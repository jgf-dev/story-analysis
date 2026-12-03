"""SQLite catalogue schema and writer for the insight platform.

One ``stories`` row per source record (canonical or duplicate), plus a
compressed ``story_text`` blob for every safety-passing Tier 1/2 story long
enough to synthesize (kept regardless of canonical status, because election
happens after the batch is written — see ``is_text_eligible``), and the ``meta``
key/value table the checkpoint uses.
"""

from __future__ import annotations

import json
import sqlite3
import zlib
from typing import Any

from pipeline.schemas import QualityTier, SafetyVerdict

PREVIEW_CHARS = 8_000  # stored preview length for all stories
KEEP_FULL_TEXT_MAX_CHARS = 400_000  # cap on stored full text (defensive)

SCHEMA = """
CREATE TABLE IF NOT EXISTS stories (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  author TEXT,
  category TEXT,
  orientation TEXT,
  path TEXT,
  publication_date TEXT,
  url TEXT,
  raw_word_count INTEGER,
  word_count INTEGER,
  char_count INTEGER,
  paragraph_count INTEGER,
  avg_sentence_len REAL,
  dialogue_ratio REAL,
  ttr REAL,
  sensory_density REAL,
  explicit_density REAL,
  safety_verdict TEXT,
  safety_terms TEXT,
  quality_formatting REAL, quality_structural REAL, quality_prose REAL,
  quality_dialogue REAL, quality_tts REAL, quality_total REAL,
  quality_tier TEXT, quality_penalties TEXT,
  tropes TEXT, archetypes TEXT, settings TEXT,
  heat_level INTEGER, pov TEXT, pacing TEXT, duration_tier TEXT,
  tts_minutes REAL,
  exact_hash TEXT,
  sig BLOB,
  is_canonical INTEGER DEFAULT 1,
  dup_of INTEGER,
  preview TEXT
);
CREATE INDEX IF NOT EXISTS idx_stories_tier ON stories(quality_tier);
CREATE INDEX IF NOT EXISTS idx_stories_category ON stories(category);
CREATE INDEX IF NOT EXISTS idx_stories_date ON stories(publication_date);
CREATE INDEX IF NOT EXISTS idx_stories_safety ON stories(safety_verdict);
CREATE TABLE IF NOT EXISTS story_text (
  id INTEGER PRIMARY KEY,
  full_text BLOB
);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
"""


def open_db(db_path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


INSERT_SQL = """INSERT INTO stories (
  id, title, author, category, orientation, path, publication_date, url,
  raw_word_count, word_count, char_count, paragraph_count, avg_sentence_len,
  dialogue_ratio, ttr, sensory_density, explicit_density,
  safety_verdict, safety_terms,
  quality_formatting, quality_structural, quality_prose, quality_dialogue,
  quality_tts, quality_total, quality_tier, quality_penalties,
  tropes, archetypes, settings, heat_level, pov, pacing, duration_tier,
  tts_minutes, exact_hash, sig, is_canonical, dup_of, preview
) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)"""


def story_row(story: dict[str, Any], is_canonical: bool, dup_of: int | None, sig: bytes | None, norm_hash: str) -> tuple:
    m = story["metrics"]
    q = story["quality"]
    t = story["taxonomy"]
    text = story["clean_text"]
    return (
        story["id"],
        story["title"],
        story["author"],
        story["category"],
        story["orientation"],
        story["path"],
        story["publication_date"],
        story["url"],
        story["raw_word_count"],
        m["word_count"],
        m["char_count"],
        m["paragraph_count"],
        m["avg_sentence_len"],
        m["dialogue_ratio"],
        m["ttr"],
        m["sensory_density"],
        m["explicit_density"],
        story["safety"],
        json.dumps(story["safety_terms"]),
        q["formatting"],
        q["structural"],
        q["prose"],
        q["dialogue"],
        q["tts"],
        q["total"],
        q["tier"],
        json.dumps(q["penalties"]),
        json.dumps(t["tropes"]),
        json.dumps(t["archetypes"]),
        json.dumps(t["settings"]),
        t["heat"],
        t["pov"],
        t["pacing"],
        t["duration_tier"],
        story["tts_minutes"],
        norm_hash,
        sig,
        1 if is_canonical else 0,
        dup_of,
        text[:PREVIEW_CHARS],
    )


def is_text_eligible(text: str, safety: str, tier: str, word_count: int) -> bool:
    """Whether a story's body is worth storing at all.

    Deliberately says nothing about canonical status. `insert_story` does not
    know which member of a duplicate cluster will win: election happens after
    the whole batch is written, and the winner can be a row that arrived later
    or scored higher. Gating on the *provisional* canonical therefore stored
    text for the wrong row and left the elected canonical with no body at all.
    Store every eligible row and let the election decide which copy is live.
    """
    return (
        safety == SafetyVerdict.PASS.value
        and tier in (QualityTier.TIER_1_MASTER.value, QualityTier.TIER_2_SECONDARY.value)
        and word_count >= 150
        and bool(text)
    )


def text_blob(text: str) -> bytes:
    """The one encoding used for `story_text.full_text`."""
    return zlib.compress(text[:KEEP_FULL_TEXT_MAX_CHARS].encode("utf-8"), level=1)


def insert_story(
    conn: sqlite3.Connection,
    story: dict[str, Any],
    is_canonical: bool,
    dup_of: int | None,
    sig: bytes | None,
    norm_hash: str,
) -> None:
    """Write one catalogue row plus, when eligible, its compressed full text."""
    conn.execute(INSERT_SQL, story_row(story, is_canonical, dup_of, sig, norm_hash))
    text = story["clean_text"]
    if is_text_eligible(text, story["safety"], story["quality"]["tier"], story["metrics"]["word_count"]):
        conn.execute(
            "INSERT OR REPLACE INTO story_text (id, full_text) VALUES (?,?)",
            (story["id"], text_blob(text)),
        )
