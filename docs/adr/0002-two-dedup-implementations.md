---
description: ADR-0002 keeps two separate MinHash deduplication implementations behind a unified DedupDecision seam for different scale contracts.
---
# ADR-0002: Keep the two dedup implementations separate

**Date**: 2026-11-25
**Status**: Accepted
**Context**: architecture-deepening step 2 (candidate 2, "one MinHash, two entrypoints")

## Context

`pipeline/dedup.py` and `insights/minhash.py` both compute MinHash signatures
for near-duplicate detection. They were flagged as duplicated concepts: one
concept, two implementations, divergent behaviour.

They differ in three independent variables:

| | `pipeline/dedup.py` | `insights/minhash.py` |
| --- | --- | --- |
| permutations | 64 | 128 |
| shingle unit | 4-word, over `re.findall(r"\b\w+\b")` | 5-word, over `str.split()` |
| retrieval | linear scan + exact Jaccard verification | banded LSH (32 bands) |
| memory | keeps every canonical shingle set | keeps uint32 signatures only |
| source | whole text | first 30,000 chars |

## Decision

Keep both. They serve different scale contracts: the batch path trades memory
for exact-Jaccard precision on small in-memory batches; the streaming path
trades precision for bounded memory over a 311K-row corpus.

Both are now behind one seam — `pipeline.dedup.DedupDecision` — so callers do
not see the split.

## Evidence

Measured on the real catalogue (`scripts/dedup_agreement.py`, 150 pairs the
streaming path labelled as near-duplicates):

- Jaccard agreement: **0.973**
- Pairs only the batch path flags: **0** (batch is a strict subset)
- Pairs only the streaming path flags: **2**
- Pairs neither flags but the catalogue calls duplicates: **75**

97.9% of the catalogue's 47,262 duplicate rows are exact-hash duplicates, so the
near-dup path is exercised on ~2% of dedup work.

Full numbers: `docs/plans/architecture-deepening/dedup-baseline.md`.

## Why not merge now

The harness cannot validate a merge. The catalogue records only what the
streaming path already decided, so there is no independent ground truth to check
a unified implementation against. Merging would move the batch path to the
streaming definition and silently relabel the 75 pairs both currently reject.

Merging is a redefinition of duplicate ground truth, and it belongs with the
change that redefines it: quality-ranked canonical selection (STO-1248) and the
duplicate-metadata finding (STO-1251).

## Consequences

- Two implementations stay, with a test asserting they remain behind
  `DedupDecision`.
- `scripts/dedup_agreement.py` is the measurement to re-run before any
  unification attempt.
- If a future change unifies them, it must produce a new ground-truth set first,
  not just re-run this harness.
