from __future__ import annotations

import sqlite3
from typing import Any

PREVIEW_CHARS: int
KEEP_FULL_TEXT_MAX_CHARS: int
SCHEMA: str
INSERT_SQL: str


def open_db(db_path: str) -> sqlite3.Connection: ...


def story_row(
    story: dict[str, Any],
    is_canonical: bool,
    dup_of: int | None,
    sig: bytes | None,
    norm_hash: str,
) -> tuple: ...


def insert_story(
    conn: sqlite3.Connection,
    story: dict[str, Any],
    is_canonical: bool,
    dup_of: int | None,
    sig: bytes | None,
    norm_hash: str,
) -> None: ...
