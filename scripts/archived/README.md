# Archived: unreachable export scripts

These scripts wrote the Parquet vector exports that `embedding/` searches. They
are archived because **the Elasticsearch endpoint they read from is no longer
reachable** (see `docs/ARCHITECTURE.md` → *Frozen embedding export*).

- `get_chuncks.py` — scanned `story_text_plain_v2` and wrote
  `data/chunks/part-NN.parquet` (1024-d float32). Its output is the frozen
  snapshot in `data/chunks/`, which is local-only and gitignored.
- `get_vectors.py` — wrote `data/vectors/` with a *different* float16 schema that
  `embedding/data_loading.py` cannot read anyway.
- `decompress_reindex.py` — one-time base64+zlib → plaintext reindex.

They require `ES_URL` / `ES_API_KEY` and will fail without a live cluster. Do not
reinstate them as importable modules; if a new vector source appears, introduce
a deep module around that source's interface (see
`docs/plans/architecture-deepening/plan.md`, step 4).
