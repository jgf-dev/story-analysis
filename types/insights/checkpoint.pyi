from __future__ import annotations

import sqlite3
from collections import Counter
from typing import Any

STATE_KEY: str
MAX_ERROR_SIGNATURES: int


class IngestCheckpoint:
    conn: sqlite3.Connection
    rows_done: int
    last_offset: int
    seen_ids: set

    def __init__(self, conn: sqlite3.Connection) -> None: ...

    def load_seen_ids(self) -> None: ...

    def advance(self, offset: int, rows_done: int) -> None: ...

    def save(self, error_types: Counter | None = None) -> None: ...

    def as_dict(self) -> dict[str, Any]: ...
