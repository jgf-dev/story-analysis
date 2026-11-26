from __future__ import annotations

from typing import Any

import numpy as np

NUM_PERMUTATIONS: int
BAND_ROWS: int
BANDS: int
MINHASH_SOURCE_CHARS: int
SHINGLE_K: int
NEAR_DUP_THRESHOLD: float


def minhash_signature(text: str) -> np.ndarray: ...


def signature_similarity(sig_a: np.ndarray, sig_b: np.ndarray) -> float: ...


def band_keys(sig: np.ndarray) -> list[int]: ...


def normalized_hash(text: str) -> str: ...


class BandedDeduper:
    threshold: float
    exact_map: dict[str, int]
    sigs: dict[int, np.ndarray]
    buckets: list[dict[int, list[int]]]

    def __init__(self, near_dup_threshold: float = ...) -> None: ...

    def add_exact(self, norm_hash: str, story_id: int) -> None: ...

    def register_canonical(self, story_id: int, sig: np.ndarray) -> None: ...

    def find_duplicate(self, norm_hash: str, sig: np.ndarray) -> int | None: ...

    def state_size(self) -> int: ...
