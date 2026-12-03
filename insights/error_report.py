"""Bounded failure accounting for a streaming ingest run.

A per-row failure is recorded rather than raised so one malformed row cannot
abort a multi-hour run. The report then keeps a *bounded* number of distinct
signatures so an error embedding a varying value cannot grow it without limit.
"""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

MAX_ERROR_SIGNATURES = 100  # distinct signatures kept in the report
FAILED_ID_SAMPLE = 100  # unprocessed row ids listed in the final stats

_ERROR_DIGITS = re.compile(r"\d+")


def error_signature(message: str) -> str:
    """Collapse an error message to a stable type signature.

    Digits are replaced with ``#`` so that messages differing only by a row id
    or character offset group together, making the distinct-cause count
    meaningful.
    """
    return _ERROR_DIGITS.sub("#", message).strip()[:200]


class ErrorReport:
    """Tallies failures under a bounded signature set."""

    def __init__(
        self,
        max_signatures: int = MAX_ERROR_SIGNATURES,
        max_ids: int = FAILED_ID_SAMPLE,
    ):
        self.max_signatures = max_signatures
        self.max_ids = max_ids
        self.types: Counter = Counter()
        self.failed_ids: list[str] = []

    def reset(self) -> None:
        """Per-run diagnostics must not leak between runs on one instance."""
        self.types = Counter()
        self.failed_ids = []

    def record(self, kind: str, message: str, row_id: Any = None) -> None:
        """Tally one failure under a bounded set of signatures.

        Overflow is folded into a single bucket so a varying error message
        cannot grow the report or the stored state without limit.
        """
        signature = f"{kind}: {error_signature(message)}"
        if signature in self.types or len(self.types) < self.max_signatures:
            self.types[signature] += 1
        else:
            self.types["(other distinct error types)"] += 1
        if row_id is not None and len(self.failed_ids) < self.max_ids:
            self.failed_ids.append(str(row_id))

    def as_dict(self) -> dict[str, Any]:
        return {
            "error_types": dict(self.types.most_common()),
            "unprocessed_ids": list(self.failed_ids),
        }


def report_failures(result: dict[str, Any]) -> None:
    """Print a loud, non-truncated summary of every distinct failure cause."""
    total = result["total_errors"]
    print(
        f"[ingest] FAILED: {total} row(s) could not be processed "
        f"({result['errors']} pipeline, {result['write_errors']} write, "
        f"{result['dedup_errors']} dedup)",
        flush=True,
    )
    types = result.get("error_types") or {}
    print(f"[ingest] distinct failure types: {len(types)}", flush=True)
    for signature, count in types.items():
        print(f"[ingest]   {count:>7,} x {signature}", flush=True)
    if result.get("blocked_batches"):
        print(
            f"[ingest] checkpoint was held for {result['blocked_batches']} batch(es); "
            "the failed rows were NOT skipped and will be retried on the next run",
            flush=True,
        )
    print(
        "[ingest] treat this run as unsuccessful: no checkpoint was advanced "
        "past a failed row",
        flush=True,
    )
