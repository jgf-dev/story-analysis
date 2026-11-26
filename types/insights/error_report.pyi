from __future__ import annotations

from collections import Counter
from typing import Any

MAX_ERROR_SIGNATURES: int
FAILED_ID_SAMPLE: int


def error_signature(message: str) -> str: ...


class ErrorReport:
    max_signatures: int
    max_ids: int
    types: Counter
    failed_ids: list[str]

    def __init__(self, max_signatures: int = ..., max_ids: int = ...) -> None: ...

    def reset(self) -> None: ...

    def record(self, kind: str, message: str, row_id: Any = None) -> None: ...

    def as_dict(self) -> dict[str, Any]: ...


def report_failures(result: dict[str, Any]) -> None: ...
