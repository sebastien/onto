---
identity: "onto:decision:composite-keys"
created: 2026-11-25T19:44:16.099091+00:00
updated: 2026-12-15T04:29:51.525357+00:00
title: "Composite keys: handles derived from several attributes"
status: accepted
date: 2026-12-15
code: DEC0022
---
# Composite keys: handles derived from several attributes

**Accepted 2026-12-15.**

Use `key=A+B` for an ordered primary key. Keep `key=A,B` for alternate
keys. A company number belongs to a register, and a contract number
belongs to a provider. Neither number identifies its subject on its own.

Encode typed parts separately before joining them so text containing a
separator cannot change the identity. A reference contributes its
canonical target handle. Resolve dependencies first and reject cycles.
Until all parts are known, retain the source-qualified identity.
Switching an existing policy requires an explicit re-keying migration.

Related: [domain/decision:ReferentialIdentities+002]

Sources: `docs/specs/spec-05-identities.md#composite-keys`,
`docs/specs/spec-06-hexa.md`, `TODO.md` at `da01e2c` ("Conditions,
unset values and set-valued maps", open items)
