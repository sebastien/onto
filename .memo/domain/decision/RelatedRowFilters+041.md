---
identity: "onto:decision:related-row-filters"
created: 2026-12-02T18:04:55.266316+00:00
updated: 2026-12-02T18:40:00.275662+00:00
code: DEC0041
title: Key queries filter by related rows and by links
status: proposed
date: "2026-12-03"
---
# Key queries filter by related rows and by links

**Status**: proposed (not decided). **Date**: 2026-12-03.

**Context**: a key query compiles predicates on the root population's fields
only, and on no link: `listQuery` skips relation fields and the fields of
other populations (`views.py` at `884eeff`), and the session's store-held
table skips links too (`sessions.py`). Store-held fields of member
populations of the root's partition kind already filter through an index, as
spec-09's `checks.Confirmed` does.

The list read often reads a row's related records itself. The consumer application's
MortgageApplicationList reads each application's lender submissions from the
deals the CRM lists under it (the integration project
`internal-mortgage-application-list.bind`, `Mortgage/MortgageDeal <-
rows[*].deals[*]`), as the population `submissions` (`applications ->
isSubmittedAs`), and its adviser through the link `isAssignedTo <-
BelongsTo`. Applications › Mortgages has no filter ("the list has no
filters", `MortgageApplicationList.js`; `src/onto/views/README.md`: "No list
filter reaches a deal's status"), and its pipeline reads every page to sort
applications into lanes by their furthest submission.

The CRM's filters take related rows and user ids:
- `MortgageFilter.status` (a set of deal statuses), `provider` and
  `loanReference` keep an application when one of its deals, not deleted,
  passes all those given (`MortgageApplicationRepositorySlick.buildQuery`,
  `filteredDeal`); `belongsTo` takes the application's adviser, a user id. No
  member takes a group.
- `MortgageStructureFilter.dealStatus` and `provider` test each split's one
  deal; `InsurancePolicyFilter` takes client ids (`clientSet`) and a user id
  (`belongsTo`); `KiwiSaverPolicyFilter` declares `groupId`, `clientId` and
  `userId`.

Applications › Mortgages could thus be filtered by a submission's status
(with [domain/decision:PredicateReversal+039], since `Client` and `Settled`
are both `Settled`), by lender and by adviser, but not by group.

**Decision** (proposed):
- **Related rows.** A list read filter may test an attribute of a related
  row type its bindings bind beside the rows: `ListFilter("Status", "in",
  of="Mortgage/MortgageDeal")`. The endpoint keeps a row when one of its
  related rows of that type passes. Filters `of` one type test one related
  row together, as the CRM's deal filters do. `ListRead.bound` checks that
  the bindings bind the type and that it has the attribute.
- **References.** A filter on a reference attribute, of the rows or of
  related rows, takes the referenced row's key, as `belongsTo` takes a user
  id.
- **Other populations.** A key query may name a field of any population. Its
  predicate holds for a row when one of the population's instances reached
  from the row satisfies it, and a query's predicates on one population hold
  for one instance together. On a system-held field, it compiles to the list
  read's filter `of` the source type the population's instances come from,
  on the attribute the field's line reads, reversed as a root field's is,
  when:
  - the list read supplies every hop from the root to the population (the
    view's `matches`), so that a row's instances are the related rows the
    list read binds for it;
  - no hop on the way filters its population, which the endpoint would not.
- **Links.** A predicate may name a link the view projects, such as
  `applications.isAssignedTo`, by `eq`, `in` or `exists`, with handles as
  values (`{"ref": …}`). It compiles to the filter on the reference attribute
  the link's line reads, each handle reversed to the referenced row's key by
  a new host adapter function, `rootValue(input, handle)`: the inverse of
  `rootHandle`, null for a handle of another source type or origin. A handle
  without a key is dropped from an `in`; an `eq`, or an `in` left without a
  key, gives an empty page without a request, as an `include` that matches no
  key does.
- **Notices.** A list read is also dropped when a noticed record's type is a
  related type its query's filters tested, since the record's change may
  move a row into or out of the list.
- **Query table.** It gives such a field its population and related type, and
  a link its referenced source key (`{path, attr}`), so that JavaScript
  compiles alike.
- Any other predicate stays unfilterable, `Session.Unfilterable`.

**Alternatives**:
- Each predicate holding for an instance of its own ("one submission is
  settled, and one is with ANZ"): it asks another question than the CRM's
  deal filters as soon as an application has two deals.
- Filtering a page's rows once read: short pages, and a total counting rows
  the page leaves out.

**Resolved** (the user, 2026-12-03):
- A query's predicates on one population hold for one instance together,
  as the CRM's deal filters test one deal (above).
- A filter `of` related rows does not declare which of them the endpoint
  tests. The CRM ignores deleted deals, which the mapping drops too
  (`{when=Deleted:false}`); an endpoint testing related rows the mapping
  drops would keep rows in which the view shows no match, and such a
  declaration waits for one.
- `rootValue` joins the host adapter, as the integration project implements it already
  (`recorded.py`, the JavaScript host adapter), rather than runtimes decoding
  source-qualified handles themselves (spec-05).

**Open questions**:
- A group filter on Applications › Mortgages needs a CRM member
  (the integration project CRM integration notes G16).

**Consequences**:
- Python: `ListFilter` gains `of`; `listQuery` walks populations and links,
  reading each hop's supplier from the view's matches (`correspondences`),
  which the bundle already carries; `compileQuery` reverses handles through
  `access.rootValue`.
- JavaScript: `compileQuery` does the same from the table, with the host's
  `access.rootValue`; a session's notices drop list reads by the related
  types their queries filtered.
- Refusals: `Session.Unfilterable` for a population the list read does not
  supply, a filtered hop, a field without a filter `of` its source type, and
  a link without a filter on its reference.
- Tests: spec-09's list view tests and their JavaScript conformance: a
  related row's predicate reaching the request, two predicates on one
  population, a link reversed to a key, a handle of another origin giving an
  empty page, a related record's notice dropping the list read.
  the consumer application: Applications › Mortgages by submission status and by
  adviser.
- the integration project declares `status`, `provider` and `loanReference` `of`
  `Mortgage/MortgageDeal`, and `belongsTo`, on `MortgageApplications`.

**Spec-09 changes**: "List reads", the Filter row (`of`, references); "Key
queries" (`filter` on any population and on links, with their meaning; the
compiled table's rows; "What pages may offer"); "Notices", the list read's
row; "Bundles and runtimes", the host adapter's `rootValue`; "Correctness
checks", List views.

Related: [domain/decision:ListReads+038]
[domain/decision:PredicateReversal+039] [domain/decision:RangeFilters+040]

Sources: `docs/specs/spec-09-sessions.md#key-queries`,
`docs/specs/spec-09-sessions.md#notices`,
`src/py/onto/integrations/hexa/views.py` (`listQuery`, `compileQuery`,
`correspondences` at `884eeff`), `src/py/onto/integrations/hexa/sessions.py`
(`listQuery`); the integration project
`internal-mortgage-application-list.bind`,
`mortgage.map`,
`recorded.py` (`MORTGAGE_LIST`,
`rootValue`); the consumer application `src/onto/views/mortgage-application-list.onto`,
`src/onto/views/README.md`,
`MortgageApplicationList.js`; source CRM `MortgageFilter.scala`, `MortgageStructureFilter.scala`,
`InsurancePolicyFilter.scala`,
`KiwiSaverPolicy.scala` (`KiwiSaverPolicyFilter`),
`MortgageApplicationRepositorySlick.scala`
