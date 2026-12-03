"""MinHash signatures and banded LSH dedup for the full-corpus catalogue.

Deterministic by construction: fixed splitmix-derived coefficients and blake2b
word hashing, no RNG. Signatures are uint32 arrays so a 300K-row corpus keeps
dedup state in bounded memory.

This is the streaming-scale dedup path (128 permutations, 5-word shingles over
whitespace tokens, banded LSH). It is deliberately separate from
``pipeline.dedup``, which trades memory for exact-Jaccard precision on small
in-memory batches.
"""

from __future__ import annotations

import hashlib

import numpy as np

from pipeline.dedup import compute_exact_hash

NUM_PERMUTATIONS = 128  # MinHash permutations
BAND_ROWS = 4  # rows per LSH band
BANDS = NUM_PERMUTATIONS // BAND_ROWS
MINHASH_SOURCE_CHARS = 30_000  # signature source: first N cleaned chars
SHINGLE_K = 5  # word k-shingles
NEAR_DUP_THRESHOLD = 0.80  # signature similarity for near-duplicate

# 32-bit Mersenne prime coefficients for MinHash (fixed for reproducibility).
# Coefficients and shingle hashes are kept <= 2^31 so a*b fits in uint64
# without overflow (an overflow here biases every permutation identically).
_PRIME31 = (1 << 31) - 1


def _coeff(seed: int) -> int:
    x = (seed * 6364136223846793005 + 1442695040888963407) & ((1 << 64) - 1)
    x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9 & ((1 << 64) - 1)
    x = (x ^ (x >> 27)) * 0x94D049BB133111EB & ((1 << 64) - 1)
    x ^= x >> 31
    return (x % (_PRIME31 - 1)) + 1


_COEFF_A = np.array([_coeff(i * 2 + 1) for i in range(1, NUM_PERMUTATIONS + 1)], dtype=np.uint64)
_COEFF_B = np.array([_coeff(i * 2 + 2) for i in range(1, NUM_PERMUTATIONS + 1)], dtype=np.uint64)


def _mix64(x: np.ndarray) -> np.ndarray:
    x = x ^ (x >> np.uint64(30))
    x = x * np.uint64(0xBF58476D1CE4E5B9)
    x = x ^ (x >> np.uint64(27))
    x = x * np.uint64(0x94D049BB133111EB)
    x = x ^ (x >> np.uint64(31))
    return x


_WORD_CACHE: dict[str, int] = {}


def _word_id(word: str) -> int:
    wid = _WORD_CACHE.get(word)
    if wid is None:
        wid = int.from_bytes(hashlib.blake2b(word.encode("utf-8"), digest_size=8).digest(), "little")
        if len(_WORD_CACHE) < 3_000_000:
            _WORD_CACHE[word] = wid
    return wid


def _shingle_hashes(text: str) -> np.ndarray:
    """Word k-shingles hashed to well-distributed uint64 ids (deterministic)."""
    words = text.split()
    if len(words) < SHINGLE_K:
        if not words:
            return np.zeros(0, dtype=np.uint64)
        joined = " ".join(words).encode("utf-8")
        return np.array([int.from_bytes(hashlib.blake2b(joined, digest_size=8).digest(), "little")], dtype=np.uint64)
    # Hash each word once (cached), then combine positionally (rolling shingle).
    word_hashes = np.array([_word_id(w) for w in words], dtype=np.uint64)
    base = np.uint64(1_000_003)
    rolling = np.zeros(len(words) - SHINGLE_K + 1, dtype=np.uint64)
    for off in range(SHINGLE_K):
        wh = word_hashes[off : off + len(rolling)]
        rolling = rolling * base + wh
    return _mix64(rolling)


def minhash_signature(text: str) -> np.ndarray:
    """128-dim MinHash signature of the first MINHASH_SOURCE_CHARS of text."""
    shingles = _shingle_hashes(text[:MINHASH_SOURCE_CHARS])
    if shingles.size == 0:
        return np.zeros(NUM_PERMUTATIONS, dtype=np.uint32)
    h = shingles % np.uint64(_PRIME31)
    # (A[:, None] * h[None, :] + B[:, None]) % PRIME31 -> min over shingles.
    # A, B, h < 2^31 so the product fits uint64 without overflow.
    vals = (np.multiply.outer(_COEFF_A, h) + _COEFF_B[:, None]) % np.uint64(_PRIME31)
    sig = vals.min(axis=1).astype(np.uint32)
    return sig


def signature_similarity(sig_a: np.ndarray, sig_b: np.ndarray) -> float:
    """Fraction of equal permutation slots — unbiased Jaccard estimate."""
    if sig_a is None or sig_b is None or sig_a.size == 0:
        return 0.0
    return float(np.mean(sig_a == sig_b))


def band_keys(sig: np.ndarray) -> list[int]:
    """Banded LSH keys: hash of each consecutive BAND_ROWS signature slots."""
    keys = []
    for b in range(BANDS):
        chunk = sig[b * BAND_ROWS : (b + 1) * BAND_ROWS]
        keys.append(int.from_bytes(chunk.tobytes(), "little") & ((1 << 62) - 1))
    return keys


def normalized_hash(text: str) -> str:
    """The catalogue's exact digest. One owner lives in ``pipeline.dedup``."""
    return compute_exact_hash(text)


class BandedDeduper:
    """Global exact + near-duplicate dedup with banded MinHash LSH."""

    def __init__(self, near_dup_threshold: float = NEAR_DUP_THRESHOLD):
        self.threshold = near_dup_threshold
        self.exact_map: dict[str, int] = {}  # normalized sha256 -> story id
        self.sigs: dict[int, np.ndarray] = {}  # canonical id -> signature
        self.buckets: list[dict[int, list[int]]] = [{} for _ in range(BANDS)]

    def add_exact(self, norm_hash: str, story_id: int) -> None:
        self.exact_map[norm_hash] = story_id

    def register_canonical(self, story_id: int, sig: np.ndarray) -> None:
        self.sigs[story_id] = sig
        for band, key in enumerate(band_keys(sig)):
            self.buckets[band].setdefault(key, []).append(story_id)

    def find_duplicate(self, norm_hash: str, sig: np.ndarray) -> int | None:
        """Return canonical story id this row duplicates, else None."""
        if norm_hash in self.exact_map:
            return self.exact_map[norm_hash]
        seen: set = set()
        for band, key in enumerate(band_keys(sig)):
            for cand in self.buckets[band].get(key, ()):
                if cand in seen:
                    continue
                seen.add(cand)
                if signature_similarity(sig, self.sigs[cand]) >= self.threshold:
                    return cand
        return None

    def state_size(self) -> int:
        return len(self.exact_map)
