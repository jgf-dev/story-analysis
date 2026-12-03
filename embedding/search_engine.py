"""Chunk search: encode a plaintext query and rank it against the Faiss index.

The whole "search" concept is one function. It owns the single dimension check
that used to be duplicated across the index, the encoder and the old engine
class. Callers build the index (``ChunkVectorIndex.from_parquet`` /
``from_sample``) and pass any ``TextEncoder``.
"""

from __future__ import annotations

from embedding.text_encoder import TextEncoder
from embedding.vector_index import ChunkVectorIndex, SearchHit


def search_chunks(
    index: ChunkVectorIndex,
    encoder: TextEncoder,
    query: str,
    top_k: int = 10,
) -> list[SearchHit]:
    """Return the ``top_k`` most cosine-similar chunks for ``query``.

    Raises ``ValueError`` if the encoder and index disagree on dimension, which
    is the one invariant that spanned three modules before.
    """
    if index.dimension != encoder.dimension:
        raise ValueError(
            f"index dimension {index.dimension} does not match "
            f"encoder dimension {encoder.dimension}"
        )
    return index.search(encoder.encode_query(query), top_k=top_k)
