"""Dedup-agreement baseline: do the two MinHash implementations agree?

`pipeline/dedup.py` (batch: 64 permutations, 4-word shingles over `re.findall`,
exact-Jaccard verification, full shingle sets) and `insights/minhash.py`
(streaming: 128 permutations, 5-word shingles over `split()`, banded LSH,
uint32) are separate on purpose. This measures how often they label the same
pair a duplicate, so "unify them" can be decided on evidence.

Ground truth is the catalogue's own `dup_of` column: the streaming path already
labelled 311K real rows. Agreement is measured against that, not against taste.

Usage:
    python scripts/dedup_agreement.py --db data/catalog.sqlite --limit 400
    python scripts/dedup_agreement.py --db data/catalog.sqlite --limit 400 --json

Reads the local catalogue only. No network.
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from insights.minhash import minhash_signature as stream_signature
from insights.minhash import signature_similarity as stream_similarity
from pipeline.dedup import (
    MinHashSignature as BatchSignature,
    generate_shingles,
    jaccard_similarity,
)


def load_stories(db_path: str, limit: int, seed: int = 0) -> list[tuple[int, int | None, str]]:
    """Return ``(id, dup_of, text)`` for sampled rows, plus their known duplicates.

    Uses stored full text when available, else the 8K preview.
    """
    conn = sqlite3.connect(db_path)
    try:
        # Canonical rows that have at least one duplicate, so we can sample both
        # sides of a real pair.
        canonical_with_dups = [
            sid for (sid,) in conn.execute(
                "SELECT id FROM stories s WHERE is_canonical=1 AND EXISTS "
                "(SELECT 1 FROM stories d WHERE d.dup_of=s.id) LIMIT 5000"
            )
        ]
        random.Random(seed).shuffle(canonical_with_dups)
        chosen = canonical_with_dups[: max(1, limit // 2)]

        out: list[tuple[int, int | None, str]] = []
        for cid in chosen:
            for sid, dup_of in conn.execute(
                "SELECT id, dup_of FROM stories WHERE id=? OR dup_of=? LIMIT 2",
                (cid, cid),
            ).fetchall():
                blob = conn.execute(
                    "SELECT full_text FROM story_text WHERE id=?", (sid,)
                ).fetchone()
                if blob and blob[0]:
                    text = zlib.decompress(blob[0]).decode("utf-8", "replace")
                else:
                    row = conn.execute("SELECT preview FROM stories WHERE id=?", (sid,)).fetchone()
                    text = (row[0] if row else "") or ""
                if text.strip():
                    out.append((sid, dup_of, text))
        return out
    finally:
        conn.close()


def main() -> None:
    p = argparse.ArgumentParser(description="Measure agreement between the two dedup paths")
    p.add_argument("--db", required=True)
    p.add_argument("--limit", type=int, default=400)
    p.add_argument("--threshold", type=float, default=0.80)
    p.add_argument("--json", action="store_true")
    args = p.parse_args()

    stories = load_stories(args.db, args.limit)
    by_id = {sid: text for sid, _, text in stories}

    # 1. Does each path reproduce the catalogue's own exact-duplicate pairs?
    real_pairs = [(sid, dup_of) for sid, dup_of, _ in stories if dup_of is not None]
    batch_agree = stream_agree = both = 0
    for sid, dup_of in real_pairs:
        if sid not in by_id or dup_of not in by_id:
            continue
        ta, tb = by_id[sid], by_id[dup_of]

        batch_sim = BatchSignature.similarity(
            BatchSignature.compute(generate_shingles(ta, k=4)),
            BatchSignature.compute(generate_shingles(tb, k=4)),
        )
        batch_verdict = (
            batch_sim >= args.threshold - 0.10
            and jaccard_similarity(generate_shingles(ta), generate_shingles(tb)) >= args.threshold
        )
        stream_verdict = (
            stream_similarity(stream_signature(ta), stream_signature(tb)) >= args.threshold
        )
        batch_agree += batch_verdict
        stream_agree += stream_verdict
        both += batch_verdict and stream_verdict

    # 2. Do they agree on random non-duplicate pairs (false-positive check)?
    ids = list(by_id)
    rng = random.Random(1)
    fp_batch = fp_stream = 0
    trials = min(len(ids) * 4, 2000)
    for _ in range(trials):
        a, b = rng.sample(ids, 2)
        if a == b:
            continue
        ta, tb = by_id[a], by_id[b]
        if BatchSignature.similarity(
            BatchSignature.compute(generate_shingles(ta, k=4)),
            BatchSignature.compute(generate_shingles(tb, k=4)),
        ) >= args.threshold:
            fp_batch += 1
        if stream_similarity(stream_signature(ta), stream_signature(tb)) >= args.threshold:
            fp_stream += 1

    n = len(real_pairs)
    result = {
        "stories_loaded": len(stories),
        "known_duplicate_pairs": n,
        "recall_on_known_dups": {
            "batch": round(batch_agree / n, 4) if n else None,
            "stream": round(stream_agree / n, 4) if n else None,
            "both": round(both / n, 4) if n else None,
        },
        "false_positive_pairs": {"batch": fp_batch, "stream": fp_stream, "trials": trials},
    }
    if args.json:
        print(json.dumps(result, indent=2))
        return
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
