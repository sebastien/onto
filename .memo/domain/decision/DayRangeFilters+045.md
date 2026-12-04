---
identity: 079f237f-27d8-4d44-97e4-922dd1ddd019
created: 2026-12-04T20:28:24.873161+00:00
updated: 2026-12-04T20:29:05.103543+00:00
code: DEC0045
title: A date-time filters by day where its endpoint compares days
status: accepted
date: "2026-12-05"
---
# A date-time filters by day where its endpoint compares days

**Status**: accepted. **Date**: 2026-12-05.

**Context**: DEC0040 reverses a bound through a plain date-time mapping as
a timestamp. Some endpoints filter the same attribute by calendar day, in
the endpoint's time zone. A timestamp is the wrong request value, and Onto
cannot infer which date to send from one.

**Decision**: Declare `ListFilter(..., days=True)` on a `DateTime` range
filter. The query supplies a date, which goes into the request unchanged.
Inclusive operators include the bound day; strict operators exclude it.
The projected attribute still gives a date-time.

**Alternatives**: Truncating a timestamp would impose a time-zone choice on
Onto. Mapping the field to `Date` would lose the timestamp in the view just
to match the endpoint's query parameters.

**Consequences**: The compiled query table gives the filter a `Date` bound.
Python and JavaScript validate dates through that table and refuse
timestamps with `Session.Unfilterable`. Ordinary date-time filters still
take timestamps.

Related: [domain/decision:RangeFilters+040]
[domain/decision:RelatedRowFilters+041]

Sources: `docs/specs/spec-09-sessions.md#list-reads`,
`docs/specs/spec-09-sessions.md#key-queries`,
`tests/T09-005-session-list-ranges.py`, `tests/T09-006-session-related-list-filters.py`
