# Data modeling guidelines

Would this model still be right if the data came from a different system,
a different country or a different product line?

Use that question to test each design choice. For example, adding a new use
for a phone number should not require a new attribute on `Person`. Rule 4.1
shows how to model the use as a value instead.

These rules are design defaults. A model can pass validation and still be
hard to extend. When a rule does not fit, document the reason in the project
and cite the rule number. Keep those numbers stable across revisions.

The principles apply to ontologies, relational schemas, API payloads and
document schemas. Examples use [Onto notation](../ref-onto-cheatsheet.md).
The [ontology specification](../../specs/spec-01-ontology.md) defines what
the language accepts.

1. [Naming](naming.md)
2. [Values and units](values.md)
3. [Vocabularies](vocabularies.md)
4. [Decomposition](decomposition.md)
5. [State, time and workflow](time-provenance.md)
6. [Facts, judgements and provenance](time-provenance.md#6-facts-judgements-and-provenance)
7. [Relations](relations.md)
8. [Domains and dependencies](domains.md)
9. [Source-system bias](source-bias.md)
10. [Review checklist](checklist.md)
