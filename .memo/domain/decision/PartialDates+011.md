---
identity: "onto:decision:partial-dates"
created: 2026-11-25T19:44:14.124289+00:00
updated: 2026-12-15T00:15:46.132676+00:00
title: "Partial dates as a precision qualifier on `Date`"
status: accepted
date: 2026-12-15
code: DEC0011
---
# Partial dates as a precision qualifier on `Date`

**Status**: accepted. **Date**: 2026-12-15 (proposed 2026-11-16 as modeling
gap 2, found writing the modeling skills).

**Context**: the modeling rules ask for values in their real precision (rule
2.4), but a `Date` was always a full day: a year built or a month of birth
could not be stated. A full date invented for a year or a month implies an
ordering the source never supplied. The workaround aliased `Text` once
(`PartialDate = Text`), losing calendar checks.

**Decision**: a `precision` measurement qualifier on `Date`, not a new
built-in type.
- `Built Date {precision=Month}` accepts `2019-03`; `{precision=?}` accepts
  `2019`, `2019-03` or `2019-03-15`, the spelling deciding. A `Date` without
  it stays a full day. The qualifier rules apply: inherited through aliases,
  `?` filled per value, never contradicted. The original spelling is kept in
  text and JSON.
- A reduced date reads as the inclusive interval of its calendar days. Two
  dates compare equal only at equal precision; unequal overlapping dates have
  no order (February 2024 overlaps 29 February 2024 and precedes March 2024).
- `valid=` accepts reduced dates as bounds: the first day on the left, the
  last on the right. The observation timestamp `at` still needs a full date.
- A finer date within a coarser one from another source refines it: both
  claims stay visible, without a conflict. Disjoint dates still conflict.
  Precision gives no precedence over the source and time rules.

**Alternatives**:
- **A new built-in type** (`PartialDate`). Rejected: it would reserve a name.
- **General union types.** Not proposed.

Sources: `docs/specs/spec-01-ontology.md`, `docs/specs/spec-02-observations.md#date-precision`,
`docs/skills/onto-modeling/rules/values.md`, `tests/T01-016-ontology-subjects-and-dates.py`
