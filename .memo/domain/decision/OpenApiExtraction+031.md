---
identity: "onto:decision:openapi-extraction"
created: 2026-11-27T04:07:57.038951+00:00
updated: 2026-11-27T04:07:57.865202+00:00
code: DEC0031
title: Extraction from OpenAPI descriptions
status: proposed
date: 2026-11-27
---
# Extraction from OpenAPI descriptions

**Status**: proposed (not decided). **Date**: 2026-11-27.

**Context**: spec-04 expects extraction to derive a source ontology, an
inventory and a default binding from the best evidence available, an OpenAPI
or JSON Schema description first ("Inventories", "Default bindings"), but
`onto inventory` reads sample documents only. The integration project derives
its source ontology from the CRM's two OpenAPI descriptions with a job of its
own. The job also writes an identity sidecar from each schema's stable
identifier (the Java class), so `onto diff` reports a change from a
class-derived name to a shorter name as a rename, not a removal and an
addition. Another job derives each binding's inventory.

**Proposal**: extraction in onto from an OpenAPI or JSON Schema description: a
source ontology, an inventory per response schema, and the `.ids` sidecar from
the schema's identifiers. Not designed yet.

**Alternatives**: extraction in host jobs, as now.

**Open questions**: the integration project deferred this (2026-11-18) until a second
OpenAPI source appears: with one source, generic rules would be that API's
rules relabelled. Which naming and identifier rules generalise; how a curated
ontology and a regenerated projection coexist (the integration project stages the
projection and applies its diff by review, so that hand annotations survive).

Related: [domain/component:Cli] [domain/component:Declarations]

Sources: `docs/specs/spec-04-mapping.md#inventories`,
`docs/specs/spec-04-mapping.md#default-bindings`; integration project's OpenAPI
projection job and design notes.
