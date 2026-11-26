# JGF Dataset Insight Platform (JGF-12)

Internal research tooling that turns the 300K-story reference corpus into
browsable insight for authoring **new and adapted** stories. The corpus has
unknown copyright and is **never** shipped, distributed, or exposed to users.
This platform is internal-only and runs locally.

## What it does

| Layer | Module | Output |
| --- | --- | --- |
| Corpus prep | `insights/corpus_prep.py` | `data/catalog.sqlite` (deduped, tagged catalogue) |
| Analysis | `insights/analysis.py` | `insights_output/analysis/analysis.json` |
| Semantic embeddings + clusters | `insights/semantic.py` | `insights_output/vectors.npz`, `clusters.json`, `pipeline.pkl` |
| Dense chunk search | `embedding/search.py` (+ `data_loading`, `vector_index`, `text_encoder`, `search_engine`) | in-memory Faiss cosine index; ranked chunk hits |
| NER + combination search | `insights/ner.py` | `entity_mentions` table in the catalogue |
| Internal UI + TTS audition | `insights/ui.py`, `insights/tts_audition.py` | local web app on `127.0.0.1:8765` |

The per-story transformations (cleaning, safety audit, metrics, quality tier,
taxonomy tags) are reused from the `pipeline/` package built in JGF-4.

### The Catalog Row seam

Row normalisation and the per-story chain live in `pipeline/catalog_row.py`, not
in `corpus_prep`. `normalize_row` resolves a raw row into a `RawStory` (title,
author, slug fallback, header metadata, tags, source metadata) and
`analyze_story` runs the chain under one `ScanBudget`
(`DEFAULT_SCAN_BUDGET`: header 3,000 / density 15,000 / tag 8,000 /
header-metadata 4,000 chars). `pipeline.cli`, `pipeline.orchestrator` and
`insights.corpus_prep` all use that one budget, so the same Story yields the same
story analysis — the same quality tier and pacing label — whichever command
profiled it. `corpus_prep.process_row` only projects `StoryAnalysis` into the
flat shape the SQLite writer consumes.

## Corpus prep (streaming, resumable)

`insights/corpus_prep.py` reads the ~18.8 GB `stories_clean.csv` in a single
bounded-memory pass:

1. **Parse** — RFC-quote-balanced record reader with byte-offset checkpoints
   (`meta.ingest_state`), so an interrupted run resumes where it stopped.
2. **Clean** — HTML/entity decode, NFKC, mojibake fixes, Usenet/author-note
   header stripping, paragraph normalisation. Header patterns are scanned over
   the first `header_scan_chars` of the post from the shared `ScanBudget`
   (3,000 by default; headers live at the top) for speed.
3. **Safety audit** — zero-tolerance underage/CSAM and extreme-violence
   screening. Flagged rows are retained as metadata only and excluded from all
   inspiration-facing views. See *Safety screening* below for the three verdicts.
4. **Metrics + quality + tags** — word counts, dialogue ratio, TTR, sensory and
   explicit density, the 0–100 quality rubric and Tier 1–4 classification,
   tropes/archetypes/settings, POV, pacing, heat, duration tier.
5. **Dedup** — normalised SHA-256 exact-hash dedup plus global **MinHash +
   banded LSH** near-duplicate detection (128 permutations, 4-row bands,
   0.80 signature-similarity threshold). MinHash uses 32-bit Mersenne
   coefficients specifically to avoid the uint64 overflow that biases every
   permutation identically.
6. **Store** — one `stories` row per source record (canonical or duplicate);
   full text stored zlib-compressed **only** for canonical, safety-passing
   Tier 1/2 stories ≥ 150 words, capped at 400 KB.

Run:

```bash
python -m insights.corpus_prep --csv data/raw/stories_clean.csv \
    --db data/catalog.sqlite --workers 2
```

Workers parallelise the per-story pipeline; the parent owns dedup state and the
single-writer SQLite connection.

### Failure handling and exit codes

A per-row failure is recorded rather than raised, so one malformed record cannot
abort a multi-hour run. The parent then treats any recorded failure as a failed
run:

- **Exit code** — `main` exits **1** when `errors + write_errors + dedup_errors`
  is non-zero, after printing a summary. A run that processed nothing can no
  longer exit 0. Pass `--allow-errors` to keep exit 0 for exploratory runs.
- **Checkpoint** — `last_offset` is **not** advanced past a batch containing a
  failure. `last_offset` is only ever seeked to, never replayed, so advancing it
  would permanently skip the failed rows. Rows that did commit are in
  `_seen_ids` and are skipped cheaply on the retry, so the cost of holding the
  checkpoint is bounded.
- **Reporting** — the first 20 failures print inline; the final summary always
  prints the total and the count of **distinct** failure types (digits
  normalised, so messages differing only by row id or offset group together),
  capped at `MAX_ERROR_SIGNATURES` so a varying message cannot grow the report
  without limit. `unprocessed_ids` lists up to `FAILED_ID_SAMPLE` affected rows.

Because a failed run does not advance the checkpoint, **re-running after a fix
reprocesses the failed rows** rather than skipping them.

### Running it in a pipeline

`python -m insights.corpus_prep ... | tee log` reports the exit status of `tee`,
not of Python — a run that failed every row looks successful. Use the wrapper,
which sets `pipefail` and additionally fails if a run exits 0 having processed
no rows:

```bash
scripts/ingest.sh --csv data/stories_clean.csv --db data/catalog.sqlite --workers 4
```

If you invoke Python directly, use `set -o pipefail` or check
`${PIPESTATUS[0]}`.

### Safety screening

`StoryProfiler.audit_safety` returns one of three verdicts, in order of
precedence:

| Verdict | Meaning | Downstream |
| --- | --- | --- |
| `FAIL_UNDERAGE_RISK` | Underage/CSAM indicator, or an underage category tag. **Fail-closed.** | Quarantined |
| `FAIL_EXTREME_VIOLENCE` | Genuinely prohibited content: necrophilia, snuff, bestiality, zoophilia. | Quarantined |
| `FLAGGED_MANUAL_REVIEW` | Ambiguous but legal language: abuse, rape, murder, assault, suicide. | Quarantined, but distinguishable for triage |
| `PASS` | No indicator. | Eligible for TTS, embeddings, NER, UI |

Every consumer gates on `== PASS`, so all three non-PASS verdicts are excluded
from inspiration-facing views. `FLAGGED_MANUAL_REVIEW` exists so a reviewer can
triage ambiguous language rather than treat it as prohibited content.

**Rules require real context.** An earlier version matched the bare words
`thirteen|fourteen|fifteen` anywhere, which failed clock times, prices, jersey
numbers and durations — 455 false positives in a 5,000-row sample. The rules now
require an age construction (`N years old`, `aged N`, or an age verb such as
`was fifteen` / `turned fourteen`), excluding a following unit of time or
measure. Removing the bare rule outright was not sufficient: it let 288 rows
containing genuine age assertions pass, so the age-verb rule replaces it.

**Boilerplate is stripped before screening.** Remailer footers such as
`anon.penet.fi` embed the string `abuse@`, which previously matched the violence
list and quarantined 109 of 350 violence verdicts. `ANONYMISER_BOILERPLATE`
patterns remove them in `clean_text`.

**Tag matching is word-boundary based.** A substring test made `"youthful"`
match the `"youth"` keyword and fail an unrelated story.

Measure the current distribution with:

```bash
python scripts/measure_safety.py --csv data/stories_clean.csv --limit 5000
```

### Regex configuration

Every cleaning and safety pattern in `pipeline/profiler.py` is compiled at
**module scope** and registered in `REGEX_PATTERNS`, which `validate_patterns()`
checks at import. This is deliberate: a malformed pattern then raises at import
time. Compiled inside a function instead, the same error is raised per row,
absorbed by `process_rows`, and the run finishes reporting "0 rows processed"
with a success exit code. `tests/test_insights.py` enforces this with an AST
check that fails if any `re.compile()` appears inside a function.

## Analysis

Aggregates over *canonical, safety-passing* stories: corpus shape, duplicate
rate, safety and tier distribution, trope/archetype/setting/heat/POV/pacing/
duration distributions, category mix, top authors, length buckets, per-year
volume + trope/category share by decade, and quality breakdowns by dimension.

```bash
python -m insights.analysis --db data/catalog.sqlite --out-dir insights_output/analysis
```

## Semantic search + topic clusters

Zero-cost, deterministic, CPU-only: `TfidfVectorizer` (1–2 grams, sublinear TF,
60K features) → `TruncatedSVD` (192 dims, fixed seed) → L2-normalised vectors.
`MiniBatchKMeans` (fixed seed) clusters the same space; cluster labels are the
top terms of the inverse-transformed centroid, with exemplar stories.

```bash
python -m insights.semantic --db data/catalog.sqlite --out-dir insights_output --clusters 40
```

## Dense chunk search (Faiss)

`embedding/search.py` is the CLI entrypoint and re-export facade for the
production query path over the 1024-d chunk embeddings exported by
`embedding/get_chuncks.py` (the script name in the repository; the task brief
calls it `get_chunks.py`). The implementation is split across four focused
modules under `embedding/`. The export writes one `data/chunks/part-NN.parquet`
shard per Elasticsearch slice with
`(id, chunk_index, start_offset, end_offset, chunk_text, embedding)`. Both
exporters require `ES_URL` and `ES_API_KEY`. They write every slice into a
staging directory and replace the published export only after all slices finish;
a failed run leaves the previous complete export intact. If interrupted while
promoting a completed run, the next search or export restores the preserved
previous directory before proceeding. Staging remains private and writable
while slices are generated, then preserves the previous export's permissions or
uses the normal directory mode under the process umask on a first export.

1. `embedding/data_loading.py` (`iter_embedding_batches`) streams each shard in
   record batches, so the ~1M vectors (about 4 GB) are never loaded as one
   array. Peak build memory is one batch plus the index.
2. `embedding/vector_index.py` (`ChunkVectorIndex`) L2-normalises each batch
   and adds it to a Faiss `IndexFlatIP`, making the score an exact cosine
   similarity. Flat search is used because 1M vectors do not justify an
   approximate index or a training step.
3. `embedding/text_encoder.py` (`JinaTextEncoder`) downloads
   `jinaai/jina-embeddings-v5-text-small` on first use (then reuses the Hugging
   Face cache). Queries are encoded with `task="retrieval"` and the model's
   `query` prompt; document text is encoded with the same task and the
   `document` prompt. Those are the defaults the `semantic_text` field uses for
   the Jina v5 models, so locally encoded vectors match the vectors
   Elasticsearch produced for the live index. The model returns 1024-d
   L2-normalised vectors, matching the export.
4. `embedding/search_engine.py` (`search_chunks`) encodes a plaintext query and
   returns ranked `(story id, chunk index, cosine score)` hits. It also owns the
   single index/encoder dimension check; the encoder seam is the `TextEncoder`
   Protocol. Chunk text is not duplicated into the index; resolve it from the
   same Parquet shard.

```bash
python -m embedding.search "two rivals at summer camp" --top-k 10
python -m embedding.search "a cabin weekend" --top-k 5 --max-vectors 50000 --json
```

`samples/faiss_embedding_chunks_sample.jsonl` holds 200 chunks as JSONL
(`id`, `content`) without vectors. `--sample` reads it, encodes each chunk with
`iter_sample_chunks` + the document prompt, and searches the same index:

```bash
# Truncate to 128 tokens to keep the CPU smoke test near two minutes
python -m embedding.search --sample --max-length 128 --encode-batch-size 4 \
  "a first time story at summer camp" --top-k 5
```

The model requires `torch` and `peft` in addition to `transformers`. Inference
uses CUDA when available (`--device cuda` to require it, `--device cpu` to force
CPU) and `float32` on CPU, `bfloat16` on GPU; on CPU the loaded model itself
needs roughly 2.7 GB on top of the index. `--threads` controls Faiss search
threads; `--max-vectors` builds a partial index for a smoke test against the
real export without reading every shard. On the `--sample` path,
`--encode-batch-size` sets how many chunks go through the model per call and
`--max-length` truncates long chunks; omit it to use the model's full 32K-token
context.

## NER combination search

Lexicon/regex entity extraction over title + preview of canonical,
safety-passing stories, written to `entity_mentions(story_id, etype, label)`:

- `setting` — locker room/gym, sauna, beach, office, cabin, truck stop, …
- `character` — jock/athlete, military/cop, student, blue collar, straight/curious, …
- `dynamic` — voyeur, exhibition, first time, cheating, hookup, reunion, slow burn
- `topic` — normalised Nifty directory category

The UI exposes facet checkboxes with live counts (each facet constrained by the
other active filters) plus category / published-after / min-words constraints.

```bash
python -m insights.ner --db data/catalog.sqlite
```

## Internal UI + TTS audition

```bash
python -m insights.ui --db data/catalog.sqlite --out-dir insights_output
# http://127.0.0.1:8765  (dashboard, /search, /combo, /story/<id>)
```

TTS audition uses the cheapest available **local** engine — `piper` if a voice
model is configured (`PIPER_VOICE`), else `espeak-ng`/`espeak`. Audio is a short
excerpt for inspiration only; it is never production audio and nothing leaves
the machine.

## Reproducibility & cost

- All transforms are deterministic (fixed MinHash coefficients/seeds, sorted
  vocabularies). No RNG, no cloud calls, no paid compute.
- The full build runs on 2 CPU cores / ~1.5 GB RSS. Projected ingest time for
  the 311K-row corpus: ~3–4 hours.
- Never commit the corpus, the catalogue DB, or the OCI PAR link. `.gitignore`
  excludes `data/raw/`, `*.sqlite*`, and analysis outputs.

## Schema (catalogue)

`stories`: id, title, author, category, orientation, path, publication_date,
url, word_count, char_count, paragraph_count, avg_sentence_len, dialogue_ratio,
ttr, sensory_density, explicit_density, safety_verdict, safety_terms,
quality_* (5 sub-scores + total + tier + penalties), tropes, archetypes,
settings, heat_level, pov, pacing, duration_tier, tts_minutes, exact_hash, sig
(MinHash blob), is_canonical, dup_of, preview.

`story_text`: id, full_text (zlib BLOB; canonical PASS Tier 1/2 only).

`entity_mentions`: story_id, etype, label.

`meta`: key/value (includes `ingest_state` checkpoint).

## Verification

`tests/test_insights.py` covers MinHash Jaccard accuracy, exact + near-dup
detection, ingest + resume idempotency, per-row extraction, analysis summary,
NER extraction/combo, and UI smoke tests.
