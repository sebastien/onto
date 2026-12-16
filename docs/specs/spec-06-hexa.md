# Running bindings and mappings on hexa

How [bindings](spec-04-mapping.md#bindings) and
[mappings](spec-04-mapping.md#mappings) run as
[hexa](../../../hexa/docs/specs/spec-001-shape_pipelines.md) programs. spec-04
defines what they mean; this spec defines one way to execute them, by compiling
them into hexa shapes, selectors, templates, codecs and stages. hexa then
provides retrieval, effects, the journal and replay, failure policies and the run
ledger, identically in its JavaScript and Python language bindings.

hexa knows nothing about onto. Everything here is built from generic hexa
constructs: nested slot namespaces, enclosing captures, tolerant positions,
holes, nested derivations, parameterised codecs, examples and origins
([hexa spec-004](../../../hexa/docs/specs/spec-004-shape_pipelines_shapes.md),
[spec-005](../../../hexa/docs/specs/spec-005-shape_pipelines_stages.md)).

**Scope.** This version covers bindings in the reading direction (documents to
source observations, in the log form of
[spec-02](spec-02-observations.md#json-form)), with [formats](#formats) learning,
[coverage](#coverage) and [re-running](#re-running); [mappings](#mappings)
between ontologies, sharing re-running; and [writing](#writing): reversed mappings
and documents written by bindings. Contextual facets in mappings preserve and
translate their contexts; registry-backed identities use [IdentityResolve](#identityresolve).

## Terms

Both specs use some of the same words for different things:

| Word | In onto | In hexa |
| --- | --- | --- |
| Binding | Correspondence between document fields and a source ontology (`.bind`) | A language binding (JavaScript, Python) |
| Projection | A mapping from a curated ontology to an output ontology | A shape and a template read as one function |
| Codec | Not used (the learned spellings are [formats](spec-04-mapping.md#formats)) | A `parse`/`format` pair between a source format and a canonical value |
| Coverage | Static status of each element: `direct`, `transformed`, ... | Per-value status: `Supplied`, `NotSupplied`, ... |
| Gap | A value that could not be translated; the claim is omitted | An expected absence, reported in the ledger |

In this spec, "binding" means an onto binding unless it says "language binding".
The sections from [Correspondence](#correspondence) to the
[binding example](#binding-example) describe bindings; [Mappings](#mappings)
builds on them.

## Integration

### Rooted retrieval

`HexaViewOperator(mapper, mapping, reads, access)` discovers
[rooted views](spec-01-ontology.md#rooted-views) in `mapper.toOntology`.
It traces each selected population back through the mapping's typed source
references, then chooses for each obligation the first admitted read whose
bindings supply the source row, guards, value and qualifiers. The rows of a
population reached backwards (`<-`) are those of the read stating their link,
and the reads keyed as that one come first for their obligations: a read of
another key reads other rows, and failing, would hide these rows' facts.
That read is chosen first among the reads keyed by the parent population,
whose input corresponds to the parent's type: rows filed under a group come
from a read of the group (its timeline), and rows filed under a client from a
read of the client (their comment list), though each read also states links
to the other. A read of another key states the link only for the rows it
happens to read.
For a population reached forward (`->`), its fields, its filter evidence
and the forward links from it come first from the read stating its incoming
link, then from reads keyed by its own type. Other reads may bind different
rows of that type: an adviser's records can name other groups, while the
application's group has its own read.
A population's value filters (`where member=value`) narrow its rows, before
any read is chosen for them, to the source types a mapping line can give the
tested value: a literal gives its own value, a value map the values it maps to,
any other line any value. A type no line gives the member cannot pass, since
missing evidence never satisfies a filter. So notes filed as comments are not
taken from a read of logged meetings, whose types map to `Meeting` or `Email`,
whatever the catalogue order. A read's `selects` does not narrow the values.
A binding on a specialisation supplies the inherited source slots too. A line
reading through a [lookup](spec-04-mapping.md#lookups) also needs the rows it
looks up: the read must supply the looked-up type and the compared attributes
of both types. Onto submits the ordered proof obligations
for each projection up to its first static gap. Hexa's `SelectionRequest`
deduplicates their read steps and adds prerequisite reads before any I/O.
Reads and their input providers are shared across views.

The adapter configures `ViewRead(input, bindings, provides=None, request=None,
source=None, selects=None, via=None, checks=None, parameters={})` per step.
Both `input` and `provides` are `ViewInput(name, path, attr)` values, for
example `ViewInput("id", "Exchange/Issuer", "Id")`. Steps match on the full
source attribute, not `name`: a view may call this argument `issuerId`.
The operator checks `{key}` and the declared value type against the source
ontology, and checks the mapping's instance correspondence to the root before
exposing the view. Starting from that source key, `provides` determines the
reachable reads. Providers precede consumers; ties use catalogue order.

`via` names the link along which a read discovers the key it provides: a binary
relation of the target, spelled as a view spells a link
(`Exchange/Issuer.issues`), leading from the read's input to that key. For an
overloaded verb, the provided key's corresponding target types narrow the
link by endpoint. If more than one remains, qualify the link with the full
endpoint type, as in `Exchange/Issuer.issues: Exchange/Instrument`. A view
takes the key from such a read only when one of its populations is bound
through that relation, in either direction (or through its `context`, in by
one selected role and out by the other, as `through` does), or when the
relation is a composition ([`{part}`](spec-01-ontology.md#binary-shorthand)): a view reaches
what its populations reach and the parts and wholes of those, never what
another link leads to. Otherwise the read is still a step of the view, keyed
by its input, and provides nothing. A read without `via` provides its key to
every view. Several reads can provide the same key when each is admitted by
its `via` link. For example, a task's application and policy can each name a
group. The reads of the groups take all the keys the providers discover, each
once. A provider without `via` must be the only provider of its key in that
view. The operator rejects a view with competing providers in that case, or
with a cycle among its providers (DEC0046).

`selects` optionally declares a condition the read's rows of a source entity
type satisfy, e.g. `{"Exchange/Listing": "Venue:XNYS"}`. Tests can list
alternative values for a single-valued attribute or be joined by `&`. The
planner skips a read for a mapping candidate if its declared selection rules
out the candidate's condition. Reads of one binding requested by different keys
(notes filed under a client, or under a matter) then each serve the mapping
lines their rows satisfy, and with them their own populations.

`request` is the template of the read's HTTP request, the argument of hexa's
`RequestSend` ([hexa.http](../../../hexa/docs/specs/spec-005-shape_pipelines_stages.md#http-requests)):
`{method?, path, api?, query?, headers?, body?}`, the method `GET` by default.
`{name}`, the input's name, stands for the input value: in `path`, as one
percent-encoded segment (hexa's `p`; the path names no other placeholder); in
`query`, `headers` and `body`, a string `"{name}"` is the value itself (a JSON
number stays a number) and `{name}` within a longer string its text. `source`
spells the response's provenance token the same way; without it the token is
`api:path` (`path` without an API). The operator rejects a template it could
not fill.

```python
ViewRead(ViewInput("isin", "Exchange/Instrument", "Isin"), [names],
  request={"method": "POST", "path": "/instruments", "body": {"isin": "{isin}"}},
  source="instrument/{isin}")
```

`HexaViewOperator(mapper, mapping, reads, access, operations=None, lists=None, writes=None)` takes the
hexa host operations of every run: `RequestSend` (usually `http(base, ...)` from
`hexa.http`, with the host's credentials) and, optionally, `FailureClassify`. The
adapter `access` holds what only the source system knows:

- `rootHandle(input, value, targetType)` translates the source identity into a target handle;
- `fetch(step, value)` returns a `ViewDocument` with the response and its source;
  only reads without a `request` need it;
- `check(step, value, response)`, optional, checks a request's response
  `{request, status, data, source}` and returns the read's `ViewDocument`: that
  the response is the case asked for, the rows the view admits, and the
  collections (`emptyTypes`) and keys (`emptyInputs`) it shows empty. Without
  it, the document is `data` with the `source` token;
- `describe(step, value)`, optional, describes a read without performing it;
  by default, its request (its template while the value is still unknown);
- `discover(boundState, provides)`, optional, validates the bound response and
  returns the concrete key values for the next read; by default, the values of
  the `provides` attribute on the bound instances of its type, in claim order.

`ViewDocument.emptyInputs` names fully qualified source keys whose result is
known to be empty. `fetch` and `check` may raise `ViewReadError` with a
source-specific reason. No adapter method takes a view name.

**Declared response checks (DEC0021).** A `ViewRead` or `ListRead` with a
request may declare `checks`, carried unchanged in its bundle. For example:

```checks
{"id":"issuer.id","deleted":"deleted","collections":{"data.rows":{
  "deleted":"removed","emptyTypes":["Finance/Instrument"],"emptyInputs":["Exchange/Instrument.Isin"]
}}}
```

All checks are optional. Paths traverse object members separated by dots.
`id` is for a single record only: a missing or different key fails the
read with `IdentityMismatch`. A true `deleted` flag on the record fails
with `Deleted`. A collection must be an array of records; omit rows whose
own deletion flag is true. A flag may be absent or null; other non-boolean
flags and malformed collections fail with `UnreadableResponse`. When no
rows remain, add the declared `emptyTypes` and `emptyInputs` to the result.
Each read checks its own copy before the optional host `check` and binding.
Filtering does not change the endpoint's count of matching records.

A report or retrieval is one hexa run. A read with a `request` is a
`RequestSend(request)` effect; any other read is a `DocumentFetch(step, value)`
effect, which `fetch` answers (plain or `async`). Reads run in waves: a read
whose input is the seed is in the first wave, and a read of a discovered key is
in the wave after its last provider. A wave's effects are performed concurrently
(hexa's `parallel`, at most `maxConcurrency` at a time), each distinct request
once, even when several reads need its response, and a response is not
requested again later in the run. Each read of the wave is then checked, bound
(`BindingRead`) and discovered in plan order; the mapping's `MappingRead` stage
closes the run. Receipts, gaps and outcomes follow the plan, so the result does
not depend on the order in which effects complete.

- A failed effect is a `Failure.Effect`. `fetch`, or a host's `RequestSend`,
  raising `ViewReadError` fails with the code `ViewRead.<reason>` (declared on
  first use), any other error with `ViewRead.UnreadableResponse`; hexa's
  `RequestSend` fails with its `Request` codes. A `ViewReadError` from `check`,
  or a failure binding or discovering a response, makes the read unavailable
  too: with its reason, or `UnreadableResponse`.
- The report gives the read status `unavailable` and the gap `{step, input,
  reason, detail}`. The reason is a `ViewRead` code's name, another code's
  qualified name (`Request.NotFound`) or a `ViewReadError`'s reason. `detail`
  is the error's message, to help resolve the failure: a hexa failure's cause,
  spelled as the journal records it, or the error itself; it is absent when
  there is no message. The message may quote the source, so a report is for
  the host that made the read.
- Each unavailable read's outcome from `runReads` also holds its failure. The
  message of a failed effect is the failure's cause, so the run's journal
  keeps it as the failure's `detail`.
- `runReads`, `report` and `retrieve` take the run options `operations` (added
  to the operator's), `record` (a journal sink, which receives the effects'
  results and failures with their details), `replay` (a journal: the reads are
  answered from it, and no host operation is called), `signal` and `policy`
  (`retry`, `maxConcurrency`). A `ViewReadError` with `transient = True`, like
  a transient `Request` failure, is retried under a retry policy.
- Replaying the journal of a retrieval gives the same report or observations, in
  Python or JavaScript.

- `await operator.retrieve(view, seed, fields=None)` returns an **Onto
  `Observations`** document. Its claims are the selected leaves and the
  original link and filter witnesses for successful paths, deduplicated
  across fields. A link an association states
  ([Rooted views](spec-01-ontology.md#rooted-views)) is witnessed by both of
  its role claims, and a report names that association as `through` on the
  fact or path step, with `valid` set to the interval both role claims support
  if bounded. Retrieval keeps the original intervals, handles, source
  identities and qualifiers.
  Use `printObservationsCompact(target, result)` for `.obs` text grouped by
  entity or `printObservationsLog(target, result)` for the flat audit log.
  No proven leaves means a document with no claims.
- Explicit `fields` select projections by `population.member`. A type-based
  spelling such as `Instrument.Name` also works if it does not match a
  population selector and identifies exactly one projection.
- `plan(...)` returns diagnostic JSON `onto.view-plan/1` (root, selected
  paths, suppliers, steps, static gaps). `report(...)` executes the plan and
  returns `onto.view-report/1`, adding calls, population-labelled answers and
  coverage with the first unproved link. An empty or unavailable read is
  attributed to its input; it cannot hide facts for a sibling. A failed read
  is a diagnostic, never a negative fact in the observation document.

[Sessions](spec-09-sessions.md) extend rooted retrieval across the systems of
an observation store:

- **Plans and reports.**
  - Each field gains its `holder` and `writable`.
  - Store reads are steps with `kind: "store"`, and plans give each page's
    reads.
  - Each fact of a report gains its `holder`; a store-held fact also gains its
    `partition` and slot `version`.
- **Catalogue.** It gains list reads (`ListRead`), and a read may declare page
  parameters. A `ViewRead` supplying one paged population can give
  `parameters={"n": ListPage("number", first=0), "limit": ListPage("size")}`.
  Use both placeholders in the request query, headers or body. The size is
  the population hint capped by the declared size maximum. A full response
  offers a continuation; a short or empty page ends it.
  - `writes` declares source operations (`Operation`, [spec-10](spec-10-operations.md#declaration)):
    an effect, a subject, body bindings used for writing, a request template, a
    preparatory read, arguments, and for creates a response and a key.
- **Roots.** `rootHandle` may answer `null` when a root's handle is known only
  after reading.
- **Bundles.** A session's `onto.view-bundle/3` adds the store bundle, holders,
  list reads and list views ([Bundles and runtimes](spec-09-sessions.md#bundles-and-runtimes)).
  Version 3 also carries direct operations with body and response programs
  on views with or without a store. A standalone operation catalogue uses
  `onto.operation-bundle/1` ([spec-10](spec-10-operations.md#bundles-and-runtimes)).
- **Writing in JavaScript.** The JavaScript runtime runs the writing stages of
  [Writing documents](#writing-documents), reverse mappings and operations, so
  that sessions write in browsers and on servers.

### View reach

`operator.reach(input, depth=4)` gives what views seeded by a source key can
retrieve, before any view is written (`onto.view-reach/1`): the links worth
following and the fields worth projecting, for the people and agents who write
views. `input` is a `ViewInput`; with `many=True` it seeds list views, whose
first read is the list read of the key's rows, and reach refuses a key without
one. It is not a mapping scope's [reach](#reach).

- **Roots.** The target types the key corresponds to: each target of the scope
  lines for the key's type that `correspondenceTarget` resolves for it.
- **Path views.** Reach plans *path views*: rooted views seeded by `input`
  whose populations follow one chain of links from a root, as a view's lines
  bind them ([Rooted views](spec-01-ontology.md#rooted-views)). From a
  population of type `T`, it tries each link of `viewLinks(model, T)`: a binary
  verb either way, an association role either way and a reference attribute
  either way, each to its declared type or a type specialising it. A
  population's fields are `viewFields(model, T)`: its attributes other than
  references, the fields of its structured attributes, the bounds of its
  single ranges and the attributes of its facets, a contextual facet's aside.
  Both are in `onto.ontology.rooted`. A range with a bound supplied lists
  itself and that bound: selecting `Price` finds the bounds it has, each fact
  naming its `member`, so an open-ended range needs no other selection.
- **Listed.** A link is listed when its hop has a supplier in its path view's
  plan, and a field when its projection has one, each with the reads that
  supply it, in catalogue order. A path view the operator rejects lists
  nothing: one taking a key from a read without `via` and from another, for one.
  Only the catalogue's reads supply: a session's store reads are not planned.
- **Exploring.** Breadth first, at most `depth` links from a root. What a
  population reaches depends on its type, the source row types behind it, the
  supplier and direction of its incoming link, and the discovery links
  (`via`) followed to it: a population reached again with the same state is
  not explored again, since its links and fields would be the same. Only
  discovery links change the reads a view may take, so the other links from a
  population are planned together. Reach plans in memory and reads nothing.
- **Result.** `{format, input, roots, links, fields}`. A link is
  `{from, link, to, suppliers}`, its `link` as a view line writes it
  (`-> issues`, `<- Payer`); `fields` gives each type reached its supplied
  members and their suppliers. Types are written as plans write them, without
  the target's namespace.
- **Guarantee.** Each link and field listed is supplied in the plan of a path
  view. A view combining several paths can still be rejected, or plan a field
  through another read: reach guides authors, and a view's plan decides.

For the [mapping example](spec-04-mapping.md#example)'s feed read in two
steps, an issuer's holdings, which give its instruments without their class or
name, then each instrument's own record:

```python
ISIN = ViewInput("isin", "Exchange/Instrument", "Isin")
reads = {"Holdings": ViewRead(ViewInput("issuerId", "Exchange/Issuer", "Id"), [holdings], ISIN),
	"Instrument": ViewRead(ISIN, [details])}
operator.reach(ViewInput("issuerId", "Exchange/Issuer", "Id"), depth=1)
```

```json
{
  "format": "onto.view-reach/1",
  "input": {"name": "issuerId", "path": "Exchange/Issuer", "attr": "Id"},
  "roots": ["Company"],
  "links": [
    {"from": "Company", "link": "-> issues", "to": "Instrument", "suppliers": ["Holdings"]},
    {"from": "Company", "link": "<- Payer", "to": "Dividend", "suppliers": ["Holdings"]}
  ],
  "fields": {
    "Company": {"Code": ["Holdings"], "RegisteredName": ["Holdings"]},
    "Dividend": {"Amount": ["Holdings"], "PayableDate": ["Holdings"]},
    "Instrument": {"AssetClass": ["Instrument"], "Code": ["Holdings"], "Isin": ["Holdings"], "Name": ["Instrument"]}
  }
}
```

A bond's terms are not listed: the mapping writes them only for class `F`, and
no one read gives both the class and the terms.

### Binding and mapping operators

The integration lives in `src/py/onto/integrations/hexa/` and is optional:

- Nothing else in onto imports hexa. `import onto` works without hexa installed.
- `onto.integrations.hexa` imports the `hexa` package
  ([language binding](../../../hexa/docs/specs/spec-003-shape_pipelines_python.md))
  when it is first imported. Without it, that import raises
  `IntegrationUnavailable` (a subclass of `ImportError`) naming the missing package.
- The integration depends on hexa's public API only and declares its vocabulary
  (below) in a hexa vocabulary of its own. It never patches hexa.
- Bindings, mappings, function libraries and referentials must be parsed into
  their spec-04 and spec-05 models first; the integration reads those models (or
  their JSON forms) and never parses text itself.

```python
import asyncio
from hexa.runtime import run
from onto.integrations.hexa import HexaBindingOperator

ops = HexaBindingOperator(ontology, mode="lenient")
program = ops.compile(binding, formats=formats, inventory=inventory)
result = asyncio.run(run(env, program.stages.BindingRead, documents))
log, report = ops.result(program, result)
```

- `HexaBindingOperator(ontology, mode="strict")` holds the source ontology and the
  [mode](#modes), like onto's other operators. The functional forms are
  `bindingCompile(ontology, binding, formats=None, inventory=None,
  mode="strict")` and `bindingResult(ontology, program, result)`.
- `compile` takes a binding in its spec-04 model or JSON form, and optionally the
  binding's [formats file](spec-04-mapping.md#formats) and the document format's
  [inventory](spec-04-mapping.md#inventories). It returns a
  `BindingProgram` with `slots`, `shapes`, `templates`, `vocabulary` and `stages`,
   a frozen, program-local `StageNamespace`. Its stages carry names for traces
   without registering them process-wide, so programs can share scope names.
   Compiling never reads documents or executes functions.
   Compiling the same inputs twice gives programs whose hexa encodings are equal.
   Declared function transforms and codecs also retain program-local evaluators:
   compiling another program must not change an existing program's behavior.
   A function may be a codec in one program and a transform in another without
   a registry name collision.
- `documents` is a list of `{src, document}`: the provenance token and the parsed
  JSON value (or, for CSV, the list of row objects) of each document of the run.
  Hosts usually produce it with their own `Retrieve` stage, piped before
  `BindingRead`, so that documents come from journaled effects and records carry
  origins.
- `result` validates the output through `observationsFromJson` and returns the
  observations log and a `BindingReport`. An output that does not validate is a
  defect of the integration, never a data error.
- `formatsUpdate(previous, report)` (functional form `bindingFormatsUpdate`)
  returns the updated formats file and its changes ([Formats](#formats)).
- `program.stages.BindingRun` extends `BindingRead` with
  [re-running](#re-running) and returns an `Outcome` for the host to persist;
  `approve(outcome, token)` (functional form `bindingApprove`) produces the log
  of a pending outcome approved by a person.

Mappings have the same shape of API:

```python
from onto.integrations.hexa import HexaMappingOperator

ops = HexaMappingOperator(fromOntology, toOntology, referential=None, mode="strict")
program = ops.compile(mapping, libraries=[markets])
result = asyncio.run(run(env, program.stages.MappingRead, state))
log, report = ops.result(program, result)
```

- `compile` takes the mapping, the function libraries it uses and, through the
  operator, the referential its header names. It returns a `MappingProgram`.
  Functional forms: `mappingCompile`, `mappingResult`, `mappingApprove`.
- `state` is the reconciled input state (`reconcileObservations`), or its JSON
  form. `MappingRun` adds re-running and returns an `Outcome`.
- `compileWrite(binding, inventory=None, formats=None)` on the binding operator
  returns a `BindingWriteProgram` ([Writing](#writing)); its `BindingWrite` stage
  takes a state and returns `{documents, report}`.

### Layout

| Module | Contents |
| --- | --- |
| `__init__.py` | Lazy import of hexa, `IntegrationUnavailable`, public API |
| `model.py` | `BindingProgram`, `MappingProgram`, `BindingReport`, `MappingReport`, `ReportGap`, `Outcome` |
| `vocabulary.py` | The `Onto` constraints, codecs and transforms, with their examples |
| `compiler.py` | Ontology → slots; binding and mapping → selectors, shapes, templates; reach and line inputs |
| `unfold.py` | `HandlesResolve`, `InstancesUnfold`, metadata tables, conflict variants |
| `writing.py` | Reverse-mapping forms, fragments, `OriginalsRestore`, `DocumentMaterialize`, `DocumentFormatsDiscover` |
| `stages.py` | `DocumentRecordsCollect`, `DocumentFieldsDiscover`, `ClaimsEmit`, the stage namespace |
| `runs.py` | Previous output, stale slots, retractions, safeguards, approval |
| `operations.py` | `HexaBindingOperator`, `HexaMappingOperator` and their functional forms |
| `catalogue.py` | `ViewRead`, list reads, link resolution and each view's reachable read steps; `Operation` and `OperationCatalogue` (spec-10) |
| `views.py` | `HexaViewOperator`: planning, execution and rooted view reports |
| `correspondence.py` | `FieldCorrespondence`: the mapping lines writing a view's fields, and the reads that supply them |
| `listing.py` | `ListQueries`: list views' query tables and compiled queries (spec-09) |
| `reach.py` | `ViewReach`: what path views from a key could retrieve |
| `responses.py` | `ViewDocument`, `ViewReadError`, declared response checks, and failure reasons |
| `requests.py` | Read and operation request templates filled into `RequestSend` requests, and provenance tokens |
| `changes.py` | `SourceChange`: direct source changes through an operation's read, body, request and confirmation (spec-10) |
| `sessions.py` | `SessionViewOperator` and `Session`: store reads beside a system's, notices and changes ([spec-09](spec-09-sessions.md)) |
| `paging.py` | `SessionCache`: the outputs a session keeps; `PopulationPages`: the pages it holds of system-supplied populations (spec-09) |
| `host.py` | `checkHost`: compiles a host's JSON catalogue for `onto check --host` (spec-10) |
| `bundle.py` | `viewBundle` and `operationBundle`: compiled programs, model facts, resolved views and operations as JSON for the JavaScript runtime |

Tests follow the onto convention, `tests/T06-<n>-hexa-<name>.py`, and are skipped
when hexa is not installed. Each `Onto` vocabulary entry is also checked by
running its examples. Onto uses `vocabularyConformance()` until the Python
hexa binding supplies its own example runner.

### Bundles and the JavaScript runtime

Python compiles; other runtimes execute. `viewBundle(operator)` returns an
`onto.view-bundle/2` document holding everything a `HexaViewOperator` needs
after compiling. Version `/2` carries the permitted read steps for each rooted
view. Recompile `/1` bundles for the current runtime. Sessions extend this
contract in `/3`, not `/2`.

The `/2` bundle contains:

- `source` and `target`: the model facts that claim emission, reconciliation,
  unfolding and projection consult (lineage, attributes with cardinality,
  numeric identity, declared qualifiers and structures, facets, binary relations,
  `@use` aliases);
- `bindings` and `reads`: each read's binding programs (hexa encodings of their
  selectors, shapes, templates and slots, and the declared functions and value
  maps they call, a function with an `inverse` as a codec), deduplicated, and
  its `request` and `source` templates;
- `mapping`: the scope plans (reach, compiled lines, handle templates) and the
  declared functions and value maps their transforms call, with resolved
  signatures; library functions name their implementation, which the host supplies;
- `views`: each rooted view resolved to populations, hops and selections,
  with the reads it may take (`steps`, each with the reads providing its key)
  and the read supplying each obligation; `keyTypes` and `inputTargets`.

Bundles with more than one provider in a step's `requires` need a runtime
that reads all of them. Earlier runtimes read only the first provider. This
also applies to session bundles (`/3`).

Slots whose shapes depend on an ontology revision stay program-local, as in
Python; fixed-shape selector captures are declared process-wide. Function
transforms and codecs are program-local too, each program with its own
evaluator. The tree keys of an unfolded instance begin with `@`, because hexa
cannot encode an optional key that begins with `$`.

Member order is significant in a bundle, as in the Python objects it encodes:
template members order a record's claims, catalogue order breaks ties between
reads, relation order resolves a verb, and selection order orders a report.
Keep it when transforming a bundle (do not sort keys).

`bindingProgramJson(operator, program)` and `mappingProgramJson(mapper,
program, libraries=None)` export single programs. The JavaScript runtime loads
them with `loadBindingProgram(data, model, {implementations})` and
`loadMappingProgram(data, sourceModel, targetModel, {implementations})`.

The JavaScript runtime in `src/js/onto/` loads a bundle on the hexa JavaScript
binding. `ViewOperator(bundle, {access, implementations, operations})` has the
methods `plan`, `report`, `retrieve` and `runReads`, whose options are `now`,
`fetch` (overriding `access.fetch`), `operations`, `record`, `replay`, `signal`
and `policy`. Reads are the same effects as in Python, so a journal recorded in
either language replays in the other. In a browser, `operations` is typically
`http({base, fetch})` from `hexa/http.js`, with a `fetch` that adds the user's
credentials. The runtime does not parse or compile text,
write documents, re-run with approval or learn formats. It does not re-validate
logs through their text form, because Python checks the same programs on the
same inputs. Its output equals Python's: the same claims, gaps, reports and
`.obs` text (flat or compact). It omits only the inventory `fields` and learned
writing formats of a binding run.

`make test-js` checks this. `tests/conformance.py`, a pytest plugin enabled by
`ONTO_CONFORMANCE=<file>`, records each `BindingRead` and `MappingRead` run and
each view plan, report and retrieval that the Python suite makes. A record holds
the exported program or bundle, the input, every answer of the host (library
function calls, view identities and discoveries), the hexa journal of a report
or retrieval and Python's output. `tests/js/conformance.test.js` replays each
record on the JavaScript runtime and compares the outputs: a view reads from
the journal, which it must consume exactly. Each report and retrieval is also
run live, its `fetch` and `RequestSend` answering (or failing) as Python's host
did, and must record the same journal. One whose reads are requests is run
again through hexa's `http` against a local server that answers each request
as Python's did.

| Module | Contents |
| --- | --- |
| `index.js` | Public API |
| `views.js` | `ViewOperator`, planning through hexa's `SelectionRequest`, evidence walks and projection |
| `requests.js` | Read and operation request templates filled into `RequestSend` requests, and provenance tokens |
| `changes.js`, `writing.js` | `SourceOperator` for direct source changes (spec-10); request bodies written from body bindings, with originals |
| `sessions.js`, `paging.js` | `Session` and `SessionViewOperator` ([spec-09](spec-09-sessions.md)); the outputs a session keeps, and its pages |
| `stages.js` | Named stages, program functions and `ClaimsBuilder`, shared by binding and mapping runs |
| `binding.js`, `mapping.js` | Binding stages and claim emission; mapping unfold, variants and emission |
| `observations.js`, `print.js` | Merge and reconcile logs; `.obs` text |
| `vocabulary.js`, `functions.js`, `types.js` | The `Onto` vocabulary, built-ins with exact decimals, function value typing |
| `model.js`, `program.js`, `values.js` | Model facts, program-local registries, spec-02 value helpers |

## Correspondence

| spec-04 | hexa |
| --- | --- |
| Source ontology `Exchange` | Slot namespace `Exchange`, one nested namespace per type |
| Attribute `Instrument.Isin` | Slot `Exchange.Instrument.Isin` |
| Scope line `Type <- path` | A selector, a shape and a record template, run as `each(project(...))` |
| Body line `Attr <- expr` | A tolerant position in the shape and a key of the template |
| `^` | Enclosing capture blocks in the selector |
| `$` (document root), `@at` | A capture block opening the selector |
| Built-in function, `@fn`, `@map` | Registered derivation, or codec when it has an inverse |
| `date(x, "YYYYMMDD")`, `date(x, $format)` | `via DatePattern("YYYYMMDD")`, a union of `DatePattern` instances |
| Gap | A hole, reported in the ledger with its reason |
| Strict and lenient [run modes](spec-04-mapping.md#run-modes) | Item policies |
| Run | One `BindingRead` over a set of documents |

## Slots

`bindingCompile` declares two kinds of slots.

**Attribute slots** hold the values claims are made of. For every attribute of
the source ontology there is a slot named by the namespace, the type's path and
the attribute path of spec-02 claims (`p`): `Exchange.Dividend.Amount`,
`Exchange.Instrument.Bond.CouponRate`, `Exchange.Person.Name.Surname`. Since `p`
is unique within a type, so is the slot name.
Slot shapes are local to a compiled program: the same name can have a
different shape in another ontology revision without affecting either program.

An attribute slot's canonical value is the attribute's
[spec-02 JSON value](spec-02-observations.md#json-form), so captured values,
derivation results and claim values are the same data:

| Ontology type | Canonical shape |
| --- | --- |
| `Text` | `Text` |
| Closed vocabulary `A\|B` | `either("A", "B")` |
| Open vocabulary `A\|B\|...` | `Text` |
| `Integer` | `Decimal where Integral` |
| `Number`, `Amount`, `Percent`, numeric `Duration` | `Decimal` |
| `Duration` with an unknown unit | `Text where IsoDuration` |
| `Boolean` | `Bool` |
| `Date` | `DateTime where DateOnly` |
| `DateTime` | `DateTime where Timed` |
| Reference to `T` | `{ref: Text}` |
| Multi-valued attribute of `S` | `{set: [S], partial?: true}` |

- hexa `Decimal` is exponent-free. Every hexa decimal is a canonical spec-02
  number, and spec-02 compares numbers by value, so bindings never produce an
  exponent spelling.
- Structure attributes have one slot per field path; the structure has none.
- Qualifiers (`cur`, `unit`, `scale`) do not change the shape. Bindings read
  values as the source ontology describes them, so no qualifier conversion is
  involved.

**Field slots** hold source fields that are not claimed directly: arguments of
functions, the parts of `??`, `id`, `valid`, `ctx`, `when` and `deleted` paths, and
`^` paths. They live in the generated namespace
`Bind.<Type>.Fields`, named after the field path in PascalCase (`exDate` →
`Bind.Dividend.Fields.ExDate`, `bond.couponRate` →
`Bind.Instrument.Fields.BondCouponRate`); enclosing records add `Outer`,
`Outer2`, and so on for each `^`. Their canonical shape is `Any`. A value read
from a capture, or from inside a field read whole (`advice.created` where
`advice` is also read), goes through `Onto.Present`: JSON `null` is not
present (spec-04), as a record's own positions say by matching `Null` first. A
function
reads its arguments in the observations value encoding of its parameter types,
as spec-04 [typing](spec-04-mapping.md#typing) requires, and raises a gap when it
cannot.

`Bind.At` holds the document's `@at` value.

## Compiling a scope line

Each scope line compiles to one selector, one shape, one record template and one
pair of stages `<Type>RecordsSelect = select(Selector)` and
`<Type>RecordsProject = each(project(Shape, Template, {outer}), Policy)`. A type
with several scope lines gets one pair per line, numbered in normal-form order
(`Instrument1RecordsSelect`, ...).
`select(Selector)` here is shorthand for the level-by-level selection below.

### Selector

The scope path becomes a hexa selector: `.` and `[*]` become `/` and `/*`, and
`$[*]` (CSV rows) becomes `*`.

- Fields read through `^` are captured by a block after the enclosing record's
  segment: `instruments[*].dividends[*]` read with `^.isin` becomes
  `instruments/*/{isin?: $Bind.Dividend.Fields.Outer.Isin}/dividends/*`. Block keys
  are optional, so an enclosing record without the field still supplies its
  children; lines that need the field have a hole.
- `^` used as a whole reads the enclosing scope line's `id` inputs, so they are
  captured the same way.
- `@at <- expr` and `$`-rooted paths are captured by a block opening the selector:
   `{asOf?: $Bind.At}/instruments/*`.
- Nested selectors execute one list level at a time. A missing child path
  reports a gap below that parent, without discarding other parents' children.
  Child locations are joined to the parent's document-root location and retain
  enclosing captures and origins. The whole selector remains available in the
  program's encoding.
- Index steps (`a[0]`) are read by shapes, since hexa selectors have no index
  access (hexa spec-004 matches a fixed position with `Tuple` and `rest`). The
  selector stops before the first index step after a scope path's last `[*]`,
  and the rest of the path prefixes every path the scope's lines read:
  `rows[*][0]` selects `rows/*`, and `id` reads position 0's `id`.
- An index step followed by `[*]` is a selector level of its own, written `*`,
  that keeps only the occurrence at that position, by its location (as hexa
  spec-004 suggests): `groups[0].items[*]` selects `groups/*` then `items/*`
  below position 0 only, so the other groups' shapes say nothing. It is a record
  level for `^`. Writing places the records at that position, padding the list
  with `null`.
- A selected record that is JSON `null` is not present (spec-04), so it makes no
  instance and no gap. A missing path is still a gap below its parent.

### Shape

The shape is a loose struct of every path the scope's lines read, nested as in the
document, with every key optional. Each leaf is a **position**:

```text
key?: either(Null, tolerant(P))
P   = $Slot                 a direct read
    | $Slot via Codec       a read through a codec (below)
    | either(P1, P2, ...)   $format: the chosen format first, then the others seen
```

- `tolerant` makes a value that does not match, or does not parse, a hole for the
  lines that read it: their claims are omitted and a gap is reported, while the
  record's other claims are made. This is spec-04's "a value did not convert" gap.
- Positions read by index steps nest in a tuple instead of a struct:
  `Tuple(S0, ..., Sn, rest(Any))`, with `Any` at the positions no line reads, so
  further items are ignored. A list too short fails the tuple: a hole for the lines
  below it, or a gap for the record when the tuple is the record's
  (`rows[*][1]`). A value read both as a list position and as a field fails to
  compile with `Binding.PathUnsupported`. Field slots name a position `At<n>`
  (`[0].id` → `At0Id`), as they name `[*]` `All`.
- A JSON `null` matches the `Null` branch and binds nothing, so it says nothing.
  A line annotated `{null=absent}` or `{null=unknown}`, or a binding header with
  `null=`, instead compiles its position as
  `either($Bind.<Type>.Nulls.<Attr>, tolerant(P))`, a marker slot whose canonical
  shape is `Null`; the template turns it into `null` or `{unknown: true}`.
- The null branch is outside `tolerant` so a failed codec retains its own reason
  rather than being reduced to a union mismatch.
- A path read by several lines is one position. When the lines need different
  slots, the position captures the field slot and each line reads it through its
  own derivation.
- Paths and quoted field names keep their source spelling as struct keys.
- A body path through `[*]` nests a list in the shape and gathers the position
  below it: `a[*].b` becomes
  `a?: either(Null, tolerant([{b?: either(Null, gather(P)), ...}]))`, and
  `a[*].b[*]` nests another list around the gathered position. The slot is
  a collection slot. A missing `a` leaves it unbound (no claim); an empty `a`
  binds `[]`, the known-empty collection.

### Template

The record template produces one **record** per occurrence:

```text
{type, handle, at?, valid?, documentValid?, ctx?, deleted?, values: {Path: Value, ...},
 facets: {Facet: true, ...}, links: {verb: Value, ...},
 formats: {FieldPath: Format, ...}, source, origin?}
```

- `handle` is `Onto.Handle("<Type>", <id expression>)`, the spec-04 handle
  encoding. Its slot inputs are optional references, so an absent key reaches
  `Onto.Handle`, which raises `Binding.KeyMissing`; a key that failed to read keeps
  its own reason. Either way `handle` is a hole, and `ClaimsEmit` skips a record
  without a handle: its gap is already in the ledger.
- `values`, `facets` and `links` hold one key per body line. Absent and hole keys
  make no claim. Since hexa derivations cannot omit a key without reporting a
  hole, a derivation's expected absence uses the internal marker
  `{"absent": true}`, which `ClaimsEmit` drops without a gap. It never becomes
  an observation value.
- `Onto.Ref` results additionally carry an internal `type` alongside `ref`.
  `ClaimsEmit` uses it to type referenced-only handles and strips it before
  observation interchange; public reference values remain `{"ref": handle}`.
- `source` is `$Location` and `origin` is `$Origin?`. Both are value-free.
- `{when=condition}` wraps the line's value: `Onto.When(C, Value)`, which is
  absent when the condition fails. On a `[Facet]` line it wraps `true`. `C` is
  the [condition](spec-04-mapping.md#conditions) as a boolean: a test
  `path:value` is `Onto.TextEquals($F, "value")` and `path:A|B` is
  `Onto.TextIn($F, ["A", "B"])`, each holding for a collection one of whose
  members is listed; a path alone is `Onto.HasValue($F)`; `&` is
  `Onto.AllOf(...)` and `|` is `Onto.AnyOf(...)`.
- `deleted=condition` compiles to `deleted: C`.
- `{unset=V}` wraps the line's value, before its condition: `Onto.Unset(Value,
  "V")` is absent when the value's text is `V`'s (numbers as canonical decimals).
- `formats` has one key per field read with `$format`, the field's binding path
  (`instruments[*].dividends[*].payableDate`), holding
  `Onto.FormatName(parsed($S))`: the formats-file name of the pattern that parsed
  it. Format names are not source data.

### Expressions

| Expression | Position | Template value |
| --- | --- | --- |
| `path`, into an attribute | `$Exchange.T.Attr` with the type's read codec | `$Exchange.T.Attr?` |
| `f(path)`, `f` with an `inverse`, into an attribute | `$Exchange.T.Attr via F` | `$Exchange.T.Attr?` |
| Any other call | Field slots for its paths | `F(args...)`, nested |
| `x ?? y` | Field slots for both | `Onto.Coalesce(x, y)` |
| `a[*]`, `a[*].b`, into a multi-valued attribute | A collection slot, gathered | `Onto.Set($Bind.T.Fields.AB?)` |
| `ref(Type, expr)` | Field slots | `Onto.Ref("<Type>", expr)` |
| `^` | Enclosing `id` inputs | `Onto.Ref("<Enclosing type>", <enclosing id>)` |
| Literal | — | The literal, in its spec-02 encoding |
| `date(x, $format)`, `datetime(x, $format)` | A union of pattern codecs ([Formats](#formats)) | As for a codec read |

- **Read codecs** implement spec-04's rule that document scalars are read in the
  observations value encoding of the target type. Numeric types read through
  `DecimalText`, which accepts JSON numbers and decimal text; Integer uses
  `Onto.IntegerText`, whose canonical shape also guarantees `Integral`. Other types read
  directly, since their JSON and canonical forms coincide.
- **Functions with an inverse** compile to codecs so that the writing pass,
  when it is specified, reuses them. Built-in pairs map to codecs as follows:
  `date(a, format)` and `format` to hexa's `DatePattern(format)`; `number` and
  `text` to `DecimalText`; `date(a)` and `epoch` to `Onto.EpochDate`; `split`
  and `join` to `Onto.SplitText(sep)`. A declared `@fn` with an `inverse` compiles
  to a codec named by its path (`Markets.FrequencyFromInterval`), and an `@map`
  whose lines are all `exact` and one-to-one compiles to a table codec.
- **Other functions** compile to derivations of transforms with the same names:
  built-ins under `Onto` (`Onto.Concat`, `Onto.Trim`, ...), and library functions
  and maps under their paths, with `/` written `.`
  (`Markets.FrequencyFromInterval`). They follow the spec-04
  [contract](spec-04-mapping.md#contract-for-implementations), which is also the
  hexa transform contract: pure, values in spec-02 JSON encoding, failure as a
  gap with a reason.
- **Examples** of every `@fn` become hexa examples of its codec or derivation, so
  hexa's conformance run is spec-04's.
- A function applied to a collection where it expects a single value is applied
  to each member (spec-04). The compiled derivation does this, not hexa.

### Vocabulary

The integration declares its constraints, codecs and transforms under `Onto`, and
its codes under `Binding` and `Mapping`:

| Kind | Names |
| --- | --- |
| Constraints | `Integral`, `IsoDuration` |
| Codecs | `EpochDate`, `IntegerText`, `SplitText(Separator)`, `DateTimePattern(Pattern)`, `DecimalNumber`, `DecimalPlaces(Places)`, `Case(Case)` |
| Transforms | `Handle`, `SourceHandle`, `Ref`, `Correspond`, `Coalesce`, `When`, `WhenNone`, `TextEquals`, `TextIn`, `HasValue`, `AllOf`, `AnyOf`, `Unset`, `Valid`, `Read`, `Set`, `Field`, `Nullable`, `At`, `Given`, `Members`, `FormatName`, `QualifierConvert`, `ToInteger`, `ToVocabulary`, `HandleKey`, and the spec-04 built-in functions in PascalCase (`Concat`, `Trim`, `Multiply`, ...) |
| Codes | `Binding.KeyMissing`, `Binding.TypeMismatch`, `Binding.PathUnsupported`, `Binding.InputEmpty`, `Binding.SnapshotOlder`, `Binding.ParentMissing`; `Mapping.InputConflicting`, `Mapping.ReferenceUnmapped`, `Mapping.ReferenceAmbiguous`, `Mapping.NotIntegral`, `Mapping.ValueUnmapped`, `Mapping.KeyReference`, `Mapping.ContextUnsupported`, `Mapping.PolicyUnsupported` |

Each has examples. Built-in functions keep their spec-04 examples and add those
the table in spec-04 implies.

Auxiliary transforms read typed values (`Read`, `Set`), navigate captured fields
(`Field`), apply null policies (`Nullable`), validate timestamps (`At`), write
conditions only for present values (`Given`) and materialize collection members
(`Members`). Registered generic function prototypes are copied into program-local
transforms/codecs with their declared names, reason codes and evaluators.

## Run

```text
BindingRead: DocumentsRead → ClaimsEmit
DocumentsRead: each(DocumentRecordsCollect), with DocumentFieldsDiscover when an inventory is given
DocumentRecordsCollect: <Type>RecordsSelect → <Type>RecordsProject, for each scope line
```

| Stage | Input → output | Policy |
| --- | --- | --- |
| `<Type>RecordsSelect` | Document → `[Occurrence]` | A missing scope path is a gap |
| `<Type>RecordsProject` | `[Occurrence]` → `[Record]` | Holes per field; records per [mode](#modes) |
| `DocumentRecordsCollect` | `{src, document}` → `{src, records, gaps}` | Hand-written: runs every scope line, in normal-form order, inside `collect` |
| `DocumentFieldsDiscover` | `{src, document}` → `{src, fields}` | Hand-written, pure; only with an inventory |
| `DocumentsRead` | `[{src, document}]` → `[{src, records, gaps, fields?}]` | `Policy.Abort` |
| `ClaimsEmit` | `[{src, records, gaps, fields?}]` → `{log, stale, formats, fields?}` | Hand-written; yields `ClockRead` when no `@at` is given |
| `BindingRead` | `[{src, document}]` → `{value, ledger}` | `collect` |

- The environment needs the host operation `ClockRead() → DateTime`, used only
  when the binding has no `@at`, and, for `BindingRun`, `OutputPreviousRead` and
  `RetractionsPendingRead` ([Re-running](#re-running)), and for `BindingWrite`,
  `DocumentPreviousRead` ([Writing](#writing)). Retrieval operations are
  the host's own, in the stages it pipes before `BindingRead`.
- `DocumentRecordsCollect` wraps its scope lines in `collect`, so the gaps it
  returns are those of its own document: ledger locations are pointers into one
  document, and would be ambiguous across the run.
- `ClaimsEmit` returns the run's spec-02 log in JSON form as `log`, the
  [stale](#stale-slots) slots as `stale`, the format tallies as `formats`, and the
  observed fields as `fields`. In the log, `obs` names the source ontology with
  the binding's `scope`; each document's `src` becomes a source alias; each record's existence claim, values, facets and links follow in record
  order, with ordinals `n` assigned in that order. A deleted record produces the
   retraction `- h` instead.
- Ordinals identify source statements, not individual expanded claims.
  A facet claim shares the existence statement's `n` when their metadata
  (excluding `valid` and `ctx`) agrees. Otherwise it carries a new existence
  claim with the same `n` and non-contextual metadata as that facet statement:
  spec-02's `h[F]` also asserts existence. Facet applicability itself has no
  `valid`; a contextual facet's `ctx` never applies to existence.
- Metadata: `src` is the document's token, `at` the record's `at` or the run's
  time from the `ClockRead` effect (so replay reproduces it), `by` is
  `bind:<Namespace>` (`bind:<Namespace>/<name>` for a named binding), and `valid` comes from the record:
  `documentValid` (`@valid`) on every claim, except that the scope's own `valid`
  takes its place on the existence claim. A record's `ctx` is a
  default only for contextual facet applicability and value claims, never for
  existence or non-contextual claims (spec-02).
- Instances referenced through `ref` and not produced by any record are typed by
  `@type` declarations; they are [implicit](spec-02-observations.md#implicit-instances).

### Modes

| Failure | Strict | Lenient |
| --- | --- | --- |
| A field that does not match or convert (tolerant position, derivation gap) | Claim omitted, gap reported | Same |
| A record without a key | Record omitted, `Binding.KeyMissing` reported | Same |
| A scope occurrence that is not an object | `Binding.TypeMismatch`; the run aborts | Record omitted, gap reported |
| A missing scope path | Gap reported; no records | Same |

Strict runs use `each(..., Policy.Abort, {on: [Failure.Shape]})`, lenient runs
`Policy.Drop`. Both report gaps as warnings, as spec-04 requires.

### Report

`bindingResult` turns the hexa ledger and the `ClaimsEmit` output into a
`BindingReport` with `gaps`, `formats` ([Formats](#formats)) and, with an
inventory, `fields` ([Coverage](#coverage)). Each gap has the
target as an onto path (`Exchange/Dividend.PayableDate`, or the type for a
record), the handle when the record had one, the reason (a hexa or onto code:
`DatePattern.Invalid`, `Issue.Mismatch`, `Binding.KeyMissing`), the document's
`src`, the location in the document and, when known, the origin. The report never
contains source values.

The report keeps holes separate from absent fields. This is the distinction
spec-04 [removals](spec-04-mapping.md#removals-and-gaps) needs: a later run must
keep a claim whose input produced a gap, and retract one whose input is gone.

Transform reasons live under their transform (for example
`Onto.Handle.KeyMissing`). Report conversion maps recognized reason suffixes to
the declared `Binding.*` or `Mapping.*` codes; other codec/function reasons are
retained. The hexa ledger keeps the original transform reason.

## Formats

A field read with `$format` is read in any format the binding knows for it, and
each run counts the formats it saw, so the [formats file](spec-04-mapping.md#formats)
can be updated.

**Reading.** The position is a union of pattern codecs, in this order:

1. the field's chosen format;
2. the other formats seen for it, most frequent first, then by name;
3. the integration's candidate patterns not already listed, in a fixed order:
   `YYYY-MM-DD`, `YYYYMMDD`, `DD/MM/YYYY`, `MM/DD/YYYY`, `DD.MM.YYYY`, `YYYY/MM/DD`
   for dates, and the same followed by `Thh:mm:ss`, `Thh:mm:ssZ` and ` hh:mm:ss`
   for date-times.

Dates use hexa's `DatePattern`; date-times use `Onto.DateTimePattern`, which
adds `hh`, `mm`, `ss` and `Z` as in spec-04's `datetime`. hexa takes the first
matching branch, so an ambiguous value (`01/02/2026`) reads in the format
already chosen or seen. A source switching between ambiguous formats is therefore
detected only when its unambiguous values outnumber the values read in the
chosen format.

**Counting.** `ClaimsEmit` tallies the record `formats` keys, and `bindingResult`
reports them as `report.formats`: for each field path, the count of each format
in this run. Records skipped for lacking a handle still count; records dropped
as a whole by their item policy do not.

**Updating.** `ops.formatsUpdate(previous, report)` returns the new formats file
and its changes:

- each format's count is added to its `seen` count;
- the chosen format becomes the most frequent, unless the field is pinned;
- a change of chosen format is listed in `changes`, as spec-04
  [run modes](spec-04-mapping.md#run-modes) require: a strict host applies the
  new file only after approval; a lenient host applies it and reports the
  warnings.

Only date and date-time patterns are learned. The file's other formats
(`decimals:N`, `case`, `trim`, `sep`) describe how to write values, which belongs
to the writing pass; they are kept unchanged.

## Coverage

Coverage has two sides (spec-04 [coverage](spec-04-mapping.md#coverage)).

- **Static coverage** of the ontology and of the inventory needs no documents:
  onto computes it from the binding, the ontology and, when given, the inventory.
  It is not part of the integration.
- **Observed fields** need documents. When `compile` receives an `inventory`, the
  run adds the hand-written stage `DocumentFieldsDiscover`, which lists the field
  paths of each document in inventory syntax (`instruments[*].bond.couponRate`)
  and their JSON types. `report.fields` lists the fields seen but missing from the
  inventory, with the number of documents they occur in, and the inventory fields
  whose type differs from what was seen. Paths and types are not source data.

## Re-running

A run withdraws what the binding's previous run claimed for the same source and
no longer claims (spec-04 [re-running](spec-04-mapping.md#re-running)). This is
onto logic over observations, run as stages after `BindingRead`; hexa contributes
the effects, the journal and per-document gaps.

```text
BindingRun: BindingRead → OutputPreviousRetrieve → RetractionsCompose
            → RetractionsAdmit → OutcomeMaterialize
```

| Stage | Input → output | Policy |
| --- | --- | --- |
| `OutputPreviousRetrieve` | Run → run with `previous` per source | Yields `OutputPreviousRead` and `RetractionsPendingRead` |
| `RetractionsCompose` | Run → run with `claims` and `retractions` | Pure (`lift`); [safeguards](#safeguards) raise |
| `RetractionsAdmit` | Run → `{admitted, held}` | Ceiling and confirmation |
| `OutcomeMaterialize` | → `Outcome` | Pure (`lift`) |

### Previous output

`documents` items may carry `replaces`, the `src` token of the snapshot they
supersede (spec-04 snapshots with one token per date). Pages sharing a `src`
are compared together as one partition and must agree on which source they
replace. For each source partition,
`OutputPreviousRead({by, src})` returns the previous output: the log of claims
and retractions with that `by` and `src` (or `replaces`), or `null` when there is
none. The integration reconciles it with `reconcileObservations` into the
previous state. `RetractionsPendingRead({by, src})` returns the retractions
held by earlier runs and not yet approved or lapsed, each with its count of
confirming runs.

Both are host operations: the host owns the store. Through the journal, a
replayed run sees the same previous output.

### Stale slots

A slot is **stale** when its input produced a gap rather than disappearing.
`ClaimsEmit` derives stale slots from each document's gaps, matching ledger
`source` to record `source`:

- a gap at template path `values.<Attr>`, `facets.<Facet>` or `links.<verb>`
  makes that slot of the record's handle stale;
- a gap at `handle` leaves the instance unidentified. No instance of that scope
  type is retracted by this run for that document, since the missing one cannot be
  told apart; unmatched instances keep their slots, and slot retractions of
  identified instances proceed.
- a failed or conflicting mapping `present=` selector leaves the target
  declaration and its slots stale. A successfully evaluated false selector
  instead means that target was not produced.

Stale slots are never retracted; the report lists them with their reasons, as
spec-04 [removals](spec-04-mapping.md#removals-and-gaps) requires.

### Composing

`RetractionsCompose` compares, per source, the run's output with the previous
state, by slot: subject, attribute path, facet or relation, and context.

- **Changed or new values** are claimed. A claim equal to the previous state's
  claim for its slot (value and metadata other than `at`) is left out, so a run
  over unchanged input produces nothing new.
- **Absent slots** get a retraction with the run's `src`, `by` and `at`, as
  spec-04 lists them (`- h.Attr`, `- h[F]`, `- s verb o`, `- h`), with
  `{of=<replaced token>}` when the document `replaces` one. Completeness limits
  them: `complete=document` retracts slots and instances, `record` only slots of
  instances present in the run, `none` nothing.
- **Deleted records** (`deleted=path:value`) produce `- h` whatever `complete`
  says.
- Stale slots and unidentified instances are excluded.

### Safeguards

| Condition | Strict | Lenient |
| --- | --- | --- |
| `complete=document` and no record in the run | `Failure.Contract` `Binding.InputEmpty` | No retractions; warning |
| A document's `at` earlier than its previous output's | `Failure.Contract` `Binding.SnapshotOlder` | Only claims the previous output lacks; no retractions; warning |
| Retractions over the `retract` ceiling | Held; the run is pending | Held; claims are written |
| A chosen format changes ([Formats](#formats)) | The run is pending | Applied; warning |

The ceiling compares a source's retractions with the number of slots in its
previous state; a source without previous output has no ceiling.

### Approval

`RetractionsAdmit` splits retractions into admitted and held:

- In lenient mode, a held retraction that was pending from earlier runs and is
  computed again gains one confirmation. Once it has `confirm` confirmations
  (default `1`), it is admitted with `approved=confirm:<n>` and its original
  `src`, `by` and `at`. Pending retractions this run does not compute again lapse.
- Retractions approved by a person are applied by the host, outside a run, with
  `approved=<token>`; `ops.approve(outcome, token)` produces that log.

### Outcome

`OutcomeMaterialize` returns the `Outcome`, which the host persists:

```text
{status: Applied | Pending, log, held, lapsed, report}
```

- `Applied`: append `log` (claims and admitted retractions) to the store, and
  record `held` as pending.
- `Pending` (strict only): write nothing; `log` and `held` wait for a person's
  approval, after which the host appends both. A strict run is all or nothing.
- `lapsed` lists pending retractions to discard.
- `report` is the `BindingReport`, extended with stale slots, held, confirmed and
  lapsed retractions, and the safeguards that applied.

## Binding example

The `Dividend` scope line of spec-04's `exchange.bind`:

```text
Dividend <- instruments[*].dividends[*] {id=concat(^.isin, "/", exDate), valid=exDate}
  Amount <- amount
  Currency <- currency
  Instrument <- ^
  PayableDate <- date(payableDate, "YYYYMMDD")
  TaxCredit <- taxCredit
```

compiles to:

```text
DividendRecordsSelect = select(instruments/*/{isin?: $Bind.Dividend.Fields.Outer.Isin}/dividends/*)

DividendRow = {exDate?:      either(Null, tolerant($Bind.Dividend.Fields.ExDate)),
               amount?:      either(Null, tolerant($Exchange.Dividend.Amount via DecimalText)),
               currency?:    either(Null, tolerant($Exchange.Dividend.Currency)),
               payableDate?: either(Null, tolerant($Exchange.Dividend.PayableDate via DatePattern("YYYYMMDD"))),
               taxCredit?:   either(Null, tolerant($Exchange.Dividend.TaxCredit via DecimalText)), ...}

DividendRecord = {type: "Exchange/Dividend",
                  handle: Onto.Handle("Dividend", Onto.Concat(Onto.Present($Bind.Dividend.Fields.Outer.Isin?), "/",
                                                              $Bind.Dividend.Fields.ExDate?)),
                  valid: Onto.Valid($Bind.Dividend.Fields.ExDate?),
                  values: {Amount: $Exchange.Dividend.Amount?,
                           Currency: $Exchange.Dividend.Currency?,
                           Instrument: Onto.Ref("Instrument", Onto.Present($Bind.Dividend.Fields.Outer.Isin?)),
                           PayableDate: $Exchange.Dividend.PayableDate?,
                           TaxCredit: $Exchange.Dividend.TaxCredit?},
                  facets: {}, links: {}, formats: {},
                  source: $Location, origin: $Origin?}

DividendRecordsProject = each(project(DividendRow, DividendRecord, {outer: [Bind.Dividend.Fields.Outer.Isin]}),
                              Policy.Drop)    // lenient
```

For the feed of spec-04, the dividend of `US0000000001` gives the record:

```json
{"type": "Exchange/Dividend", "handle": "Dividend_US0000000001_2F2026_2D09_2D01",
 "valid": "2026-09-01",
 "values": {"Amount": "0.42", "Currency": "USD", "Instrument": {"ref": "Instrument_US0000000001"},
            "PayableDate": "2026-09-15", "TaxCredit": "0.05"},
 "facets": {}, "links": {}, "formats": {},
 "source": "/instruments/0/dividends/0"}
```

A `payableDate` of `"2026-02-30"` would leave out `PayableDate` only, and report
`DatePattern.Invalid` at `Exchange/Dividend.PayableDate` for that handle.

## Mappings

A [mapping](spec-04-mapping.md#mappings) reads a reconciled state, which is a
graph, and hexa projects trees. The integration therefore **unfolds** each scope
instance into a tree holding exactly what the mapping's lines read, projects it
with hexa as for bindings, and computes claim metadata itself.

```text
MappingRead: HandlesResolve → InstancesUnfold → <S><T>RecordsProject → <S><T>VariantsProject
             → ClaimsEmit
MappingRun:  MappingRead → (the re-running stages of bindings)
```

Each scope has a program ID used by its stages and by references to the scope.
The default spelling is `<S><T>` with the short type names, plus `_Name` for a
named scope. If those spellings collide in a program, the ID also encodes the
full source and target paths and the scope name. Claim handles are unchanged.

This version supports contextual facets, scalar and composite key policies with optional `from=Ns`,
and mappings without a referential (source-qualified handles). Minted handles and
alternate keys require a host [IdentityResolve](#identityresolve) operation.
For a composite key, project each part separately. Resolve references
through the corresponding target scope before deriving the dependent
handle. A source-qualified fallback is never a canonical provider key.
The key dependency order affects handle resolution only and preserves
the order of emitted records. See [composite keys](spec-05-identities.md#composite-keys).
No new hexa construct is needed: unfolding, metadata
and fan-out are onto code around ordinary projections.

### IdentityResolve

During HandlesResolve, each selected row of a minted or alternate-key
policy asks the host for a handle. A read with no such policies requires
no extra host operation. Skip inactive rows. For a reference with no
existence claim, look up existing registrations without allocating.

The request names the `namespace` of the referential, policy `type`,
source-qualified `source` handle, optional derived `primary` handle,
`minted` flag, known scalar `keys` by alternate attribute and `lookupOnly`.
Apply the [spec-05 precedence](spec-05-identities.md#producing-handles).
Return `handle` and whether a new source `alias` was registered.
Report conflicting matches as `conflict` without allocating or registering
any part of that row. Omit that row, report an identity conflict, and
hold a strict run for approval. Existing registrations remain in force.
Return the source handle when no match and no allocation apply.

A host opens one isolated draft per run, seeded by the registry and the
retained high-water marks. A new minted type starts with an explicit zero.
When accepting the log, atomically publish its draft and counters against
the snapshot version used for the run. If the version changed, discard
the draft and re-run. Failed, dry and pending runs publish nothing.
Replaying a journal consumes recorded answers without allocating.
Emit each new alias once as a spec-02 identity link at the run time with
`by=ref:<namespace>`. Registration is scoped to a referential.

A Python host can use `IdentityResolver.fromLog(ontology, ref, log)`
with the complete retained history, or `IdentityResolver(ref, registry,
highWater)` for a snapshot with durable counters. A draft's `snapshot()`
is a provisional index. Rebuild from the accepted log after withdrawals or
replacements so that retired key claims leave the index.

A mapping re-run reports `implicitCounts` by type and `implicitWarnings`
with the handle, type, earliest surviving reference time and configured
age. Apply years and months first, clamping to the destination month's
last day. Then add weeks, days and elapsed time. The exact limit does
not warn. Use the nearest type setting, otherwise the operator's
`implicitAge` (default `P7D`).

### Reach

When the mapping is compiled, each scope `S -> T` gets its **reach**: every path
its lines read, including `when`, `ctx`, `valid` and `src` paths, the key lines of
`T`'s policy, and the `$` metadata. Paths through references extend the reach into
the referenced type. The reach is finite even when references form cycles, since
it is the union of finitely many paths.

Each line also gets its **inputs**: the claims along every path it reads,
including those of `when`. A path's last claim is its **source input**. The line's
source input is that of its `{src=Path}`, or else of its first path.

### Unfolding

`InstancesUnfold` turns each instance of `S` (and of its specialisations) in the
state into a tree:

```text
{@handle, @type, @scope, @target, @self?, @valid?, @at, @src, Attr: Value, ...}
```

- `@handle` and `@type` are the instance's; `@scope` is the state's `@scope`;
  `@target` is the handle of its target instance for this scope ([Handles](#handles));
  `@self`, present when a line reads `$`, is the instance as a reference
  (`{ref, target, targets?}`); `@valid`, `@at` and `@src` come from its existence
  claim, `@src` as the provenance token. Root keys begin with `@`, never `$`:
  hexa cannot encode an optional key that begins with `$`.
- Keys are attribute paths as in spec-02 claims (`p`, e.g. `Bond.CouponRate`),
  binary relations by verb, and the roles of an n-ary relation instance by role
  name. Only keys in the reach are present.
- Values are [spec-02 JSON values](spec-02-observations.md#json-form), including
  `null` and `{"unknown": true}`.
- A reference becomes `{ref, target?, of?}`: `target` is the handle that the
  instance correspondence gives the referenced instance, when its type has a `->`
  line, and `of` is the referenced instance's tree, limited to the reach. A
  multi-valued attribute or relation is `{set: [...], partial?}` of such values.
- A slot holding conflicting claims is left out of the tree and its pointer listed
  in the occurrence's `conflicts`.

Alongside the tree, the unfold builds a **metadata table** from tree pointers to
the metadata of the claim each value came from: `{src, at, valid?, conf?}`, with
`src` as the provenance token. A conflicting slot's pointer maps to the list of
its claims, each with its value and metadata.

Occurrences are `{tree, meta, conflicts}`, listed per scope in handle order.
Unfolding is pure; it runs as a `lift` stage.

### Contextual mappings

An attribute slot includes its context. Claims at the same attribute path in
different contexts are never merged or treated as a conflict with one another.

- Global lines run once per instance. Lines reading contextual attributes run
  once per source context found along their finite read paths, including through
  references. Global values are available in each occurrence; contextual values
  must match that occurrence's context handle. There is no cross-context
  Cartesian product or fallback to another context.
- Context occurrences are ordered by source context handle after the global
  occurrence. Their locations add `/contexts/<escaped handle>` to the instance
  location. Only the lines active for that occurrence emit claims or gaps.
  A contextual scope condition or scope metadata expression is evaluated per
  context, with its scope lines; identical existence claims are emitted once.
- A contextual target inherits the source context, translated through the
  instance correspondence. Scope `{ctx=expr}` replaces it with the translated
  reference returned by `expr`. A conflict in that expression is a gap, even
  when coalescing could otherwise return a different context.
- Only contextual facet applicability and attribute claims carry `ctx`.
  Existence and non-contextual claims never do. Referenced-only context handles
  retain their target type without an invented existence claim.
- An unavailable context correspondence is `Mapping.ReferenceUnmapped`, never
  permission to emit an uncontextual claim. Conflict variants remain within
  their occurrence's context; failed variants report gaps like main projections.
- Stale slots retain both their output context and the source input's provenance.
  Re-running may therefore keep a stale slot in one context while retracting a
  missing slot in another. If a failed context translation leaves the old output
  context unknown, retention is conservative across that target slot's contexts.
  A conflicting scope condition also protects the instance's existence.
  Context types needed by retractions survive even after disappearing from input.

### Handles

`HandlesResolve` gives every scope instance its target handle before unfolding,
since references need the targets of the instances they point to.

- Minted and alternate-key policies use [IdentityResolve](#identityresolve).
  A source restriction limits primary derivation only. Other sources can
  still match a registered alternate key or source alias.
- When `T`'s policy derives the handle from a key `A` (with `from`, only when
  the mapping's `From` is that namespace), the handle template is
  `Onto.KeyedHandle("<T>", <expression of the line assigning A>, $Map.Root.Scope,
  $Map.Root.Handle, "<S>")`, projected over a first unfold limited to the paths
  that line reads. An instance without a value for `A` keeps its
  source-qualified handle (spec-05 [Producing handles](spec-05-identities.md#producing-handles),
  step 4): it is not a gap.
- For a composite key use the [ordered parts](spec-05-identities.md#composite-keys)
  after resolving its dependencies. Missing parts use the source-qualified fallback.
- Otherwise the handle is source-qualified:
  `Onto.SourceHandle("<T>", $Map.Root.Scope, $Map.Root.Handle, "<S>")`, which
  encodes `<scope>/<S>/<key>` with the source type and the source handle's key, as spec-04 specifies.
- A scalar key line whose expression reads a reference's target cannot be resolved
  before the targets exist: it fails to compile with `Mapping.KeyReference`.
- Multiple active assignments to a referential key fail to compile with
  `Mapping.PolicyUnsupported`, even when their conditions are exclusive.
- An instance whose handle is a hole gets no target. It produces nothing, and
  references to it are gaps (`Mapping.ReferenceUnmapped`).

The pairs of source and target handles are the instance correspondence. They are
reported with the run, and used by the unfold for `@target` and `target`.

A source type with several scope lines (spec-04 Instances) has one target per
line: the unfold keeps them by target type, gives each scope's tree the `@target`
of its own type, and adds `targets: {<T>: handle}` to references to such an
instance. A line receiving one compiles `Onto.CorrespondAs(value, "<T>")`, `<T>`
being the target type the receiver accepts, chosen at compile time; other
references keep `Onto.Correspond`. The reported correspondence keeps the first
scope's target.

### Compiling a scope

A scope compiles as a binding scope line does, over trees instead of documents:

- Attribute slots come from the `From` ontology. Their canonical shape adds
  `Null` and `{unknown: true}` to the type's shape, since state values may be
  either. Positions are `tolerant(P)`; there is no read codec, since state values
  are already canonical. Reference positions capture their `{ref, target}` value
  into a field slot.
- Every call compiles to a derivation, including functions with an inverse:
  in a mapping a conversion changes the type, so its result never fits the
  source attribute's slot. Built-in functions are the `Onto` transforms (`date`
  is `Onto.Date`); `@fn`, `@map` and library functions are transforms under their
  names. Reversal will use the inverse pairs, not the compiled codecs.
- `?` and `null` arguments make an `Onto` transform return `?` or `null`
  (`null` when both occur), except for functions declared `{nulls}`, which receive
  them. Bindings never pass them, so the same transforms serve both.
- Typing conversions from spec-04 [typing](spec-04-mapping.md#typing) become
  transforms when a check at compile time does not suffice:
  `Onto.QualifierConvert(x, From, To)` for `scale` and `unit`, with the qualifiers
  as literal objects; `Onto.ToInteger(x)` for Number to Integer
  (`Mapping.NotIntegral`); `Onto.ToVocabulary(x, [Values])` for Text to a
  vocabulary (`Mapping.ValueUnmapped`). Reference translation is
  `Onto.Correspond(r)`, which returns `{ref: target}`, or raises
  `Mapping.ReferenceUnmapped` when the reference has no target.
- The record's `handle` is `$Map.Root.Target`, captured from `@target`. Root
  keys starting with `$` are written `$$` in hexa's JSON encoding.
- Scope `{when}` is evaluated by `InstancesUnfold`: instances whose condition
  fails are not unfolded, and a conflicting condition is a gap
  (`Mapping.InputConflicting`) for the instance. Scope `{valid}` and `{ctx}` give
  the record's `valid` and `ctx`.
- Lines marked `candidate` compile only with `candidates=true`. A line reading
  outside the mapping's `view` is a compile error, as spec-04 requires.

### Conflicts

spec-04: a conflicting input fans out into one claim per value when it is the
line's source input; any other conflicting input, including a `when` path, makes
the line a gap.

- The main projection sees no conflicting value. `ClaimsEmit` drops every line
  whose inputs include a conflicting pointer and reports `Mapping.InputConflicting`
  for it. It does so even when the line produced a value, so that `x ?? y` never
  falls through to `y` because `x` was in conflict.
- `<S><T>VariantsProject` fans out. For each conflicting pointer that is the
  source input of some lines, and each of its claims, it projects a copy of the
  tree holding that claim's value, through a template limited to those lines.
  Lines in a variant with another conflicting input are still dropped as gaps.
- Each variant claim takes its metadata from its own value's claim, so the
  conflict is kept, with one claim per source, as spec-04 requires.

### Claims and metadata

`ClaimsEmit` turns records into claims as for bindings. Metadata follows spec-04
[claims and metadata](spec-04-mapping.md#claims-and-metadata), computed from each
line's inputs in the metadata table:

- `src`: the inputs' source when they share one; otherwise the source of the
  line's source input, with the other sources reported as mixed provenance.
  An unattributed source stays unattributed and has no previous-output
  partition to compare or retract.
- `valid`: the intersection of the inputs' `valid`; `conf`: the lowest.
- `at`: the run's time from `ClockRead`; `by`: `map:<From>-><To>`.
- A line without inputs (a literal) takes the metadata of the scope instance's
  existence claim, as does the existence claim of the target instance, whose
  `valid` is the source's unless the scope sets one.
- A `links` key holding an inverse verb (`issuedBy`) is claimed with the
  ontology's forward verb and swapped endpoints.

### Modes and report

Inputs are validated state, so no input element is unknown and both modes treat
gaps alike: the claim is omitted and the gap reported. Modes matter for
re-running and approval, which mappings share with bindings, with the input
complete by construction (`complete=document`). The `MappingReport` lists gaps by
target path, mixed provenance, the instance correspondence and, after re-running,
stale slots and held retractions.

### Mapping example

The `Instrument -> Instrument` scope of spec-04's `exchange-finance.map`, with the
referential `MarketIds` (`F/Instrument key=Isin`, `F/Company key=Code
from=Exchange`). `HandlesResolve` gives `Issuer_C_2D17` the target `Company_ACME`
and `Instrument_US0000000019` the target `Instrument_US0000000019`. The unfolded
tree of the bond, and its metadata table (all claims from the feed, source alias
`f`):

```json
{"@handle": "Instrument_US0000000019", "@type": "Exchange/Instrument", "@scope": "Exchange",
 "@target": "Instrument_US0000000019", "@at": "2026-11-10", "@src": "feed:instruments/2026-11-10",
 "Class": "F", "Code": "ACM30", "CouponRate": "0.0525", "Isin": "US0000000019",
 "MaturityDate": "1907712000", "Name": "Acme 5.25% 2030", "PaymentInterval": "6",
 "Issuer": {"ref": "Issuer_C_2D17", "target": "Company_ACME"}}
```

```json
{"/Class": {"src": "feed:instruments/2026-11-10", "at": "2026-11-10"}, "/Code": {...}, ...}
```

compiles to:

```text
InstrumentTree = {@target?: $Map.Root.Target,
                  Class?: tolerant($Exchange.Instrument.Class),
                  Code?: tolerant($Exchange.Instrument.Code),
                  CouponRate?: tolerant($Exchange.Instrument.CouponRate),
                  Isin?: tolerant($Exchange.Instrument.Isin),
                  Issuer?: tolerant($Map.Instrument.Fields.Issuer),
                  MaturityDate?: tolerant($Exchange.Instrument.MaturityDate),
                  Name?: tolerant($Exchange.Instrument.Name),
                  PaymentInterval?: tolerant($Exchange.Instrument.PaymentInterval), ...}

Bond(V) = Onto.When(Onto.TextEquals($Exchange.Instrument.Class?, "F"), V)

InstrumentRecord = {type: "Finance/Instrument", handle: $Map.Root.Target,
  values: {AssetClass: AssetClassFromCode($Exchange.Instrument.Class?),
           Bond.CouponRate: Bond(Onto.QualifierConvert($Exchange.Instrument.CouponRate?,
                                                       {scale: "1"}, {scale: "100"})),
           Bond.InterestFrequency: Bond(Markets.FrequencyFromInterval($Exchange.Instrument.PaymentInterval?)),
           Bond.MaturityDate: Bond(Onto.Date($Exchange.Instrument.MaturityDate?)),
           Code: $Exchange.Instrument.Code?, Isin: $Exchange.Instrument.Isin?,
           Name: $Exchange.Instrument.Name?},
  facets: {Bond: Bond(true)},
  links: {issuedBy: Onto.Correspond($Map.Instrument.Fields.Issuer?)},
  formats: {}, source: $Location}

InstrumentInstrumentRecordsProject = each(project(InstrumentTree, InstrumentRecord), Policy.Drop)
```

`Bond(V)` is notation for the `when` wrapper, written out in the compiled
template. `AssetClassFromCode` has a `broader` line, so it is a transform, not a
codec. The record gives the claims of spec-04's example: `[Bond]`, `AssetClass
Bond`, `Bond.CouponRate 5.25`, `Bond.InterestFrequency Biannually`,
`Bond.MaturityDate 2030-06-15`, `Code`, `Isin`, `Name`, and
`Company_ACME issues Instrument_US0000000019`, each with `src` `f`, `at` the
run's time and `by=map:Exchange->Finance`.

Had two sources disagreed on `Class`, the variants would give two `AssetClass`
claims, one per source, since `Class` is that line's source input. The `Bond`
facet and the three `Bond.*` lines read `Class` only in `when`, so they would be
gaps, reported as `Mapping.InputConflicting`.

## Writing

Writing is the reading direction reversed (spec-04 [reversal](spec-04-mapping.md#reversal)
and [writing](spec-04-mapping.md#writing)). A projection is a mapping into an
output ontology followed by a binding used for writing; reading data back is
the reverse mapping. Both reuse the machinery above:

- a reversed **mapping** is an ordinary mapping, run by `MappingRead`;
- a binding **writes** documents through hexa templates that format values,
  followed by onto stages that restore original spellings and place fragments in
  the document.

As for mappings, no new hexa construct is needed.

### Reversing mappings

`mappingReverse(mapping, fromOntology, toOntology)` is an onto operation, defined
by spec-04's reversal rules and implemented outside the integration. It returns
the reverse mapping `B -> A` and its **lossy** lines, which the report lists.
The integration compiles the reverse like any mapping, with three forms that only
generated reverses contain:

| Form | Produced by | Compiles to |
| --- | --- | --- |
| `Ref <- ref(T, Key)` | A forward line `Key <- Ref.Key`, where `Key` is `{key}` in `T` | `Onto.Ref("<T>", $Key?)`, with the handle from the reverse referential's policy for `T`: derived when the policy derives `T` from that key, source-qualified with the key as source key otherwise |
| `Ref.Attr <- Path` | A forward line with `{reverse}` | An entry of the record's `also`: `{handle: <Ref's handle>, values: {Attr: ...}}`, claimed on that instance |
| `F⁻¹(x)` | A forward call to `F` with `inverse=G` | `G(x)`, a derivation |

- An `@map` whose lines are all `exact` and one-to-one reverses into the `@map`
  with its columns swapped.
- Qualifier conversions reverse with `From` and `To` swapped.
- `$valid` reverses to the scope's `{valid}`.
- Records may carry `also`, a list of claims on other instances, so `ClaimsEmit`
  accepts it in mapping records generally; forward mappings never produce it.

The reversals of [spec-10](spec-10-operations.md#reversal) add these forms:

| Form | Produced by | Compiles to |
| --- | --- | --- |
| An unconditional reverse scope, with `Path <- "v"` | A source-side condition `{when=Path:v}` | A literal assignment on the source record |
| A reverse scope condition `{when=Attr:v}` | A literal line `Attr <- "v"` | The guard of the reverse scope |
| A reverse scope over a named scope's instances | A scope with `name=` | A scope whose source handle is the one the named handle encodes |
| A row scope `S <- …`, with its selector line | A scope with `into=` | Records of the update's source type, placed under the destination's source instance |
| `Key <- key(Ref)`, and the asserted `when` value | `Ref <- ref(S, Key)` | The key of the referenced instance's source, and the line's test value |

- **Presence.** Retracting a presence-selected instance writes its `present`
  paths as absent.

A reverse mapping is normally run with the reverse referential, so that keys
read back give the handles the forward direction started from. Sessions take
each instance's source instance from the instance correspondence of the reads
that delivered it instead (spec-10).

### Writing documents

`HexaBindingOperator.compileWrite(binding, inventory=None, formats=None)` returns a
`BindingWriteProgram`, whose stage `BindingWrite` takes the state of the binding's
ontology and returns the documents.

```text
BindingWrite: DocumentPreviousRetrieve → RecordsPreviousProject → InstancesUnfold
              → <Type>FragmentsProject → OriginalsRestore → DocumentMaterialize
```

| Stage | Input → output | Policy |
| --- | --- | --- |
| `DocumentPreviousRetrieve` | State → state with the previous document | Yields `DocumentPreviousRead({binding, src})`; `null` when there is none |
| `RecordsPreviousProject` | Previous document → records by handle | The reading stages of `BindingRead`, without claims |
| `InstancesUnfold` | State → occurrences per scope line | As for mappings; reach is what the reversible lines read |
| `<Type>FragmentsProject` | Occurrences → fragments | `each(project(Tree, Fragment), Policy.Drop)`; format failures are holes |
| `OriginalsRestore` | Fragments + previous records → fragments | Hand-written, pure |
| `DocumentMaterialize` | Fragments → document | Hand-written, pure |

**Lines.** Each body line reverses as follows; lines that cannot are lossy and
listed in the report:

| Line | Written |
| --- | --- |
| `Attr <- path` | The value at `path` |
| `Attr <- f(path)`, `f` with an inverse | The value formatted through the line's codec (compiled in the reading direction, used to format) |
| `Attr <- trim(path)`, `lower`, `upper` | The value unchanged: these lose only spelling, which originals and formats restore |
| `Attr <- a ?? b` | At `a` |
| `Ref <- ref(T, path)` | The key of the referenced handle, `Onto.HandleKey($Ref?)`, decoded from the handle's encoding |
| `Ref <- ^` | Nothing: it places the record under its parent ([Materializing](#materializing)) |
| `Attr <- a[*]`, `a[*].b` | A list, of values or of `{b: value}` objects; with a `sep:` format, one text |
| `[Facet] {when=path:value}`, `{when}` on a line | `value` at `path` when the facet or line applies, if no reversible line assigns `path` otherwise |
| Literals, other calls, `$` metadata | Lossy |

`id=` expressions are not written: the key fields are written by the lines that
assign them. `@at <- path` writes the run's time from `ClockRead`.

**Fragments.** The template of a scope line is the document fragment of one
record: its paths as nested keys, each leaf a formatted reference
`$Exchange.T.Attr via Codec` (or `?`-optional), so absent values write nothing
and a value that cannot be formatted is a hole, reported with the codec's reason
(`DatePattern.Unformattable`). `null` and `?` values are written only by lines
with a [null policy](spec-04-mapping.md#body-lines): `{null=absent}` writes JSON
`null` for a `null` claim, `{null=unknown}` for a `?` claim; `DocumentMaterialize`
writes them from the occurrence, since templates do not format nulls. Fragments
also carry the record's `handle` and, for a nested scope, its parent's handle.

### Spelling

Each written value is spelled in spec-04's two steps.

**Originals.** `RecordsPreviousProject` reads the previous document with the reading
program, giving each previous record's handle, location and canonical values.
`OriginalsRestore` keeps, for each field of a fragment, the previous raw value at
the previous record's location and the field's path, when the previous record's
canonical value for that line equals the value being written. Reading the
original therefore gives the value to write, as spec-04 requires, and its
spelling survives: padding removed by `trim`, trailing zeros, a time of day,
member order. Raw values never leave the host: they come from the host's own
previous document and go into the new one.

For an operation's request body ([spec-10](spec-10-operations.md)), the
previous document is the response of the operation's preparatory read, read by
that read's bindings. Originals are then matched by record handle and source
slot rather than by field path.

**Formats.** Otherwise the field's codec spells it:

| Field | Codec |
| --- | --- |
| A date or date-time with a chosen pattern | `DatePattern(chosen)`, `Onto.DateTimePattern(chosen)` |
| A line's inverse function | Its compiled codec, after the pattern |
| A number, in a field whose JSON type is `number` | `Onto.DecimalNumber` (JSON numbers keep no trailing zeros, so `decimals:N` does not apply) |
| A number, in a `text` field | `DecimalText`, or `Onto.DecimalPlaces(N)` with `decimals:N` |
| Text with `case:upper` or `case:lower` | `Onto.Case("upper")`, `Onto.Case("lower")` |
| A collection with `sep:<text>` | `Onto.SplitText(<text>)` |
| Anything else | The observations encoding, unchanged |

- A field's JSON type comes from the inventory; without one, from the previous
  document's value at that field; otherwise it is `text`, the observations
  encoding.
- `Onto.DecimalNumber` formats a decimal as a JSON number only when the number
  reads back as the same decimal; otherwise it raises `Onto.DecimalNumber.Inexact`
  and the field is a hole. Precision is never lost silently.
- `padded` cannot be produced without an original and formats as `trim`.

**Learning writing formats.** In a reading run with a formats file,
`DocumentFormatsDiscover` (next to `DocumentFieldsDiscover`) walks each bound
field of each document and classifies its raw values: `decimals:N` for decimal
text, `case:upper` or `case:lower` for text, `trim` or `padded`. It
returns names and counts only. `formatsUpdate` folds them into the formats file
like date patterns, so a field's writing format follows what the system writes.

Each raw text value contributes one format: decimal text first contributes
`decimals:N`; otherwise leading or trailing whitespace contributes `padded`,
before any case check. Unpadded text whose cased characters are all uppercase
contributes `case:upper`, or `case:lower` when all are lowercase. Mixed-case text
and text without cased characters (including empty text) contribute `trim`.
Digits and punctuation do not affect the case check. Original spellings still
take precedence over the chosen format when the canonical value is unchanged.

### Materializing

`DocumentMaterialize` builds the document from the fragments:

- each scope path is created as needed; records of `instruments[*]` become
  elements of `instruments`, in handle order;
- records of a nested scope (`instruments[*].dividends[*]`) are placed under
  the element of the parent their `^` line references, in handle order; a record
  whose parent is not written is a gap, `Binding.ParentMissing`;
- for CSV, each record is a row, columns follow `@columns`, and a column without a
  reversible line is empty;
- fields of the previous document that no line writes are not kept: the binding
  describes the whole document it writes.

The `WriteReport` lists lossy lines, holes, parentless records and, per field,
how many values kept their original and how many were formatted.

### Writing example

Writing `Instrument_US0000000019` back to `instruments.json` with `exchange.bind`,
after reading the spec-04 feed:

```json
{"isin": "US0000000019", "code": "ACM30", "name": " Acme 5.25% 2030 ", "class": "F",
 "issuerId": "C-17", "bond": {"couponRate": 0.0525, "interval": 6, "maturity": 1907712000}}
```

- `name` keeps its padding: the previous record read it as `Acme 5.25% 2030`
  through `trim`, the value being written.
- `couponRate`, `interval` and `maturity` are JSON numbers: the inventory types
  them `number`, and each reads back exactly.
- `issuerId` is the key decoded from `Issuer_C_2D17`.
- The feed spelled the code as `ticker`. `Code <- code ?? ticker` writes `code`,
  as spec-04 specifies, so this record changes shape on writing. A binding that
  must preserve `ticker` needs one scope line per spelling, with `{when}`.

## Deferred

Index steps before `[*]` in scope paths, once deferred here, are read as a
selector level of their own ([Selector](#selector)).
