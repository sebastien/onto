---
identity: "onto:decision:view-key-providers"
created: 2026-12-04T21:29:34.396880+00:00
updated: 2026-12-04T21:29:35.185168+00:00
code: DEC0046
title: A view can take a key from several linked reads
status: accepted
date: "2026-12-05"
---
# A view can take a key from several linked reads

**Status**: accepted. **Date**: 2026-12-05.

**Context**: DEC0029 admits key discovery through links that a view follows
and through compositions. It rejected any view that admitted two providers
for the same key. A task can legitimately reach groups through both its
application and its policy, and a history view can reach an application's
own analysis as well as its clients' analyses.

**Decision**: Allow several providers of one key when each is admitted by its
`via` link under DEC0029. A consumer takes the union of successful discoveries,
each input once, in the wave after its last provider. Within a wave, reads
keep catalogue order. A provider without `via` remains exclusive because it
would supply keys to every view that reaches it. Cyclic dependencies are
refused when the operator builds the view.

**Alternatives**: Requiring a single provider forces callers to split a view
or lose one path's keys. Admitting all providers regardless of `via` would
read unrelated records. Choosing a provider by catalogue order would also
discard valid keys.

**Consequences**: Plans and bundles list all providers in a step's `requires`.
Older bundles still run; bundles with multiple providers need a runtime that
consumes all of them. The rules for which links admit discovery are unchanged.

Related: [domain/decision:Compositions+029]

Sources: `docs/specs/spec-06-hexa.md#rooted-retrieval`,
`docs/specs/spec-06-hexa.md#bundles-and-the-javascript-runtime`,
`tests/T06-025-hexa-part-links.py`
