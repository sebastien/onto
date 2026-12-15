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

## Open work

1. **Overlays** (spec-03) and `onto overlay`.
2. **CLI**: `onto formats update`, and re-running against a host store
   (spec-07 "Deferred").
3. **Ontology and Meta**:
   - address a range's bounds (`Attr.Low`, `Attr.High`) in observations and
     mapping targets, for sources with separate columns;
   - add `Meta/Field` records for structure fields, make `ItemField` a
     reference instead of a path, and have `onto check` flag stale
     `onto meta --decl` output;
   - represent a binary relation's participation counts (`L:R`) in `Meta`.
4. **Observation store** (spec-08), beyond its core, the change feed and
   indexes: remaining lifecycle transitions, scheduled destruction, redaction, the reference index and
   erasure, in Python and JavaScript, with the Cloudflare adapter's scope
   objects; and the
   `Meta` checks in the JavaScript store's validation
   (`domain/decision:ObservationStore+026`).
5. **Sessions** (spec-09): `more` for the next page
   of a population; notices; a population both a system and the store supply;
   and journaling the store's operations as hexa effects
   (`domain/decision:Sessions+028`).
6. **Operations** (spec-10): check host declarations from the CLI, widen
   reversal, derive target writability and route system-held session changes
   through source operations. Refresh session outputs after writes
   (`domain/decision:Operations+030`, `domain/decision:SourceOperations+047`).
7. **Histories** (spec-09 History): newest-first log reads with `was`
    (spec-08), the `history` role in spec-06's catalogue, and `history` in
    sessions, in Python and JavaScript; after the AdviceOS read path's first
    milestone (`domain/decision:FactHistory+036`).

## Elsewhere

- hexa: a runner for vocabulary examples; onto's `vocabularyConformance()`
  stands in until hexa has one.
