---
description: All architecture deepening steps implemented; catalog row adapter and dedup seam done, Elasticsearch endpoint removed.
---
# Plan: deepened catalog row + dedup seam (all 8 candidates scoped)

**Date**: 2026-11-24
**Source**: `/improve-codebase-architecture` review (8 candidates).
**User direction**: implement candidates **1** and **2**; plan **all** recommendations; write the plan into the repo **before** any code change.

## Approved scope for this pass

| Step | What | Authorized |
| --- | --- | --- |
| 0 | Write this plan into `docs/plans/architecture-deepening/plan.md` | **done** |
| 1 | One adapter for the catalog row (`pipeline/catalog_row.py`) | **done** |
| 2 | `StoryDeduplicator` seam (`DedupDecision`) | **done** |
| 3 | Split `corpus_prep` | **done** |
| 4 | Collapse search engine + archive dead exporters | **done** |
| 5 | Delete `parse/` | **done** |
| 6 | Data-driven micro-drama adapter | **done** |
| 7 | One owner for safety rules | **done** |
| 8 | Typed `StoryMetrics` | **done** |

All nine steps are implemented. Verification: `pytest` is **143 passed** (from
the 103 baseline), `ruff --select F,E9` is clean on changed source, and dense
search was exercised offline against the frozen `data/chunks/` shards. See
`CHANGELOG.md` `[Unreleased]` for the entry per change.

## Follow-up outcomes

- **Step 2 deviation resolved: keep both MinHash implementations.** The plan
  required a baseline before unifying them. Measured with the new
  `scripts/dedup_agreement.py` on the real catalogue: 97.3% agreement on 150
  true near-duplicate pairs, with the batch path a strict subset of the
  streaming path. They stay separate because no independent ground truth exists
  to validate a merge — see `docs/adr/0002-two-dedup-implementations.md` and
  `docs/plans/architecture-deepening/dedup-baseline.md`.
- **Vector search verified end to end without Elasticsearch.** The full frozen
  export indexes 1,831,983 vectors across all four shards in ~60s, and `--sample`
  works with the real Jina model (200 chunks encoded and ranked). Relevance was
  spot-checked on the top hits, not just asserted.
- **`unstructured-transform-client` removed** from `pyproject.toml` and
  `uv.lock` once `parse/` was gone; no importer remained.

**Commit boundary**: when steps 0–2 are done, verification is green, and the
changelog has its entries — stop. Do not fold anything from steps 3–8 in "while
we're in there". If a step 1–2 change turns out to need a file outside the lists
below, stop and report rather than widening the diff.

## Hard constraint: the Elasticsearch embedding endpoint is gone

Vector embeddings can no longer be fetched from Elasticsearch. Confirmed state:

- `data/chunks/part-00..03.parquet` (4 shards, ~3.7 GB, ~1M 1024-d float32
  vectors, written 2026-11-13) are a **frozen snapshot**. Gitignored, local-only,
  irreplaceable. Read-only input: do not delete, regenerate, or re-publish.
- `data/vectors/` is empty and can **never** be populated: `embedding/get_vectors.py`
  writes a float16 schema that `embedding/data_loading.py` cannot read anyway.
- `embedding/get_chuncks.py`, `embedding/get_vectors.py`, and
  `scripts/elasticsearch/decompress_reindex.py` are now unrunnable. `ES_URL` /
  `ES_API_KEY` in `README.md`, `.flox/env/manifest.toml`, `docs/ARCHITECTURE.md`
  and `docs/INSIGHT_PLATFORM.md` are dead configuration.
- `tests/test_embedding_export_utils.py` exercises `require_environment()` in
  isolation with `monkeypatch`; no test needs a live endpoint. Baseline:
  **103 passed, 2 warnings, 26 subtests**.

Consequences:

1. No candidate may assume a re-export. All `embedding/` verification uses the
   frozen shards (`--max-vectors` smoke test), the committed
   `samples/faiss_embedding_chunks_sample.jsonl`, or synthetic Parquet in `tmp_path`.
2. `--sample` downloads `jinaai/jina-embeddings-v5-text-small` from Hugging Face
   on first use — a separate network dependency. Tests keep using fake encoders.
3. Candidate 4 is amended: archive the dead exporters/reindex script and remove
   dead ES config. Keep `embedding/export_utils.py`: `data_loading._parquet_shards()`
   calls `recover_published_directory()` at read time, and the frozen export may
   still need recovery.
4. Candidates 1, 2, 3, 6, 7, 8 touch no Elasticsearch code. Candidate 5 uses
   `unstructured-transform-client`, a different dependency. All unaffected.
   **The approved scope (steps 1–2) touches zero Elasticsearch code** — it
   changes `pipeline/` and `insights/corpus_prep.py` only.
5. Record this constraint in `CHANGELOG.md` in the same session, because
   `README.md` and `docs/ARCHITECTURE.md` currently instruct the reader to run
   `python -m embedding.get_chuncks`.

## Domain language

See `GLOSSARY.md` at the repo root. Terms introduced by this work: **Catalog
Row**, **Story Analysis**, **Dedup Decision** (plus existing **Story**, **Safety
Verdict**, **Canonical Story**).

No ADR is warranted: no candidate was rejected with a load-bearing reason, and
the one notable design decision (keep two MinHash implementations, below) is a
scoping call already covered by open findings STO-1248 / STO-1251 in `COMMENTS.md`.

---

# Step 1 — Candidate 1: one adapter for the catalog row (IMPLEMENT)

**Files**: new `pipeline/catalog_row.py`, new `GLOSSARY.md`, new
`tests/test_catalog_row.py`; `pipeline/schemas.py`, `pipeline/cli.py`,
`pipeline/orchestrator.py`, `insights/corpus_prep.py`, `CHANGELOG.md`,
`docs/INSIGHT_PLATFORM.md`, `docs/ARCHITECTURE.md`.

**Problem**: `cli.load_raw_stories()` and `corpus_prep.process_row()` each own
catalog-row normalisation and each own a different configuration of the
per-story chain (`header_scan_chars=3000` / `density_scan_chars=15000` /
`tag_story(clean[:8000])` vs full text). `orchestrator.process_raw_story()` is a
third copy. The same Story gets different tiers and pacing labels depending on
the entrypoint. The module is shallow: its interface leaks the whole chain.

**Solution — one deep module, one narrow interface:**

1. `pipeline/schemas.py`: add `StoryAnalysis` frozen dataclass with
   `clean_text: str`, `metrics: dict[str, Any]`, `safety: SafetyAudit`,
   `quality: QualityBreakdown`, `taxonomy: StoryTaxonomy`, `tts: TTSMetadata`.
   `metrics` stays a dict here; candidate 8 replaces it with a typed value.
   Use PEP 585/604 annotations in the new code.
2. New `pipeline/catalog_row.py` owns:
   - `ScanBudget` frozen dataclass: `header_scan_chars: int | None`,
     `density_scan_chars: int | None`, `tag_scan_chars: int | None`,
     `header_metadata_chars: int | None`; one `DEFAULT_SCAN_BUDGET =
     ScanBudget(3000, 15000, 8000, 4000)` — the documented production values in
     `docs/INSIGHT_PLATFORM.md`. Both entrypoints use this one value. No
     per-caller knobs.
   - `normalize_row(row: Mapping[str, Any]) -> RawStory` — the only owner of
     title/author fallback, slug fallback, header metadata extraction (on
     `content[:header_metadata_chars]`), tag derivation from
     `orientation`/`category`, `source_url`, `source_archive`, `created_date`,
     `raw_metadata`. Reconcile the two divergences: accept the `author` alias
     (superset of both), and use the 4000-char header window. Extra CSV columns
     (`category`, `orientation`, `path`, `publication_date`, `url`,
     `raw_word_count`) go into `RawStory.raw_metadata`, the declared bag for them.
   - `analyze_story(raw: RawStory, *, budget: ScanBudget = DEFAULT_SCAN_BUDGET)
     -> StoryAnalysis` — the only owner of clean → safety → metrics → quality →
     taxonomy → TTS, with the same budget for every caller.
3. `pipeline/cli.py`: the CSV branch calls `normalize_row`. JSON/JSONL branches
   stay (their inputs are already `RawStory`-shaped). Delete the duplicated
   fallback block and the now-unused `StoryProfiler` import. Keep
   `csv.field_size_limit`.
4. `pipeline/orchestrator.py`: `process_raw_story` calls `analyze_story`, then
   `deduplicator.process_story`, then builds `ProcessedStory` from
   `StoryAnalysis`. Delete its copy of the chain and the four stateless instance
   attributes that only existed to call it. Keep `generate_audit_report` and
   `process_batch` unchanged.
5. `insights/corpus_prep.py`: `process_row` calls `normalize_row` +
   `analyze_story`, then projects `StoryAnalysis` into the flat dict its SQLite
   writer already consumes. Keep the `int(id)` conversion in that projection so
   catalogue ids do not change. Keep `SCHEMA`, `INSERT_SQL`, `story_row`,
   `_write`, `read_batches`, `_flush_batch`, and all checkpoint/error logic
   untouched. Delete `_PROFILER` / `_SCORER` / `_TAGGER` / `_TTS` and the
   duplicated normalisation. Keep `_norm_text_for_hash` (dedup uses it).

**Deliberate non-change**: do **not** fix `profiler.calculate_text_metrics`'s
`dialogue_ratio` denominator (truncated numerator over full-text `word_count`).
Both entrypoints now use one budget, so they agree; the formula fix belongs to
candidate 8 and would silently change catalogue values. Deferred there.

**Behaviour change to declare**: the batch CLI now uses the bounded scan budget,
so its tier/pacing output for long stories matches the full-corpus catalogue.
That is the intended "same Story, one tier" outcome.

**Tests — write first, run against pre-change code to confirm failure:**
- `tests/test_catalog_row.py` (new):
  - `normalize_row` resolves title/author/tags/header metadata from a CSV-shaped
    row, including the `author` alias and `Unknown / Anonymous` sentinel.
  - `analyze_story` populates all six `StoryAnalysis` fields.
  - **Reproduction**: one Story >15000 chars with dialogue in the tail yields the
    same `quality.tier`, `taxonomy.pacing`, and `dialogue_ratio` through
    `PipelineOrchestrator` and `corpus_prep.process_row`. Fails before.
- `tests/test_pipeline.py`: `TestCSVLoading` and `TestTTSPrioritizer` pass
  unchanged — regression net for the CLI seam (`test_load_csv_stories` asserts
  title `Working On My Lunge`, author `John Thomas`, tag `athletics`).
- `tests/test_insights.py`: `test_process_row_extracts_metadata`,
  `test_process_batch_splits_across_workers_and_preserves_order`, and all
  ingest/checkpoint tests pass. `process_rows` runs through a `fork` pool, so
  `normalize_row` and `analyze_story` must stay module-level and picklable.

**Verification**: `python -m pytest tests/ -q`; `python -m ruff check <changed>`;
`python -m pipeline.cli -i samples/sample_stories.json -o /tmp/catalog-smoke`;
`python -m insights.corpus_prep --csv <small fixture> --db <tmp> --limit 5
--workers 1`.

**Locality / leverage**: one interface (`normalize_row` + `analyze_story`),
three call sites. The chain's configuration stops leaking across the seam.

---

# Step 2 — Candidate 2: give `StoryDeduplicator` a real seam (IMPLEMENT)

**Files**: `pipeline/dedup.py`, `pipeline/orchestrator.py`,
`insights/corpus_prep.py`, `tests/test_catalog_row.py`,
`tests/test_pipeline.py`, `CHANGELOG.md`, `docs/ARCHITECTURE.md`.

**Problem**: `orchestrator.process_raw_story` reads
`self.deduplicator.exact_hash_map` with a *text* key against a *hash*-keyed map.
The inner lookup always misses, so `ProcessedStory.exact_hash` is always the row
id, never a hash. `process_story` also accepts `quality_score` and never uses
it, so its interface lies about canonical selection.

**Solution:**

1. `pipeline/dedup.py`: add `DedupDecision` frozen dataclass
   (`is_canonical: bool`, `cluster_id: str | None`, `similarity: float`,
   `exact_hash: str`). `process_story` returns it. The hash crosses the seam by
   contract, not by reaching into a private map.
2. Make the three internal maps private (`_exact_hash_map`,
   `_cluster_signatures`, `_clusters`). Only `orchestrator.py` read
   `exact_hash_map`; no test or other module touches them.
3. **Drop** the unused `quality_score` parameter. Canonical selection stays
   first-seen (current behaviour), but the interface no longer claims otherwise.
   Quality-ranked canonical selection is open finding STO-1248 in `COMMENTS.md`
   and is deliberately a separate decision.
4. `pipeline/orchestrator.py`: use `decision.exact_hash`,
   `decision.is_canonical`, `decision.cluster_id`; delete the private-map lookup.
5. One owner for the exact hash: `compute_exact_hash()` in `pipeline/dedup.py`
   adopts the production normalisation `" ".join(text.lower().split())` so
   existing catalogue digests are byte-identical; `corpus_prep.normalized_hash`
   becomes a thin call into it (keep the name — `tests/test_insights.py` imports
   it). Note the two functions receive different *inputs* today (corpus_prep
   truncates via `_norm_text_for_hash`); unify the function, not the truncation.
6. Fix `extract_series_metadata`'s `Dict[str, Any]` annotation: `Any` is not
   imported (masked by `from __future__ import annotations`).

**Deviation from the review card (flag to the user)**: the card's "one MinHash,
two entrypoints" win is **not** delivered in this pass. The two implementations
have different scale contracts — `pipeline/dedup.py` uses 64 permutations,
4-word shingles, exact-Jaccard verification and retains full shingle sets
(bounded precision for small in-memory batches); `insights/corpus_prep.py` uses
128 permutations, 5-word shingles, banded LSH, uint32 signatures, 30k-char
source (bounded memory for a 300K-row stream). Collapsing them now would either
regress batch precision or force the streaming path to retain full shingle sets,
and importing `insights/` from `pipeline/` would invert the dependency
direction. Keep both behind the one `DedupDecision` interface; unification is
deferred to candidate 3 (which extracts a shared `insights/minhash.py`) and
needs a dedup-agreement baseline on the frozen catalogue.

**Tests — write first, confirm failure before the fix:**
- **Reproduction**: `PipelineOrchestrator().process_raw_story(RawStory(...))
  .exact_hash == compute_exact_hash(clean_text)` and is a 64-char hex digest.
  Fails before (returns the story id).
- `DedupDecision` for an exact duplicate exposes the same hash as canonical.
- `compute_exact_hash` and `corpus_prep.normalized_hash` agree on
  whitespace/casing edge cases.
- New `process_story` signature rejects `quality_score`.
- Update `tests/test_pipeline.py::TestDeduplication` to read `DedupDecision`
  fields instead of unpacking a 3-tuple; existing assertions on
  `is_canonical`, `cluster_id`, `similarity` stay identical.

**Verification**: same as step 1.

---

# Steps 3–8 — planned, NOT authorized in this pass

The user approved steps 0, 1 and 2 only. The following are recorded so the
review's full scope is traceable, but no work may begin on them until they are
separately approved.

## Step 3 — Candidate 3: split `insights/corpus_prep.py` (PLANNED)

`insights/corpus_prep.py` → new `insights/minhash.py`, `insights/catalog_db.py`,
`insights/checkpoint.py`, `insights/error_report.py`; `tests/test_insights.py`.
Depends on step 1 (`process_row` becomes a thin call).

Move `_coeff`, `_mix64`, `_word_id`, `_shingle_hashes`, `minhash_signature`,
`signature_similarity`, `band_keys`, `BandedDeduper` into `insights/minhash.py`
(re-export from `corpus_prep` so existing test imports work, then migrate);
move `SCHEMA`, `open_db`, `INSERT_SQL`, `story_row`, `_write` into
`insights/catalog_db.py`; move `_load_state` / `_save_state` / `_load_seen_ids`
and offset-advance rules into `insights/checkpoint.py`; move `error_signature`,
`_record_error`, `_report_failures` into `insights/error_report.py`.
`corpus_prep` keeps `read_batches`, `_flush_batch`, `ingest`, `main`.

Fix three audit defects while extracting, each with a test that fails without it:
- `corpus_prep.py:675` `or offset >= 0` is always true, so `COMMIT_ROWS = 600`
  never applies; effective interval is `BATCH_ROWS = 300`.
- `FullCorpusIngester.state_path` is stored and never read; the docstring wrongly
  claims state lives in `ingest_state.json`.
- `_decide` registers a canonical id **before** `_write`; a write failure leaves
  a phantom canonical with no row. Register only after a successful write.

Also replace `process_batch`'s `pool._processes` private read with an injected
worker count so a fake pool can be used. Tests: checkpoint without a CSV,
MinHash without SQLite, `test_write_failure_leaves_no_phantom_canonical`.
**ES impact**: none. This step is also the prerequisite for any MinHash
unification (see step 2 deviation).

## Step 4 — Candidate 4: collapse `ChunkSearchEngine`, shrink the facade
(PLANNED, amended for the ES constraint)

Files: `embedding/search.py`, `embedding/search_engine.py`,
`embedding/vector_index.py`, `embedding/text_encoder.py`,
`embedding/data_loading.py`, `tests/test_embedding_search.py`; plus
`embedding/get_chuncks.py`, `embedding/get_vectors.py`,
`scripts/elasticsearch/decompress_reindex.py`, `README.md`,
`docs/ARCHITECTURE.md`, `docs/INSIGHT_PLATFORM.md`, `.flox/env/manifest.toml`.

Move `from_parquet` / `from_sample` onto `ChunkVectorIndex`; declare the encoder
with a one-method `Protocol` (`dimension`, `encode_documents`, `encode_query`)
so `vector_index.py` stops importing `text_encoder.py`; delete
`search_engine.py`; trim `search.py::__all__` and delete the two private
re-exports (`_batch_vectors`, `_parquet_shards`) plus
`test_search_facade_reexports_split_modules`. Promote `_batch_vectors` to public
`vectors_from_column`. Collapse the four duplicate dimension checks into one.

**ES-constraint amendments**: move the two exporters and `decompress_reindex.py`
into `scripts/archived/` (or delete) and record in `CHANGELOG.md`. They can no
longer run, and `get_vectors.py` writes a schema the reader cannot consume. Do
**not** delete `embedding/export_utils.py`. Remove `ES_URL` / `ES_API_KEY` from
`.flox/env/manifest.toml`, `README.md`, `docs/ARCHITECTURE.md`,
`docs/INSIGHT_PLATFORM.md`, replacing with "frozen local export, no live
source". Add a dated note to `analysis_outputs/SUMMARY.md` and `RISKS.md`
rather than rewriting them (they describe a live ES producer).

Tests: synthetic Parquet shards + fake encoders + the committed 200-row sample.
One **opt-in** smoke test against `data/chunks/` with `--max-vectors 10000`,
skipped when shards are absent — never required, never re-exported. Keep
`tests/test_embedding_export_utils.py` (recovery still matters for the frozen
export). **ES impact**: primary. No test may require ES credentials or network.

## Step 5 — Candidate 5: delete `parse/parse.py` (PLANNED)

Delete `parse/parse.py`, `parse/__init__.py`, `types/parse/parse.pyi`; update
`README.md`, `AGENTS.md`, `docs/ARCHITECTURE.md`. Confirm no importer (already
verified), then delete. Reason: unreachable, six `-> bool` methods that never
return, `MALLFORMED_SCHEMA` typo, unused `Limits` / `VariableLimits`, no
`__main__`. Reintroduce a deep module around a consumer's interface when one
appears, not around the vendor SDK.

Record explicitly that this **closes** `COMMENTS.md` finding 8 / STO-1250
("parse not wired in") by removal, so a future explorer does not reopen it.
**ES impact**: none (`unstructured-transform-client` is a different dependency).

## Step 6 — Candidate 6: make the micro-drama adapter data-driven (PLANNED)

Files: `pipeline/micro_drama/script_adapter.py`, `models.py`,
`pipeline_runner.py`, `video_compositor.py`, `audio_engine.py`, new
`tests/test_micro_drama.py`.

Replace the id/title dispatch in `adapt_story` (`raw_story_007_micro_drama`,
`"Cabin" in title`, `"Shift" in title`) with one input contract over
`ProcessedStory` / **Catalog Row** (`clean_text`, `title`, `taxonomy`); move
canned casts into `samples/` as data; compute `compliance_verified` from
`check_compliance` on every branch (currently asserted `True` on canned
branches); make the compositor and social copy read `script.cta_text` /
`script.tags` instead of hardcoded literals; derive the 4.5s outro from one
constant shared by `audio_engine` and `video_compositor`; let
`MicroDramaPipeline.__init__` own `AudioEngine` / `VideoCompositor` config.
Add the first tests for this ~1,350-line package (script contract, compliance,
CTA flow, caption safe zones) with no ffmpeg or edge-tts calls.
**ES impact**: none. `edge-tts` is a separate network dependency, unchanged.

## Step 7 — Candidate 7: one owner for the safety rules (PLANNED)

Files: `scripts/measure_safety.py`, `pipeline/profiler.py`,
`tests/test_pipeline.py`.

Delete `BARE_NUMERAL`, `AGE_PHRASE`, `AGED_PHRASE`, `UNDERAGE_TAGS`,
`ANONYMISER` from the harness; classify causes from
`audit_safety().flagged_terms` against the existing `profiler.REGEX_PATTERNS`
registry so the harness cannot drift from the rules. Remove the unreachable
`"BARE NUMERAL ONLY"` branch (it classifies a rule deleted in STO-1247) and the
unused `tags` argument. Reuse the catalog-row shape instead of `read_rows`
being a third copy of the quote-balanced CSV reader, but keep the symlink test
(`test_measure_safety_read_rows_supports_symlink`). Re-measure against
`docs/plans/STO-1247/baseline.md`. **ES impact**: none.

## Step 8 — Candidate 8: deepen the metrics relay into a typed value (PLANNED)

Files: `pipeline/profiler.py`, `pipeline/quality.py`, `pipeline/tagging.py`,
`pipeline/tts_prioritizer.py`, `pipeline/catalog_row.py`,
`pipeline/schemas.py`, `tests/test_pipeline.py`.

Replace the ten-key `dict[str, Any]` with a `StoryMetrics` dataclass;
`calculate_text_metrics` returns it; `StoryAnalysis.metrics` becomes
`StoryMetrics`; readers take attributes so a rename fails loudly. **Then** fix
`dialogue_ratio` to divide the `density_text` dialogue count by
`len(density_words)`, with a length-stability test. `quality.py`'s
`.get(key, 0.0)` silent defaults and `orchestrator.py`'s `[...]` KeyError become
one consistent access. Depends on step 1: do not start before
`pipeline/catalog_row.py` exists. **ES impact**: none.

---

# Cross-cutting obligations (`AGENTS.md`)

- **Changelog is mandatory in this session**: one `[Unreleased] / ### Added`
  entry for the repo plan file + `GLOSSARY.md` + ES-constraint documentation, and
  one `[Unreleased] / ### Changed` entry for steps 1–2 (behaviour change: one
  scan budget; bug fix: `exact_hash`; the MinHash re-scoping). Append only —
  never rewrite existing entries. Do not invent a version number.
- **Verification**: `python -m pytest tests/ -q` and
  `python -m ruff check <changed files>`. Outside Flox, `numpy` needs
  `LD_LIBRARY_PATH=/nix/store/<hash>-gcc-16.2.0-lib/lib:$LD_LIBRARY_PATH`
  (`libstdc++.so.6` missing); that is an environment issue, not a code failure.
  Baseline before changes: **103 passed, 2 warnings, 26 subtests**.
- **Reproduce before claiming a fix**: `exact_hash` and divergent-tier tests are
  written and run against pre-change code first. `tests/test_insights.py`
  already enforces module-scope regex compilation with an AST check — keep all
  new patterns module-scope.
- **Docs**: `docs/INSIGHT_PLATFORM.md` gains a short "Catalog Row" seam note (it
  currently describes the scan windows as a property of `corpus_prep`).
  `docs/ARCHITECTURE.md` gains the ES constraint, the new
  `pipeline/catalog_row.py` entry, and the resolved `exact_hash` drift item.
  `README.md`'s ES setup section is corrected in step 4 (NOT in this pass).
- **Type stubs** under `types/` mirror the source and are already drifted
  (`types/insights/corpus_prep.pyi` declares `COMMIT_ROWS = 5_000` vs `600`).
  Update stubs touched by steps 1–2 in the same session, or record the drift in
  the changelog.
- **No dataset artifacts in git**: `data/chunks/*.parquet` stays local and frozen.
