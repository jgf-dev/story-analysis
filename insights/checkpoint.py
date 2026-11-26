"""Resumable ingest checkpoints stored in the catalogue's ``meta`` table.

The checkpoint has exactly one invariant: ``last_offset`` is never advanced past
a row that failed. It is only ever seeked to, never replayed, so advancing it
past a failed row would skip that row permanently. Rows that did commit are
skipped cheaply via ``seen_ids``, so holding the checkpoint is bounded in cost.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from typing import Any

STATE_KEY = "ingest_state"
# Distinct error signatures kept in the stored state, for post-mortem only.
MAX_ERROR_SIGNATURES = 100


class IngestCheckpoint:
    """Owns rows_done / last_offset and the seen-id set for one catalogue DB."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.rows_done = 0
        self.last_offset = 0
        self.seen_ids: set = set()
        self._load()

    def _load(self) -> None:
        row = self.conn.execute(
            "SELECT value FROM meta WHERE key=?", (STATE_KEY,)
        ).fetchone()
        if row:
            state = json.loads(row[0])
            self.rows_done = state["rows_done"]
            self.last_offset = state["last_offset"]

    def load_seen_ids(self) -> None:
        """On resume, avoid re-inserting rows committed but not checkpointed."""
        self.seen_ids = set()
        if self.rows_done > 0:
            for (sid,) in self.conn.execute("SELECT id FROM stories"):
                self.seen_ids.add(sid)

    def advance(self, offset: int, rows_done: int) -> None:
        """Commit and move the checkpoint to a record boundary."""
        self.conn.commit()
        self.last_offset = offset
        self.rows_done = rows_done
        self.save()

    def save(self, error_types: Counter | None = None) -> None:
        """Persist the checkpoint. Error counters are diagnostic only."""
        state = {
            "rows_done": self.rows_done,
            "last_offset": self.last_offset,
            # Not read back: the counters are per-run, so a failed run's report
            # is never mixed into the next run's.
            "error_types": dict((error_types or Counter()).most_common(MAX_ERROR_SIGNATURES)),
        }
        self.conn.execute(
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (STATE_KEY, json.dumps(state)),
        )
        self.conn.commit()

    def as_dict(self) -> dict[str, Any]:
        return {"rows_done": self.rows_done, "last_offset": self.last_offset}
