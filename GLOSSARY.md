# Story Analysis

The internal corpus-processing context: an archive of narrative fiction is
profiled per Story, deduplicated into a catalogue, and mined for TTS and
authoring insight. Nothing here ships the corpus content to users.

## Language

**Story**:
One narrative record from the internal archive.
_Avoid_: document, entry, item

**Catalog Row**:
One Story after column normalisation, where title, author, tags, source
metadata and body text are resolved to fixed names. The single input shape of
the per-story chain.
_Avoid_: raw row, CSV row, record

**Story Analysis**:
The outcome of profiling one Catalog Row: cleaned text, text metrics, Safety
Verdict, quality breakdown, taxonomy and TTS metadata.
_Avoid_: profile, feature set

**Safety Verdict**:
The compliance outcome for a Story: `PASS`, `FAIL_UNDERAGE_RISK`,
`FAIL_EXTREME_VIOLENCE` or `FLAGGED_MANUAL_REVIEW`. Every consumer admits only
`PASS`.
_Avoid_: safety flag, moderation result

**Canonical Story**:
The surviving member of a duplicate cluster. All other members of the cluster
are duplicates of it.
_Avoid_: primary story, original

**Dedup Decision**:
The answer to "is this Story canonical?": the canonical flag, cluster id,
similarity and exact hash.
_Avoid_: dedup result, dup verdict
