---
identity: "onto:decision:list-read-keys"
created: 2026-12-02T18:04:57.133090+00:00
updated: 2026-12-02T18:40:00.610145+00:00
code: DEC0042
title: A list read provides keys to the reads of the records its rows name
status: accepted
date: "2026-12-16"
---
# A list read provides keys to the reads of the records its rows name

**Status**: accepted on 2026-12-16. **Proposed**: 2026-12-03.

**Context**: spec-09 "Rows" plans a list view's remaining obligations "for
all rows of a page at once: one store read of every row's partition, and
system reads per row, deduplicated". A list read provides only its rows' keys
(at `884eeff`):
- `ListRead` sets `provides` and `via` to none and takes neither
  (`catalogue.py`);
- `planReadSteps` makes the list read the provider of the view's key, and
  leaves list reads out of the providers it collects;
- a list read's output holds its rows' keys (`readProcess`, `views.py` and
  `views.js`), which `readValues` hands to every read it provides.

A list view thus reaches a related record's own facts only through a read
keyed by its rows that provides the record's key. The integration project has one, for
mortgage applications: `MortgageGroup`, the application's mortgage view
(`GET /mortgage/application/get-view/{id}`), provides its group along
`isForClientGroup`. Adding `group: Client/Group = applications ->
isForClientGroup` and `group.Name` to a copy of MortgageApplicationList plans
`MortgageApplications`, then `MortgageGroup` per row, then `Group` once per
group; over the recordings, a page of 25 sent 26 requests, the 25 mortgage
views unrecorded (`MissingFixture`). The same change to
InsuranceApplicationList leaves `group.Name` unsupplied
(`SelectionRequest.NotSupplied`): no read is keyed by an insurance
application. (A planning run over a scratch copy of the views, 2026-12-03.)

The list responses already name each row's group, as a reference
(`isForClientGroup`, `isListedForGroup`, `structures.isRecordedFor` in
The consumer application's tests), and the integration project's host `discover` reads keys from
such references (`recorded.py` `LINKS` and `linkedIds`, which name
`Mortgage/MortgageApplication.Group`). The consumer application works around the limit:
its application, policy and split lists give a row's group as a handle the
page opens beside the list (`src/onto/views/README.md`: "A list view cannot
read other records per row"), and Products › KiwiSaver names each holder
through one `ClientName` read per client (`KiwiSaverAccountList.js`).

DEC0032 (rejected) keeps one provided key per read, several reads of one
request providing one key each. A list view has one list read
(`planReadSteps` rejects several), so that form does not apply to it.

**Decision**:
- **Declaration.** A list read may declare `provides` and `via`, as reads do
  (spec-06 "Rooted retrieval"): one key of a source type its rows name, and
  the link along which it is discovered, such as
  `ViewInput("groupId", "SourceCRM/Group/Group", "Id")` along
  `Consumer/AdvicePractice/Matter.isForClientGroup`.
- **Discovery.** Its provided keys are discovered from what its bindings
  bound for the page's rows, as a read's are: by the host's `discover`, or by
  default as the values of the provided attribute on bound instances of its
  type. They are kept apart from the rows' keys, each once, in the response's
  order.
- **Local paging.** Follow references from selected source rows only.
  Unlinked records need the host's `discover(state, provides, rowKeys)`
  to avoid issuing follow-up reads for another page.
- **Planning.** In a list view, the list read provides the view's key and,
  when the view takes it (spec-06 `via`), its provided key. Reads keyed by
  the provided key run in the next wave, once per distinct key across the
  page's rows, together, each request sent once. A read keyed by the rows
  that provides the same key is not its provider in that view, rather than
  the view being rejected for two providers: the list read has the keys
  without a request per row.
- **Bounds.** A page reads each provided key once, so it makes no more such
  reads than the keys its rows name: a key a row names once, such as its
  group, costs at most one read per row, within the view's `max`. Plans give
  these reads with the reads per row (spec-09 "Hints", Cost).
- **Results.** Their facts name the rows that reach them, as a row's other
  facts do: a record several rows name is read once and shown under each.

**Alternatives**:
- A read per row of the row's own record that provides the key, as
  `MortgageGroup` does: a request per row for a key the list response
  already holds, and only where the system has such a read.
- Several list reads of one request, one per provided key (DEC0032's form
  for reads): list views would take several list reads of their rows,
  compiled from one query.

**Resolved** (the user, 2026-12-03):
- One provided key per list read first: the groups every list names.
  Several keys, such as a policy's group and its owners, wait.
- One read per distinct key, as above. Reading them through a list read
  that takes their keys (`include`), one request a page, as the CRM's
  `GroupFilter.idSet` allows, is a later optimisation.
- Keys past the view's `max`, as clients a row names may be, are left
  unread as a reported gap, never silently.

**Open questions**:
- Discovering keys from references (`ref(Type, key)`) by default, as
  the integration project's `discover` does, without a host.

**Consequences**:
- Python: `ListRead` takes `provides` and `via`, which `readLink` checks;
  `planReadSteps` registers the list read's provided key before the reads
  keyed by its rows; `readProcess` keeps a list read's rows and provided keys
  apart, and `readValues` hands each read the keys of its own key.
- JavaScript: `readProcess` and `readValues` do the same; the bundle's list
  reads carry `provides`.
- Refusals: a list read whose `via` does not lead from its rows to the
  provided key is rejected when the operator is built, as a read is.
- Tests: spec-09's list view tests and their JavaScript conformance: rows
  naming two groups, one of them twice, reading each once; plans and receipts
  giving the provided keys; a read of the rows providing the same key not
  taken. The consumer application: the application, policy and split lists with their
  groups' names, and Products › KiwiSaver with its holders' names, without
  `ClientName` reads.
- the integration project: `MortgageApplications`, `InsuranceApplications`,
  `InsurancePolicies` and `MortgageSplits` provide their groups,
  `KiwiSaverPolicies` its holders, and `LINKS` names the references their
  discovery reads.

**Spec-09 changes**: "List reads" (`provides` and `via`); "Rows" (the
remaining obligations: reads of the provided keys, once per distinct key, and
the precedence over reads of the rows); "Limits and pages", Hints, Cost;
"Correctness checks", List views. spec-06 "Rooted retrieval" would name a
list read's `provides` and the precedence.

Related: [domain/decision:ListReads+038] [domain/decision:MultiKeyReads+032]

Sources: `docs/specs/spec-09-sessions.md#rows`,
`docs/specs/spec-06-hexa.md#rooted-retrieval`,
`src/py/onto/integrations/hexa/catalogue.py` (`ListRead`, `planReadSteps`),
`src/py/onto/integrations/hexa/views.py` (`readProcess`, `readValues`),
`src/js/onto/views.js` (`readProcess`, `readValues`), at `884eeff`;
The integration project `recorded.py` (`READS`,
`LISTS`, `LINKS`, `linkedIds`); the consumer application `src/onto/views/README.md`,
`src/onto/views/mortgage-application-list.onto`,
`src/onto/views/insurance-application-list.onto`,
`KiwiSaverAccountList.js`, `tests/`
