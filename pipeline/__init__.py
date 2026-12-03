"""300K Story Dataset Ingestion, Audit, and Quality Processing Pipeline."""

from pipeline.ldfix import ensure_libstdcxx

__version__ = "1.0.0"

# Runs first, before any module that may import numpy/faiss. When the Flox
# environment is active this is a cheap no-op (libstdc++ already resolves).
ensure_libstdcxx()

from pipeline.env import load_environment  # noqa: E402

# Every entrypoint imports `pipeline`, so `.env` is available before any module
# reads a key. Keys are read at call time, never at import, so this stays cheap.
load_environment()
