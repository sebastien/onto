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

1. **Histories** (spec-09 History): `history` in sessions and the history reads
   of spec-06's catalogue, in Python and JavaScript; after the first AdviceOS
   read milestone and newest-first log reads with `was` in `onto-storage`
   (`domain/decision:FactHistory+036`).
2. **Operations** (spec-10): general target reversal, target planning and
   derived target writability, so that system-held session changes go through
   source operations; this would replace the JavaScript-only `rootUpdates`
   (`domain/decision:Operations+030`, `domain/decision:SourceOperations+047`).
3. **Store migration**: move callers to `onto-storage`, then retire the
   embedded stores (`domain/decision:ObservationStore+026`).

## Elsewhere

- hexa: a runner for vocabulary examples; onto's `vocabularyConformance()`
  stands in until hexa has one.
