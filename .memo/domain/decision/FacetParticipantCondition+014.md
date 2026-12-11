---
identity: "onto:decision:facet-participant-condition"
created: 2026-11-25T19:44:14.652899+00:00
updated: 2026-12-15T00:15:47.791756+00:00
title: "Facets limited by a participant's type"
status: accepted
date: 2026-12-15
code: DEC0014
---
# Facets limited by a participant's type

**Status**: accepted. **Date**: 2026-12-15 (proposed 2026-11-16 as modeling
gap 6, found applying the modeling rules to the target ontology).

**Context**: a facet applies to every instance of its subject. One holding
model covers accounts and property, but title details only apply to property:
`Property/Ownership of Finance/Holding` applied to any holding. The conditional
facets of 2026-11-18 (`{when=Attr:Value}`) restrict a facet by a *value* of its
subject, not by the *type* of one of its participants.

**Decision**: a `when` term on a facet of an association may name a role and a
type: `Property/Ownership of Finance/Holding {when=Position:Property/Property}`.
The generic domain stays independent of property.
- A role and an attribute cannot share a name, so the name tells a type test
  from a value test. The type is stored as a full path and must specialise the
  role's declared type.
- Terms join with `&` as a conjunction: `{when=Asset:House&Owner:Person}`.
- Every known member of a collection role is checked. An incompatible
  participant invalidates the claim even when another role is still unknown;
  a missing participant or an unspecialised base defers its check until the
  type is known, including after identity joins.
- For an entity subject, the condition would be the subject's own
  specialisation, better written as a facet of that specialisation.

**Open questions resolved**:
- *One condition or several*: several, joined by conjunction.
- *Keeping value and type tests distinguishable* under the shared
  `when=Name:Value` spelling: by the kind of the name, a role or an attribute.

**Alternatives**: none recorded.

Sources: `docs/specs/spec-01-ontology.md#conditional-facets`, `docs/specs/spec-02-observations.md`,
`tests/T01-016-ontology-subjects-and-dates.py`
