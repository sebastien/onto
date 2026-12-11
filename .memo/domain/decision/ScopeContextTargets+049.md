---
identity: "onto:decision:scope-context-targets"
created: 2026-12-15T00:49:19.694326+00:00
updated: 2026-12-15T00:49:19.988960+00:00
title: "A scope's ctx translates through the context type of its contextual target facets"
status: accepted
date: "2026-12-15"
code: DEC0049
---
# A scope's ctx translates through the context type of its contextual target facets

**Status**: accepted. **Date**: 2026-12-15.

**Context**: a scope's `{ctx=expr}` names the context of the contextual facets
its lines write. The expression yields a source reference, translated to a
target instance through the instance correspondence. When the source type had
several scope lines (`Scenario -> Scenario` and `Scenario -> ArchivedScenario`),
nothing chose among them, though the target facets accept only one context
type.

**Decision**: the context translates through the context type the scope's
contextual target facets require (spec-04, beside "a mapping may span several
files").
- The expected types are the `ctx` of each target facet the scope's lines
  write, skipping candidate lines unless the mapping enables them.
- When those types are compatible, the most specific one guides the
  translation; otherwise no type is preferred and translation proceeds as
  before.
- The resolver and the Hexa compiler use the same choice
  (`scopeContextTargets`).

**Alternatives**: none recorded.

Sources: `docs/specs/spec-04-mapping.md`, `tests/T06-006-hexa-contexts.py`
