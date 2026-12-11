---
identity: "onto:decision:source-operations"
created: 2026-12-08T18:27:32.299126+00:00
updated: 2026-12-08T18:28:03.867736+00:00
title: "Source operations: run spec-10 operations from changes in source terms, before reversal"
status: proposed
date: "2026-12-09"
code: DEC0047
---
# Source operations: run spec-10 operations from changes in source terms, before reversal

**Status**: proposed (not decided). **Date**: 2026-12-09.

**Context**: spec-10 (`domain/decision:Operations+030`) reaches an operation
only from a change set on target slots: reverse, plan, then run. Nothing of it
is implemented. A consumer needs the second half sooner than the first:
- **adviceos-crm** writes AdviceLink records from forms that edit the CRM's
  own concepts (needs analysis sections, households, policy covers), not
  AdviceOS facts. About forty of its integrations build request bodies, check
  responses and confirm writes by hand, because Onto cannot write.
- **adviceos-data** prototypes the second half outside Onto: field corrections
  compiled to Hexa reshapes from request body bindings (`client_update.py`),
  run by `recordUpdater` in JavaScript.
- **Reversal** is the larger half. It still refuses named, presence-selected
  and `into` scopes (`mapping/reversal.py`), which the AdviceLink mapping uses
  widely.
- **Writing documents** exists in Python (`integrations/hexa/writing.py`,
  spec-06 Writing), not in JavaScript.

**Proposal**: implement spec-10's operations, runs and results first, entered
from **source changes**, and defer reversal, planning from target change sets
and writability.

- **Entry point.** A host submits changes in the source ontology's terms:
  - the subject, by its source handle or its key;
  - for each changed source slot, its value and its seen value (`was`);
  - for a new instance, its slots and the operation that creates it;
  - optionally, the operation to run, and the arguments.

  This is spec-10 "Planning" from step 2 (Group) onward. Without a named
  operation, step 3 (Choose) applies as specified, and a slot no operation
  writes is `readonly`.
- **Implemented as specified.** Spec-10's Declaration, Checks, "Running an
  update", "Running a create or a delete", Results, dry runs, the bundle's
  operations with their body and response programs, the JavaScript port of
  `BindingWrite` with a read's response as originals, and Python–JavaScript
  conformance.
- **Refresh** as specified: the session drops its outputs for the subjects
  written.
- **Deferred to the rest of spec-10:** widened reversal, reversing target
  change sets, choosing source types for new target instances (`ambiguous`),
  and writability per target slot.
- **Spec change.** Spec-10 gains a section, "Changing source slots", for the
  entry point, and "Changing system-held slots" says it reverses into one.
  Spec-09 sessions expose the entry point beside `apply`.

**What the consumer needs of it.** The AdviceLink writes fit spec-10's
effects:
- a needs analysis section save is a full-record update (`/advice/cna/save`);
- adding or deleting a household is a create or a delete with a response
  binding;
- moving a client between households updates one slot of a membership;
- an advice outcome updates its status, with the reason as an argument.

Uploads stay out, as spec-10 defers files.

**Alternatives**:
- **Wait for the whole of spec-10.** Rejected for now: reversal gates every
  write, and consumers keep writing by hand meanwhile.
- **Keep the writes in the consumer** (`recordUpdater`, extended). Rejected:
  a second write runtime outside Onto, without `onto check`'s full-record
  check or conformance, replaced later anyway.

**Open questions**:
- whether the entry point belongs to sessions (spec-09) or to the hexa
  integration, for hosts without a session, such as a Worker forwarding
  edits;
- how a source change names a row of a nested scope (a household's client
  membership): by its source handle only, or also by its parent and key.

Related: [domain/decision:Operations+030], [domain/decision:Sessions+028],
[domain/decision:PredicateReversal+039]

Sources: `docs/specs/spec-10-operations.md`, `docs/specs/spec-06-hexa.md#writing`,
`TODO.md` (open work 10), adviceos-crm `docs/plan/plan-006-integration-mapping.md`
