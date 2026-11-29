"""300K Story Dataset Ingestion, Audit, and Quality Processing Pipeline."""

from pipeline.env import load_environment

__version__ = "1.0.0"

# Every entrypoint imports `pipeline`, so `.env` is available before any module
# reads a key. Keys are read at call time, never at import, so this stays cheap.
load_environment()
