# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Entries are grouped by the change types defined in Keep a Changelog:
`Added`, `Changed`, `Deprecated`, `Removed`, `Fixed`, `Security`.

## [Unreleased]

### Security

- **Sonar's "Connection String Injection" findings are dismissed, with
  evidence.** The earlier note in this file said only that the DB path is a
  local file, which does not actually address the pattern (a *caller-supplied*
  path). Verified directly instead: `sqlite3.connect()` defaults to
  `uri=False`, and with `uri=False` a `file:`-prefixed argument is opened
  literally — `sqlite3.connect("file:/tmp/x.sqlite?mode=ro")` raises
  `unable to open database file` rather than honouring `mode=ro`. The only way
  to get URI interpretation is to pass `uri=True`, which the code does not do
  in `insights/catalog_db.py`, `scripts/dedup_agreement.py` or anywhere else.
  An attempted "fix" adding `uri=True` was reverted: it *enables* the injection
  class rather than closing it. The `random.Random` flags (S2245) stand too:
  `scripts/dedup_agreement.py` uses it as a reproducible sampling seed for a
  measurement, not for anything security-relevant.

### Added

- **CI runs the tests and the linter.** `.github/workflows/ci.yml` runs
  `python -m pytest tests/ -q` and `ruff check .` on every pull request and on
  pushes to `main`. Previously only CodeQL ran, so a green PR meant "no static
  alerts", not "the tests pass". The job also asserts that at least 180 tests
  were collected, so a suite that silently stops collecting fails rather than
  reporting success.

  It does **not** activate Flox. `flox activate` builds the CUDA package set,
  which needs a GPU-class runner and is currently broken by an upstream signing
  key rotation (`Package 'faiss' is not signed by a trusted key`). The suite
  needs no CUDA: FAISS is exercised through the in-memory index and every
  model-backed path is faked. `.github/requirements-ci.txt` lists the CPU
  dependencies, resolved into `.github/ci-requirements/lock.txt` with SHA-256
  hashes and installed under `uv pip install --require-hashes`, so a changed or
  substituted artifact fails the job rather than silently installing. Verified
  by building an empty venv from the lock file and running the workflow's exact
  steps (198 passed, ruff clean).

  Actions are pinned to full commit SHAs rather than mutable tags.

- **A ruff baseline the repository is actually clean on.** `.ruff.toml` selects
  `E4,E7,E9,F` and excludes `types/` (hand-written stubs, where unused imports
  and forward references are intentional) and `big-query/` (a checked-in
  notebook ruff cannot parse). `pipeline`, `insights`, `embedding`, `tests` and
  `scripts` now report zero findings under it. The set is narrow on purpose: a
  gate that ships red is a gate people learn to ignore.

### Removed

- **Dead local variables and imports that the new lint gate flagged.**
  `insights/analysis.py` built an unused `category_by_era`, `insights/semantic.py`
  an unused `vocab_index` and `config` (the latter re-read a file the pickle path
  replaces), and `insights/ui.py` an unused `state` query. A `sqlite3` import in
  `insights/semantic.py` moved to module scope — it was imported inside `main()`
  while the module's own helper used it at top level. Unused imports were dropped
  from `insights/ner.py`, `insights/ui.py`, `pipeline/embeddings.py`,
  `pipeline/schemas.py`, `pipeline/tts_prioritizer.py` and `tests/test_pipeline.py`.
  No behaviour change; every removal was verified by the suite.

- **Stale documentation that pointed at removed tooling.** `docs/ARCHITECTURE.md`
  told the reader to run `python -m embedding.get_chuncks` to produce
  `data/chunks/`; that script is archived because the Elasticsearch cluster is
  gone and the Parquet export is a frozen local snapshot. The same document
  listed `python scripts/elasticsearch/decompress_reindex.py` and described
  `ES_URL`/`ES_API_KEY` as live configuration — they were removed from
  `.flox/env/manifest.toml`. `README.md` and `README.md`'s "Key Improvements"
  claimed "GPU-accelerated FAISS"; `embedding/vector_index.py` builds a CPU
  `faiss.IndexFlatIP` and never calls `index_cpu_to_gpu`, so the claim now
  describes what the code does.

### Changed

- **`story_text` no longer depends on provisional canonical status.**
  `insights/catalog_db.py` stores the body of every safety-passing Tier 1/2
  story with `word_count >= 150`, not only the row that happened to be canonical
  when it was inserted. The ingest streams, so it does not know which member of
  a duplicate cluster will win; election happens after the batch is written and
  can promote a row that arrived later. Gating on the provisional canonical
  therefore stored the body of the *wrong* row. On the current catalogue this
  covers 141,768 rows instead of 119,402 (+18.7%, roughly +0.2 GB compressed).
  `is_text_eligible()` and `text_blob()` in `insights/catalog_db.py` are the
  single definition of the rule, shared by insert and election.

### Fixed

- **PR #12 review findings.** Six correctness and two security issues raised on
  the pull request, all verified against the code before fixing:

  1. **`elect_canonicals` left canonical-keyed maps stale.**
     `pipeline/dedup.py` re-keyed `_clusters` but not `_exact_hash_map` or
     `_cluster_signatures`, so a duplicate arriving in a *later* batch resolved
     to the demoted leader and could form a phantom cluster. Both maps now follow
     the move; covered by two regression tests.
  2. **Election left the stored full text on the demoted row.**
     `insert_story` writes `story_text` only for the canonical present at insert
     time, so after re-election the new canonical had no stored text and readers
     joining canonical rows to `story_text` lost the story.
     `_elect_canonicals` now moves the blob.
  3. **A failed dedup poisoned later rows.** `_flush_batch` registered an
     all-zero signature on the error path; every subsequent failure matched it at
     similarity 1.0 and was falsely deduplicated. The row is still written, but
     its placeholder signature is no longer registered.
  4. **Gemini videos were returned silent.** The renderer downloaded and returned
     Gemini's MP4 without pairing the audio the pipeline had just produced.
     `_mux_audio` now combines them (`ffmpeg -map 0:v -map 1:a -shortest`).
  5. **`StoryAnalysis.metrics` stub was stale** — still `Dict[str, Any]`, and
     `StoryMetrics` was missing from `types/pipeline/schemas.pyi`.
  6. **Path traversal in `_write_script` (Sonar S8707).** `story_id` came from
     caller data and was joined straight into output paths, so
     `--story-id ../../etc/evil` wrote outside the output directory.
     `_safe_component` / `_safe_relative_path` now sanitise every component, and
     all filename construction uses them.
  7. **World-writable work directories (Sonar S5443).** `AudioComposer`,
     `VideoCompositor` and `FfmpegRenderer` defaulted to fixed `/tmp` paths, which
     are predictable and writable by any local user. They now use
     `tempfile.mkdtemp` unless a directory is supplied.

  Also fixed while verifying: `render_video` referenced `safe_id` without
  defining it, which `ruff` caught but the test suite did not, because no test
  exercised the video path. The video path now renders and is probed for an
  audio track.

  Not fixed, and deliberately: the Sonar "Connection String Injection" findings
  on `sqlite3.connect(db_path)` and the `random.Random` flags in
  `dedup_agreement.py` are false positives — the DB path is a local file and the
  PRNG is a reproducible sampling seed.


- **A promoted canonical could still end up with no stored text.**
  The entry above describing a blob "move" was incomplete: it moved the
  *demoted leader's* blob, which only helps when that leader had one. A
  first-seen canonical that was Tier 3 never stored a body, so promoting a
  Tier 1 duplicate over it moved nothing and left the elected canonical —
  the one every reader joins to — with no text either. `insights/corpus_prep.py`
  `_elect_canonicals()` now keeps the winner's own body when it has one, borrows
  the demoted leader's only as a fallback (which also rescues rows written by an
  older ingest), and then prunes every blob that does not belong to a canonical
  row in a single `DELETE ... WHERE id NOT IN (SELECT id FROM stories WHERE
  is_canonical=1)`, so `story_text` means "the canonical's body" and nothing
  else. Running that once after the loop, rather than per cluster, also covers
  clusters whose leader did not change and keeps the cost independent of the
  number of clusters. Regression tests cover the end-to-end write path and fail
  without both halves of the fix.

- **A short ingest run stored a row count but no byte offset.** The reader
  tracked its offset, but the only code that persisted it was the periodic
  `COMMIT_ROWS` commit, so any run that ended earlier — a `--limit` probe, or
  any import smaller than 600 rows — saved `rows_done` and left `last_offset` at
  `0`. Every later resume then reread the file from the top. `ingest()` now
  records the offset it actually reached on exit, and still holds it back when a
  batch failed (the one invariant `insights/checkpoint.py` documents).

- **`--limit` counted rereads, so a resumed run could process nothing.**
  The cap compared against rows *read*, and a resumed reader starts at
  `last_offset` where the first rows are usually already in `seen_ids`. A small
  limit could therefore be consumed entirely by already-imported rows: resuming
  a 10-row import with `--limit 5` looked at one known row, stopped, and exited
  reporting `processed: 0` with exit code 0. The limit now counts rows not yet
  seen. Regression tests cover both halves and fail without the fix.

- **Rows that belonged to no cluster are repaired (STO-1251 / finding 3).**
  Four rows in the real catalogue carried `is_canonical=0` and `dup_of=NULL`:
  non-canonical, yet pointing at nothing, so no aggregate could see them. All
  four turned out to be empty stories sharing `exact_hash = ''`.
  `insights.corpus_prep._elect_canonicals()` now also repairs orphans: it groups
  them by `exact_hash` — their real identity — and folds each group into one
  cluster so score-based election can normalise it. On a copy of the catalogue
  this repaired all 4 (4 -> 0 orphans) and made the three empty duplicates point
  at the fourth. The repair commits unconditionally, since it changes rows even
  when no canonical moves, and it is idempotent.


- **Canonical selection is score-based (STO-1248 / finding 5, final part).**
  `docs/INGESTION_SPECIFICATION.md` Stage 4 requires the *highest-scoring* member
  of a duplicate cluster to be elected canonical; the code elected the
  first-seen member, so a junk copy arriving first beat a clean copy arriving
  later. Both dedup paths now elect by score:

  - `StoryDeduplicator.process_story` takes `quality_score` again (it was
    removed when it was accepted and ignored — this time it decides the winner)
    and `elect_canonicals()` re-points each finished cluster at its best member,
    returning the clusters that changed. Ties keep the first-seen member, so
    behaviour is deterministic.
  - `PipelineOrchestrator.process_batch` runs the election once the batch is
    complete and applies the result to the already-built `ProcessedStory`
    objects: every member's `cluster_id` and `is_canonical` are rewritten.
  - `insights.corpus_prep` runs `_elect_canonicals()` against the catalogue at
    the end of `ingest()`, so a resumed run and an in-memory run agree. It is
    idempotent (a second pass re-elects 0) and records `canonicals_elected` in
    the result.
  On the real catalogue this re-elected **153 clusters** — e.g. story 807
  (score 75) handing canonical status to 1398 (score 86).

- **`import insights` now applies the loader fix.** The Nix-store library
  preload ran on `import pipeline`, but `insights` can be imported without it
  (a plain script, or a test module), so numpy failed before any code ran.
  `insights/__init__.py` now calls it too.


- **Audit findings 5 and 6 updated in `COMMENTS.md`.** Finding 6
  (`dialogue_percentage` > 100%) is closed: the `dialogue_ratio` denominator fix
  means an all-dialogue stress case now caps at exactly 1.0. Finding 5 is marked
  partly fixed — `duplicate_count` and `exact_hash` are both correct now, leaving
  score-based canonical selection as the remaining item (STO-1248).


- **`duplicate_count` was never populated (STO-1248 / `COMMENTS.md` finding 5).**
  Every `ProcessedStory` carried the field's default of 0, so a story with two
  duplicates reported 0 and the catalogue claimed no duplication at all.
  `StoryDeduplicator.duplicate_count(story_id)` now reports the final cluster size
  minus one, backed by a `member -> canonical` index (the naive version scanned
  every cluster, which would have been O(n^2) over 300K stories).
  `PipelineOrchestrator.process_batch` backfills the field after the batch,
  because a cluster is still growing while `process_raw_story` runs. Verified on
  the sample corpus: a canonical and its near-duplicate both report 1.

- **Final audio mixes were not level-consistent.** Per-clip normalisation evens
  clips against each other, but the concatenate/mix step could still leave the
  delivered file quiet or hot: a Gemini audiobook peaked at -1.6 dBFS while an
  edge-tts one sat lower. `AudioComposer` now peak-normalises the finished mix to
  -3 dBFS in both the audiobook and micro-drama paths
  (`engines/_audio.py::normalise_in_place`). Unlike per-clip gain, which only
  attenuates, this also amplifies a quiet assembly up to the delivery level.
  Both engines now deliver at exactly -3.0 dBFS.


- **Corrupt audio could ship silently, and numpy could not import outside
  Flox.** Two separate problems behind an audiobook with artefacts at the end of
  every line that only VLC would play.

  1. **No validation of synthesized audio.** `EdgeTTSEngine.synthesize` wrote
     whatever ffmpeg produced and trusted it. `engines/_audio.py::validate_clip`
     now rejects a clip that does not decode, is under 50 ms, is not 16-bit PCM,
     or is clipped (a run of `CLIP_RUN_SAMPLES` full-scale samples). It runs
     after every synthesis in both engines and on the final mix.
     A sample-to-sample discontinuity check was implemented and then
     **deliberately removed**: the jump-to-peak ratio of legitimate audio spans
     0.25-1.0 across engines and sample rates (24 kHz content legitimately
     exceeds 1.0, because a 3 kHz tone flips sign every sample), so every
     threshold either rejected 26 of 62 real clips or caught nothing. The guard
     keeps only checks with unambiguous definitions.

  2. **`import numpy` failed outside `flox activate`**, which is why the wrong
     interpreter was never noticed: the venv Python is a Nix build linked against
     glibc 2.44, but numpy's extension needs `libstdc++.so.6` and `libz.so.1`
     from the store, which are only on the loader path once Flox sets it.
     `pipeline/ldfix.py` now resolves them (anchored on the `libgcc_s` the
     interpreter already loaded, so the matching libstdc++ is chosen rather than
     an incompatible system one) and preloads them with
     `ctypes.CDLL(..., RTLD_GLOBAL)`. Preloading in-process is the right
     mechanism: an earlier re-exec implementation silently swallowed pytest's
     output and dropped stdin scripts. No-op when Flox is active.

  3. `python` on `PATH` is system `/usr/bin/python`, which has no `edge_tts`;
     there are also two venvs (`.venv` 3.14, `/mnt/1tb-nvme/venvs/story-analysis`
     3.12). README now says to use the project interpreter.

- **Gemini TTS produced hot audio; peak normalisation added.**
  `normalize_wav` now applies a peak-normalisation filter (default -3 dBFS) when
  transcoding. Gemini returns audio peaking at full scale while edge-tts sits near
  -7 dBFS; concatenating them without matching levels gives audible volume steps
  and clipping. Quiet audio is never amplified. The Gemini engine now produces a
  complete audiobook (18.2 s, 44.1 kHz stereo, -1.6 dB max peak).

- **`.env` was never loaded, so every key in it was invisible.**
  `GEMINI_API_KEY` and the Elasticsearch keys were in `.env`, but the only
  `load_dotenv()` call lived in `scripts/archived/decompress_reindex.py`, which
  nothing imports. `pipeline/env.py::load_environment()` now runs on
  `import pipeline` (which every entrypoint does), so `--engine gemini` and the
  Gemini video renderer find their key without an `export`. `dotenv` stays an
  application-level concern — `micro_drama` remains extractable and keeps reading
  `os.environ` at call time. Added `.env.example`, which the README told you to
  copy but did not exist, and documented `GEMINI_API_KEY` there and in the README.

### Changed

- **Micro-drama gained a TTS seam and a video seam; audiobook is now the default
  path.** `pipeline/micro_drama/tts.py` defines a `TTSEngine` Protocol and
  `pipeline/micro_drama/video.py` a `VideoRenderer` Protocol. Two real adapters
  exist per role, which is what justifies the seams:
  `engines/edge_tts_engine.py` (free, local, no credentials — dev and tests) and
  `engines/gemini_tts_engine.py` (the production voice); `renderers/ffmpeg_renderer.py`
  (local PIL + ASS + ffmpeg) and `renderers/gemini_video_renderer.py` (Gemini
  Omni). `AudioEngine` became `AudioComposer`, which takes an engine instead of
  hardcoding edge-tts; `AudioEngine` remains as an alias.

  `MicroDramaPipeline` is now three independent stages — `adapt`, `produce_audio`,
  `render_video` — plus `produce_audiobook`, the common story -> short-audiobook
  path that never touches video code. `process_story(..., with_video=False)` runs
  audio only. The CLI defaults to audio-only with `--engine {edge-tts,gemini}` and
  opts into video with `--video [--video-backend ffmpeg|gemini-omni]`.

  The Gemini TTS adapter uses only the standard library (`urllib`, `wave`,
  `base64`) — no SDK — so the micro-drama core needs just `edge-tts` and `pillow`,
  which is what makes it extractable to a small standalone repo. It reads
  `GEMINI_API_KEY` / `GOOGLE_API_KEY` at call time, sends the key as a header
  rather than in the URL, wraps Gemini's 24 kHz mono PCM in a WAV container, and
  normalises to 44.1 kHz stereo so any engine's output concatenates identically.

  Revideo, Motion Canvas, Shotstack and Motionflare are **not** adapters here:
  they are not Python. They consume `MicroDramaScript.to_dict()`, which is the
  contract a non-Python renderer would read.

- **Verified end to end, for the first time.** `produce_audiobook` on the cabin
  cast produced 21.0 s of real speech (44.1 kHz stereo PCM, −24.5 dB mean), and
  `process_story(with_video=True)` produced a 2.3 MB MP4 (1080×1920 H.264 + AAC,
  25.5 s) with ASS/SRT sidecars. Neither path had ever been run end to end before
  this change. The Gemini adapters are constructed and unit-tested against faked
  HTTP responses but have **not** been exercised against a live key.

- **Dedup implementations measured and kept separate (ADR-0002).** Added
  `scripts/dedup_agreement.py` and measured both MinHash paths on the real
  catalogue (`data/catalog.sqlite`, 311,410 stories). On 150 true near-duplicate
  pairs the paths agree 97.3%; the batch path never flags a pair the streaming
  path misses. 97.9% of the catalogue's 47,262 duplicate rows are exact-hash
  duplicates, so near-dup scoring covers ~2% of dedup work. They stay separate
  because the catalogue records only what the streaming path already decided, so
  no independent ground truth exists to validate a merge; 75 pairs are labelled
  duplicates that neither path accepts at 0.80. Merging belongs with the change
  that redefines duplicate ground truth (STO-1248 / STO-1251). Recorded in
  `docs/adr/0002-two-dedup-implementations.md` and
  `docs/plans/architecture-deepening/dedup-baseline.md`; pinned by
  `tests/test_insights.py::test_two_dedup_implementations_stay_separate`.
- **Vector search verified offline end to end.** With the Elasticsearch exporter
  gone, both remaining query paths were exercised against the real data: the
  full frozen export (`data/chunks/`, **1,831,983** vectors indexed in 60s, all
  four shards) and `--sample` with the real `jinaai/jina-embeddings-v5-text-small`
  model (200 chunks encoded, ranked). Relevance spot-checked: "a cabin weekend"
  returns "At My River Cabin", a rented-cabin story, and a cabin-interior scene
  as its top three. No network is required for the frozen-shard path.
- **`unstructured-transform-client` removed.** With `parse/` deleted it had no
  importer. Dropped from `pyproject.toml` and `uv.lock` (one package removed,
  the lock diff is 16 deletions and nothing else); the suite still passes.
- **`insights/corpus_prep.py` split into focused modules.** The 751-line module is
  now the streaming loop only: `insights/minhash.py` (signatures, banded LSH,
  `BandedDeduper`), `insights/catalog_db.py` (schema, `open_db`, `insert_story`),
  `insights/checkpoint.py` (`IngestCheckpoint`, the single owner of
  rows_done/last_offset/seen_ids) and `insights/error_report.py`
  (`ErrorReport`, `error_signature`, `report_failures`). `corpus_prep`
  re-exports the public names so existing imports keep working. Three defects
  found while extracting are fixed, each with a test: the commit guard's
  `or offset >= 0` was always true so `COMMIT_ROWS` never applied; `state_path`
  was stored and never read (the docstring wrongly claimed file-based state);
  and a canonical id entered dedup state **before** its row was written, so a
  failed write left a phantom canonical with no row behind it.
- **Typed `StoryMetrics`.** `StoryProfiler.calculate_text_metrics` returns a
  `StoryMetrics` dataclass instead of a ten-key `dict[str, Any]`. `quality.py`,
  `tagging.py`, `catalog_row.py` and `orchestrator.py` read attributes, so a
  renamed field now fails at import rather than silently zeroing a quality
  dimension. `story_row` still consumes a dict because `corpus_prep` projects
  `StoryMetrics` with `asdict`.
- **`scripts/measure_safety.py` owns no rules.** The harness no longer restates
  the safety regexes or the tag set; it attributes each verdict from the terms
  `audit_safety` actually flagged against `profiler.REGEX_PATTERNS` and
  `UNDERAGE_TAG_KEYWORDS`. This removes the unreachable "BARE NUMERAL ONLY"
  branch (whose rule was deleted in STO-1247) and reports
  `FLAGGED_MANUAL_REVIEW` causes too.
- **Micro-drama adaptation is data-driven.** `ScriptAdapter.adapt_story` takes an
  explicit `cast` name and an `AdaptationInput` built from a `ProcessedStory`
  (contract field `clean_text`, not `text`). Canned casts moved to
  `samples/micro_drama_casts.json`. Production no longer dispatches on sample
  ids or title words — a story titled "Night Shift" no longer receives Officer
  Miller. `compliance_verified` is computed from each script's own dialogue on
  every branch, the compositor and social copy read `script.cta_text` /
  `script.tags` instead of hardcoded literals, and the 4.5s outro is one
  `models.OUTRO_SECONDS` constant shared by the audio engine and compositor.
  First tests for the package: `tests/test_micro_drama.py`.
- **Dense search collapsed to one function.** `ChunkSearchEngine` (a 83-line
  pass-through whose only unique logic was a fifth dimension check) is now
  `embedding/search_engine.py::search_chunks(index, encoder, query, top_k)`. The
  encoder is declared as the `embedding/text_encoder.py::TextEncoder` Protocol,
  so `embedding/vector_index.py` no longer imports `text_encoder`. The index
  owns `from_parquet`/`from_sample`; `embedding/search.py` is the CLI and no
  longer a 19-name re-export facade with two private aliases. Verified offline
  against the frozen `data/chunks/` shards (5,000 vectors indexed and ranked);
  no Elasticsearch or network call is made.

### Removed

- **`parse/` deleted.** The module had zero importers, six `-> bool` methods that
  never returned, a typo'd `MALLFORMED_SCHEMA` constant, unused
  `Limits`/`VariableLimits`, and no `__main__`. Its stub `types/parse/parse.pyi`
  goes with it. This closes `COMMENTS.md` finding 8 / STO-1250 ("parse not wired
  into the pipeline") by removal. `unstructured-transform-client` stays declared
  in `pyproject.toml` but is now unused.
- **Elasticsearch export scripts archived.** `embedding/get_chuncks.py`,
  `embedding/get_vectors.py` and `scripts/elasticsearch/decompress_reindex.py`
  moved to `scripts/archived/` with a README explaining that the ES cluster is
  unreachable and `data/chunks/` is a frozen local snapshot. `ES_URL` /
  `ES_API_KEY` removed from `.flox/env/manifest.toml` and the README setup
  section. `embedding/export_utils.py` is kept: `data_loading` still calls
  `recover_published_directory` at read time.

### Fixed

- **`dialogue_ratio` divided a windowed count by the full-text word count.**
  `calculate_text_metrics(text, density_scan_chars=…)` counted dialogue words in
  the truncated window but divided by the whole story's `word_count`, so the
  ratio shrank as a story grew (a 21.7k-char fixture reported 0.0 instead of
  0.161, dropping its quality tier from 2 to 3). Both numerator and denominator
  now come from the same window.
- **One Catalog Row adapter for the per-story chain.** `pipeline/catalog_row.py`
  now owns row normalisation (`normalize_row`) and the clean → safety → metrics →
  quality → taxonomy → TTS chain (`analyze_story`), under a single
  `ScanBudget` (`DEFAULT_SCAN_BUDGET`: header 3,000 / density 15,000 / tag 8,000
  / header-metadata 4,000 chars). `pipeline/orchestrator.py`,
  `pipeline/cli.py` and `insights/corpus_prep.py` all call it instead of keeping
  private copies. **Behaviour change:** the batch CLI previously scanned the
  whole text (`clean_text(raw.text)` with no windows) while the ingester used
  bounded windows, so the same Story could land in a different quality tier and
  pacing label depending on the entrypoint — a 21.7k-char fixture was Tier 2 /
  Medium Pace through `pipeline.cli` but Tier 3 / Slow Burn through
  `insights.corpus_prep`. Both now produce the same Story Analysis.
  `pipeline/schemas.StoryAnalysis` is the shared result shape;
  `RawStory.raw_metadata` carries the extra CSV columns. Covered by the new
  `tests/test_catalog_row.py`.
- **`StoryDeduplicator` returns a Dedup Decision.** `process_story` now returns
  a `DedupDecision` (`is_canonical`, `cluster_id`, `similarity`, `exact_hash`)
  instead of a 3-tuple, and its three internal maps are private.
  **Bug fix:** `pipeline/orchestrator.py` looked the exact hash up in the private
  `exact_hash_map` with a *text* key against a *hash*-keyed map, so the lookup
  always missed and `ProcessedStory.exact_hash` was the story id — never a
  digest. It now carries the digest across the seam. `compute_exact_hash` is the
  single owner of the digest contract and `insights.corpus_prep.normalized_hash`
  delegates to it, so batch and streaming catalogues produce identical hashes.
- **Dedup's `quality_score` parameter removed.** `process_story` accepted a
  quality score it never read, implying quality-ranked canonical selection. It
  never happened: canonical selection is first-seen. The parameter is gone; the
  interface no longer claims otherwise. Quality-ranked selection remains open as
  STO-1248.
- **Not collapsed: the two MinHash implementations.** `pipeline/dedup.py` (64
  permutations, 4-word shingles, exact-Jaccard verification, full shingle sets)
  and `insights/corpus_prep.py` (128 permutations, 5-word shingles, banded LSH,
  uint32 signatures, 30k-char source) serve different scale contracts — bounded
  precision in memory versus bounded memory over a 300K-row stream. They stay
  separate behind the one `DedupDecision` interface; unifying them is deferred
  to step 3 of `docs/plans/architecture-deepening/plan.md`.
- **Catalog Row seam note.** `docs/INSIGHT_PLATFORM.md` records that the scan
  windows are a property of `pipeline/catalog_row.py`, not of `insights.corpus_prep.py`.
  `docs/ARCHITECTURE.md` gains the new module, the resolved `exact_hash` drift,
  and the frozen-export constraint. Type stubs under `types/` follow the new
  interfaces, and the drifted `types/insights/corpus_prep.pyi` `COMMIT_ROWS`
  (`5_000` → the actual `600`) is corrected.

### Fixed

- **`exact_hash` was never a hash.** See the dedup-seam entry above:
  `ProcessedStory.exact_hash` now contains the 64-hex normalised SHA-256 digest
  instead of falling back to the story id. Covered by
  `tests/test_catalog_row.py::test_dedup_decision_hash_survives_the_orchestrator_seam`.

### Added

- **Architecture-deepening plan, glossary, and the frozen-export constraint.**
  `docs/plans/architecture-deepening/plan.md` records the reviewed plan for all
  eight findings from the `/improve-codebase-architecture` review, scoping steps
  0–2 for implementation and steps 3–8 as planned. `GLOSSARY.md` is the first
  domain glossary for this repository (**Catalog Row**, **Story Analysis**,
  **Dedup Decision**, plus the existing **Story**, **Safety Verdict** and
  **Canonical Story**). The plan records that the Elasticsearch embedding
  endpoint is no longer reachable: `data/chunks/part-00..03.parquet` are a frozen
  local snapshot (~3.7 GB, read-only, gitignored) and
  `embedding/get_chuncks.py`, `embedding/get_vectors.py` and
  `scripts/elasticsearch/decompress_reindex.py` can no longer run, so `ES_URL` /
  `ES_API_KEY` and the instructions to regenerate the export are stale. No code
  changed in this entry.
- **`docs/ARCHITECTURE.md`.** Single onboarding entry point for the whole
  repository: the three deliverables (TTS catalogue, insight platform,
  micro-drama videos), the `pipeline/` → `insights/` → `embedding/` module map,
  entry points, data-flow and architecture diagrams, the SQLite/Parquet data
  model, the key invariants (module-scope regexes, fail-loud ingest, atomic
  exports, `== PASS` gating), a key-files table, how-to guides, and a
  troubleshooting section. It also documents `pipeline/micro_drama/` (absent
  from the README tree) and records the README/code drift found while writing it
  (missing `embedding/data.py` and `faiss_demo.py`, `--output` vs
  `--output-dir`, `measure_safety` `--csv`, UI port `5000` vs `8765`, and the
  CPU-vs-GPU Faiss description). No code changed.
- **Document vector-search architecture and risks.** `analysis_outputs/SUMMARY.md`, `analysis_outputs/RISKS.md`, and `analysis_outputs/status.json` map the `embedding/` search paths and record implementation evidence, the CPU-vs-GPU documentation mismatch, and unverified scale/relevance assumptions so future changes can start from an explicit system boundary.
- **Declare the chunk-export serializer dependency.** `embedding/get_chuncks.py`
  imports `orjson` directly, so `pyproject.toml` now declares it instead of
  relying on an undeclared or transitive installation; a fresh project sync can
  run the exporter without manual package installation.
- **Production Faiss chunk search.** `embedding/search.py` streams the 1024-d
  embeddings written by `embedding/get_chuncks.py` from `data/chunks/*.parquet`
  into an exact cosine index (`faiss.IndexFlatIP` over L2-normalised vectors),
  encodes plaintext queries with `jinaai/jina-embeddings-v5-text-small` and its
  retrieval query prompt, and returns ranked `(story id, chunk index)` hits.
  Peak build memory is one Parquet batch plus the ~4 GB index, so the ~1M-row
  export is never loaded whole. `python -m embedding.search "..."` runs the
  query path, and `--max-vectors` builds a partial index for smoke tests. The
  model needs `torch`, `peft` and `pyarrow`, which are now declared in
  `pyproject.toml` so a fresh `uv sync` can run the query path. Covered by
  `tests/test_embedding_search.py`: shard streaming, schema and dimension
  failures, cosine ranking, `max_vectors`, encoder validation, and the CLI's
  missing-directory error. See `docs/INSIGHT_PLATFORM.md` for usage.
- **Sample chunk search.** `embedding/search.py` can now build the same Faiss
  index from `samples/faiss_embedding_chunks_sample.jsonl` (200 rows) through
  `iter_sample_chunks` and `ChunkVectorIndex.from_sample`. The sample carries
  chunk text but no vectors, so `JinaTextEncoder` encodes it locally with
  `task="retrieval"` and the model's `document` prompt — the defaults used by
  Elasticsearch's `semantic_text` field — while queries use the matching
  `query` prompt. `python -m embedding.search --sample ...` runs the path, with
  `--encode-batch-size` and `--max-length` to bound CPU smoke tests. Covered by
  new tests for the committed sample, malformed JSONL rows, document-prompt
  encoding, batching, and `max_vectors`; `docs/INSIGHT_PLATFORM.md`, `README.md`
  and `embedding/AGENTS.md` now describe the sample accurately.
- `README.md` — comprehensive project documentation with repository structure,
  setup instructions, usage examples, and development guidelines. Provides a
  single entry point for understanding the project.
- `scripts/measure_safety.py` — samples the corpus and reports the safety
  verdict distribution plus the false-positive classes, so the effect of a rule
  change is measurable rather than asserted. Supports `--limit` and `--json`.
- Implementation plan for STO-1247 (safety filter false positives) under
  `docs/plans/STO-1247/`: `plan.md` with 6 phases and 29 tasks, `baseline.md`
  with the pre-change measurements, and `checkpoints/spec-to-plan.yaml` +
  `checkpoints/plan-to-tasks.yaml` for requirement traceability (8/8
  requirements mapped). The plan is documentation only — no code changed.
- `scripts/ingest.sh` — wrapper for full-corpus ingestion runs. Sets
  `set -Eeuo pipefail`, tees output to a timestamped log under `data/logs/`,
  and captures `${PIPESTATUS[0]}` so the pipeline reports Python's exit status
  rather than `tee`'s. It additionally fails when a run exits 0 having processed
  no rows.
- `pipeline.profiler.REGEX_PATTERNS` and `validate_patterns()`, called at import
  time. Validates every cleaning and safety pattern, including rejecting an
  empty rule list (which would silently disable a whole safety gate) and a
  non-pattern entry.
- `insights.corpus_prep.error_signature()` — normalises an error message to a
  stable signature by replacing digits with `#`, so messages differing only by
  row id or character offset group into one reported cause.
- `insights.corpus_prep.FullCorpusIngester._record_error()` — tallies failures
  under a bounded set of signatures (`MAX_ERROR_SIGNATURES`, default 100), with
  overflow folded into a single bucket so a varying error message cannot grow
  the report or the stored state without limit.
- `--allow-errors` flag on `insights.corpus_prep`, to keep exit code 0 when rows
  failed (for exploratory runs).
- New result fields in `<db>.ingest_result.json`: `total_errors`,
  `blocked_batches`, `error_types`, and `unprocessed_ids` (capped at
  `FAILED_ID_SAMPLE`, default 100).
- `AGENTS.md` — repository instructions for AI coding agents, including the
  requirement to record every change in this file.
- Regression tests in `tests/test_insights.py` covering error exit codes,
  checkpoint blocking, retry of failed rows, bounded error signatures, the
  regex guard, and an AST check that forbids `re.compile()` inside functions.

### Changed

- **Use `bun` in Flox activation and document Flox setup.** Switched the
  `on-activate` hook in `.flox/env/manifest.toml` from `npm install` to
  `bun install` (adding the `bun` package and updating `.flox/env/manifest.lock`
  and `.flox/env.lock`), and replaced the legacy `python -m venv` /
  `pip install -e .` instructions in `README.md` with Flox installation steps
  and `flox activate` documentation explaining how `.flox/env/manifest.toml`
  installs system/CUDA packages, runs `bun install`, creates and syncs `.venv`
  with `uv`, and activates `.venv` in the shell.
- **Publish only complete embedding exports.** `embedding/get_chuncks.py` and
  `embedding/get_vectors.py` now write all slices into a staging directory and
  publish it only after every slice succeeds, preserving the previous complete
  export after a failed run; if interrupted during promotion, the previous
  export is restored on the next search or export. Staging remains private and
  writable until publication, then preserves the prior directory permissions or
  applies the normal directory mode under the current umask on a first export.
  Missing `ES_URL` or
  `ES_API_KEY` now produces a concise CLI error. `README.md` and
  `docs/INSIGHT_PLATFORM.md` document the required settings and publication
  behavior.
- **Split `embedding/search.py` into focused modules.** Extracted data
  streaming (`embedding/data_loading.py`), the Faiss cosine index
  (`embedding/vector_index.py`), the Jina v5 text encoder
  (`embedding/text_encoder.py`), and the search engine
  (`embedding/search_engine.py`) out of `embedding/search.py`.
  `embedding/search.py` remains the CLI entrypoint (`python -m embedding.search`)
  and re-export facade for backwards compatibility. Updated
  `tests/test_embedding_search.py`, `docs/INSIGHT_PLATFORM.md`, and
  `README.md` to match.
- `AGENTS.md` — updated repository layout to include new `embedding/`, `samples/`,
  and `big-query/` directories. Updated conventions to reflect Python 3.14+
  requirement and added notes about FAISS indexes and vector data storage.
- `COMMENTS.md` — added repository state update documenting the new embedding
  and vector search capabilities, including `embedding/` directory contents,
  sample data, BigQuery notebooks, and updated project configuration.
- `pipeline.cli.main()` now accepts an optional `argv: list[str] | None = None`
  parameter so the CLI entry point can be tested or invoked programmatically
  without modifying `sys.argv`.
- `pipeline.cli.export_tts_chunks(output_dir, tts_candidates)` — extracted as a
  dedicated helper from `main()` to handle exporting pre-segmented SSML audio
  chunks for top TTS candidates and pruning stale outputs from previous runs.
- **Safety verdicts are now three-tier.** `abuse`, `rape`, `murder`, `assault`
  and `suicide` moved out of `EXTREME_VIOLENCE_INDICATORS` into a new
  `MANUAL_REVIEW_INDICATORS` list, producing `FLAGGED_MANUAL_REVIEW` instead of
  `FAIL_EXTREME_VIOLENCE`. The verdict was already defined in
  `pipeline/schemas.py` but never produced. It is quarantined from every
  inspiration-facing view exactly like a FAIL, but distinguishable so a reviewer
  can triage ambiguous language rather than treat it as prohibited content.
  `FAIL_EXTREME_VIOLENCE` now covers only necrophilia, snuff, bestiality and
  zoophilia.
- **Measured effect on a 5,000-row corpus sample**: PASS rate **56.9% → 59.1%**;
  bare-numeral false positives **455 → 0**; `abuse`-only violence verdicts
  **109 → 0**; `FAIL_EXTREME_VIOLENCE` **350 → 9**. The remaining
  `FAIL_UNDERAGE_RISK` verdicts are genuine: tag-driven (574), real age phrases
  (437), age-verb constructions (403), and the retained fail-closed school-level
  and `boyhood` rules (264).
- Documentation: `docs/INSIGHT_PLATFORM.md` gained a *Safety screening* section
  describing the three verdicts and the context requirements.
- `insights.corpus_prep.main()` now exits **1** when
  `errors + write_errors + dedup_errors` is non-zero, after printing a summary.
  Previously a run in which every row failed exited 0.
- The final ingest summary always prints the total failure count and the number
  of **distinct** failure types. The inline per-row print remains capped at 20
  for volume.
- `meta.ingest_state` now also stores `error_types` for post-mortem inspection.
  These counters are per-run and are not read back, so a failed run's report is
  never mixed into the next run's.
- Documentation: `docs/INSIGHT_PLATFORM.md` gained *Failure handling and exit
  codes*, *Running it in a pipeline*, and *Regex configuration* sections.
- The corpus-audit findings in `COMMENTS.md` now carry their Linear issue
  references. Open findings are tracked in the *Nifty Corpus data analysis and
  NLP* project as STO-1245 (quality rubric), STO-1247 (safety false positives),
  STO-1248 (dedup metadata), STO-1249 (dialogue regex), STO-1250 (parse module
  and corpus-scale coverage) and STO-1251 (repeat artifacts).

### Fixed

- **Hardened export recovery and cleaned up PR #9 review findings.**
  `embedding/export_utils.py` (`recover_published_directory`) now rejects invalid
  destination names, dangling destination symlinks, and symlinked or escaping
  `.backup-*` directories via resolved `is_relative_to()` checks, covered by
  `tests/test_embedding_export_utils.py`. `README.md` removes the stale
  `embedding/faiss_demo.py` invocation in favour of `python -m embedding.search`,
  and `embedding/search.py` extracts `_load_engine()` and `_render_results()`
  from `main()`.
- **Safety filter false positives quarantined 43% of the corpus.** Three
  independent defects in `pipeline/profiler.py` caused it, all now fixed:
  - The bare-numeral rule matched the words `thirteen|fourteen|fifteen` with no
    age context, failing clock times, prices, jersey numbers and durations —
    **455 false positives** in a 5,000-row sample. Replaced with an age-verb
    construction (`was fifteen`, `turned fourteen`) that excludes a following
    unit of time or measure. Removing the rule outright was not sufficient: it
    let **288 rows** containing genuine age assertions pass, so the age-verb
    rule replaces it rather than simply deleting the alternatives.
  - The `anon.penet.fi` remailer footer embeds the string `abuse@`, which
    matched the bare `abuse` alternative in the violence list and quarantined
    **109 of 350** violence verdicts. New `ANONYMISER_BOILERPLATE` patterns
    strip these footers in `clean_text` before screening.
  - Tag matching was substring-based, so `"youthful"` matched the `"youth"`
    keyword and failed an unrelated story. Now word-boundary based.
- **Silent ingest failures.** A malformed regex in `pipeline/profiler.py` raised
  once per row, was absorbed by `process_rows`, and the ingest finished
  reporting `processed: 0` with **exit code 0**. Two things made it invisible:
  the per-row `except` in the worker, and `$?` after a pipe reporting `tee`'s
  status rather than Python's. The run now fails loudly and names the cause.
- **Checkpoint advanced past failed rows.** `last_offset` is only ever seeked
  to, never replayed, so advancing it past a row that raised skipped that row
  permanently. The checkpoint is now held for the whole run once any batch has
  failed — including against a *later* successful batch, which would otherwise
  have advanced past the earlier failure. Failed rows are retried on the next
  run; rows that did commit are skipped cheaply via `_seen_ids`.
- Removed a leftover module-scope debug statement
  `print(EXPLICIT_PATTERN.groups)` in `pipeline/profiler.py` that executed on
  every import.
- `.gitignore` now covers `data/logs/` and `.pytest_cache/`. The new
  `scripts/ingest.sh` writes its run logs to `data/logs/`, which was not
  ignored and would have been committed.
- **Stale TTS chunk files accumulated across runs.** `pipeline/cli.py` wrote
  `tts_chunks/<id>_chunks.json` with `mkdir(exist_ok=True)` and never pruned, so
  a run over a different input left the previous run's chunks in place. The
  directory then no longer matched the candidate queue it represents — a
  directory of 1,414 files sat alongside a 1,302-entry queue, and the surplus
  was indistinguishable from current output. The export now deletes any
  `*_chunks.json` not belonging to the current candidate set before writing.
- **Broken fixture path after `data/samples/` moved to `samples/`.** The move
  left three stale references, one of which failed
  `tests/test_pipeline.py::TestTTSPrioritizer::test_filter_and_rank` with
  `FileNotFoundError`. Updated `tests/test_pipeline.py`, the `--input` default
  in `pipeline/cli.py`, and the example in `docs/INGESTION_SPECIFICATION.md`.

### Security

- The regex guard closes a class of failure in which a broken safety pattern
  would silently disable screening while the run reported success. An empty
  `UNDERAGE_INDICATORS` or `EXTREME_VIOLENCE_INDICATORS` list now raises at
  import instead of matching nothing.

## History

Backfilled from the commit log; entries predate the introduction of this file.

### 2026-10-21

- `refactor(parse)`: simplify client creation parameters. (`7c3e5ea`)
- `feat(insights)`: add parsing module, update embeddings and profiler, remove
  Databricks config, add new story and comments. (`1294b1c`)
- Add type stubs under `types/`. (`5626685`)

### 2026-10-09

- `feat(insights)`: strip site chrome before embedding to decontaminate
  clusters. (`f4b5aab`)
- `perf(insights)`: parallelize batch processing across workers; fix resume
  offset skip. (`f7995d1`)
- `feat(insights)`: internal UI, local TTS audition, tests, and platform docs;
  fix MinHash overflow bias. (`f2bc456`)
- `feat(insights)`: analysis, semantic search, NER combo engine; cap
  header/tag/density regex scans for full-corpus streaming. (`b40d2cc`)

### 2026-10-08

- `feat(insights)`: streaming full-corpus ingester with banded MinHash LSH dedup
  and checkpointed SQLite catalog. (`f06866b`)
- `feat(pipeline)`: implement 300K story ingestion, quality audit, and TTS
  prioritization pipeline. (`43a7205`)

### 2026-09-02

- `feat`: initialize project with Databricks bundle configuration and narrative
  story content. (`ff08e9c`)

[Unreleased]: https://github.com/jgf-dev/story-analysis/commits/main
