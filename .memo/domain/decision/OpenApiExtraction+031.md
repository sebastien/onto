---
identity: "onto:decision:openapi-extraction"
created: 2026-11-27T04:07:57.038951+00:00
updated: 2026-11-27T04:07:57.865202+00:00
code: DEC0031
title: Extraction from OpenAPI descriptions
status: accepted
date: 2026-11-27
---
# Extraction from OpenAPI descriptions

**Status**: accepted 2026-12-16. **Proposed**: 2026-11-27.

**Context**: spec-04 expects extraction to derive a source ontology, an
inventory and a default binding from the best evidence available, an OpenAPI
or JSON Schema description first ("Inventories", "Default bindings"), but
`onto inventory` reads sample documents only. The integration project derives
its source ontology from the CRM's two OpenAPI descriptions with a job of its
own. The job also writes an identity sidecar from each schema's stable
identifier (the Java class), so `onto diff` reports a change from a
class-derived name to a shorter name as a rename, not a removal and an
addition. Another job derives each binding's inventory.

**Decision**: extract from OpenAPI descriptions in Onto, producing a
source ontology, an inventory per response schema, and the `.ids` sidecar from
the schema's identifiers.

**Alternatives**: extraction in host jobs, as now.

**Boundary**: use explicit schema IDs or component keys and allow host
overrides. Stage drafts for review. The host owns naming conventions,
wire exceptions and any merge with curated declarations. A second
independent API is no longer a prerequisite.

Related: [domain/component:Cli] [domain/component:Declarations]

Sources: `docs/specs/spec-04-mapping.md#inventories`,
`docs/specs/spec-04-mapping.md#default-bindings`; integration project's OpenAPI
projection job and design notes.
