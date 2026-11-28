---
identity: "onto:decision:conditional-line-filters"
created: 2026-12-02T18:12:06.567091+00:00
updated: 2026-12-02T18:40:00.965034+00:00
code: DEC0043
title: "A predicate takes a conditional line's tests as list filters"
status: proposed
date: "2026-12-03"
---
# A predicate takes a conditional line's tests as list filters

**Status**: proposed (not decided). **Date**: 2026-12-03.

**Context**: [domain/decision:PredicateReversal+039] (accepted) filters a
field through a value map's source values: one line reading an attribute
through a single-valued `@map`, and literal lines, every `when` among them
testing that attribute for listed values (spec-09 "Source values"). Any
other conditional line still leaves its field unfilterable
(`Session.Unfilterable`):
- **A test of another attribute.** A split's `FixedRateExpiryDate <- Review
  {when=Structure:Fixed}` and `FixedTerm <- Months {when=Structure:Fixed}`
  (the integration project `mortgage.map`): a split has a fixed-rate end only at a
  fixed rate. The consumer application's Products › Mortgages cannot ask for the fixed
  rates ending within 90 days (`MortgageSplitList.js`, `REFIX`), though the
  CRM's structure list filters both attributes: `structure`, which the
  `MortgageSplits` list read takes already (`rateType`), and
  `fixedRateReview`, by range ([domain/decision:RangeFilters+040]).
- **Literal lines alone.** `LoanSubmission.IsRecordOfAdviceEmailed <- true
  {when=RoaStatus:EmailSent}` and `<- false
  {when=RoaStatus:CreateReport|CreateEmail}` (`mortgage.map`) read no map,
  so whether a record of advice was emailed, which Applications › Mortgages
  flags ("ROA not emailed"), cannot be filtered, even through an endpoint that
  takes `RoaStatus`.
- **Parameters filled twice.** A predicate filling a parameter another one
  filled replaces it (`compileQuery`, Python and JavaScript): a condition's
  filter and a query's own predicate on one attribute, such as a floating
  rate with a fixed-rate end, would send only the later.

**Decision** (proposed):
- **Tests of other attributes.** A predicate through a line with `when` holds
  for the rows the condition passes whose value satisfies it. A condition
  testing other attributes of the row for listed values (`Structure:Fixed`,
  `Kind:A|B`), its tests joined by `&`, adds the list read's `eq` or `in`
  filter on each tested attribute, with the tested source values as they
  are. The line itself compiles as without its condition: a path read
  unchanged, a range ([domain/decision:RangeFilters+040]), or a map's source
  values (DEC0039).
- Alternatives across attributes (`A:x | B:y`), presence tests, tests of
  paths through references, and a tested attribute the list read does not
  filter by `eq` or `in` leave the field unfilterable, as now.
- **Literal lines alone.** Literal lines whose conditions test one attribute
  for listed values give their literals to those values, as literal lines
  beside a map line do (DEC0039): `IsRecordOfAdviceEmailed` `false` is
  `RoaStatus` `CreateReport` or `CreateEmail`.
- **A plain line under a test of its own attribute** gives a value only when
  it is one the test lists: an `eq` or an `in` keeps the query's values among
  them.
- **Parameters filled twice.** Predicates that fill one parameter, from the
  query or from a condition, combine: their values intersect, an `eq` as one
  value and an `in` as a set, and of two bounds on one side the narrower
  holds. An empty intersection gives an empty page without a request, as an
  `include` that matches no key does.
- **Query table.** An operator's entry names the filters its line's
  condition adds, as parameters and source values (`requires`), so that
  runtimes compile alike.

**Not done**: a scope's own conditions (`{when=Deleted:false}`) stay the list
read's selection, as now.

**Scope**: apart from [domain/decision:PredicateReversal+039], accepted,
whose title names the conditions it decides: those on the attribute its map
reads (the user, 2026-12-03).

**Alternatives**:
- Dropping the condition: a floating split would claim a fixed-rate end, its
  `Review` date.
- Ordering instead of filtering, as Products › Mortgages does now: the list's
  default order is by `Review`, floating rates first, so a page shows the
  soonest ends without keeping only them.

**Consequences**:
- Python: a field's conditional lines compile with their tests
  (`HexaViewOperator.fieldSource`, `listQuery`); `compileQuery` merges the
  parameters predicates fill.
- JavaScript: `ViewOperator.compileQuery` does the same from the table.
- Bundle: the query table's entries gain the filters their conditions add
  (`requires`).
- Refusals: `Session.Unfilterable` for the conditions above.
- Tests: spec-09's list view tests and their JavaScript conformance: a
  fixed-rate end's predicate adding `structure`, a query contradicting a
  condition giving an empty page without a request, two predicates on one
  parameter intersecting, literal lines alone. The consumer application: Products ›
  Mortgages keeping the fixed rates ending within 90 days, with
  [domain/decision:RangeFilters+040].

**Spec-09 changes**: "Key queries": "Source values" (tests of other
attributes, literal lines alone, plain lines under a test), the compiled
table's system-held row, a rule for parameters filled twice, and "What pages
may offer" (`requires`); "Correctness checks", List views.

Related: [domain/decision:PredicateReversal+039]
[domain/decision:RangeFilters+040] [domain/decision:RelatedRowFilters+041]

Sources: `docs/specs/spec-09-sessions.md#key-queries`,
`src/py/onto/integrations/hexa/views.py` (`fieldSource`, `compileQuery`),
`src/js/onto/views.js` (`compileQuery`); the integration project
`mortgage.map`,
`recorded.py` (`MORTGAGE_SPLIT_LIST`,
`LISTS`); the consumer application `MortgageSplitList.js`,
`MortgageApplicationList.js`; source CRM `MortgageStructureFilter.scala`,
`MortgageApplicationRepositorySlick.scala`
