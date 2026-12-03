# Comments

## 11/14/2026

### Repository State Update

The repository has been significantly expanded with new embedding and vector search capabilities:

- **New `embedding/` directory**: Contains FAISS-based vector search implementation
  - `data.py`: Test embedding vectors (1030 lines)
  - `faiss_demo.py`: Demonstration script for FAISS search
  - `get_chuncks.py`: Chunk extraction utilities
  - `get_vectors.py`: Vector generation utilities
  - `AGENTS.md`: Embedding-specific documentation
- **New `samples/` directory**: Sample data for testing
  - `sample_stories.json`: Sample stories
  - `faiss_embedding_chunks_sample.jsonl`: 200 sample chunks with text (vectors are encoded locally)
- **New `big-query/` directory**: Data exploration notebooks
  - `data_exploration.ipynb`: BigQuery analysis notebook
- **Updated `pyproject.toml`**: Now requires Python 3.14+ with FAISS, CUDA, and GPU dependencies
- **Updated `CHANGELOG.md`**: Documents all recent changes including embedding additions

The `embedding/` directory represents a major expansion of the project's capabilities, enabling
semantic search and similarity matching across the story corpus using GPU-accelerated FAISS indexes.

## 10/20/2026

[INGESTION_SPECIFICATION.md](docs/INGESTION_SPECIFICATION.md)

4.2 Databricks PySpark Distributed Execution (`jgf-dev/story-analysis`)

> Databricks will not be used.

## 10/21/2026

Silent-failure hardening for `insights/corpus_prep.py` (see
[INSIGHT_PLATFORM.md](docs/INSIGHT_PLATFORM.md#failure-handling-and-exit-codes)).

A malformed regex in `pipeline/profiler.py` raised once per row, was absorbed by
`process_rows`, and the ingest finished reporting `processed: 0` with **exit
code 0**. Two things made it invisible: the per-row `except` in the worker, and
`$?` after a pipe reporting `tee`'s status rather than Python's.

Changes:

1. `main` exits 1 when any row failed (`--allow-errors` opts out).
2. The byte-offset checkpoint is no longer advanced past a failed batch, so
   failed rows are retried instead of skipped forever.
3. The final summary always prints the total and the count of distinct failure
   types, capped so a varying message cannot grow the report without limit.
4. `pipeline/profiler.py` registers its patterns in `REGEX_PATTERNS` and
   validates them at import; a test forbids `re.compile()` inside functions.
5. `scripts/ingest.sh` wraps the run with `set -o pipefail` and fails if a run
   exits 0 having processed no rows.

### Status of the 8-finding corpus audit

Re-checked against the code and the current 100-row `data/output/` run.

| # | Finding | Status |
| - | - | - |
| 1 | `[3-22]` regex breaks the pipeline | **Fixed.** Now `(?:[3-9]\|[12]\d)\s?(?:in(?:ches)?\|cm\|centimeters)`, and the `[in\|cm\|...]` character-class bug is gone. Imports clean. |
| 2 | Safety false positives | **Fixed** — STO-1247. Bare-numeral rule replaced with an age-verb construction (455 → 0 false positives on a 5,000-row sample); `anon.penet.fi` footer stripped before screening (109 → 0 `abuse`-only verdicts); tag matching now word-boundary based. `abuse`/`rape`/`murder`/`assault` route to `FLAGGED_MANUAL_REVIEW` instead of `FAIL_EXTREME_VIOLENCE`. PASS rate 56.9% → 59.1%. |
| 3 | Duplication / repeat artifacts | **Partly fixed** — STO-1251. The 4 catalogue rows that belonged to no cluster (`is_canonical=0`, `dup_of=NULL`, all empty stories) are now repaired by `_elect_canonicals()`. Moot on the current 100-row run (effective words 99.8%, ratio 1.0), but was material at 5,000 rows where it doubled the audio-hours estimate; not re-measured since. |
| 4 | Chunks written for safety failures | **Retracted — I was wrong.** The export *is* correctly gated: it iterates `tts_candidates`, which `filter_and_rank_candidates` restricts to `SafetyVerdict.PASS`. Verified on the fixture, which contains a real `FAIL_UNDERAGE_RISK` story: it produces no chunk file. The 109-file surplus was **stale files from an earlier run** left by the never-pruned directory. Fixed by pruning; see the changelog. |
| 5 | `duplicate_count` / `exact_hash` / canonical | **Fixed** — STO-1248. `duplicate_count` is the cluster size - 1, `exact_hash` is the real SHA-256 digest, and canonical selection is now score-based in both dedup paths per Stage 4 (re-elected 153 clusters on the real catalogue). |
| 6 | `dialogue_percentage` > 100% | **Fixed as a side effect** of the `dialogue_ratio` denominator fix (STO-1249): the ratio divides a windowed dialogue count by that window's token count, and an all-dialogue stress case now caps at exactly 1.0. |
| 7 | Quality calibration | **Open** — STO-1245. `structural_arc == 20` for 82/100; no row lands in Tier 4; `prose_richness` still floors at 6.0 (9 rows); 4 rows still carry the BBS-artifact formatting penalty; `Contemporary Romance` still ranks #2 as the fallback bucket. |
| 8 | Coverage gaps | **Partly addressed** — STO-1250. The stale `data/samples/` path is fixed. Still open: `parse/parse.py` is not wired into the pipeline, there is no test above fixture scale, and `data/stories_clean.csv` is a local-only symlink. |

Findings 2, 5, 6 and 7 are judgement calls about screening precision and the
quality rubric, not defects with one obvious fix — they change what the corpus
contains and what gets produced from it, so they are left for a deliberate
decision rather than changed unilaterally. All open findings are tracked in the
[**Nifty Corpus data analysis and NLP**](https://linear.app/jgfdev/project/nifty-corpus-data-analysis-and-nlp-fd2863838f42/overview)
project.
