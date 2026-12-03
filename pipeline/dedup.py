"""Deduplication and near-duplicate clustering engine for story archives."""

from __future__ import annotations
import hashlib
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Set, Tuple


def compute_exact_hash(text: str) -> str:
    """Compute the normalized SHA-256 digest of a story body.

    The single owner of the digest contract: casing and any run of whitespace
    collapse to a single space before hashing. ``insights.corpus_prep`` calls
    this so the batch and streaming catalogues produce identical digests.
    """
    normalized = " ".join(text.lower().split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def generate_shingles(text: str, k: int = 4) -> Set[str]:
    """Generate word k-shingles from text for Jaccard / MinHash estimation."""
    words = re.findall(r"\b\w+\b", text.lower())
    if len(words) < k:
        return set([" ".join(words)]) if words else set()
    return {" ".join(words[i:i + k]) for i in range(len(words) - k + 1)}


def jaccard_similarity(set_a: Set[str], set_b: Set[str]) -> float:
    """Compute exact Jaccard similarity between two shingle sets."""
    if not set_a and not set_b:
        return 1.0
    if not set_a or not set_b:
        return 0.0
    intersection = len(set_a.intersection(set_b))
    union = len(set_a.union(set_b))
    return round(intersection / union, 4) if union > 0 else 0.0


NUM_PERMUTATIONS = 64
PRIME = 4294967311
COEFF_A = [(i * 10007 + 3) % PRIME for i in range(1, NUM_PERMUTATIONS + 1)]
COEFF_B = [(i * 20011 + 7) % PRIME for i in range(1, NUM_PERMUTATIONS + 1)]


class MinHashSignature:
    """Lightweight 64-bit MinHash signature generator for fast LSH clustering."""
    NUM_PERMUTATIONS = NUM_PERMUTATIONS
    PRIME = PRIME
    COEFF_A = COEFF_A
    COEFF_B = COEFF_B

    @classmethod
    def compute(cls, shingles: Set[str]) -> List[int]:
        if not shingles:
            return [0] * cls.NUM_PERMUTATIONS

        # Hash each shingle to a 32-bit uint
        shingle_hashes = [
            int(hashlib.md5(s.encode("utf-8")).hexdigest()[:8], 16)
            for s in shingles
        ]

        sig = []
        for i in range(cls.NUM_PERMUTATIONS):
            a = cls.COEFF_A[i]
            b = cls.COEFF_B[i]
            min_val = min((a * h + b) % cls.PRIME for h in shingle_hashes)
            sig.append(min_val)
        return sig

    @classmethod
    def similarity(cls, sig_a: List[int], sig_b: List[int]) -> float:
        if len(sig_a) != len(sig_b) or not sig_a:
            return 0.0
        matches = sum(1 for a, b in zip(sig_a, sig_b) if a == b)
        return round(matches / len(sig_a), 4)


@dataclass(frozen=True)
class DedupDecision:
    """The answer to "is this Story canonical?".

    Carries the exact hash across the seam so callers never need to reach into
    the deduplicator's private maps to recover it.
    """

    is_canonical: bool
    cluster_id: str | None
    similarity: float
    exact_hash: str


class StoryDeduplicator:
    """Orchestrates exact deduplication and near-duplicate clustering."""

    def __init__(self, near_dup_threshold: float = 0.80):
        self.near_dup_threshold = near_dup_threshold
        self._exact_hash_map: Dict[str, str] = {}  # hash -> canonical_id
        self._cluster_signatures: Dict[str, Tuple[List[int], Set[str]]] = {}
        self._clusters: Dict[str, List[str]] = {}  # canonical_id -> [member_ids]
        self._cluster_of: Dict[str, str] = {}  # member_id -> canonical_id
        self._scores: Dict[str, float] = {}  # member_id -> quality score

    def process_story(self, story_id: str, text: str, quality_score: float = 0.0) -> DedupDecision:
        """Evaluate one story for deduplication.

        The returned decision is provisional: canonical selection is *score
        based* (INGESTION_SPECIFICATION Stage 4), but a cluster is still growing
        while the batch runs, so the winner can change when a better copy
        arrives. Call :meth:`elect_canonicals` once the batch is complete; it
        re-points each cluster at its highest-scoring member and reports what
        changed. Until then the first-seen member is canonical, so a single
        ``process_story`` call is still usable on its own.
        """
        exact_h = compute_exact_hash(text)
        self._scores[story_id] = quality_score

        # 1. Exact duplicate check
        if exact_h in self._exact_hash_map:
            canonical_id = self._exact_hash_map[exact_h]
            self._clusters.setdefault(canonical_id, []).append(story_id)
            self._cluster_of[story_id] = canonical_id
            return DedupDecision(False, canonical_id, 1.0, exact_h)

        # 2. Near-duplicate check using MinHash + Jaccard verification
        shingles = generate_shingles(text, k=4)
        sig = MinHashSignature.compute(shingles)

        for canonical_id, (can_sig, can_shingles) in self._cluster_signatures.items():
            est_sim = MinHashSignature.similarity(sig, can_sig)
            # If MinHash indicates potential match, verify with exact Jaccard
            if est_sim >= (self.near_dup_threshold - 0.10):
                exact_sim = jaccard_similarity(shingles, can_shingles)
                if exact_sim >= self.near_dup_threshold:
                    self._clusters.setdefault(canonical_id, []).append(story_id)
                    self._cluster_of[story_id] = canonical_id
                    return DedupDecision(False, canonical_id, exact_sim, exact_h)

        # 3. New unique cluster canonical
        self._exact_hash_map[exact_h] = story_id
        self._cluster_signatures[story_id] = (sig, shingles)
        self._clusters[story_id] = [story_id]
        self._cluster_of[story_id] = story_id
        return DedupDecision(True, story_id, 0.0, exact_h)

    def duplicate_count(self, story_id: str) -> int:
        """How many *other* stories share this story's cluster.

        Zero for a story that is its own cluster, and zero for an id never seen.
        Because a cluster grows as later duplicates arrive, this is only final
        after the batch has been processed — hence querying it rather than
        returning it from ``process_story``.
        """
        canonical_id = self._cluster_of.get(story_id)
        if canonical_id is None:
            return 0
        return len(self._clusters.get(canonical_id, ())) - 1

    def canonical_of(self, story_id: str) -> str | None:
        """The canonical id of this story's cluster, or None if never seen."""
        return self._cluster_of.get(story_id)

    def is_canonical(self, story_id: str) -> bool:
        return self._cluster_of.get(story_id) == story_id

    def elect_canonicals(self) -> Dict[str, str]:
        """Re-point every cluster at its highest-scoring member.

        INGESTION_SPECIFICATION Stage 4: "Highest score among cluster members is
        elected ``is_canonical = True``". Run this once the batch is complete;
        it is a no-op when the first-seen member already scores highest.

        Ties keep the first-seen member, so behaviour is deterministic and
        unchanged for equal scores.

        Returns a mapping of ``old_canonical_id -> new_canonical_id`` for the
        clusters whose winner changed, so callers can report what moved.
        """
        moved: Dict[str, str] = {}
        for old_canonical, members in list(self._clusters.items()):
            # max() with a stable key over arrival order keeps ties first-seen.
            best = max(members, key=lambda sid: (self._scores.get(sid, 0.0), -members.index(sid)))
            if best == old_canonical:
                continue
            self._clusters[best] = members
            del self._clusters[old_canonical]
            for member in members:
                self._cluster_of[member] = best

            # Every lookup keyed by canonical id must follow the move, or a later
            # batch dedups against the demoted leader: `_exact_hash_map` would
            # return it for an exact copy, and `_cluster_signatures` would make
            # near-duplicates cluster under an id that is no longer canonical.
            for norm_hash, canonical_id in list(self._exact_hash_map.items()):
                if canonical_id == old_canonical:
                    self._exact_hash_map[norm_hash] = best
            if old_canonical in self._cluster_signatures:
                self._cluster_signatures[best] = self._cluster_signatures.pop(old_canonical)

            moved[old_canonical] = best
        return moved

    @staticmethod
    def extract_series_metadata(title: str) -> Dict[str, Any]:
        """Detect if story belongs to a serialized installment (e.g. 'Part 2', 'Chapter 3')."""
        part_match = re.search(r"\b(part|chapter|ch\.|pt\.)\s*(\d+)(?:\s*(?:of|/)\s*(\d+))?", title, re.IGNORECASE)
        if part_match:
            part_num = int(part_match.group(2))
            total_parts = int(part_match.group(3)) if part_match.group(3) else None
            # Normalized series base title
            series_name = re.sub(r"[\(\[\{]?(?:part|chapter|ch\.|pt\.)\s*\d+.*$", "", title, flags=re.IGNORECASE).strip(" -:[]()")
            return {
                "is_series": True,
                "series_name": series_name or title,
                "part_number": part_num,
                "total_parts": total_parts
            }
        return {"is_series": False, "series_name": title, "part_number": 1, "total_parts": None}
