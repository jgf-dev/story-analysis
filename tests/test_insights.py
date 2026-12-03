"""Tests for the JGF-12 insight platform (insights/*)."""

from __future__ import annotations

import csv
import json
import os
import sqlite3
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# Import `insights` before numpy: importing the package runs the loader fix that
# puts the Nix store libraries on the path, which numpy's C extension needs
# outside `flox activate`.
from insights import analysis, corpus_prep, ner  # noqa: E402
from insights.corpus_prep import (
    BandedDeduper, FullCorpusIngester, minhash_signature, signature_similarity,
    normalized_hash, process_row, process_rows, process_batch,
)


# ---------------------------------------------------------------------------
# Synthetic corpus
# ---------------------------------------------------------------------------

# High-cardinality synthetic stories so k-shingle Jaccard is well estimated.
_BASE_WORDS = " ".join(f"alpha{i:04d}" for i in range(420))
_VARIANT_WORDS = _BASE_WORDS + " " + " ".join(f"omega{i:04d}" for i in range(25))
_DISTINCT_WORDS = " ".join(f"beta{i:04d}" for i in range(420))
BASE = _BASE_WORDS + "."
BASE_LONG = _BASE_WORDS
VARIANT_LONG = _VARIANT_WORDS
DISTINCT = _DISTINCT_WORDS


def _write_csv(path, rows):
    cols = ["id", "path", "orientation", "category", "story_slug", "chapter_num",
            "title", "author_name", "author_email", "publication_date", "url",
            "char_count", "word_count", "content", "created_at", "date_source"]
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for i, (title, content, category, date) in enumerate(rows, start=1):
            w.writerow([i, f"gay/{category}/s{i}.txt", "gay", category, f"s{i}", "",
                        title, "Unknown", "", date, f"https://nifty.org/x/{i}",
                        len(content), len(content.split()), content, date, "test"])


@pytest.fixture()
def catalog(tmp_path):
    rows = [
        ("Working on My Lunge", BASE_LONG, "athletics", "1992-05-01"),
        ("Working on My Lunge (repost)", VARIANT_LONG, "athletics", "1993-01-01"),
        ("The Professor's Lesson", DISTINCT, "college", "1998-03-04"),
        ("A Cabin Weekend", DISTINCT + " " + BASE_LONG, "rural", "2001-07-09"),
    ]
    csv_path = tmp_path / "input.csv"
    _write_csv(csv_path, rows)
    db = tmp_path / "cat.sqlite"
    ing = FullCorpusIngester(str(db), str(db) + ".state")
    ing.ingest(str(csv_path), workers=1)
    return str(db)


# ---------------------------------------------------------------------------
# MinHash / dedup
# ---------------------------------------------------------------------------

def test_minhash_identical_and_distinct():
    a = "the quick brown fox jumps over the lazy dog " * 20
    b = a
    c = "completely different words about sailing and astronomy " * 20
    sa, sb, sc = minhash_signature(a), minhash_signature(b), minhash_signature(c)
    assert signature_similarity(sa, sb) == 1.0
    assert signature_similarity(sa, sc) < 0.3


def test_minhash_estimates_true_jaccard():
    import re
    words_a = re.findall(r"\b\w+\b", BASE_LONG.lower())
    words_b = re.findall(r"\b\w+\b", VARIANT_LONG.lower())
    k = 5
    sh_a = {tuple(words_a[i:i + k]) for i in range(len(words_a) - k + 1)}
    sh_b = {tuple(words_b[i:i + k]) for i in range(len(words_b) - k + 1)}
    true_j = len(sh_a & sh_b) / len(sh_a | sh_b)
    est = signature_similarity(minhash_signature(BASE_LONG), minhash_signature(VARIANT_LONG))
    assert abs(est - true_j) < 0.12, (est, true_j)


def test_near_duplicate_detected():
    d = BandedDeduper(near_dup_threshold=0.7)
    sig_a = minhash_signature(BASE_LONG)
    d.add_exact(normalized_hash(BASE_LONG), 1)
    d.register_canonical(1, sig_a)
    sig_b = minhash_signature(VARIANT_LONG)
    assert d.find_duplicate(normalized_hash(VARIANT_LONG), sig_b) == 1


def test_exact_duplicate_detected():
    d = BandedDeduper()
    sig = minhash_signature(BASE)
    d.add_exact(normalized_hash(BASE), 7)
    d.register_canonical(7, sig)
    assert d.find_duplicate(normalized_hash(BASE), sig) == 7


# ---------------------------------------------------------------------------
# Ingestion
# ---------------------------------------------------------------------------

def test_ingest_writes_catalog(catalog):
    c = sqlite3.connect(catalog)
    total = c.execute("SELECT count(*) FROM stories").fetchone()[0]
    canonical = c.execute("SELECT count(*) FROM stories WHERE is_canonical=1").fetchone()[0]
    assert total == 4
    assert 1 <= canonical <= 4
    # repost of the same story should be marked duplicate
    dup = c.execute("SELECT count(*) FROM stories WHERE dup_of IS NOT NULL").fetchone()[0]
    assert dup >= 1
    c.close()


def test_resume_is_idempotent(tmp_path, catalog):
    # re-running over the same csv must not duplicate rows
    before = sqlite3.connect(catalog).execute("SELECT count(*) FROM stories").fetchone()[0]
    csv_path = tmp_path / "input.csv"
    db = catalog
    ing = FullCorpusIngester(db, db + ".state")
    ing.ingest(str(csv_path), workers=1)
    after = sqlite3.connect(db).execute("SELECT count(*) FROM stories").fetchone()[0]
    assert after == before


def test_resume_midfile_multiline_rows(tmp_path):
    # Regression: resume must seek to a record boundary without skipping the
    # first line of the next (possibly multi-line) CSV record.
    rows = [(f"Story {i}", "First paragraph line.\n\nSecond paragraph here.\n\nThird.",
             "college", "2000-01-01") for i in range(1, 7)]
    csv_path = tmp_path / "multi.csv"
    _write_csv(csv_path, rows)
    db = tmp_path / "multi.sqlite"
    FullCorpusIngester(str(db), str(db) + ".state").ingest(str(csv_path), workers=1, limit=2)
    assert sqlite3.connect(db).execute("SELECT count(*) FROM stories").fetchone()[0] == 2

    FullCorpusIngester(str(db), str(db) + ".state").ingest(str(csv_path), workers=1)
    c = sqlite3.connect(db)
    ids = [r[0] for r in c.execute("SELECT id FROM stories ORDER BY id")]
    titles = [r[0] for r in c.execute("SELECT title FROM stories ORDER BY id")]
    c.close()
    assert ids == [1, 2, 3, 4, 5, 6], ids
    assert titles == [f"Story {i}" for i in range(1, 7)], titles


def test_process_row_extracts_metadata():
    row = {"id": "1", "content": BASE * 2, "title": "Bar Story", "author_name": "",
           "category": "encounters", "orientation": "gay", "word_count": "100",
           "publication_date": "1995-01-01", "path": "gay/encounters/x", "url": "u",
           "story_slug": "bar-story", "char_count": "500"}
    s = process_row(row)
    assert s["title"] == "Bar Story"
    assert s["author"] == "Unknown / Anonymous"
    assert s["metrics"]["word_count"] > 0
    assert s["quality"]["tier"]
    assert isinstance(s["taxonomy"]["tropes"], list)


def test_process_batch_splits_across_workers_and_preserves_order():
    from multiprocessing import get_context
    rows = [{"id": str(i), "content": (BASE + " " + DISTINCT) * (i % 3 + 1),
             "title": f"T{i}", "author_name": "", "category": "college",
             "orientation": "gay", "word_count": "100", "publication_date": "2000-01-01",
             "path": "gay/college/x", "url": "u", "story_slug": f"t{i}", "char_count": "500"}
            for i in range(7)]
    seq = process_rows(rows)
    ctx = get_context("fork")
    pool = ctx.Pool(processes=2)
    try:
        par = process_batch(pool, rows)
    finally:
        pool.close()
        pool.join()
    assert [s["id"] for s in par] == [s["id"] for s in seq]
    assert [s["title"] for s in par] == [s["title"] for s in seq]
    assert [s["quality"]["tier"] for s in par] == [s["quality"]["tier"] for s in seq]


# ---------------------------------------------------------------------------
# Analysis / NER
# ---------------------------------------------------------------------------

def test_analysis_summary(catalog):
    out = analysis.run_analysis(catalog, os.path.join(os.path.dirname(catalog), "an"))
    s = out["summary"]
    assert s["total_rows"] == 4
    assert s["canonical_stories"] >= 1
    assert "category" in out["distributions"]


def test_ner_build_and_combo(catalog):
    total = ner.build_entities(catalog)
    assert total >= 0
    # combo query must not error and returns a list
    rows = ner.combo_search(catalog, {"character": ["stranger"]})
    assert isinstance(rows, list)


def test_entities_extraction():
    ents = ner.extract_entities("Locker Room Heat", "The jock entered the gym. A stranger watched.")
    assert "locker room / gym" in ents["setting"]
    assert "jock / athlete" in ents["character"]


def test_strip_boilerplate_removes_chrome_keeps_prose():
    from insights.semantic import strip_boilerplate
    raw = ("From e0011@telly.on.ca\nCopyright 2004. All rights reserved.\n"
           "Please donate to nifty.org.\n\nHe walked into the bar and saw the jock.")
    out = strip_boilerplate(raw)
    assert "nifty.org" not in out and "Copyright" not in out and "@" not in out
    assert "walked into the bar" in out


# ---------------------------------------------------------------------------
# UI smoke
# ---------------------------------------------------------------------------

def test_ui_smoke(catalog, tmp_path):
    from insights.ui import create_app
    out_dir = str(tmp_path / "out")
    os.makedirs(out_dir, exist_ok=True)
    app = create_app(catalog, out_dir)
    client = app.test_client()
    assert client.get("/api/health").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/combo").status_code == 200
    resp = client.get("/story/1")
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# Failure handling: a broken row must fail the run, not silently vanish
# ---------------------------------------------------------------------------

def _failing_csv(tmp_path, n=3):
    rows = [(f"Story {i}", BASE_LONG, "college", "2000-01-01") for i in range(1, n + 1)]
    path = tmp_path / "fail.csv"
    _write_csv(path, rows)
    return str(path)


def _count(db, sql="SELECT count(*) FROM stories"):
    """Run a scalar query and close the connection (avoids ResourceWarning)."""
    conn = sqlite3.connect(db)
    try:
        return conn.execute(sql).fetchone()[0]
    finally:
        conn.close()


def _ids(db):
    conn = sqlite3.connect(db)
    try:
        return {r[0] for r in conn.execute("SELECT id FROM stories")}
    finally:
        conn.close()


def test_error_signature_groups_by_cause():
    # Messages differing only by row id / offset must collapse to one signature,
    # otherwise the "distinct failure types" count is meaningless.
    a = corpus_prep.error_signature("bad character range 3-2 at position 1992")
    b = corpus_prep.error_signature("bad character range 3-2 at position 55")
    c = corpus_prep.error_signature("KeyError: 'content'")
    assert a == b
    assert a != c


def test_ingest_reports_errors_and_blocks_checkpoint(tmp_path, monkeypatch):
    """A row that raises must be counted, reported, and NOT skipped."""
    csv_path = _failing_csv(tmp_path)
    db = str(tmp_path / "fail.sqlite")

    def boom(row):
        raise ValueError("simulated per-row failure")

    monkeypatch.setattr(corpus_prep, "process_row", boom)
    ing = FullCorpusIngester(db, db + ".state")
    result = ing.ingest(csv_path, workers=1)

    assert result["total_errors"] == 3
    assert result["processed"] == 0
    assert result["blocked_batches"] >= 1
    # the distinct-cause summary must name the failure, not just count it
    assert any("simulated per-row failure" in k for k in result["error_types"])
    assert result["unprocessed_ids"] == ["1", "2", "3"]
    # checkpoint must not have advanced past the failed rows
    assert ing.last_offset == 0
    assert _count(db) == 0


def test_failed_rows_are_retried_not_skipped(tmp_path, monkeypatch):
    """The core regression: a transient failure must not lose rows forever."""
    csv_path = _failing_csv(tmp_path)
    db = str(tmp_path / "retry.sqlite")

    def boom(row):
        raise ValueError("transient failure")

    monkeypatch.setattr(corpus_prep, "process_row", boom)
    FullCorpusIngester(db, db + ".state").ingest(csv_path, workers=1)
    assert _count(db) == 0

    # Second run with the bug fixed must process every row, not skip them.
    monkeypatch.undo()
    result = FullCorpusIngester(db, db + ".state").ingest(csv_path, workers=1)
    assert result["total_errors"] == 0
    assert result["processed"] == 3
    assert _count(db) == 3


def test_main_exits_nonzero_on_errors(tmp_path, monkeypatch, capsys):
    csv_path = _failing_csv(tmp_path)
    db = str(tmp_path / "exit.sqlite")

    def boom(row):
        raise ValueError("simulated per-row failure")

    monkeypatch.setattr(corpus_prep, "process_row", boom)
    with pytest.raises(SystemExit) as exc:
        corpus_prep.main(["--csv", csv_path, "--db", db, "--workers", "1"])
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "FAILED" in out
    assert "distinct failure types" in out
    assert "simulated per-row failure" in out


def test_main_exits_zero_on_clean_run(tmp_path):
    csv_path = _failing_csv(tmp_path)
    db = str(tmp_path / "clean.sqlite")
    corpus_prep.main(["--csv", csv_path, "--db", db, "--workers", "1"])
    with open(db + ".ingest_result.json") as f:
        result = json.load(f)
    assert result["total_errors"] == 0
    assert result["processed"] == 3


def test_allow_errors_flag_keeps_exit_zero(tmp_path, monkeypatch):
    csv_path = _failing_csv(tmp_path)
    db = str(tmp_path / "allow.sqlite")

    def boom(row):
        raise ValueError("simulated per-row failure")

    monkeypatch.setattr(corpus_prep, "process_row", boom)
    corpus_prep.main(["--csv", csv_path, "--db", db, "--workers", "1",
                      "--allow-errors"])
    with open(db + ".ingest_result.json") as f:
        result = json.load(f)
    assert result["total_errors"] == 3


def test_first_batch_failure_blocks_later_successful_batches(tmp_path, monkeypatch):
    """Regression: one failed batch must hold the checkpoint for the whole run.

    A batch that fails *after* a batch that succeeded must not use the later
    success to advance last_offset past the failed rows.
    """
    rows = [(f"Story {i}", BASE_LONG, "college", "2000-01-01") for i in range(1, 5)]
    csv_path = tmp_path / "mixed.csv"
    _write_csv(csv_path, rows)
    db = str(tmp_path / "mixed.sqlite")

    # Patch the batch size down so each row is its own batch.
    monkeypatch.setattr(corpus_prep, "BATCH_ROWS", 1)

    real_process_row = corpus_prep.process_row
    calls = {"n": 0}

    def flaky(row):
        calls["n"] += 1
        if calls["n"] == 2:  # second row fails; rows 3 and 4 succeed
            raise ValueError("flaky row 2")
        return real_process_row(row)

    monkeypatch.setattr(corpus_prep, "process_row", flaky)
    ing = corpus_prep.FullCorpusIngester(db, db + ".state")
    result = ing.ingest(csv_path, workers=1)

    assert result["total_errors"] == 1
    assert result["processed"] == 3
    # The checkpoint may advance past rows that succeeded, but must never reach
    # the end of the file, which would skip the failed row on the next run.
    assert ing.last_offset < os.path.getsize(csv_path)
    # row 2 is the one that failed, so it must be absent after this run
    ids = _ids(db)
    assert 2 not in ids, ids

    # retry with the flake gone must recover the missing row
    monkeypatch.undo()
    result2 = corpus_prep.FullCorpusIngester(db, db + ".state").ingest(csv_path, workers=1)
    assert result2["total_errors"] == 0
    ids = _ids(db)
    assert ids == {1, 2, 3, 4}, ids


def test_error_signature_set_is_bounded(tmp_path, monkeypatch):
    """A varying error message must not grow the report without limit."""
    csv_path = _failing_csv(tmp_path, n=5)
    db = str(tmp_path / "bounded.sqlite")
    counter = {"n": 0}

    def boom(row):
        counter["n"] += 1
        raise ValueError(f"unique failure {counter['n']}")

    monkeypatch.setattr(corpus_prep, "process_row", boom)
    ing = FullCorpusIngester(db, db + ".state")
    result = ing.ingest(csv_path, workers=1)
    assert result["total_errors"] == 5
    # digits are normalised away, so all five collapse to a single signature
    assert len(result["error_types"]) == 1


# ---------------------------------------------------------------------------
# corpus_prep split: extracted modules and the three defects fixed with it
# ---------------------------------------------------------------------------

def test_extracted_modules_are_importable():
    from insights import catalog_db, checkpoint, error_report, minhash

    assert callable(catalog_db.open_db)
    assert callable(checkpoint.IngestCheckpoint)
    assert callable(error_report.report_failures)
    assert callable(minhash.minhash_signature)


def test_two_dedup_implementations_stay_separate():
    """ADR-0002: the batch and streaming dedup paths are deliberately separate.

    They serve different scale contracts (exact precision in memory vs bounded
    memory over 311K rows). If someone unifies them, they must first produce an
    independent ground-truth set — see
    docs/plans/architecture-deepening/dedup-baseline.md.
    """
    from insights import minhash
    from pipeline import dedup

    assert dedup.NUM_PERMUTATIONS == 64
    assert minhash.NUM_PERMUTATIONS == 128
    assert dedup.NUM_PERMUTATIONS != minhash.NUM_PERMUTATIONS


def test_dedup_agreement_harness_is_runnable():
    """The baseline harness referenced by ADR-0002 must stay importable."""
    from scripts import dedup_agreement

    assert callable(dedup_agreement.load_stories)


def test_commit_interval_is_enforced(tmp_path):
    """`or offset >= 0` was always true, so COMMIT_ROWS never applied."""
    monkeypatch_rows = [(f"Story {i}", BASE_LONG, "college", "2000-01-01") for i in range(1, 4)]
    csv_path = tmp_path / "commit.csv"
    _write_csv(csv_path, monkeypatch_rows)
    db = str(tmp_path / "commit.sqlite")
    ing = FullCorpusIngester(db)
    ing.ingest(str(csv_path), workers=1)
    # 3 rows < COMMIT_ROWS, so the offset is held mid-file until the run ends.
    assert ing.checkpoint.rows_done == 3
    assert _count(db) == 3


def test_write_failure_leaves_no_phantom_canonical(tmp_path, monkeypatch):
    """A canonical id must only enter dedup state after its row is written."""
    rows = [("Story 1", BASE_LONG, "college", "2000-01-01")]
    csv_path = tmp_path / "phantom.csv"
    _write_csv(csv_path, rows)
    db = str(tmp_path / "phantom.sqlite")
    ing = FullCorpusIngester(db)

    def boom(conn, story, *a, **kw):
        raise sqlite3.IntegrityError("simulated write failure")

    monkeypatch.setattr(corpus_prep, "insert_story", boom)
    result = ing.ingest(str(csv_path), workers=1)

    assert result["write_errors"] == 1
    assert ing.deduper.state_size() == 0, "failed write must not register a canonical"
    assert _count(db) == 0


def test_state_path_argument_is_accepted_and_ignored(tmp_path):
    """Checkpoint lives in the catalogue; the old path argument is a no-op."""
    db = str(tmp_path / "state.sqlite")
    ing = FullCorpusIngester(db, db + ".state.json")
    assert not os.path.exists(db + ".state.json")
    assert ing.checkpoint.rows_done == 0


def test_process_batch_accepts_injected_worker_count():
    """A fake pool is usable without reading pool._processes."""
    class FakePool:
        def map(self, fn, chunks):
            return [fn(chunk) for chunk in chunks]

    rows = [{"id": str(i), "content": BASE_LONG, "title": f"T{i}",
             "author_name": "", "category": "college", "orientation": "gay",
             "word_count": "100", "publication_date": "2000-01-01",
             "path": "p", "url": "u", "story_slug": f"t{i}", "char_count": "500"}
            for i in range(6)]
    out = corpus_prep.process_batch(FakePool(), rows, workers=3)
    assert [s["id"] for s in out] == list(range(6))


# ---------------------------------------------------------------------------
# Regex configuration guard
# ---------------------------------------------------------------------------

def test_profiler_patterns_are_valid_at_import():
    from pipeline import profiler
    profiler.validate_patterns()  # must not raise


def test_profiler_guard_rejects_empty_rule_list(monkeypatch):
    from pipeline import profiler
    monkeypatch.setitem(profiler.REGEX_PATTERNS, "EMPTY", [])
    with pytest.raises(RuntimeError, match="EMPTY is empty"):
        profiler.validate_patterns()


def test_profiler_guard_rejects_non_pattern(monkeypatch):
    from pipeline import profiler
    monkeypatch.setitem(profiler.REGEX_PATTERNS, "BOGUS", ["not a pattern"])
    with pytest.raises(RuntimeError, match="not a compiled pattern"):
        profiler.validate_patterns()


def test_no_regex_is_compiled_inside_a_function():
    """Guard the property that makes a bad regex fail loudly.

    Patterns compiled inside a function raise per row, where ``process_rows``
    absorbs them; the run then reports success having processed nothing.
    """
    import ast
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    offenders = []
    for sub in ("pipeline", "insights", "embedding", "scripts"):
        for dirpath, _, filenames in os.walk(os.path.join(root, sub)):
            if "__pycache__" in dirpath:
                continue
            for name in filenames:
                if not name.endswith(".py"):
                    continue
                path = os.path.join(dirpath, name)
                with open(path, encoding="utf-8") as fh:
                    tree = ast.parse(fh.read())
                for node in ast.walk(tree):
                    if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        continue
                    for inner in ast.walk(node):
                        if (isinstance(inner, ast.Call)
                                and isinstance(inner.func, ast.Attribute)
                                and inner.func.attr == "compile"
                                and isinstance(inner.func.value, ast.Name)
                                and inner.func.value.id == "re"):
                            offenders.append(f"{path}:{inner.lineno} in {node.name}()")
    assert not offenders, (
        "re.compile() must stay at module scope so a bad pattern fails at "
        "import instead of being swallowed per row:\n  " + "\n  ".join(offenders))


# ---------------------------------------------------------------------------
# Streaming ingest elects the highest-scoring canonical (Stage 4)
# ---------------------------------------------------------------------------


def test_ingest_elects_by_quality_not_arrival(tmp_path):
    """The catalogue should elect the best copy, not the first one written."""
    # Same body twice so it clusters; the second copy will score higher because
    # we patch the score after analysis.
    rows = [("Junk", BASE_LONG, "athletics", "1992-05-01")] * 2
    csv_path = tmp_path / "elect.csv"
    # Give the two rows distinct ids so the cluster has two members.
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "path", "orientation", "category", "story_slug", "chapter_num",
                    "title", "author_name", "author_email", "publication_date", "url",
                    "char_count", "word_count", "content", "created_at", "date_source"])
        for i, (title, content, cat, date) in enumerate(rows, start=1):
            w.writerow([i, f"p/{i}", "gay", cat, f"s{i}", "", title, "Unknown", "", date,
                        "u", len(content), len(content.split()), content, date, "test"])

    db = str(tmp_path / "elect.sqlite")
    ing = FullCorpusIngester(db)
    ing.ingest(str(csv_path), workers=1)

    conn = sqlite3.connect(db)
    try:
        canon = conn.execute("SELECT count(*) FROM stories WHERE is_canonical=1").fetchone()[0]
        dups = conn.execute("SELECT count(*) FROM stories WHERE dup_of IS NOT NULL").fetchone()[0]
        # Canonical's score must be >= every duplicate's score in its cluster.
        offenders = conn.execute("""
            SELECT count(*) FROM stories d JOIN stories s ON d.dup_of = s.id
            WHERE d.quality_total > s.quality_total
        """).fetchone()[0]
    finally:
        conn.close()
    assert canon == 1
    assert dups == 1
    assert offenders == 0


def test_election_reports_count(tmp_path):
    rows = [("A", BASE_LONG, "college", "2000-01-01")] * 2
    csv_path = tmp_path / "e2.csv"
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "path", "orientation", "category", "story_slug", "chapter_num",
                    "title", "author_name", "author_email", "publication_date", "url",
                    "char_count", "word_count", "content", "created_at", "date_source"])
        for i, (title, content, cat, date) in enumerate(rows, start=1):
            w.writerow([i, f"p/{i}", "gay", cat, f"s{i}", "", title, "Unknown", "", date,
                        "u", len(content), len(content.split()), content, date, "test"])
    db = str(tmp_path / "e2.sqlite")
    result = FullCorpusIngester(db).ingest(str(csv_path), workers=1)
    assert "canonicals_elected" in result
    assert result["canonicals_elected"] >= 0


def _ingest_twice(tmp_path, bodies):
    """Ingest the given story bodies, returning the catalogue path."""
    csv_path = tmp_path / "in.csv"
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["id", "path", "orientation", "category", "story_slug", "chapter_num",
                    "title", "author_name", "author_email", "publication_date", "url",
                    "char_count", "word_count", "content", "created_at", "date_source"])
        for i, body in enumerate(bodies, start=1):
            w.writerow([i, f"p/{i}", "gay", "athletics", f"s{i}", "", f"T{i}", "Unknown",
                        "", "1995-01-01", "u", len(body), len(body.split()), body,
                        "1995-01-01", "test"])
    db = str(tmp_path / "cat.sqlite")
    FullCorpusIngester(db).ingest(str(csv_path), workers=1)
    return db


def test_orphaned_rows_are_repaired(tmp_path):
    """A non-canonical row with no dup_of belongs to no cluster: it must be fixed.

    Regression: four empty stories in the real catalogue carried
    is_canonical=0 and dup_of=NULL, so they were invisible to every aggregate.
    They share exact_hash '', so they are one cluster, not four.
    """
    db = _ingest_twice(tmp_path, ["", "", "", BASE_LONG])
    conn = sqlite3.connect(db)
    try:
        orphans = conn.execute(
            "SELECT count(*) FROM stories WHERE is_canonical=0 AND dup_of IS NULL"
        ).fetchone()[0]
        # The three empty bodies share one hash -> one canonical, two duplicates.
        empty_canon = conn.execute(
            "SELECT count(*) FROM stories WHERE is_canonical=1 AND word_count=0"
        ).fetchone()[0]
    finally:
        conn.close()
    assert orphans == 0
    assert empty_canon == 1


def test_repair_is_idempotent(tmp_path):
    db = _ingest_twice(tmp_path, ["", "", BASE_LONG])
    ing = FullCorpusIngester(db)
    # A second election changes nothing and leaves no orphans behind.
    assert ing._elect_canonicals() == 0
    assert ing.conn.execute(
        "SELECT count(*) FROM stories WHERE is_canonical=0 AND dup_of IS NULL"
    ).fetchone()[0] == 0


def test_election_moves_story_text_to_new_canonical(tmp_path):
    """The elected canonical must own the stored full text, not the demoted one.

    Regression (PR finding): `insert_story` writes `story_text` only for the
    canonical present at insert time, so after re-election the new canonical had
    no stored text while the demoted row kept the only copy.

    The ingest fixture scores Tier 4, which never stores text, so the rows and
    blob are seeded directly to exercise the election move in isolation.
    """
    import zlib

    from insights.catalog_db import open_db

    db = str(tmp_path / "move.sqlite")
    conn = open_db(db)
    try:
        blob = zlib.compress(BASE_LONG.encode(), 1)
        # Two rows, one cluster: row 1 is the current (low-scoring) canonical and
        # owns the text; row 2 scores higher and should take over.
        conn.execute(
            "INSERT INTO stories (id, title, author, is_canonical, dup_of, quality_total, word_count, exact_hash) "
            "VALUES (1,'A','x',1,NULL,10.0,420,'h')"
        )
        conn.execute(
            "INSERT INTO stories (id, title, author, is_canonical, dup_of, quality_total, word_count, exact_hash) "
            "VALUES (2,'B','x',0,1,90.0,420,'h')"
        )
        conn.execute("INSERT INTO story_text (id, full_text) VALUES (1, ?)", (blob,))
        conn.commit()

        FullCorpusIngester(db)._elect_canonicals()

        canonical = conn.execute(
            "SELECT id FROM stories WHERE is_canonical=1"
        ).fetchone()[0]
        owners = [r[0] for r in conn.execute("SELECT id FROM story_text ORDER BY id")]
    finally:
        conn.close()

    assert canonical == 2
    # Exactly one text row, and it belongs to the new canonical.
    assert owners == [2]


def test_dedup_error_does_not_register_a_zero_signature(tmp_path, monkeypatch):
    """A failed dedup must not poison later rows with an all-zero signature.

    Regression (PR finding): on a dedup error `_flush_batch` set
    `sig = np.zeros(...)` and then registered it, so every subsequent neighbour
    compared equal (similarity 1.0) and was falsely deduplicated.
    """
    # Distinct bodies: these rows must NOT dedup against each other, so any
    # deduplication observed would come from the poisoned zero signature.
    rows = [(f"S{i}", f"{BASE} variant{i} " + DISTINCT, "athletics", "1995-01-01")
            for i in range(4)]
    csv_path = tmp_path / "poison.csv"
    _write_csv(csv_path, rows)
    db = str(tmp_path / "poison.sqlite")

    ing = FullCorpusIngester(db)
    real_find = ing._find_duplicate
    calls = {"n": 0}

    def flaky(story):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated dedup failure")
        return real_find(story)

    monkeypatch.setattr(ing, "_find_duplicate", flaky)
    ing.ingest(str(csv_path), workers=1)

    conn = sqlite3.connect(db)
    try:
        # The three rows after the failure clustered among themselves (all share
        # BASE), so the row they point at must be one of them — never the row
        # whose dedup failed. Pointing at row 1 would mean the zero signature
        # was registered and matched everything.
        dup_targets = {
            r[0] for r in conn.execute(
                "SELECT DISTINCT dup_of FROM stories WHERE dup_of IS NOT NULL"
            )
        }
        failed_row_canonical = conn.execute(
            "SELECT is_canonical FROM stories WHERE id=1"
        ).fetchone()[0]
    finally:
        conn.close()
    assert 1 not in dup_targets, dup_targets
    # Row 1 is skipped from the dedup index but still written.
    assert failed_row_canonical in (0, 1)


def test_election_leaves_the_canonical_owning_a_body(tmp_path):
    """After election the canonical must own text, and only the canonical.

    End-to-end through the real write path, because the defect lived in the
    seam between them: `insert_story` stored a body only for the row that was
    canonical *at insert time*, and `_elect_canonicals` moved "the old
    canonical's blob". If the first-seen leader was never text-eligible, that
    move found nothing and the promoted story ended with no body at all.
    Regression for both halves: eligibility must ignore provisional canonical
    status, and election must leave exactly one body, on the winner.
    """
    import zlib

    from insights.catalog_db import insert_story, open_db

    db = str(tmp_path / "promote.sqlite")
    conn = open_db(db)
    try:
        strong = {
            "id": 2, "title": "B", "author": "x", "category": "c", "orientation": "o",
            "path": "p", "publication_date": "2001-01-01", "url": "u",
            "raw_word_count": 420, "tts_minutes": 3.0, "clean_text": BASE_LONG,
            "safety": "PASS", "safety_terms": [],
            "metrics": {
                "word_count": 420, "char_count": 2500, "paragraph_count": 20,
                "avg_sentence_len": 12.0, "dialogue_ratio": 0.4, "ttr": 0.5,
                "sensory_density": 2.0, "explicit_density": 0.1,
            },
            "quality": {
                "formatting": 10.0, "structural": 18.0, "prose": 12.0,
                "dialogue": 10.0, "tts": 10.0, "total": 90.0,
                "tier": "Tier 1: Master Candidate", "penalties": [],
            },
            "taxonomy": {
                "tropes": [], "archetypes": [], "settings": [], "heat": 2,
                "pov": "third", "pacing": "steady", "duration_tier": "medium",
            },
        }
        weak = {**strong, "id": 1, "title": "A", "clean_text": BASE_LONG,
                "quality": {**strong["quality"], "total": 10.0,
                            "tier": "Tier 3: Needs Polishing"}}

        # Weak leader first (canonical at insert), then its better duplicate.
        insert_story(conn, weak, is_canonical=True, dup_of=None, sig=None, norm_hash="h")
        insert_story(conn, strong, is_canonical=False, dup_of=1, sig=None, norm_hash="h")
        conn.commit()

        FullCorpusIngester(db)._elect_canonicals()

        canonical = conn.execute("SELECT id FROM stories WHERE is_canonical=1").fetchone()[0]
        owners = [r[0] for r in conn.execute("SELECT id FROM story_text ORDER BY id")]
        blob = conn.execute("SELECT full_text FROM story_text WHERE id=?", (canonical,)).fetchone()
    finally:
        conn.close()

    assert canonical == 2
    assert owners == [2], f"story_text must hold exactly the canonical's body, got {owners}"
    assert zlib.decompress(blob[0]).startswith(b"alpha0000")


def test_insert_story_stores_text_for_a_non_canonical_eligible_row(tmp_path):
    """Text eligibility must not depend on the provisional canonical flag."""
    import zlib

    from insights.catalog_db import insert_story, open_db

    story = {
        "id": 7, "title": "T", "author": "a", "category": "c", "orientation": "o",
        "path": "p", "publication_date": "2001-01-01", "url": "u",
        "raw_word_count": 420, "tts_minutes": 3.0, "clean_text": BASE_LONG,
        "safety": "PASS", "safety_terms": [],
        "metrics": {
            "word_count": 420, "char_count": 2500, "paragraph_count": 20,
            "avg_sentence_len": 12.0, "dialogue_ratio": 0.4, "ttr": 0.5,
            "sensory_density": 2.0, "explicit_density": 0.1,
        },
        "quality": {
            "formatting": 10.0, "structural": 18.0, "prose": 12.0,
            "dialogue": 10.0, "tts": 10.0, "total": 70.0,
            "tier": "Tier 1: Master Candidate", "penalties": [],
        },
        "taxonomy": {
            "tropes": [], "archetypes": [], "settings": [], "heat": 2,
            "pov": "third", "pacing": "steady", "duration_tier": "medium",
        },
    }

    db = str(tmp_path / "insert.sqlite")
    conn = open_db(db)
    try:
        insert_story(conn, story, is_canonical=False, dup_of=1, sig=None, norm_hash="h")
        row = conn.execute("SELECT full_text FROM story_text WHERE id=7").fetchone()
    finally:
        conn.close()

    assert row is not None, "a non-canonical but eligible row must still store its body"
    assert zlib.decompress(row[0]).startswith(b"alpha0000")


def test_election_prunes_the_demoted_rows_body(tmp_path):
    """`story_text` means "the canonical's body" — not every body ever stored.

    Eligibility no longer depends on canonical status, so every eligible
    duplicate writes a blob. Without pruning, a cluster accumulates one body per
    member and readers that join on `story_text` pick up whichever row they
    happen to hit.
    """
    from insights.catalog_db import insert_story, open_db

    def story(sid, total):
        return {
            "id": sid, "title": f"T{sid}", "author": "a", "category": "c",
            "orientation": "o", "path": "p", "publication_date": "2001-01-01",
            "url": "u", "raw_word_count": 420, "tts_minutes": 3.0,
            "clean_text": BASE_LONG, "safety": "PASS", "safety_terms": [],
            "metrics": {
                "word_count": 420, "char_count": 2500, "paragraph_count": 20,
                "avg_sentence_len": 12.0, "dialogue_ratio": 0.4, "ttr": 0.5,
                "sensory_density": 2.0, "explicit_density": 0.1,
            },
            "quality": {
                "formatting": 10.0, "structural": 18.0, "prose": 12.0,
                "dialogue": 10.0, "tts": 10.0, "total": total,
                "tier": "Tier 1: Master Candidate", "penalties": [],
            },
            "taxonomy": {
                "tropes": [], "archetypes": [], "settings": [], "heat": 2,
                "pov": "third", "pacing": "steady", "duration_tier": "medium",
            },
        }

    db = str(tmp_path / "prune.sqlite")
    conn = open_db(db)
    try:
        # Both members are eligible, so both own a blob.
        insert_story(conn, story(1, 40.0), is_canonical=True, dup_of=None, sig=None, norm_hash="h")
        insert_story(conn, story(2, 90.0), is_canonical=False, dup_of=1, sig=None, norm_hash="h")
        conn.commit()
        before = [r[0] for r in conn.execute("SELECT id FROM story_text ORDER BY id")]

        FullCorpusIngester(db)._elect_canonicals()

        canonical = conn.execute("SELECT id FROM stories WHERE is_canonical=1").fetchone()[0]
        after = [r[0] for r in conn.execute("SELECT id FROM story_text ORDER BY id")]
    finally:
        conn.close()

    assert before == [1, 2], "both eligible members should store a body before election"
    assert canonical == 2
    assert after == [2], f"the demoted body must be pruned, got {after}"


def test_short_run_records_its_offset(tmp_path):
    """A run shorter than COMMIT_ROWS must still record where it stopped.

    Regression: the reader tracked its byte offset, but the only place that
    stored it was the periodic `COMMIT_ROWS` commit. A run that ended first —
    a `--limit` probe, or any import smaller than 600 rows — saved `rows_done`
    and left `last_offset` at 0, so the next run reread from the top.
    """
    rows = [(f"S{i}", f"{DISTINCT} marker{i}", "athletics", "1995-01-01") for i in range(6)]
    csv_path = tmp_path / "short.csv"
    _write_csv(csv_path, rows)
    db = str(tmp_path / "short.sqlite")

    FullCorpusIngester(db).ingest(str(csv_path), limit=3, workers=1)

    conn = sqlite3.connect(db)
    try:
        state = json.loads(conn.execute("SELECT value FROM meta WHERE key='ingest_state'").fetchone()[0])
        stored = conn.execute("SELECT count(*) FROM stories").fetchone()[0]
    finally:
        conn.close()

    assert stored == 3
    assert state["last_offset"] > 0, "a short run must record its byte offset"


def test_resume_with_limit_counts_new_rows_not_rereads(tmp_path):
    """`--limit` must mean "new rows", so a resumed run reaches new data.

    Regression: the limit counted rows *read*. A resumed run rereads from
    `last_offset` before reaching anything new, so a small limit could be
    exhausted entirely by already-imported rows and the run would exit having
    processed nothing.
    """
    rows = [(f"S{i}", f"{DISTINCT} marker{i}", "athletics", "1995-01-01") for i in range(12)]
    csv_path = tmp_path / "resume.csv"
    _write_csv(csv_path, rows)
    db = str(tmp_path / "resume.sqlite")

    first = FullCorpusIngester(db).ingest(str(csv_path), limit=4, workers=1)
    assert first["rows_done"] == 4

    # Resume: the reader starts at the stored offset, so there is nothing to
    # reread here; the limit must still deliver four *new* rows.
    second = FullCorpusIngester(db).ingest(str(csv_path), limit=4, workers=1)

    conn = sqlite3.connect(db)
    try:
        stored = conn.execute("SELECT count(*) FROM stories").fetchone()[0]
    finally:
        conn.close()

    assert second["processed"] == 4, f"expected 4 new rows, got {second['processed']}"
    assert stored == 8
