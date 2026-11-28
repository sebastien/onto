---
identity: "onto:decision:predicate-reversal"
created: 2026-12-02T18:04:51.745719+00:00
updated: 2026-12-03T00:00:00+00:00
code: DEC0039
title: A predicate reverses through many-to-one maps and conditions on the attribute they read
status: accepted
date: "2026-12-03"
---
# A predicate reverses through many-to-one maps and conditions on the attribute they read

**Status**: accepted. **Date**: 2026-12-03.

**Context**: a list view filtered a system-held field only through a line that
reverses (spec-04 Reversal), so a value map had to be exact and one-to-one.
The integration maps the source CRM's insurance statuses to the application's
contract states using `broader` lines. For example, a pending status and the
active status both map to the active contract state. The map line is
conditional on the statuses it covers; another status uses a literal line.
The application's insurance list had no status filter through Onto, so its
list read handled the source statuses itself.

**Decision**:
- A filter asks only which source values give a target value. A field filled
  by at most one line reading an attribute, unchanged or through a single-valued
  `@map`, with literal lines beside it, filters when every `when` among them
  tests that attribute (or, with literal lines alone, one attribute) for listed
  values. A target value's **source values** are those its literal's condition
  lists, or those the reading line gives it that its condition admits.
- A value passing unchanged beside literal lines filters through the source
  attribute's closed vocabulary; open text does not filter. Before, such a line
  filtered as if the literals were not there, sending a literal's value to the
  system unchanged.
- A query's `in` takes the list read's `in` of all its values' source values.
  Its `eq` takes the list read's `eq` when each target value has one source
  value; otherwise the list read's `in`, and without one, `eq` takes only the
  target values that have one.
- The query table keeps a value's source value as text when every value has
  one (the earlier shape), and as a list of source values otherwise, so
  JavaScript compiles queries from the bundle as before.
- Such a field takes `eq` and `in`, not `exists` nor `contains`, and does not
  sort.

**Alternatives**:
- widening spec-04 Reversal to many-to-one maps: a write cannot choose among a
  value's source values, and only filters need them;
- a parameter on each integration read holding fixed status lists: a second
  copy of the map to keep in step.

**Approval**: the user asked to proceed with the Onto change (2026-12-03).

Related: [domain/decision:ListReads+038]

Sources: `docs/specs/spec-09-sessions.md#key-queries`,
`src/py/onto/integrations/hexa/views.py` (`fieldSource`),
`tests/T09-004-session-list-filters-through-maps.py`; the integration
project's insurance mapping and design notes.
