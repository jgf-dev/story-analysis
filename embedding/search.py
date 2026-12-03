"""CLI for dense-vector search over the exported story chunk embeddings.

The frozen export in ``data/chunks/`` (written once by the now-unreachable
Elasticsearch exporter) holds one Parquet shard per slice with the schema
``(id, chunk_index, start_offset, end_offset, chunk_text, embedding:
fixed_size_list<float32>[1024])``. This module is the CLI entrypoint for that
query path, backed by :mod:`embedding.data_loading`,
:mod:`embedding.vector_index`, :mod:`embedding.text_encoder` and
:func:`embedding.search_engine.search_chunks`.

Run it with::

    python -m embedding.search "a first time story at summer camp" --top-k 10

``--sample`` reads ``samples/faiss_embedding_chunks_sample.jsonl`` (chunk text,
no vectors) and encodes it with the model's ``document`` prompt before searching.

The first ``--sample`` run downloads the Jina model into the Hugging Face cache.
Chunk text is not copied into the index; resolve it from the Parquet shard using
``(story_id, chunk_index)``.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from dataclasses import asdict
from pathlib import Path

import faiss

from embedding.data_loading import (
    DEFAULT_BATCH_SIZE,
    DEFAULT_ENCODE_BATCH_SIZE,
    DEFAULT_PARQUET_DIR,
    DEFAULT_SAMPLE_PATH,
    EmbeddingDataError,
)
from embedding.search_engine import search_chunks
from embedding.text_encoder import DEFAULT_MODEL, TASKS, JinaTextEncoder
from embedding.vector_index import ChunkVectorIndex

__all__ = ["main"]


def _positive_int(value: str) -> int:
    number = int(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Search story chunk embeddings with Faiss and Jina v5."
    )
    parser.add_argument("queries", nargs="+", help="plaintext query string(s)")
    source = parser.add_mutually_exclusive_group()
    source.add_argument(
        "--parquet-dir",
        type=Path,
        default=DEFAULT_PARQUET_DIR,
        help=f"directory of chunk shards (default: {DEFAULT_PARQUET_DIR})",
    )
    source.add_argument(
        "--sample",
        action="store_true",
        help=(
            f"build from {DEFAULT_SAMPLE_PATH} and encode its chunk text "
            "locally with the document prompt"
        ),
    )
    parser.add_argument("--top-k", type=_positive_int, default=10)
    parser.add_argument(
        "--batch-size",
        type=_positive_int,
        default=DEFAULT_BATCH_SIZE,
        help="Parquet rows read per batch while building the index",
    )
    parser.add_argument(
        "--encode-batch-size",
        type=_positive_int,
        default=DEFAULT_ENCODE_BATCH_SIZE,
        help="sample chunks encoded per model call",
    )
    parser.add_argument(
        "--max-length",
        type=_positive_int,
        default=None,
        help="token limit for local sample encoding (default: model maximum)",
    )
    parser.add_argument(
        "--max-vectors",
        type=_positive_int,
        default=None,
        help="index only the first N vectors (for smoke tests)",
    )
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument(
        "--device", default=None, help="torch device (default: auto: cuda, else cpu)"
    )
    parser.add_argument("--task", choices=TASKS, default="retrieval")
    parser.add_argument(
        "--threads", type=_positive_int, default=None, help="Faiss CPU thread count"
    )
    parser.add_argument(
        "--json", action="store_true", dest="as_json", help="print JSON results"
    )
    return parser


def _load(args: argparse.Namespace) -> tuple[ChunkVectorIndex, JinaTextEncoder, Path]:
    """Build the index and encoder for one CLI invocation."""
    if args.sample:
        encoder = JinaTextEncoder(
            args.model,
            device=args.device,
            task=args.task,
            encode_batch_size=args.encode_batch_size,
            max_length=args.max_length,
        )
        index = ChunkVectorIndex.from_sample(
            batch_size=args.encode_batch_size,
            max_vectors=args.max_vectors,
            encoder=encoder,
        )
        return index, encoder, DEFAULT_SAMPLE_PATH

    index = ChunkVectorIndex.from_parquet(
        args.parquet_dir,
        batch_size=args.batch_size,
        max_vectors=args.max_vectors,
    )
    encoder = JinaTextEncoder(
        args.model,
        device=args.device,
        task=args.task,
        dimension=index.dimension,
    )
    return index, encoder, args.parquet_dir


def _render_results(results: list[dict[str, object]], *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(results, indent=2))
        return
    for result in results:
        print(f"\n{result['query']}")
        for rank, hit in enumerate(result["hits"], start=1):
            print(
                f"{rank:>3}. score={hit['score']:.4f} "
                f"story={hit['story_id']} chunk={hit['chunk_index']}"
            )


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.threads is not None:
        faiss.omp_set_num_threads(args.threads)

    try:
        index, encoder, source_name = _load(args)
    except (FileNotFoundError, EmbeddingDataError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(
        f"Indexed {index.size:,} chunk vectors from {source_name}",
        file=sys.stderr,
    )
    results = [
        {
            "query": query,
            "hits": [asdict(hit) for hit in search_chunks(index, encoder, query, top_k=args.top_k)],
        }
        for query in args.queries
    ]
    _render_results(results, as_json=args.as_json)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
