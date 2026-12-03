# Measurement: dedup implementations compared on the real catalogue

**Date**: 2026-11-25
**Tool**: `scripts/dedup_agreement.py`
**Data**: `data/catalog.sqlite` (311,410 stories, 47,232 duplicate rows)

This is the baseline the architecture-deepening plan (step 2 deviation) required
before deciding whether to collapse `pipeline/dedup.py` and `insights/minhash.py`
into one implementation.

## 1. The corpus is almost entirely exact duplicates

| Quantity | Count |
| --- | --- |
| duplicate rows | 47,262 |
| of which exact-hash duplicates | 46,271 (**97.9%**) |
| of which true near-duplicates | ~991 (**2.1%**) |

So the near-duplicate path is exercised on under 3% of dedup work. Any change to
near-dup scoring has a bounded blast radius today, but a growing one: near-dups
are exactly the rows that survive a stricter exact check.

## 2. Where the two implementations agree (150 real near-dup pairs)

Pairs sampled from the catalogue's own `dup_of` where `s.exact_hash != d.exact_hash`
— i.e. pairs the streaming path already decided were near-dups, not exact.

| Outcome | Pairs |
| --- | --- |
| both flag duplicate | 73 |
| batch only (`pipeline/dedup.py`) | 0 |
| stream only (`insights/minhash.py`) | 2 |
| neither | 75 |
| **Jaccard agreement** | **0.973** |

Reading:

- The batch path is a strict subset of the streaming path: it never flags a pair
  the streaming path misses (`batch only = 0`).
- On 75 pairs both fall below the 0.80 threshold even though the catalogue
  labels them duplicates. That is not disagreement between the two; it is the two
  implementations agreeing that the *label* is loose. These are the truncation
  and 4-vs-5-shingle differences showing up as a shared blind spot, and is the
  loudest argument for a single owner.
- `scripts/dedup_agreement.py` as first written compared previews, which are
  byte-identical for exact dups (100/100), so every metric agreed trivially.
  The numbers above come from full/near texts with differing `exact_hash`.

## 3. Why this does not yet justify a merge

97.3% agreement sounds decisive, but the two implementations differ in three
independent variables at once (shingle unit, permutation count, retrieval
strategy). A merge cannot be validated by re-running this harness, because there
is no third, independent ground truth: the catalogue only records what the
streaming path already decided. Merging would move the batch path to the
streaming definition and silently relabel the 75 "neither" pairs.

That decision belongs with the quality-ranked canonical selection work
(STO-1248) and the duplicate-metadata finding (STO-1248 / STO-1251), where the
ground truth is being redefined anyway.

**Recommendation**: keep both implementations, keep them behind `DedupDecision`,
and fold unification into whichever change first redefines duplicate ground
truth. Tracked in ADR-0002.
