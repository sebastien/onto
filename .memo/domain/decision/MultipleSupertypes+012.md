---
identity: "onto:decision:multiple-supertypes"
created: 2026-11-25T19:44:14.300161+00:00
updated: 2026-12-15T00:15:46.984915+00:00
title: More than one supertype
status: accepted
date: 2026-12-15
code: DEC0012
---
# More than one supertype

**Status**: accepted (option A). **Date**: 2026-12-15 (proposed 2026-11-16 as
modeling gap 3, found writing the modeling skills).

**Context**: specialisation is single. A linear chain of supertypes works, but
not a cross-cutting capability (`Subject`, `Asset`, `Insurable`) shared by
entities with unrelated bases: a task may concern several unrelated kinds of
things. The workaround chained the supertypes, the most generic at the root, or
kept the relation on the root flagged `{check=supertype}` (rules 7.2 and 4.6).

**Decision**: multi-subject facets, usable as reference, participant and
binary relation end types.
- `Subject of Customer, Order, Shipment`, then `Note -concerns-> Subject`
  meaning any instance the facet applies to. It fits "a role is a facet", and
  single inheritance stays.
- A later domain adds subjects only when the facet opts in:
  `Subject of Party {extensible}`, then `FilingSubject of Case {extends=Subject}`.
  An extension contributes subjects only; the original facet keeps its name,
  fields and conditions. JSON keeps the first `subject` and lists the others
  in `additionalSubjects`.
- Addressing (`Subject.Facet.Attr`) is unchanged. Inverse verbs resolve on
  every eligible subject, and verb ambiguity is checked over all their
  lineages, extensions included.
- A reference typed by a facet implies the facet on its target, by the
  referencing claim's source and over its validity. It is not written as a
  claim; the facet's conditions apply to it, so only a contradiction by the
  same source is an error (amended 2026-12-15, see below).
- A shared or extensible facet's generated history relation starts at the
  facet.

**Alternatives**:
- **B, multiple inheritance** (`E < A, B`). Rejected: it needs rules for
  inherited attribute and facet collisions, and widens the verb-clash rule.
- **Requiring evidence for a facet used as a type** (a facet claim or a claim
  on one of its fields, except for marker facets), as first accepted.
  Replaced at review on 2026-12-15: checked within the loaded batch, it made
  every document repeat a facet claim nobody disputed, rejecting mapping runs
  and later sources that reference instances established elsewhere; checked
  over the whole store, a batch's validity would depend on arrival order and
  on retractions, and validation would read the store (another partition, in
  the JavaScript store). An implied facet follows spec-01's rule of deferring
  what is unknown and reporting only contradictions.

Sources: `docs/specs/spec-01-ontology.md#shared-subjects`, `docs/specs/spec-02-observations.md`,
`docs/skills/onto-modeling/rules/relations.md`, `tests/T01-016-ontology-subjects-and-dates.py`
