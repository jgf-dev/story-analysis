"""Streaming full-corpus ingestion for the insight platform.

Reads the ~18.8 GB ``stories_clean.csv`` export with bounded memory, runs the
Catalog Row adapter (``pipeline.catalog_row``) per row, then applies global
exact + near-duplicate deduplication and writes a compact SQLite catalogue.

This module owns the streaming loop only. Its parts live in focused modules:

- ``insights.minhash``      — signatures, banded LSH, dedup state
- ``insights.catalog_db``   — SQLite schema and row writer
- ``insights.checkpoint``   — resumable byte-offset checkpoint
- ``insights.error_report`` — bounded failure accounting

Design constraints (JGF-12):
- Memory bounded: batches are processed and released; signatures are uint32.
- Resumable: the byte offset lives in the catalogue's ``meta.ingest_state``;
  dedup state is rebuilt from the DB on resume.
- Deterministic: fixed hash coefficients, no RNG.

Never point this module at anything except the local copy of the internal
dataset; the download URL must not be committed or logged anywhere.
"""

from __future__ import annotations

import csv
import io
import json
import sys
import time
from collections import Counter
from dataclasses import asdict
from typing import Any

import numpy as np

from insights.catalog_db import (
    INSERT_SQL,
    PREVIEW_CHARS,
    SCHEMA,
    insert_story,
    open_db,
    story_row,
)
from insights.checkpoint import MAX_ERROR_SIGNATURES, IngestCheckpoint
from insights.error_report import (
    FAILED_ID_SAMPLE,
    ErrorReport,
    error_signature,
    report_failures,
)
from insights.minhash import (
    BAND_ROWS,
    BANDS,
    MINHASH_SOURCE_CHARS,
    NEAR_DUP_THRESHOLD,
    NUM_PERMUTATIONS,
    SHINGLE_K,
    BandedDeduper,
    band_keys,
    minhash_signature,
    normalized_hash,
    signature_similarity,
)
from pipeline.catalog_row import analyze_story, normalize_row

csv.field_size_limit(64 * 1024 * 1024)  # story fields exceed the 128KB default

BATCH_ROWS = 300  # rows per work unit
COMMIT_ROWS = 600  # rows between checkpoints

__all__ = [
    "BAND_ROWS",
    "BANDS",
    "BATCH_ROWS",
    "COMMIT_ROWS",
    "FAILED_ID_SAMPLE",
    "INSERT_SQL",
    "MAX_ERROR_SIGNATURES",
    "MINHASH_SOURCE_CHARS",
    "NEAR_DUP_THRESHOLD",
    "NUM_PERMUTATIONS",
    "PREVIEW_CHARS",
    "SCHEMA",
    "SHINGLE_K",
    "BandedDeduper",
    "ErrorReport",
    "FullCorpusIngester",
    "IngestCheckpoint",
    "band_keys",
    "error_signature",
    "insert_story",
    "main",
    "minhash_signature",
    "normalized_hash",
    "open_db",
    "process_batch",
    "process_row",
    "process_rows",
    "report_failures",
    "signature_similarity",
    "story_row",
]


# ---------------------------------------------------------------------------
# Per-row processing (worker payload)
# ---------------------------------------------------------------------------


def _catalog_id(row: dict[str, Any]) -> int | str:
    raw_id = str(row.get("id", "")).strip()
    return int(raw_id) if raw_id.isdigit() else str(row.get("id"))


def process_row(row: dict[str, Any]) -> dict[str, Any]:
    """Run the per-story pipeline on one CSV row (no dedup yet).

    Normalisation and the chain live in ``pipeline.catalog_row`` so this row and
    the batch CLI produce the same Story Analysis. This projects that analysis
    into the flat shape the SQLite writer consumes.
    """
    raw = normalize_row(row)
    analysis = analyze_story(raw)
    metrics = analysis.metrics
    quality = analysis.quality
    taxonomy = analysis.taxonomy

    return {
        "id": _catalog_id(row),
        "title": raw.title,
        "author": raw.author,
        "category": row.get("category") or "",
        "orientation": row.get("orientation") or "",
        "path": row.get("path") or "",
        "publication_date": row.get("publication_date") or "",
        "url": row.get("url") or "",
        "raw_word_count": int(row.get("word_count") or 0),
        "clean_text": analysis.clean_text,
        "metrics": asdict(metrics),
        "safety": analysis.safety.verdict.value,
        "safety_terms": list(analysis.safety.flagged_terms),
        "quality": {
            "formatting": quality.formatting_cleanliness,
            "structural": quality.structural_arc,
            "prose": quality.prose_richness,
            "dialogue": quality.dialogue_pacing,
            "tts": quality.tts_readability,
            "total": quality.total_score,
            "tier": quality.tier.value,
            "penalties": quality.penalties,
        },
        "taxonomy": {
            "tropes": taxonomy.primary_tropes,
            "archetypes": taxonomy.character_archetypes,
            "settings": taxonomy.setting,
            "heat": taxonomy.heat_level.value,
            "pov": taxonomy.point_of_view,
            "pacing": taxonomy.pacing,
            "duration_tier": taxonomy.duration_tier.value,
        },
        "tts_minutes": analysis.tts.estimated_duration_min,
    }


def process_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Worker entry: run the per-story pipeline on a batch of CSV rows.

    A failure here is recorded rather than raised so one malformed row cannot
    abort a multi-hour run. The parent MUST treat the resulting ``__error__``
    markers as a failed run (see ``main``): a systematically broken row turns
    into "processed 0 rows, exit 0" if the parent ignores them.
    """
    out = []
    for row in rows:
        try:
            out.append(process_row(row))
        except Exception as exc:  # surfaced by the writer for stats
            out.append({"__error__": f"{type(exc).__name__}: {exc}", "id": row.get("id", "?")})
    return out


def process_batch(
    pool, raw_batch: list[dict[str, Any]], workers: int | None = None
) -> list[dict[str, Any]]:
    """Process a batch, splitting it across workers for real parallelism.

    ``pool.map(func, (raw_batch,))`` submits the whole batch as a single task
    and therefore runs on one worker only. Split the batch into one contiguous
    chunk per worker so every worker participates while preserving row order.

    ``workers`` is passed explicitly so a fake pool is usable in tests; when it
    is omitted the pool's own size is used.
    """
    if pool is None:
        return process_rows(raw_batch)
    if workers is None:
        workers = getattr(pool, "_processes", 1) or 1
    n_workers = max(1, workers)
    if n_workers == 1 or len(raw_batch) <= 1:
        return pool.map(process_rows, (raw_batch,))[0]
    chunk_size = (len(raw_batch) + n_workers - 1) // n_workers
    chunks = [raw_batch[i : i + chunk_size] for i in range(0, len(raw_batch), chunk_size)]
    out: list[dict[str, Any]] = []
    for part in pool.map(process_rows, chunks):
        out.extend(part)
    return out


def _norm_text_for_hash(clean_text: str) -> str:
    return clean_text[:200_000]


# ---------------------------------------------------------------------------
# Main ingester
# ---------------------------------------------------------------------------


class FullCorpusIngester:
    def __init__(
        self,
        db_path: str,
        state_path: str | None = None,
        near_dup_threshold: float = NEAR_DUP_THRESHOLD,
    ):
        """``state_path`` is accepted for backward compatibility and ignored.

        The checkpoint lives in the catalogue's ``meta.ingest_state`` row, so the
        state and the data it describes cannot diverge.
        """
        self.db_path = db_path
        self.conn = open_db(db_path)
        self.deduper = BandedDeduper(near_dup_threshold)
        self.checkpoint = IngestCheckpoint(self.conn)
        self.errors = ErrorReport()
        self._read_rows = self.checkpoint.rows_done
        self._cur_offset = self.checkpoint.last_offset
        self._pending_since_commit = 0
        self._t_start = time.time()

    # Checkpoint is the single owner of resume state; these are conveniences.
    @property
    def rows_done(self) -> int:
        return self.checkpoint.rows_done

    @property
    def last_offset(self) -> int:
        return self.checkpoint.last_offset

    # -- dedup --------------------------------------------------------------
    def _find_duplicate(self, story: dict[str, Any]) -> tuple[int | None, np.ndarray, str]:
        """Return (dup_of, signature, norm_hash) without mutating dedup state."""
        text = story["clean_text"]
        norm_hash = normalized_hash(_norm_text_for_hash(text))
        sig = minhash_signature(text)
        return self.deduper.find_duplicate(norm_hash, sig), sig, norm_hash

    def _register_canonical(self, story_id: int, sig: np.ndarray, norm_hash: str) -> None:
        """Only called *after* a successful write, so no phantom canonical."""
        self.deduper.add_exact(norm_hash, story_id)
        self.deduper.register_canonical(story_id, sig)

    # -- writer --------------------------------------------------------------
    def _write(
        self,
        story: dict[str, Any],
        is_canonical: bool,
        dup_of: int | None,
        sig: np.ndarray | None,
        norm_hash: str,
    ) -> None:
        sig_bytes = sig.tobytes() if sig is not None else None
        insert_story(self.conn, story, is_canonical, dup_of, sig_bytes, norm_hash)

    # -- main loop -----------------------------------------------------------
    def ingest(self, csv_path: str, limit: int | None = None, progress_every: int = 20000, workers: int = 2) -> dict[str, Any]:
        from multiprocessing import get_context

        stats = Counter()
        canonical_stats = Counter()
        self.errors.reset()
        self._load_dedup_state()
        self.checkpoint.load_seen_ids()
        self._read_rows = self.checkpoint.rows_done
        fieldnames = self._fieldnames(csv_path)
        ctx = get_context("fork")

        def read_batches():
            """Yield raw row batches while tracking byte-offset checkpoints."""
            with open(csv_path, "r", encoding="utf-8", errors="replace", newline="") as f:
                if self.checkpoint.last_offset:
                    # last_offset is always a completed-record boundary (it is
                    # captured only after a full CSV record is parsed), so seek
                    # lands exactly at the start of the next record. Do NOT
                    # readline() here: that would discard the first line of the
                    # next record and misalign every following multi-line row.
                    f.seek(self.last_offset)
                else:
                    f.readline()  # skip CSV header
                buf: list[str] = []
                quote_count = 0
                batch: list[dict[str, Any]] = []
                offset = self.last_offset
                # `limit` counts rows *processed*, not rows read. On a resumed
                # run the first rows from `last_offset` are usually already in
                # `seen_ids`; counting them would let the limit be consumed
                # entirely by rereads, so the run would stop before reaching a
                # single new row.
                new_rows = 0
                while True:
                    line = f.readline()
                    if not line:
                        break
                    buf.append(line)
                    quote_count += line.count('"')
                    if quote_count % 2 == 0:
                        # Complete CSV record (quotes balanced): parse it.
                        row = next(csv.reader(io.StringIO("".join(buf))))
                        buf = []
                        quote_count = 0
                        parsed = {name: row[i] if i < len(row) else "" for i, name in enumerate(fieldnames)}
                        batch.append(parsed)
                        self._read_rows += 1
                        offset = f.tell()
                        if _catalog_id(parsed) not in self.checkpoint.seen_ids:
                            new_rows += 1
                            if limit and new_rows >= limit:
                                yield batch, offset, True
                                return
                        if len(batch) >= BATCH_ROWS:
                            yield batch, offset, False
                            batch = []
                if batch:
                    yield batch, offset, True

        self._read_rows = self.rows_done
        pool = ctx.Pool(processes=max(1, workers)) if workers > 1 else None
        try:
            for raw_batch, offset, _is_last in read_batches():
                stories = process_batch(pool, raw_batch, workers=workers)
                self._flush_batch(stories, offset, stats, canonical_stats)
                if self.rows_done % progress_every < BATCH_ROWS and self.rows_done:
                    self._log_progress(stats)
        finally:
            if pool is not None:
                pool.close()
                pool.join()
        self.checkpoint.rows_done = self._read_rows
        # Record the offset the reader actually reached. Without this, a run
        # that ends before `COMMIT_ROWS` pending rows leaves `last_offset` at
        # 0 while storing `rows_done`, and every later resume rereads the file
        # from the top. Only advance on an unblocked run: a failed batch must
        # keep the checkpoint behind it (see `checkpoint.py`).
        if not stats["blocked_batches"] and self._cur_offset is not None:
            self.checkpoint.last_offset = self._cur_offset
        self.checkpoint.save(self.errors.types)
        elected = self._elect_canonicals()
        return self._final_stats(stats, canonical_stats, elected)

    def _elect_canonicals(self) -> int:
        """Re-point each cluster at its highest-scoring member.

        INGESTION_SPECIFICATION Stage 4: "Highest score among cluster members is
        elected ``is_canonical = True``". The streaming loop elects first-seen,
        because a cluster is still forming while rows stream past; this corrects
        that once the batch is written.

        Runs against the catalogue rather than in memory, so it also works on a
        resumed run and is idempotent. Returns the number of clusters whose
        canonical changed.
        """
        conn = self.conn
        # Recover clusters: canonical rows plus the duplicates pointing at them.
        clusters: dict[int, list[int]] = {}
        for sid, dup_of in conn.execute(
            "SELECT id, dup_of FROM stories WHERE dup_of IS NOT NULL"
        ):
            clusters.setdefault(dup_of, []).append(sid)
        for (sid,) in conn.execute("SELECT id FROM stories WHERE is_canonical=1"):
            clusters.setdefault(sid, []).append(sid)

        # Repair orphans: a row that is neither canonical nor has dup_of belongs
        # to no cluster, so it is invisible to every aggregate. They arise from
        # older ingests (the observed cases are empty stories sharing
        # exact_hash = ""). Group them by exact_hash — their real identity — and
        # elect one canonical for each group. An empty hash is a real identity
        # here: every empty story is the same empty story.
        orphans = conn.execute(
            "SELECT id, exact_hash FROM stories WHERE is_canonical=0 AND dup_of IS NULL"
        ).fetchall()
        by_hash: dict[str, list[int]] = {}
        for sid, exact_hash in orphans:
            by_hash.setdefault(exact_hash, []).append(sid)
        for group in by_hash.values():
            # One cluster per hash. The first id is a placeholder canonical; the
            # score-based election below then normalises every member and picks
            # the winner, which for equal scores is the lowest id (deterministic).
            clusters[group[0]] = group

        moved = 0
        for old_canonical, members in clusters.items():
            best = conn.execute(
                "SELECT id FROM stories WHERE id IN ({}) "
                "ORDER BY quality_total DESC, id ASC LIMIT 1".format(
                    ",".join("?" * len(members))
                ),
                members,
            ).fetchone()[0]

            # Normalise EVERY member, not only when the winner changes: an orphan
            # folded into a cluster needs its dup_of set even when the leader
            # already scores highest.
            for member in members:
                if member == best:
                    continue
                conn.execute(
                    "UPDATE stories SET is_canonical=0, dup_of=? WHERE id=?",
                    (best, member),
                )
            conn.execute(
                "UPDATE stories SET is_canonical=1, dup_of=NULL WHERE id=?", (best,)
            )

            # Move the stored full text to the new canonical. Every eligible row
            # now has a blob of its own (see `catalog_db.is_text_eligible`), so
            # the winner normally already owns one; borrow the demoted leader's
            # only when it does not, which is what rescues rows written by an
            # older ingest that stored text for the provisional canonical alone.
            has_best = conn.execute(
                "SELECT 1 FROM story_text WHERE id=?", (best,)
            ).fetchone()
            if not has_best:
                row = conn.execute(
                    "SELECT full_text FROM story_text WHERE id=?", (old_canonical,)
                ).fetchone()
                if row is not None:
                    conn.execute(
                        "INSERT OR REPLACE INTO story_text (id, full_text) VALUES (?,?)",
                        (best, row[0]),
                    )

            if best != old_canonical:
                moved += 1

        # Drop every body that does not belong to a canonical row, in one
        # statement rather than per cluster: `story_text` means "the canonical's
        # body", and because eligibility no longer depends on canonical status
        # every duplicate stored one too. Doing this after the loop also covers
        # clusters whose leader did not change, and keeps the cost independent of
        # the number of clusters.
        pruned = conn.execute(
            "DELETE FROM story_text WHERE id NOT IN "
            "(SELECT id FROM stories WHERE is_canonical=1)"
        ).rowcount

        # Commit unconditionally: orphan repairs change rows even when no
        # canonical moved.
        conn.commit()
        if moved:
            print(f"[ingest] elected a higher-scoring canonical in {moved:,} cluster(s)", flush=True)
        if orphans:
            print(f"[ingest] repaired {len(orphans):,} row(s) that belonged to no cluster", flush=True)
        if pruned:
            print(f"[ingest] pruned {pruned:,} non-canonical stored text blob(s)", flush=True)
        return moved

    def _fieldnames(self, csv_path: str) -> list[str]:
        with open(csv_path, "r", encoding="utf-8", errors="replace", newline="") as f:
            return next(csv.reader(f))

    def _load_dedup_state(self) -> None:
        """Rebuild exact map + LSH buckets from committed canonical rows."""
        for norm_hash, sid, sig_blob in self.conn.execute(
            "SELECT exact_hash, id, sig FROM stories WHERE is_canonical=1 AND sig IS NOT NULL"
        ):
            self.deduper.add_exact(norm_hash, sid)
            if sig_blob is not None:
                self.deduper.register_canonical(sid, np.frombuffer(sig_blob, dtype=np.uint32))

    def _flush_batch(self, stories: list[dict[str, Any]], offset: int, stats, canonical_stats) -> None:
        batch_failed = 0
        for story in stories:
            if story.get("__error__"):
                batch_failed += 1
                stats["errors"] += 1
                self.errors.record("pipeline", story["__error__"], story.get("id"))
                if stats["errors"] <= 20:
                    print(f"[ingest] row {story.get('id')} error: {story['__error__']}", flush=True)
                continue
            story_id = story["id"]
            if story_id in self.checkpoint.seen_ids:
                stats["reprocessed_skips"] += 1
                continue

            dedup_failed = False
            try:
                dup_of, sig, norm_hash = self._find_duplicate(story)
            except Exception as exc:
                stats["dedup_errors"] += 1
                batch_failed += 1
                self.errors.record("dedup", f"{type(exc).__name__}: {exc}", story_id)
                dup_of = None
                # Keep the row but never register this placeholder signature:
                # an all-zero signature matches every other zero signature at
                # similarity 1.0, which would falsely deduplicate every later
                # row that also failed dedup.
                sig = np.zeros(NUM_PERMUTATIONS, dtype=np.uint32)
                norm_hash = normalized_hash(_norm_text_for_hash(story["clean_text"]))
                dedup_failed = True

            is_canonical = dup_of is None
            try:
                self._write(story, is_canonical, dup_of, sig, norm_hash)
            except Exception as exc:
                # One malformed row must not abort a multi-hour full-corpus run.
                stats["write_errors"] += 1
                batch_failed += 1
                self.errors.record("write", f"{type(exc).__name__}: {exc}", story_id)
                if stats["write_errors"] <= 20:
                    print(f"[ingest] row {story_id} write error: {type(exc).__name__}: {exc}", flush=True)
                continue

            # Register only after the row is committed: a failed write must not
            # leave a canonical id in the dedup state with no row behind it. A
            # row whose dedup failed is also skipped, so its placeholder
            # signature never enters the index.
            if is_canonical and not dedup_failed:
                self._register_canonical(story_id, sig, norm_hash)

            self.checkpoint.seen_ids.add(story_id)
            stats["processed"] += 1
            if is_canonical:
                canonical_stats["canonical"] += 1
                canonical_stats[story["quality"]["tier"]] += 1
                canonical_stats["safety_" + story["safety"]] += 1
            else:
                canonical_stats["duplicates"] += 1
            self._pending_since_commit += 1

        self._cur_offset = offset
        if batch_failed:
            # A row in this batch raised. Advancing the checkpoint past it
            # would permanently skip it (last_offset is only ever seeked to,
            # never replayed), so the whole batch is retried by the next run.
            # Successful rows are still committed so the retry can skip them
            # cheaply via seen_ids instead of re-inserting (which would hit the
            # primary key); only the offset is held.
            self.conn.commit()
            self._pending_since_commit = 0
            stats["blocked_batches"] += 1
            print(
                f"[ingest] checkpoint held at offset {self.checkpoint.last_offset}: "
                f"{batch_failed} row(s) in this batch failed; they will be retried "
                "on the next run",
                flush=True,
            )
        elif not stats["blocked_batches"] and self._pending_since_commit >= COMMIT_ROWS:
            # The blocked_batches guard is sticky for the whole run: once any
            # batch has failed, a later successful batch must not advance the
            # checkpoint past the failed rows either.
            self.checkpoint.advance(self._cur_offset, self._read_rows)
            self._pending_since_commit = 0

    def _log_progress(self, stats) -> None:
        elapsed = max(time.time() - self._t_start, 0.001)
        print(
            f"[ingest] rows={self.rows_done} elapsed={elapsed / 60:.1f}min "
            f"rate={self.rows_done / elapsed:.0f}rows/s errors={stats['errors']}",
            flush=True,
        )
        if self._pending_since_commit:
            self.conn.commit()
            if stats["blocked_batches"]:
                print("[ingest] checkpoint held (a batch failed since the last commit); progress is not advanced past failed rows", flush=True)
            else:
                self.checkpoint.last_offset = self._cur_offset
            self.checkpoint.save(self.errors.types)
            self._pending_since_commit = 0

    def _final_stats(self, stats, canonical_stats, elected: int = 0) -> dict[str, Any]:
        total_errors = stats["errors"] + stats["write_errors"] + stats["dedup_errors"]
        return {
            "rows_done": self.rows_done,
            "processed": stats["processed"],
            "errors": stats["errors"],
            "write_errors": stats["write_errors"],
            "dedup_errors": stats["dedup_errors"],
            "total_errors": total_errors,
            "blocked_batches": stats["blocked_batches"],
            "error_types": dict(self.errors.types.most_common()),
            "unprocessed_ids": list(self.errors.failed_ids),
            "reprocessed_skips": stats["reprocessed_skips"],
            "canonical": canonical_stats["canonical"],
            "duplicates": canonical_stats["duplicates"],
            "canonicals_elected": elected,
            "tiers": {k: v for k, v in canonical_stats.items() if k.startswith("Tier")},
            "safety": {k[7:]: v for k, v in canonical_stats.items() if k.startswith("safety_")},
        }


def main(argv: list[str] | None = None) -> None:
    import argparse

    p = argparse.ArgumentParser(description="Full-corpus streaming ingestion (JGF-12)")
    p.add_argument("--csv", required=True, help="Path to local stories_clean.csv")
    p.add_argument("--db", required=True, help="Output SQLite catalog path")
    p.add_argument("--limit", type=int, default=None, help="Stop after N rows (testing)")
    p.add_argument("--workers", type=int, default=2, help="Row-processing workers")
    p.add_argument("--allow-errors", action="store_true", help="Exit 0 even when rows failed (default: fail the run)")
    args = p.parse_args(argv)
    ingester = FullCorpusIngester(args.db)
    result = ingester.ingest(args.csv, limit=args.limit, workers=args.workers)
    print(json.dumps(result, indent=2))
    with open(args.db + ".ingest_result.json", "w") as f:
        json.dump(result, f, indent=2)
    if result["total_errors"]:
        report_failures(result)
        if not args.allow_errors:
            sys.exit(1)


if __name__ == "__main__":
    main()
