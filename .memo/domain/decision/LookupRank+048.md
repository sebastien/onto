---
identity: "onto:decision:lookup-rank"
created: 2026-12-15T00:49:19.165066+00:00
updated: 2026-12-15T00:49:19.439233+00:00
title: "A lookup may choose among several matches by the lowest integer rank"
status: accepted
date: "2026-12-15"
code: DEC0048
---
# A lookup may choose among several matches by the lowest integer rank

**Status**: accepted. **Date**: 2026-12-15.

**Context**: a lookup (spec-04 "Lookups") finds the one instance of a type
whose compared attributes equal the owner's. Sources often hold several rows
matching those attributes, ordered by a rank (an address's position among a
client's addresses for one analysis). Several matches made the lookup
ambiguous, a `Mapping.ReferenceAmbiguous` gap, so the first-ranked row could
not be read.

**Decision**: `@lookup Owner.Name -> Type {min=Attr}`.
- With several matches, the lookup resolves to the instance with the unique
  lowest value of `Attr`. A single match needs no ranking value.
- `Attr` is a single-valued, non-contextual `Integer` attribute of `Type`,
  inside the mapping's view. Ranks compare numerically, exponent notation
  included, never by handle or document order; JavaScript compares canonical
  integer text without converting to floating point.
- If any match lacks a known, unconflicted rank, or several share the
  minimum, the lookup stays ambiguous: a gap, never a guess.
- A rooted view reads the ranking attribute like the compared ones, and
  coverage counts it as read by a condition. JSON carries it as `min`.

**Alternatives**: none recorded.

Sources: `docs/specs/spec-04-mapping.md#lookups`, `tests/T06-028-hexa-lookups.py`
