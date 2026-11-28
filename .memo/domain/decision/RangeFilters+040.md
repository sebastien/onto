---
identity: "onto:decision:range-filters"
created: 2026-12-02T18:04:53.503334+00:00
updated: 2026-12-02T18:39:59.832140+00:00
code: DEC0040
title: List filters and key queries take ranges of dates and numbers
status: proposed
date: "2026-12-03"
---
# List filters and key queries take ranges of dates and numbers

**Status**: proposed (not decided). **Date**: 2026-12-03.

**Context**: list read filters take `eq`, `in`, `exists` and `contains`
(`catalogue.py` `LIST_OPERATORS` at `884eeff`), and key queries the same
(spec-09 "Key queries"), so no list view keeps the rows whose date or amount
lies in a span; the integration project lists it as waiting on Onto (`TODO.md`, "Date
ranges in list filters"). The consumer application's lists mark what falls due among the
rows a page happened to read:
- Products › Insurance: a next review within 60 days
  (`InsurancePolicyList.js`, `SOON`, `reviewOf`);
- Products › Mortgages: a fixed rate ending within 90 days
  (`MortgageSplitList.js`, `REFIX`, `fixedEndOf`), the list's default order
  standing in for a filter;
- Applications › Mortgages: a settlement within 7 days
  (`MortgageApplicationList.js`, `SOON`, `settlesOf`).

The CRM's list filters take ranges:
- `DateFilter(from, until, on)` keeps dates `>= from`, `<= until` and
  `= on`, together when several are given (`FilterHelpers.filteredLocalDate`):
  inclusive bounds, both in one member. `InsurancePolicyFilter` takes
  `nextReviewDate` and `anniversaryDate`, `MortgageStructureFilter`
  `fixedRateReview` and `startDate`.
- `MoreLessEqualFilter(mode, value)` keeps values `>`, `<` or `=` its value
  (`FilterHelpers.filteredDecimalValue`): one strict bound per member.
  `MortgageStructureFilter` takes `amount` and `rate`.
- A row without a value passes no bound, as SQL compares null.
- `MortgageFilter` has no amount, and `KiwiSaverPolicyFilter` declares one
  `balance` and one `policyCommencementDate`, not ranges.

The cases differ:
- **Next reviews**: `NextReviewDate <- NextReviewDate` (the integration project
  `insurance.map`) and `nextReviewDate`: ranges suffice.
- **Fixed rates' ends**: `FixedRateExpiryDate <- Review
  {when=Structure:Fixed}` (`mortgage.map`) and `fixedRateReview`: ranges, and
  the condition as a filter ([domain/decision:ConditionalLineFilters+043]).
- **Amounts**: a split's `Amount <- Amount` and `amount`, one strict bound
  per request.
- **Settlements due**: `submissions.LoanSubmission.ExpectedSettlementDate` is
  a field of a population other than the root
  ([domain/decision:RelatedRowFilters+041]), and no CRM filter tests it:
  `MortgageFilter.settlementDate` is declared but never applied
  (`MortgageApplicationRepositorySlick.buildQuery`), and is named after a
  deal's `settlementDate`, not its `expectedSettlementData`. It needs a CRM
  change.
- **Anniversaries**: a policy's `AnniversaryDate` is its first anniversary as
  entered (2011 to 2019 on the recorded page; the integration project
  CRM integration notes G4), so a range keeps the anniversaries of a span of
  years, not the coming ones. Not proposed here.

**Decision** (proposed):
- **Operators.** `gt`, `gte`, `lt` and `lte`: after, at or after, before, at
  or before. They compare dates, date-times and numbers (`Integer`, `Number`,
  and the measurements `Amount`, `Percent` and `Duration`). A range is two
  predicates joined by `and`, one per bound. There is no `between`: an
  endpoint may take its bounds in separate members, or only one.
- **List reads.** A filter may take a range operator on a source attribute of
  such a type, which `ListRead.bound` checks. A row without a value passes no
  bound, as a test of an absent value fails (spec-04 Conditions).
- **Spelling.** A filter may give its value's `spelling`: the JSON its
  `{value}` placeholder is put in, such as `{"mode": "MoreThan", "value":
  "{value}"}`. Its request member is then the parameter's placeholder alone,
  left out or `null` as a whole without a bound. A template keeps the
  constants of a member whose placeholders are absent (`templateFillMany`),
  which would send the CRM a `mode` without a value. Bounds an endpoint takes
  in one member each have a placeholder in it: `{"from": "{reviewFrom}",
  "until": "{reviewUntil}", "on": null}`.
- **Key queries.** Range operators apply to system-held fields whose list
  read filter takes them. A bound is checked against the field's type, in its
  observations encoding (spec-02 Values), and reverses through the field's
  line only when the line keeps the order:
  - a path read unchanged: the bound as given;
  - a qualifier conversion (spec-04 "Qualifier conversion"): the bound is
    converted back by the inverse of the line's `scale` or `unit` factor.
    Factors are positive, so an operator keeps its direction. A result that
    is not an exact decimal (a bound in months into years) is refused rather
    than rounded, since rounding moves the bound. `cur` and `period` never
    convert, so a bound is in the field's currency and period. spec-04's
    `Bond.CouponRate <- CouponRate`, rescaled from `0..1` to `0..100` by its
    qualifiers, sends a bound of 5 as 0.05;
  - no other line: a function's (a date read from text with a format is text
    to the system, ordered as text), a value map's, a literal's.
- **Refusals.** A range on a field or by an operator the list read does not
  filter, a bound of another type, and an inexact conversion fail the query,
  `Session.Unfilterable`.
- **Query table.** Each range operator gives its parameter and, for a
  converting line, its factor, which JavaScript applies with the runtime's
  exact decimals, as Python does.

**Not done**: ranges on store-held fields, whose index filters are `eq`, `in`
and `exists` (spec-08); both bounds on one `MoreLessEqualFilter` member,
which takes one; recurring dates, such as anniversaries.

**Alternatives**:
- `between`: the CRM's amounts take one bound, and its dates each bound in a
  member of its own.
- Leaving out a member whose placeholders are all absent, constants and all:
  the integration project's client list sends its whole `details` member with or
  without its `search` (`CLIENT_LIST`), as the CRM requires.
- A spelling per operator, so that one member such as the CRM's `amount`
  takes `gt`, `lt` or `eq`, one at a time: left until a page needs both
  directions, since each case above takes one (the user, 2026-12-03).

**Consequences**:
- Python: `LIST_OPERATORS` gains the four operators; `ListFilter` gains
  `spelling`, which list requests fill; `ListRead.bound` checks a range's
  attribute; `listQuery` gives range operators and factors; `compileQuery`
  checks and converts bounds.
- JavaScript: `compileQuery` and list requests do the same, from the bundle,
  whose list parameters carry `spelling`.
- Tests: spec-09's list view tests and their JavaScript conformance: a bound
  reaching the request unchanged, a converted bound, an inexact conversion
  refused, a spelled bound left out with its member. The consumer application: next
  reviews within 60 days; with [domain/decision:ConditionalLineFilters+043],
  fixed rates ending within 90 days; splits above an amount.
- the integration project declares `nextReviewDate` on `InsurancePolicies`, and
  `fixedRateReview`, `startDate`, `amount` and `rate` on `MortgageSplits`.

**Spec-09 changes**: "List reads", the Filter row (range operators,
`spelling`); "Key queries" (`filter`'s operators; the compiled table's
system-held row: lines that keep the order, and factors; "What pages may
offer"; refusals); "Correctness checks", List views; "Deferred" (ranges on
store-held fields).

Related: [domain/decision:ListReads+038]
[domain/decision:PredicateReversal+039]
[domain/decision:RelatedRowFilters+041]
[domain/decision:ConditionalLineFilters+043]

Sources: `docs/specs/spec-09-sessions.md#list-reads`,
`docs/specs/spec-09-sessions.md#key-queries`,
`docs/specs/spec-04-mapping.md#qualifier-conversion`,
`src/py/onto/integrations/hexa/catalogue.py` (`LIST_OPERATORS`,
`ListFilter`), `src/py/onto/integrations/hexa/requests.py`
(`templateFillMany`), `src/py/onto/integrations/hexa/views.py`
(`listQuery`, `compileQuery` at `884eeff`); the integration project `TODO.md`
("Waiting on Onto"), CRM integration notes (G4),
`insurance.map`, `mortgage.map`,
`recorded.py` (`MORTGAGE_SPLIT_LIST`,
`INSURANCE_POLICY_LIST`, `CLIENT_LIST`); the consumer application
`InsurancePolicyList.js`, `MortgageSplitList.js`,
`MortgageApplicationList.js`; source CRM `DateFilter.scala`,
`MoreLessEqualFilter.scala`, `FilterHelpers.scala`, `MortgageFilter.scala`,
`MortgageStructureFilter.scala`, `InsurancePolicyFilter.scala`,
`MortgageApplicationRepositorySlick.scala`
