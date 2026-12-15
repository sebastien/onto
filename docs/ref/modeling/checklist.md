# 10. Review checklist

## [Naming](naming.md)
- [ ] Does every name mean one thing, with one type, everywhere?
- [ ] Does any name repeat its container, its type or its unit?
- [ ] Are boolean, date, instant, plural and label conventions uniform?

## [Values](values.md)
- [ ] Does every quantity carry its unit in the value?
- [ ] Are stocks and flows different types?
- [ ] Do ranges, partial dates and taxed amounts use types that preserve their meaning and precision?

## [Vocabularies](vocabularies.md)
- [ ] Does each vocabulary have one axis?
- [ ] Are there values that mean "missing"?
- [ ] Is each set either closed or open, or should it be a reference entity?

## [Decomposition](decomposition.md)
- [ ] Is there any attribute whose name contains a value of a vocabulary?
- [ ] Is every fact stored once, on the concept it is true of?
- [ ] Is anything stored that could be derived?
- [ ] Are there parallel concepts that share most attributes?
- [ ] Are variant-specific attributes in facets?

## [State and provenance](time-provenance.md)
- [ ] Is workflow state separate from the thing?
- [ ] Does each lifecycle have its own status vocabulary?
- [ ] Are there `Reported`, `Declared`, `Verified` or `Source` attributes?
- [ ] Are judgements scoped to their context?

## [Relations](relations.md) and [domains](domains.md)
- [ ] Is any relation declared against a long list of targets?
- [ ] Do dependencies between domains run in one direction with no cycle?
- [ ] Does any generic concept carry a specific domain's attributes?

## [Source-system bias](source-bias.md)
- [ ] Does any concept exist only because the source system has it?
- [ ] Would the model survive a change of system, country or product line?
