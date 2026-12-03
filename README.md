# Story Analysis

A comprehensive pipeline for processing, analyzing, and generating insights from narrative story data. This project provides tools for corpus ingestion, safety filtering, quality scoring, semantic search, and TTS preparation at scale.

## Overview

The **Story Analysis** project is designed to handle large-scale processing of narrative content (300K+ stories) with a focus on:

- **Safety**: Content filtering and classification to prevent harmful material
- **Quality**: Automated scoring and ranking of stories based on narrative metrics
- **Deduplication**: Identifying and handling duplicate content
- **Semantic Search**: Vector embeddings and similarity search
- **TTS Preparation**: Converting text to speech-ready formats

## Repository Structure

```
story-analysis/
├── pipeline/              # Per-story processing modules
│   ├── cli.py             # Command-line interface for pipeline operations
│   ├── profiler.py        # Story profiling, cleaning, and safety screening
│   ├── quality.py         # Quality metrics and scoring
│   ├── dedup.py           # Deduplication logic
│   ├── tagging.py         # Tag classification and management
│   ├── tts_prioritizer.py # TTS candidate prioritization
│   ├── embeddings.py      # Embedding generation
│   └── schemas.py         # Data schemas and types
│
├── insights/              # Full-corpus platform
│   ├── corpus_prep.py     # Streaming ingestion and corpus preparation
│   ├── analysis.py        # Corpus-wide analysis
│   ├── semantic.py        # Semantic search and similarity
│   ├── ner.py             # Named entity recognition
│   ├── tts_audition.py    # TTS audition interface
│   └── ui.py              # Internal web UI
│
├── embedding/             # Vector embedding and search
│   ├── data_loading.py    # Streaming Parquet shard and JSONL sample readers
│   ├── export_utils.py    # Atomic staged publish + crash recovery
│   ├── search.py          # Production Faiss chunk search CLI
│   ├── search_engine.py   # search_chunks(query -> encoder -> index)
│   ├── text_encoder.py    # Jina v5 query and document text encoder
│   └── vector_index.py    # Faiss exact cosine-similarity chunk index
│
├── scripts/               # Operational scripts
│   ├── ingest.sh          # Full-corpus ingestion wrapper
│   ├── measure_safety.py  # Safety filter measurement and analysis
│   └── archived/          # Unreachable ES export scripts (frozen snapshot)
│
├── tests/                 # Test suite
│   ├── test_insights.py   # Tests for insights module
│   └── test_pipeline.py   # Tests for pipeline module
│
├── docs/                  # Documentation and specifications
│   ├── INGESTION_SPECIFICATION.md  # Original pipeline design
│   ├── INSIGHT_PLATFORM.md         # Platform architecture and features
│   ├── DATASET_AUDIT_REPORT.md     # Dataset audit findings
│   └── plans/             # Implementation plans (e.g., STO-1247)
│
├── samples/               # Sample data
│   ├── sample_stories.json        # Sample stories for testing
│   └── faiss_embedding_chunks_sample.jsonl  # 200 sample chunks (text)
│
├── big-query/             # BigQuery data exploration
│   └── data_exploration.ipynb     # Jupyter notebook for data analysis
│
├── types/                 # Type stubs
├── data/                  # Local data (gitignored)
│   ├── raw/               # Raw input data
│   ├── output/            # Processed output
│   ├── chunks/            # Processed chunks
│   ├── vectors/           # Generated vectors
│   └── logs/              # Run logs
│
├── .env                   # Environment configuration
├── .flox/                 # Flox environment configuration
├── package.json           # Node.js dependencies
├── pyproject.toml         # Python project configuration
├── uv.lock                # Python dependency lock file
├── CHANGELOG.md           # Change history
├── AGENTS.md              # Instructions for AI coding agents
└── COMMENTS.md            # Maintainer notes and decisions
```

## Key Features

### Pipeline Processing

The `pipeline/` directory contains the core per-story processing logic:

- **Safety Screening**: Multi-tier verdict system with `PASS`, `FLAGGED_MANUAL_REVIEW`, and `FAIL_EXTREME_VIOLENCE` classifications
- **Text Cleaning**: Removal of boilerplate, site chrome, and formatting artifacts
- **Quality Metrics**: Structural arc detection, prose richness, dialogue percentage
- **Tagging**: Genre and content classification
- **TTS Prioritization**: Ranking stories for text-to-speech conversion

### Insights Platform

The `insights/` directory provides full-corpus capabilities:

- **Streaming Ingestion**: Checkpointed, resumable ingestion with error handling
- **Banded MinHash LSH**: Efficient deduplication for large corpora
- **Semantic Search**: Vector embeddings with FAISS support
- **Named Entity Recognition**: Entity extraction and analysis
- **Internal UI**: Web interface for corpus exploration

### Embedding and Search

The `embedding/` directory contains:

- **FAISS Integration**: exact cosine-similarity search over chunk vectors
  (`faiss.IndexFlatIP` on the CPU — no GPU replica in the query path)
- **Test Data**: `samples/faiss_embedding_chunks_sample.jsonl` for development and testing
- **Data loading**: streaming readers for the frozen `data/chunks/` Parquet export

## Setup

### Prerequisites

- **Linux (`x86_64-linux`)**, as configured in `.flox/env/manifest.toml`
- **[Flox](https://flox.dev)** — manages Python 3.14+, `uv`, `bun`, Node.js, and CUDA-enabled packages declaratively via `.flox/env/manifest.toml`
- **CUDA-capable GPU** (optional; `cuda-detection = true` is enabled in
  `.flox/env/manifest.toml`. Training and encoding can use it, but the shipped search index
  is a CPU `faiss.IndexFlatIP`, so GPU is not required to run a search)

### Installing Flox

Install Flox using the official installer script (which detects Debian/Ubuntu or Fedora/RHEL automatically):

```bash
curl -fsSL https://get.flox.dev | sh
```

Or install the native package manually on `x86_64-linux`:

- **Debian / Ubuntu (`.deb`):**

  ```bash
  wget https://downloads.flox.dev/by-env/stable/deb/flox-latest.x86_64-linux.deb
  sudo apt-get install ./flox-latest.x86_64-linux.deb
  ```

- **Fedora / RHEL (`.rpm`):**

  ```bash
  wget https://downloads.flox.dev/by-env/stable/rpm/flox-latest.x86_64-linux.rpm
  sudo dnf install ./flox-latest.x86_64-linux.rpm
  ```

Verify the installation:

```bash
flox --version
```

### Repository Setup & Activating the Environment (`flox activate`)

Clone the repository and run `flox activate` from the project root:

```bash
git clone git@github.com:jgf-dev/story-analysis.git
cd story-analysis
flox activate
```

When you run `flox activate`, `.flox/env/manifest.toml` automatically provisions the full environment and activates the Python virtual environment in your shell:

1. **System & runtime packages (`[install]`):** Installs `python3` (`>=3.14.*`), `uv`, `bun`, `nodejs`, and CUDA-enabled builds of `faiss`, `numpy`, and `transformers` (along with `pyarrow`, `pandas`, `elasticsearch`, and `flox-mcp-server`).
2. **Dependency installation (`[hook].on-activate`):**
   - Runs `bun install` to install JavaScript dependencies from `package.json`.
   - Creates `.venv` (`uv venv "$FLOX_ENV_PROJECT/.venv"`) if it does not already exist.
   - Syncs Python dependencies from `pyproject.toml` and `uv.lock` via `uv sync`.
3. **Virtual environment activation (`[profile].bash`):** Sources `.venv/bin/activate` so the project's Python virtual environment is immediately active in your Bash session.

> **Alternative (without Flox):** If you already have Python 3.14+, `uv`, `bun`, and the required system libraries installed manually, you can set up the virtual environment directly with:
>
> ```bash
> bun install
> uv venv .venv
> source .venv/bin/activate
> uv sync
> ```

### Environment Configuration

Create a `.env` file with the API keys you need. It is gitignored and loaded
automatically on `import pipeline` (`pipeline/env.py`), so no `export` is needed:

```bash
cp .env.example .env
# Edit .env with your API keys
```

Keys:

- `GEMINI_API_KEY`: Gemini API key. Needed for `--engine gemini` and the Gemini
  video renderer; the edge-tts engine needs no key. `GOOGLE_API_KEY` is accepted
  as a fallback.
- `HYDRA_DB_API_KEY`: Database API key
- `ES_HOST`: Elasticsearch host URL
- `ES_KB_HOST`: Elasticsearch Knowledge Base host URL

> The Elasticsearch cluster that produced `data/chunks/` is **no longer
> reachable**. That export is a frozen local snapshot (gitignored); the scripts
> that regenerated it are in `scripts/archived/` and cannot run. `ES_URL` /
> `ES_API_KEY` are no longer used; verify search offline with `--sample` or
> `--max-vectors`.

## Usage

> **Use the project's interpreter, not bare `python`.** `python` on `PATH` is
> usually system `/usr/bin/python`, which does not have this project's packages
> (`edge_tts` in particular). Either run `flox activate` first, or call
> `.venv/bin/python` explicitly. Running the wrong interpreter is silent until a
> missing module turns up, and a stray interpreter can produce audio that plays
> in some players but not others.

### Running the Pipeline

Process a batch of stories:

```bash
# Process stories from a CSV file
python -m pipeline.cli --input data/stories.csv --output data/output/

# With custom parameters
python -m pipeline.cli --input data/stories.csv --output data/output/ \
    --limit 1000 --allow-errors
```

### Full Corpus Ingestion

Use the ingestion wrapper script:

```bash
# Run full ingestion with logging
./scripts/ingest.sh

# With custom parameters
./scripts/ingest.sh --input data/raw/stories.csv --workers 8
```

### Safety Filter Analysis

Measure safety filter performance:

```bash
# Analyze safety verdicts on a sample
python scripts/measure_safety.py --limit 5000 --json

# Get verbose output
python scripts/measure_safety.py --limit 1000 --verbose
```

### FAISS Vector Search

Search the committed 200-chunk sample. The sample carries chunk text but no
vectors, so the search pipeline encodes it locally with the Jina document
prompt before searching:

```bash
# Fast smoke test: truncate chunks to 128 tokens and encode one at a time
python -m embedding.search --sample --max-length 128 --encode-batch-size 1 \
  "a first time story at summer camp" --top-k 5

# Search the frozen local Parquet export in data/chunks/ (read-only snapshot)
python -m embedding.search "a cabin weekend" --top-k 10
```

### Web UI

Start the internal web interface:

```bash
python -m insights.ui
```

Then open `http://localhost:5000` in your browser.

## Testing

Run the test suite:

```bash
# Run all tests
python -m pytest tests/ -q

# Run specific test module
python -m pytest tests/test_pipeline.py -v

# Run with coverage
python -m pytest tests/ --cov=pipeline --cov=insights
```

Run the linter:

```bash
# Check all files
python -m ruff check .

# Check specific files
python -m ruff check pipeline/ insights/
```

## Development

### Project Structure

- **pipeline/**: Core processing logic, designed for per-story operations
- **insights/**: Full-corpus analysis and platform features
- **embedding/**: Vector embeddings and similarity search
- **scripts/**: Operational wrappers and utilities
- **tests/**: Comprehensive test suite
- **docs/**: Specifications, plans, and documentation

### Adding New Features

1. Create a new module in the appropriate directory
2. Add corresponding tests in `tests/`
3. Update the relevant documentation
4. Record changes in `CHANGELOG.md`
5. Verify all tests pass

### Conventions

- Python 3.14+ with `from __future__ import annotations`
- PEP 585/604 type annotations (`list[str]`, `int | None`)
- Regex patterns compiled at module scope
- Long-running jobs must fail loudly (non-zero exit on failure)
- Do not commit dataset artifacts (see `.gitignore`)

## Data Flow

```
Raw Stories
    ↓
[pipeline/profiler.py] Text Cleaning & Safety Screening
    ↓
[pipeline/quality.py] Quality Scoring
    ↓
[pipeline/tagging.py] Tag Classification
    ↓
[pipeline/dedup.py] Deduplication
    ↓
[pipeline/tts_prioritizer.py] TTS Ranking
    ↓
[insights/corpus_prep.py] Corpus Ingestion
    ↓
[insights/embeddings.py] Vector Embedding
    ↓
[insights/semantic.py] Semantic Index
    ↓
[insights/ui.py] Web Interface
```

## Recent Changes

See `CHANGELOG.md` for detailed change history.

### Latest Additions (Unreleased)

- **embedding/** directory: FAISS vector search demonstration and test data
- **samples/faiss_embedding_chunks_sample.jsonl**: 200 sample chunks with text for local encoding
- **embedding/data.py**: Test embedding vectors
- **embedding/faiss_demo.py**: FAISS search demonstration script
- **big-query/data_exploration.ipynb**: BigQuery data analysis notebook
- Updated **pyproject.toml**: Added FAISS and CUDA dependencies

### Key Improvements

- Three-tier safety verdict system (PASS, FLAGGED_MANUAL_REVIEW, FAIL)
- Reduced false positives from 43% to <1% (STO-1247)
- Checkpointed, resumable ingestion with error handling
- FAISS cosine-similarity chunk search (CPU `IndexFlatIP`; exact, no index training)

## Related Projects

- **Nifty Corpus data analysis and NLP**: Linear project tracking corpus-related issues
- **Linear Issues**: STO-1245, STO-1247, STO-1248, STO-1249, STO-1250, STO-1251

## License

This project is internal and proprietary. Do not distribute.

## Contributing

See `AGENTS.md` for coding guidelines and requirements.

All changes must be recorded in `CHANGELOG.md` before being committed.

## Contact

For questions or issues, refer to the Linear project: **Nifty Corpus data analysis and NLP**
