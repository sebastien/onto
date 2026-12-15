---
identity: "onto:decision:declared-response-checks"
created: 2026-11-25T19:44:15.920173+00:00
updated: 2026-11-25T19:44:36.546429+00:00
title: Declared response checks for view reads
status: accepted
date: 2026-12-16
code: DEC0021
---
# Declared response checks for view reads

**Status**: accepted on 2026-12-16. **Proposed**: 2026-11-25.

**Context**: a view read with a request template is a `RequestSend` effect,
deduplicated within the run. The host's optional
`check(step, value, response)` verifies a response: that it is the record
asked for, the rows the view admits, the collections and keys it shows empty.
The integration project implements the same checks twice, in Python (`recorded.py`) and
JavaScript (the JavaScript host adapter); its recorded next step was to move its catalogue
to request templates and its checks to `check`.

**Decision**: request reads declare `checks` (spec-06, Rooted retrieval).
Reject mismatched or deleted records, filter deleted collection rows and
declare empty collections before the host check. Each read checks its own
copy so a shared response can serve different projections.

**Alternatives**: keep checks in host code, as now.

`rootHandle` stays a host hook regardless: a target handle may depend on more
than the source key.

Related: [domain/component:HexaIntegration], [domain/component:JsRuntime]

Sources: `docs/specs/spec-06-hexa.md#rooted-retrieval`, `TODO.md` at
`da01e2c` ("Later work", Views; "Conditions, unset values and set-valued
maps", open items)
