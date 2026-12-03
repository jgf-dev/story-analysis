"""Safety-filter measurement harness for STO-1247.

Samples the full corpus and reports the verdict distribution plus the classes of
flagged term each verdict came from, so the effect of a rule change is
measurable rather than asserted.

Cause classification reads the *live* rules: it takes the terms
``StoryProfiler.audit_safety`` actually flagged and attributes each to the rule
that produced it, using ``profiler.REGEX_PATTERNS`` and the underage tag set.
No regex is re-stated here, so the harness cannot drift from the rules.

Usage:
    python scripts/measure_safety.py --csv data/stories_clean.csv --limit 5000
    python scripts/measure_safety.py --csv data/stories_clean.csv --limit 5000 --json
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from collections import Counter
from collections.abc import Generator
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.profiler import (
    MANUAL_REVIEW_INDICATORS,
    REGEX_PATTERNS,
    UNDERAGE_INDICATORS,
    UNDERAGE_TAG_KEYWORDS,
    StoryProfiler,
)

csv.field_size_limit(64 * 1024 * 1024)


def read_rows(csv_path: str, limit: int | None = None) -> Generator[dict[str, str], None, None]:
    """Yield dict rows safely using an RFC-quote-balanced reader."""
    target_path = Path(csv_path)

    # Ensure it's a file, not a directory or special device
    if not target_path.is_file():
        raise FileNotFoundError(f"The specified file does not exist or is invalid: {csv_path}")

    with open(target_path, "r", encoding="utf-8", errors="replace", newline="") as f:
        # Avoid crashing if the file is completely empty
        first_line = next(csv.reader(f), None)
        if not first_line:
            return
        fieldnames = first_line

        buf: list[str] = []
        quote_count = 0
        n = 0
        for line in f:
            buf.append(line)
            quote_count += line.count('"')
            if quote_count % 2:
                continue

            # Safely parse the buffered lines
            try:
                row = next(csv.reader(io.StringIO("".join(buf))))
            except StopIteration:
                break

            buf = []
            quote_count = 0
            yield {name: row[i] if i < len(row) else "" for i, name in enumerate(fieldnames)}

            n += 1
            if limit and n >= limit:
                return


def classify_underage(tags: list[str], flagged: set[str]) -> str:
    """Attribute an underage verdict to a rule that actually exists.

    ``flagged`` carries the surface forms ``audit_safety`` matched. Tag matches
    are reported by the tag: they do not appear as regex matches.
    """
    tag_words: set[str] = set()
    for tag in tags:
        tag_words.update(tag.lower().replace("_", "-").split("-"))
    if tag_words & UNDERAGE_TAG_KEYWORDS:
        return "tag-driven"
    if any("old" in term for term in flagged):
        return "age-phrase"
    if any(term.lower().startswith(("was ", "were ", "turned ", "aged ", "is ", "are ")) for term in flagged):
        return "age-verb"
    for pattern in UNDERAGE_INDICATORS:
        if any(pattern.fullmatch(term) for term in flagged):
            return "underage-indicator"
    return "other"


def classify_violence(flagged: set[str]) -> str:
    """Attribute an extreme-violence verdict to the rule list that matched."""
    for pattern in REGEX_PATTERNS["EXTREME_VIOLENCE_INDICATORS"]:
        if any(pattern.fullmatch(term) for term in flagged):
            return "prohibited-content"
    return "other"


def classify_review(flagged: set[str]) -> str:
    """Attribute a manual-review verdict to the rule list that matched."""
    for pattern in MANUAL_REVIEW_INDICATORS:
        if any(pattern.fullmatch(term) for term in flagged):
            return "ambiguous-violence"
    return "other"


def _median(xs: list[int]) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    return float(s[len(s) // 2])


def main() -> None:
    p = argparse.ArgumentParser(description="Measure safety-filter verdicts over the corpus")
    p.add_argument("--csv", required=True)
    p.add_argument("--limit", type=int, default=5000)
    p.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    args = p.parse_args()

    profiler = StoryProfiler()
    verdicts: Counter = Counter()
    underage_causes: Counter = Counter()
    violence_causes: Counter = Counter()
    review_causes: Counter = Counter()
    words_by_verdict: dict[str, list[int]] = {}
    anon_footer = 0
    anon_footer_failed = 0
    n = 0

    for row in read_rows(args.csv, args.limit):
        content = row.get("content") or ""
        tags = [t for t in (row.get("orientation"), row.get("category")) if t]
        clean = profiler.clean_text(content, header_scan_chars=3000)
        audit = profiler.audit_safety(clean, tags)
        metrics = profiler.calculate_text_metrics(clean)
        verdict = audit.verdict.value
        verdicts[verdict] += 1
        n += 1

        words_by_verdict.setdefault(verdict, []).append(metrics.word_count)

        flagged = set(audit.flagged_terms or [])
        if verdict == "FAIL_UNDERAGE_RISK":
            underage_causes[classify_underage(tags, flagged)] += 1
        elif verdict == "FAIL_EXTREME_VIOLENCE":
            violence_causes[classify_violence(flagged)] += 1
        elif verdict == "FLAGGED_MANUAL_REVIEW":
            review_causes[classify_review(flagged)] += 1

        if any(pattern.search(content) for pattern in REGEX_PATTERNS["ANONYMISER_BOILERPLATE"]):
            anon_footer += 1
            if verdict != "PASS":
                anon_footer_failed += 1

    result = {
        "rows_sampled": n,
        "verdicts": dict(verdicts),
        "pass_rate_pct": round(100 * verdicts.get("PASS", 0) / max(n, 1), 1),
        "median_words_by_verdict": {k: _median(v) for k, v in words_by_verdict.items()},
        "underage_causes": dict(underage_causes),
        "violence_causes": dict(violence_causes),
        "review_causes": dict(review_causes),
        "anon_footer_rows": anon_footer,
        "anon_footer_non_pass": anon_footer_failed,
    }

    if args.json:
        print(json.dumps(result, indent=2))
        return

    print(f"rows sampled: {n}")
    print(f"PASS rate   : {result['pass_rate_pct']}%")
    print()
    print("verdicts:")
    for k, v in verdicts.most_common():
        print(f"  {k:24s} {v:6d}  ({100 * v / max(n, 1):5.1f}%)  median_words={_median(words_by_verdict.get(k, [])):,.0f}")
    for label, counter in (
        ("FAIL_UNDERAGE_RISK causes", underage_causes),
        ("FAIL_EXTREME_VIOLENCE causes", violence_causes),
        ("FLAGGED_MANUAL_REVIEW causes", review_causes),
    ):
        print()
        print(f"{label}:")
        for k, v in counter.most_common():
            print(f"  {k:40s} {v:6d}")
    print()
    print(f"rows containing an anonymiser footer: {anon_footer}")
    print(f"  of those, non-PASS verdicts        : {anon_footer_failed}")


if __name__ == "__main__":
    main()
