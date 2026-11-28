---
identity: "onto:decision:view-reach"
created: 2026-12-03T04:29:35.865825+00:00
updated: 2026-12-03T04:29:36.352638+00:00
code: DEC0044
title: A view's reach is planned from path views, in memory
status: accepted
date: "2026-12-03"
---
# A view's reach is planned from path views, in memory

**Status**: accepted. **Date**: 2026-12-03.

**Context**: People and agents writing views need to know what views
seeded by a source key can retrieve: which links are worth following and
which fields are worth projecting. An integration project probed for it with
views written as text, each batch compiled into a new operator and planned:
for 17 seeds of its catalogue, four links deep, about 13 minutes on four
processes. Expanding each type once per seed lost about half the links: a
client and an adviser are both people, reached through different reads.
Planning itself was slow: `correspondences` matched every mapping line
against every field with `writesViewField`, and each match recomputed
lineages and scanned the relations.

**Decision**: `HexaViewOperator.reach(input, depth)` plans path views
(spec-06 View reach): rooted views built in memory, one chain of links from
a root, planned by `planReadSteps` and `correspondences` as a written view
is. A population is explored once per type, source row types, read of its
rows and discovery links followed, since those decide what it reaches. Links
that discover no key are planned together, since they cannot change each
other's plans. Supporting it, and every plan:
- a `Model` memoizes lineages, `isA`, `verbs`, attributes, facets, outermost
  lookups and view fields, computed from the declarations it was built from,
  as its index already was;
- an operator indexes its mapping lines by the members and relations they
  write, and keeps what each line needs and gives (`fieldCandidates`).

**Alternatives**:
- Probing with views written as text: correct, but it compiles an operator
  per batch, and it took minutes for one catalogue.
- A separate reach algorithm: fast, but a second definition of "supplied"
  that would drift from the planner's.
- Exploring each type once, or every path: the first loses what a type
  reaches by another read; the second doubles per link followed.

**Rationale**: One definition of what a read supplies, the plan's, so every
link and field listed is supplied in some path view's plan; planning in
memory is about thirty times cheaper than probing.

**Consequences**: Reach gives links and fields by type, a union over paths:
a view following listed links can still be rejected, and its plan decides.
Reach is Python's, as compiling is; the JavaScript runtime does not compute
it. Over the integration project's catalogue, all 17 seeds four links deep
take about 30 seconds in one process, and list every link and field the
probes found, plus links they never tried; this test suite runs in half the
time.

Sources: `docs/specs/spec-06-hexa.md#view-reach`, `src/py/onto/integrations/hexa/views.py`
(`reach`, `fieldCandidates`), `src/py/onto/ontology/rooted.py` (`viewFields`,
`viewLinks`), `src/py/onto/ontology/model.py`, `tests/T06-030-view-reach-members.py`,
`tests/T06-031-hexa-view-reach.py`, `tests/T06-032-hexa-field-lines.py`
