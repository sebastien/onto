# Continue: onto implementation

## Where things are

- **Working rules** (conventions, constraints, workspace hygiene): learnings of
  the project agent, loaded with `memo agent wake` (see `AGENTS.md`).
- **Design knowledge**: the knowledge store `.memo/`. Start with
  `memo read domain/architecture:Onto`; decisions and their rationale are
  listed by `memo list decision:`; `usage/guide:Conventions` explains the store.
- **Specifications** (`docs/specs/`) are authoritative; `docs/doc-overview.md`
  introduces the concepts.
- This file holds **open work only**. Finished work is described by the specs
  and tests; the implementation notes up to 2026-11-26 are in git (`TODO.md`
  at commit `da01e2c`).

## Status (2026-11-28)

Implemented in Python: ontologies (spec-01), with the `Meta` domain and
semantic diff; observations (spec-02); bindings, mappings and function
libraries (spec-04); referential policies and registry resolution (spec-05); the hexa integration,
including rooted views (spec-06); and the CLI (spec-07). The JavaScript runtime
(`src/js/onto/`) executes bundles that Python compiles. The observation
store's core (spec-08: store files, appends, reads, the change feed and
indexes) runs in Python and in JavaScript, with an HTTP handler, a client and
a Cloudflare adapter; sessions (spec-09) plan and read page views and list
views over a system's list reads, and route changes, in Python and
JavaScript. Overlays (spec-03) and operations (spec-10) remain open.

## Open work

1. **Overlays** (spec-03) and `onto overlay`.
2. **CLI**: `onto formats update`, and re-running against a host store
   (spec-07 "Deferred").
3. **Declared response checks** for view reads, so that hosts need no code but
   their credentials (`domain/decision:DeclaredResponseChecks+021`).
4. **JavaScript beyond execution**, if still wanted: parsers, compilers,
   writing (`compileWrite`), re-running (`BindingRun`, `MappingRun`, approval),
   inventory fields and writing-format learning are Python-only.
5. **Small open questions**:
   - addressing a range's bounds (`Attr.Low`, `Attr.High`) in observations and
     mapping targets, for sources with separate columns;
   - `Meta/Field` records for structure fields (then `ItemField` could be a
     reference instead of a path), and whether `onto check` should flag stale
     `onto meta --decl` output;
   - describing a binary relation's participation counts (`L:R`) in `Meta`;
   - a value read both as a list position and as a field
     (`Binding.PathUnsupported`).
6. **Python 3.14**: run the suite on the minimum supported version; only 3.15
   is installed locally.
7. **Observation store** (spec-08), beyond its core, the change feed and
   indexes: remaining lifecycle transitions, redaction, purge, the reference index and
   erasure, in Python and JavaScript, with the Cloudflare adapter's scope
   objects (the feed's `purged` and lifecycle states wait for them); and the
   `Meta` checks in the JavaScript store's validation
   (`domain/decision:ObservationStore+026`).
8. **Sessions** (spec-09), beyond page views, list views over list reads with
   key queries on store-held fields, and changes (done in Python and
   JavaScript, `domain/decision:ListReads+038`): several sort fields; `more` for the next page
   of a population; notices; a population both a system and the store supply;
   and journaling the store's operations as hexa effects
   (`domain/decision:Sessions+028`).
9. **Operations** (spec-10): check host declarations from the CLI, widen
   reversal, derive target writability and route system-held session changes
   through source operations. Refresh session outputs after writes
   (`domain/decision:Operations+030`, `domain/decision:SourceOperations+047`).
10. **Extraction from OpenAPI** (spec-04 "Inventories"): a source ontology,
    inventories and the `.ids` sidecar from an OpenAPI description; wanted
    once a second OpenAPI source appears
    (`domain/decision:OpenApiExtraction+031`).
11. **Histories** (spec-09 History): newest-first log reads with `was`
    (spec-08), the `history` role in spec-06's catalogue, and `history` in
    sessions, in Python and JavaScript; after the AdviceOS read path's first
    milestone (`domain/decision:FactHistory+036`).
12. **List view filters and keys** (spec-09 "List views"), proposed for
    adviceos-crm's lists: list reads that provide keys
    (`domain/decision:ListReadKeys+042`), and combining repeated explicit predicates
    on the same parameter (`domain/decision:ConditionalLineFilters+043`).

## Elsewhere

- hexa: a runner for vocabulary examples; onto's `vocabularyConformance()`
  stands in until hexa has one.
