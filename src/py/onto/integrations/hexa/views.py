"""Module: integrations.hexa.views — plan and retrieve a declared rooted view over a host read catalogue.

A retrieval is one hexa run. A read with a request template is a `RequestSend` effect (an HTTP request, see
`hexa.http`); any other read is a `DocumentFetch` effect answered by the host. Effects are journaled and
replayable, and the reads whose input is known run concurrently.
"""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from functools import cached_property
from hashlib import sha256
import json
from math import isfinite

from hexa.combinators import parallel, pipe, plan, validate
from hexa.runtime import run
from hexa.shapes import Failure, SelectionRequest, profile
from ...mapping.model import Mapping
from ...mapping.operations import correspondenceScopes, correspondenceTarget
from ...observations.model import Observations, activeHandles, observationStatus, referenceHandles
from ...observations.operations import mergeObservationLogs, observationsFromJson, observationsToJson, reconcileObservations, sourceToken
from ...observations.rooted import Evidence, Witness, conflicted, inContext, roleValidity
from ...ontology.model import Model, ViewInput, unkeyed
from ...ontology.rooted import Hop, RootedView
from ...text import FormatError, isName, isPath
from .catalogue import ListPage, ListRead, Operation, OperationCatalogue, ViewRead, planReadSteps, readLink, readSelection
from .changes import SourceChange
from .compiler import MappingCompiler
from .correspondence import FieldCorrespondence
from .listing import ListQueries
from .operations import HexaBindingOperator, HexaMappingOperator
from .reach import ViewReach
from .requests import checkListRequest, checkRequest, listRequestFor, requestFor, requestSource, requestTemplate
from .responses import checkDeclaration, checkedResponse, documentDict, documentFetch, readClassify, readCode, readDetail, readReason, responseValue

# -----------------------------------------------------------------------------
#
# DEFINITIONS
#
# -----------------------------------------------------------------------------


@dataclass(slots=True)
class ReadOutcome:
	"""Scope a read's status and empty collections to the concrete input that was fetched; `failure` says why it is unavailable."""

	handles: set[str]
	status: str
	emptyTypes: tuple[str, ...] = ()
	failure: BaseException | None = None


# -----------------------------------------------------------------------------
#
# UTILITIES
#
# -----------------------------------------------------------------------------


def keyValue(value: object, builtin: str | None) -> object:
	"""A claim value as a key value: canonical decimal text is a JSON number for numeric keys."""
	if isinstance(value, str) and builtin in ("Integer", "Number"):
		try:
			number = Decimal(value)
		except InvalidOperation:
			return value
		return int(number) if builtin == "Integer" or number == number.to_integral_value() else float(number)
	return value


def readWaves(steps: list[str], providers: dict[str, list[str]]) -> dict[str, int]:
	"""Each planned read's wave: 0 without a provider, one more than its last provider's otherwise."""
	waves = {}
	for name in steps:
		waves[name] = max((waves[provider] + 1 for provider in providers[name]), default=0)
	return waves


def describeHop(hop: Hop) -> dict:
	"""Render a planned traversal or filter for the diagnostic path."""
	if hop.test is not None:
		return {"on": hop.population, "where": hop.field.path, "equals": hop.test}
	return {"from": hop.parent, "bind": hop.population, "via": hop.field.path, "reverse": hop.reverse,
		**({"proves": hop.proves} if hop.proves else {})}


def describeWitness(state: Observations, witness: Witness) -> dict:
	"""Render observed path evidence without exposing its internal claim object."""
	hop = witness.hop
	data = {"from": witness.subject, "source": sourceToken(state, witness.claim),
		**describeAssociation(witness.claim, witness.subjectRoleClaim)}
	if hop.test is not None:
		return {**data, "where": hop.field.path, "value": witness.value}
	return {**data, "via": hop.field.path, "to": witness.value,
		**({"reverse": True} if hop.reverse else {}), **({"proves": hop.proves} if hop.proves else {})}


def describeAssociation(claim: dict, subjectRoleClaim: dict | None) -> dict:
	"""The association witnessing a link and the validity both role claims support."""
	if subjectRoleClaim is None:
		return {}
	valid = roleValidity(claim, subjectRoleClaim)
	return {"through": claim["s"], **({"valid": valid} if valid else {})}


# -----------------------------------------------------------------------------
#
# OPERATIONS
#
# -----------------------------------------------------------------------------


class HexaViewOperator:
	"""Discover rooted views in the mapping target. `access` supplies only source-wide I/O and identity.

	`operations` are hexa host operations for every run: `RequestSend` for reads with a request template (e.g. from
	`hexa.http.http`), and optionally `FailureClassify`.
	"""

	def __init__(self, mapper: HexaMappingOperator, mapping: Mapping, reads: dict[str, ViewRead], access, operations: dict | None = None,
		lists: dict[str, ListRead] | None = None, writes: dict[str, Operation] | None = None):
		self.source, self.target = mapper.fromOntology, mapper.toOntology
		self.sourceModel, self.targetModel = Model(self.source), Model(self.target)
		# NOTE: List reads join the catalogue, keyed by their rows' key, for the list views whose parameter names it.
		bound = {}
		for step, read in (lists or {}).items():
			if step in reads:
				raise ValueError(f"{step}: a list read and a read share the name")
			try:
				bound[step] = read.bound(self.sourceModel)
				checkListRequest(step, bound[step])
			except ValueError as error:
				raise ValueError(f"{step}: {error}") from None
		reads = {**reads, **bound}
		self.mapper, self.mapping, self.reads, self.access, self.operations = mapper, mapping, reads, access, dict(operations or {})
		self.rowValues = {}  # Per step, the values its request leaves the attributes it selects rows by.
		for step, read in reads.items():
			if not isinstance(read, ListRead):
				checkRequest(step, read)
			if read.request is None and not callable(getattr(access, "fetch", None)):
				raise ValueError(f"{step}: a read without a request template needs the host's fetch")
			try:
				self.rowValues[step] = readSelection(self.sourceModel, read.selects or {})
				if read.checks is not None:
					checkDeclaration(read)
			except ValueError as error:
				raise ValueError(f"{step}: {error}") from None
		compiler = MappingCompiler(self.source, self.target, mapping, mapper.referential, mapper.libraries, mapper.implementations, mapper.ontologies)
		self.valueMaps = compiler.calls.evaluator.maps
		self.scopes = compiler.compile()
		self.binder = HexaBindingOperator(self.source, mode=mapper.mode, libraries=mapper.libraries, implementations=mapper.implementations, ontologies=mapper.ontologies)
		self.writes = OperationCatalogue(self.binder, reads, writes or {})
		self.footprints, self.programs = {}, {}
		for step, read in reads.items():
			# NOTE: A binding on a specialisation also supplies inherited mapping slots.
			self.footprints[step] = {(kind, member)
				for binding in read.bindings for scope in binding.scopes
				for kind in self.sourceModel.lineage(scope.type)
				for member in ("", *(unkeyed(line.target or line.verb) for line in scope.lines if line.target or line.verb))}
		self.views = {d.path.removeprefix(self.target.namespace + "/"): RootedView(self.targetModel, d)
			for d in self.target.decls if d.viewInput}
		keys = {k for r in reads.values() for k in (r.input, r.provides) if k} | {view.input for view in self.views.values()}
		self.keyTypes = {k.key: k.resolve(self.sourceModel) for k in keys}
		self.inputTargets = {k.key: {s.target for s in correspondenceScopes(self.sourceModel, mapping, k.path)} for k in keys}
		self.correspondence = FieldCorrespondence(self.sourceModel, self.targetModel, mapping, self.scopes, reads, self.footprints, self.inputTargets, self.rowValues)
		self.rootTargets = {}
		for name, view in self.views.items():
			root = view.populations[view.root].type
			target = correspondenceTarget(self.sourceModel, self.targetModel, mapping, view.input.path, [root])
			if not target or not self.targetModel.isA(target, root):
				raise ValueError(f"{name}: no root correspondence from {view.input.key} to {root}")
			self.rootTargets[name] = target
		links = {step: readLink(self.targetModel, self.inputTargets, step, read) for step, read in reads.items() if read.via is not None}
		# The links along which reads discover keys, for the steps of views written later (`reach`).
		self.links = links
		self.steps = {}
		for name, view in self.views.items():
			try:
				self.steps[name] = planReadSteps(self.targetModel, view, self.reads, links)
			except ValueError as error:
				raise ValueError(f"{name}: {error}") from None
		self.listing = ListQueries(self)
		# Each list view's list read, and the query table compiled from it (DEC0038).
		self.listQueries = {name: self.listQuery(name, view, step) for name, view in self.views.items() if view.many
			for step in self.steps[name] if isinstance(self.reads[step], ListRead)}

	# -- List views ---------------------------------------------------------------

	def listQuery(self, name: str, view: RootedView, step: str) -> dict:
		"""The list view's query table; a session's adds the fields its store holds."""
		return self.listing.table(name, view, step)

	def compileQuery(self, view: str, query: object) -> dict:
		"""A list view's query as its list read's parameters, with the page it asks for (spec-09 "Key queries")."""
		return self.listing.compile(view, query)

	# -- View reach ---------------------------------------------------------------

	def reach(self, input: ViewInput, depth: int = 4) -> dict:
		"""What views seeded by `input` can retrieve, before any is written (`onto.view-reach/1`, spec-06 View reach)."""
		return ViewReach(self).reach(input, depth)

	# -- Retrieval ----------------------------------------------------------------

	@cached_property
	def mapProgram(self):
		return self.mapper.compile(self.mapping)

	def checkValue(self, param: ViewInput, value) -> None:
		"""Check the concrete JSON argument against its declared source key before using it for a read."""
		t = self.keyTypes[param.key]
		if t.builtin == "Integer":
			ok = type(value) is int
		elif t.builtin == "Number":
			ok = type(value) is int or type(value) is float and isfinite(value)
		elif t.kind == "vocab":
			ok = isinstance(value, str) and (isPath if t.hierarchical else isName)(value) and (t.open or value in t.values)
		else:
			ok = isinstance(value, str)
		if not ok:
			raise ValueError(f"{param.name} requires {t.builtin or t.path or 'a vocabulary value'} for {param.key}")

	async def changeSource(self, change: dict, *, dryRun: bool = False) -> dict:
		"""Plan or execute a direct source change using the host's effects."""
		effects = dict(self.operations)
		if callable(getattr(self.access, "fetch", None)):
			effects["DocumentFetch"] = documentFetch(self.access.fetch)
		return await SourceChange(self.writes, change, effects, self.readDocument).apply(dryRun)

	async def plan(self, view: str, seed: dict, fields: list[str] | None = None) -> dict:
		"""Plan the required reads for a view without fetching documents."""
		rooted = self.views[view]
		param = rooted.input
		if set(seed) != {param.name}:
			raise ValueError(f"{view} requires {param.name}: {param.key}")
		value = seed[param.name]
		kind = rooted.populations[rooted.root].type
		if rooted.many:
			# NOTE: A list view's seed is its query; its roots are known once its list read answers (DEC0038).
			value, handle = self.compileQuery(view, value), None
		else:
			self.checkValue(param, value)
			handle = self.access.rootHandle(param, value, self.rootTargets[view])
		wanted = rooted.select(fields)
		steps = self.steps[view]
		matches = self.correspondence.correspondences(rooted, steps)
		supplier = {key: entries[0]["supplier"] if entries else None for key, entries in matches.items()}
		dependents, paths, outputs = defaultdict(list), {}, {}
		for spelling, key in wanted.items():
			projection = rooted.selections[key]
			alias, f = projection.population, projection.field
			child = rooted.guardedLinks.get((alias, f.relation, f.roles))
			chain = rooted.paths[child or alias]
			paths[spelling] = {"population": alias, "hops": [{**describeHop(h), "supplier": supplier[h.key]} for h in chain], "leaf": f.path}
			if child:
				paths[spelling]["objectPopulation"] = child
			outputs[spelling] = supplier[key]
			# NOTE: Onto orders the proof. Hexa schedules each obligation up to and including the first static gap.
			for obligation, at in [*((h.key, h.field.path) for h in chain), (key, f.path)]:
				dependents[obligation].append((spelling, at))
				if supplier[obligation] is None:
					break
		obligations = list(dependents)
		attributes = {key: {"correspondences": entries} for key, entries in matches.items()}
		options = {"versions": [1], "entitySets": {"Proof": list(attributes)}, "relations": [], "maxSelections": 1, "maxRelations": 0}
		caller = profile("OntoView" + sha256(json.dumps(options, sort_keys=True).encode()).hexdigest(), requests={SelectionRequest: options})
		catalog = {"steps": steps, "entitySets": {"Proof": {"type": kind, "attributes": attributes}}}
		env = {"policy": {"profile": caller, "allow": list(steps)}, "vocabulary": {"SelectionRequest": catalog}}
		request = {"version": 1, "selections": {"Proof": {"from": "Proof", "attributes": obligations}}}
		compiled = await run(env, pipe(validate(SelectionRequest), plan(SelectionRequest)), request)
		reads = []
		for item in compiled["steps"]:
			name = item["step"]
			read = self.reads[name]
			own = isinstance(read, ListRead) or read.key == param.key and not rooted.many
			description = {"step": name, "input": read.input.name, "requires": steps[name]["requires"], "bindings": [b.header.get("name", b.ontology) for b in read.bindings],
				**self.describeRead(name, value if own else "{" + read.input.name + "}")}
			reads.append(description)
		gaps = []
		for gap in compiled["gaps"]:
			index = gap["path"][-1]
			for spelling, at in dependents[obligations[index]]:
				gaps.append({"field": spelling, "reason": gap["code"], "stoppedAt": at})
				outputs[spelling] = None
		return {"format": "onto.view-plan/1", "view": view, "seed": dict(seed),
			"root": {"role": rooted.root, "type": kind.removeprefix(self.target.namespace + "/"), "handle": handle},
			**({"query": value} if rooted.many else {}), "fields": outputs, "paths": paths, "steps": reads, "gaps": gaps}

	async def report(self, view: str, seed: dict, fields: list[str] | None = None, now: str | None = None, **options) -> dict:
		"""Explain the reads, proven answers and missing links as a diagnostic report; `options` as for `runReads`."""
		result, state, outcomes = await self.runReads(view, seed, fields, now, **options)
		result["format"] = "onto.view-report/1"
		result["facts"], result["coverage"] = self.project(state, result, outcomes)
		return result

	async def retrieve(self, view: str, seed: dict, fields: list[str] | None = None, now: str | None = None, **options) -> Observations:
		"""Return native observations: selected claims and the evidence that connects them to the seed; `options` as for `runReads`."""
		result, state, outcomes = await self.runReads(view, seed, fields, now, **options)
		selected = set()
		self.project(state, result, outcomes, selected)
		claims = [c for c in state.claims if id(c) in selected]
		handles = activeHandles(claims)
		sources = {c.get("src") for c in claims}
		header = {k: v for k, v in state.obs.items() if k in ("ontology", "rev", "scope")}
		header.update({k: str(claims[0][k]) for k in ("at", "by", "src", "conf") if claims and k in claims[0] and all(c.get(k) == claims[0][k] for c in claims)})
		return Observations(header, {k: v for k, v in state.sources.items() if k in sources},
			{h: {"type": item["type"]} for h, item in state.instances.items() if h in handles}, claims, [])

	async def runReads(self, view: str, seed: dict, fields: list[str] | None = None, now: str | None = None, *,
		fetch=None, operations: dict | None = None, record=None, replay: list | None = None, signal=None, policy: dict | None = None,
		planned: dict | None = None, cache=None, pageOutput=None, requests=None):
		"""Return the plan/receipts, reconciled state and read outcomes before rooted projection.

		One hexa run reads, binds and maps. A read with a request template is a `RequestSend` effect; another read is
		a `DocumentFetch(step, value)` effect answered by `fetch` (default `access.fetch`). Reads run in waves: a
		wave's effects are performed concurrently (`parallel`), each distinct request once, then its reads are
		checked, bound and accounted for in plan order. `now` fixes the clock; `operations` add to the operator's;
		`record` (a journal sink), `replay`, `signal` and `policy` (retry, concurrency) go to the run. A failed read
		is reported by reason and message; its outcome keeps the failure, and the journal a failed effect's details.
		`planned` is this view's plan when the caller has it, as a session does with its system's reads (spec-09).
		"""
		result = planned if planned is not None else await self.plan(view, seed, fields)
		param = self.views[view].input
		if "query" in result:
			seed = {param.name: result["query"]}
		steps = [step["step"] for step in result["steps"]]
		# NOTE: The view's providers of each key, not any earlier read discovering it: the view may not take it from that one.
		providers = {step["step"]: step["requires"] for step in result["steps"]}
		waves = readWaves(steps, providers)
		# NOTE: A replayed journal may name host reasons this process has not declared yet.
		for entry in replay or ():
			code = entry.get("failure", {}).get("code") if isinstance(entry, dict) else None
			if isinstance(code, str) and code.startswith("ViewRead."):
				readCode(code.removeprefix("ViewRead."))
		now = now or datetime.now(timezone.utc).isoformat(timespec="seconds")
		env = {"FailureClassify": readClassify, **self.operations, **(operations or {}), "ClockRead": lambda context: now,
			"DocumentFetch": documentFetch(fetch or getattr(self.access, "fetch", None)), "policy": {"maxNodes": 500000, **(policy or {})},
			**{key: item for key, item in (("record", record), ("replay", replay), ("signal", signal)) if item is not None}}
		operator = self

		def ReadSend(env, effect):
			operation, *arguments = effect
			try:
				return {"status": "ok", "result": (yield getattr(env, operation)(*arguments))}
			except Failure as failure:
				if failure.kind is Failure.Defect:
					raise
				return {"status": "unavailable", "reason": readReason(failure), "failure": failure}
		send = parallel(ReadSend)

		def ViewRetrieve(env):
			values, outputs, sent = {}, {}, {}
			for wave in range(max(waves.values(), default=-1) + 1):
				names = [name for name in steps if waves[name] == wave]
				items, effects = [], {}
				for name in names:
					inputs = operator.readValues(name, providers[name], param, seed, outputs)
					values[name] = [(value, page) for value in inputs for page in (requests or {}).get(name, [None])]
					for value, page in values[name]:
						key = (name, json.dumps(value, sort_keys=True), json.dumps(page, sort_keys=True))
						if cache is not None and (held := cache.recall(key)) is not None:
							items.append((name, value, key, {"held": held}))
							continue
						item = operator.readEffect(name, value, page)
						items.append((name, value, key, item))
						if "key" in item and item["key"] not in sent:
							effects.setdefault(item["key"], item["effect"])
				sent.update(zip(effects, (yield from send(env, list(effects.values()))) if effects else ()))
				for name in names:
					outputs[name] = []
				for name, value, key, item in items:
					output = item.get("held")
					if output is None:
						output = yield from operator.readProcess(env, name, value, item, sent.get(item.get("key")))
					if cache is not None:
						cache.keep(key, output)
					if pageOutput:
						output = pageOutput(name, output, len(outputs[name]))
					if "related" in output:
						limit = operator.views[view].max or 100
						if len(output["related"]) > limit:
							output["gaps"].append({"step": name, "reason": "KeyLimit", "limit": limit})
							del output["related"][limit:]
					outputs[name].append(output)
			logs = [log for name in steps for output in outputs[name] if output["status"] == "ok" for log in output["logs"]]
			mapped = (yield from operator.mapProgram.stages.MappingRead(env, operator.sourceState(logs))) if logs else None
			return values, outputs, mapped

		values, outputs, mapped = await run(env, ViewRetrieve)
		emptyInputs, calls, outcomes = set(), [], defaultdict(list)
		for name in steps:
			read = self.reads[name]
			if not values[name]:
				outcomes[name].append(ReadOutcome(set(), "empty" if read.key in emptyInputs else "unavailable"))
				if read.key not in emptyInputs:
					result["gaps"].append({"step": name, "reason": "MissingInput", "input": read.input.name})
			for (value, page), output in zip(values[name], outputs[name]):
				if isinstance(read, ListRead):
					self.listRows(view, result, read, output)
				description = requestFor(read, value, page) if page else self.describeRead(name, value)
				receipt = {"step": name, "input": {read.input.name: value}, **description, "status": output["status"]}
				calls.append(receipt)
				result["gaps"].extend(output["gaps"])
				if output["status"] == "ok":
					emptyInputs.update(output["emptyInputs"])
					if read.provides:
						receipt["discovered"] = {read.provides.name: output.get("related", output["discovered"])}
				else:
					result["gaps"].append({"step": name, "input": receipt["input"], "reason": output["reason"], **readDetail(output["failure"])})
				keys = output.get("discovered", []) if isinstance(read, ListRead) else [value]
				handles = {self.access.rootHandle(read.input, key, kind) for key in keys for kind in self.inputTargets[read.key]}
				ok = output["status"] == "ok"
				outcomes[name].append(ReadOutcome(handles, output["status"], tuple(output["emptyTypes"]) if ok else (), None if ok else output["failure"]))
		state = Observations({"ontology": self.target.namespace, "scope": None}, {}, {}, [], [])
		if mapped is not None:
			log, report = self.mapper.result(self.mapProgram, mapped)
			result["gaps"].extend(asdict(g) for g in report.gaps)
			state = reconcileObservations(self.target, log, mode=self.mapper.mode)
		result["calls"] = calls
		if "query" in result and "rows" not in result:
			result.update(rows=[], total=None, page=result["query"]["page"], next=None)
		return result, state, outcomes

	def listRows(self, view: str, result: dict, read: ListRead, output: dict) -> None:
		"""A list page's rows in the list read's order, each with its key and root handle; the total the response gives;
		and the next page while more rows remain (spec-09 "Rows")."""
		page = result["query"]["page"]
		keys = output.get("discovered", []) if output["status"] == "ok" else []
		total = output.get("total") if output["status"] == "ok" else None
		more = page["number"] * page["size"] < total if isinstance(total, int) else len(keys) == page["size"]
		result.update(rows=[{"key": key, "handle": self.access.rootHandle(self.views[view].input, key, self.rootTargets[view])} for key in keys],
			total=total, page=page, next={"number": page["number"] + 1, "size": page["size"]} if more else None)

	def describeRead(self, name: str, value: object) -> dict:
		"""The host's description of a read, else its request (its template while the value is the placeholder `{name}`)."""
		read = self.reads[name]
		if isinstance(read, ListRead) and value.get("empty"):
			return {}
		if callable(describe := getattr(self.access, "describe", None)):
			return describe(name, value)
		if read.request is None:
			return {}
		if isinstance(read, ListRead):
			return listRequestFor(read, value["parameters"])
		return requestTemplate(read) if value == "{" + read.input.name + "}" else requestFor(read, value)

	def readValues(self, name: str, providers: list[str], param: ViewInput, seed: dict, outputs: dict) -> list:
		"""A read's input values: the seed, or what its `providers` (earlier waves) discovered, in order, each once."""
		if self.reads[name].key == param.key and not providers:
			return [seed[param.name]]
		return list(dict.fromkeys(item for provider in providers for output in outputs.get(provider, ()) if output["status"] == "ok"
			for item in (output["related"] if isinstance(self.reads[provider], ListRead) and self.reads[name].key != param.key else output["discovered"])))

	def readEffect(self, name: str, value: object, page=None) -> dict:
		"""The effect a read needs, `[operation, ...arguments]`, keyed so that equal requests are sent once."""
		read = self.reads[name]
		if isinstance(read, ListRead) and value.get("empty"):
			return {"empty": True}
		try:
			if isinstance(read, ListRead) and "keys" in value:
				# NOTE: The host runs the index query and the list read, and answers only the list read (spec-09 "Key queries").
				effect = ["KeyQuery", {"read": name, "request": listRequestFor(read, value["parameters"]), "keys": value["keys"]}]
			else:
				effect = ["DocumentFetch", name, value] if read.request is None else ["RequestSend", listRequestFor(read, value["parameters"])
					if isinstance(read, ListRead) else requestFor(read, value, page)]
		except Failure as failure:
			return {"failure": failure}
		return {"effect": effect, "key": json.dumps(effect, sort_keys=True)}

	def readDocument(self, name: str, value: object, effect: list, result: dict) -> dict:
		"""The document of a read from its effect's result: a request's response, checked by the host's `check`."""
		if effect[0] == "DocumentFetch":
			return result
		read, request = self.reads[name], effect[1]["request"] if effect[0] == "KeyQuery" else effect[1]
		source = requestSource(read, request, value)
		# NOTE: Reads sharing a request share its response; each checks a copy of its own.
		check = getattr(self.access, "check", None)
		data = deepcopy(result["data"]) if read.checks or callable(check) else result["data"]
		empty = checkedResponse(data, value, read.checks) if read.checks else {"emptyTypes": [], "emptyInputs": []}
		if not callable(check):
			return {"document": data, "source": source, **empty}
		document = documentDict(check(name, value, {"request": request, "status": result["status"], "data": data, "source": source}))
		for key in empty:
			document[key].extend(empty[key])
		return document

	def discoverKeys(self, state: dict, provides: ViewInput | None) -> list:
		"""Without a host `discover`: the provided key's values on the bound instances of its type, in claim order."""
		if provides is None:
			return []
		builtin, found = getattr(self.keyTypes[provides.key], "builtin", None), []
		for claim in state["claims"]:
			instance = state["instances"].get(claim.get("s"))
			if (claim.get("p") == provides.attr and not claim.get("conflict") and instance and self.sourceModel.isA(instance["type"], provides.path)
				and isinstance(claim.get("v"), (str, int, float)) and not isinstance(claim["v"], bool)):
				found.append(keyValue(claim["v"], builtin))
		return list(dict.fromkeys(found))

	def relatedKeys(self, state, read, rows, local):
		"""Discover related keys only for the selected rows of a locally paged response."""
		if not rows:
			return []
		if callable(discover := getattr(self.access, "discover", None)):
			return list(dict.fromkeys(discover(state, read.provides, rows) if local else discover(state, read.provides)))
		if local:
			builtin = self.keyTypes[read.key].builtin
			roots = {c["s"] for c in state["claims"] if c.get("p") == read.input.attr and not c.get("conflict")
				and self.sourceModel.isA(state["instances"][c["s"]]["type"], read.rows) and keyValue(c.get("v"), builtin) in rows}
			linked = {ref for c in state["claims"] if c.get("s") in roots and not c.get("conflict") for ref in referenceHandles(c.get("v"))}
			state = {**state, "claims": [c for c in state["claims"] if c.get("s") in linked]}
		return self.discoverKeys(state, read.provides)

	def readProcess(self, env, name: str, value: object, item: dict, sent: dict | None):
		"""One read after its effect: the document, its bindings and discovered keys. A failure makes it unavailable, with a reason."""
		read, gaps, logs = self.reads[name], [], []
		if "failure" in item:
			return {"status": "unavailable", "gaps": [], "reason": readReason(item["failure"]), "failure": item["failure"]}
		if item.get("empty"):
			sent = {"status": "ok", "result": {"empty": True}}
		if sent["status"] != "ok":
			return {"status": "unavailable", "gaps": [], "reason": sent["reason"], "failure": sent["failure"]}
		if isinstance(read, ListRead) and sent["result"].get("empty"):
			# NOTE: An include no key matched: the host read nothing, and the page has no rows.
			return {"status": "ok", "logs": [], "gaps": [], "discovered": [], "related": [], "emptyTypes": [], "emptyInputs": [], "total": 0}
		try:
			response = self.readDocument(name, value, item["effect"], sent["result"])
			for index, binding in enumerate(read.bindings):
				if (name, index) not in self.programs:
					self.programs[name, index] = self.binder.compile(binding)
				program = self.programs[name, index]
				raw = yield from program.stages.BindingRead(env, [{"src": response["source"], "document": response["document"]}])
				log, report = self.binder.result(program, raw)
				logs.append(log)
				gaps.extend({"step": name, **asdict(g)} for g in report.gaps)
			state = self.sourceState(logs)
			discover = getattr(self.access, "discover", None)
			total = None
			extra = {}
			if isinstance(read, ListRead):
				# NOTE: A list read's rows are the keys on the instances its bindings state, in their order (spec-09).
				discovered = self.discoverKeys(state, read.input)
				total = responseValue(sent["result"].get("data"), read.total) if read.total else None
				local = not any(isinstance(item, ListPage) for item in read.parameters.values())
				if local:
					# NOTE: A list read without page parameters is read whole; the session keeps the page asked for.
					page = value["page"]
					discovered = discovered[(page["number"] - 1) * page["size"]:][:page["size"]]
				if read.provides:
					extra["related"] = self.relatedKeys(state, read, discovered, local)
					for key in extra["related"]:
						self.checkValue(read.provides, key)
			else:
				discovered = list(discover(state, read.provides)) if callable(discover) else self.discoverKeys(state, read.provides)
			for key in discovered if read.provides or isinstance(read, ListRead) else ():
				self.checkValue(read.input if isinstance(read, ListRead) else read.provides, key)
		except (OSError, ValueError, KeyError, IndexError, TypeError, FormatError, Failure) as exc:
			if isinstance(exc, Failure) and exc.kind is Failure.Defect:
				raise
			return {"status": "unavailable", "gaps": gaps, "reason": readReason(exc), "failure": exc}
		return {"status": "ok", **extra, "logs": logs, "gaps": gaps, "discovered": discovered, "emptyTypes": response["emptyTypes"], "emptyInputs": response["emptyInputs"],
			**({"total": total} if isinstance(total, int) and not isinstance(total, bool) else {})}

	def sourceState(self, logs: list) -> dict:
		"""Merge and reconcile bound source logs into a JSON state."""
		mode = self.mapper.mode
		data = mergeObservationLogs(self.source, logs)
		return observationsToJson(reconcileObservations(self.source, observationsFromJson(self.source, data, mode=mode), mode=mode))

	def project(self, state: Observations, result: dict, outcomes: dict, selected: set[int] | None = None) -> tuple[list, list]:
		"""Only emit leaves reached from this seed, with the claims that established each path."""
		facts, coverage = [], []
		view = self.views[result["view"]]
		graph = Evidence(self.targetModel, state)
		# NOTE: A list view's projection walks from each row's root, and its facts name their row (spec-09 "Rows").
		many = "rows" in result
		roots = [item["handle"] for item in result["rows"]] if many else [result["root"]["handle"]]
		gaps = {g["field"]: g["reason"] for g in result["gaps"] if "field" in g}
		for spelling, key in view.select(list(result["fields"])).items():
			projection = view.selections[key]
			alias, f = projection.population, projection.field
			supplier = result["fields"][spelling]
			path = result["paths"][spelling]
			child = path.get("objectPopulation")
			hopSuppliers = {h.key: route["supplier"] for h, route in zip(view.paths[child or alias], path["hops"], strict=True)}

			def blocked(step: str | list[str] | None, population: str, bindings: dict[str, str], other: str = "") -> str | None:
				if isinstance(step, list):
					# NOTE: A projection with a supplier in each holder (spec-09 "Keyed elements") is blocked when all are.
					reasons = [blocked(item, population, bindings, other) for item in step]
					return None if None in reasons else "unavailable" if "unavailable" in reasons else reasons[0]
				if step is None:
					return "notSupplied" if gaps.get(spelling) == "SelectionRequest.NotSupplied" else "unmapped"
				cases = outcomes.get(step, ())
				for handle in reversed(bindings.values()):
					if scoped := [case for case in cases if handle in case.handles]:
						cases = scoped
						break
				if cases and all(case.status == "unavailable" for case in cases):
					return "unavailable"
				if cases and all(case.status == "empty" or view.populations[population].type in case.emptyTypes or other in case.emptyTypes for case in cases):
					return "empty"
				return None

			for root in roots:
				row = {"row": root} if many else {}
				reached, stops = graph.walk(view, child or alias, root, lambda h, bound: blocked(hopSuppliers[h.key], h.population, bound))
				if selected is None:
					coverage.extend({"field": spelling, "population": alias, **row, **stop,
						"path": [describeWitness(state, w) for w in stop["path"]]} for stop in stops)
				incoming = next((h for h in view.paths[alias] if h.population == alias and h.test is None), None)
				returnsToParent = (f.relation and incoming and incoming.field.relation == f.relation
					and f.roles == (incoming.field.roles if incoming.reverse else incoming.field.roles[::-1]))
				for bindings, trail in reached:
					h = bindings[alias]
					seen = set()
					reason = blocked(supplier, alias, bindings, f.other)
					for subject, value, c, roleClaim in graph.rows(f) if reason is None else ():
						if subject != h or not inContext(c, projection.contextPopulation, bindings):
							continue  # Another subject's value, or one holding within another context.
						if returnsToParent and value.get("ref") != bindings[incoming.parent]:
							continue  # Returning a filing/review link back to the root must preserve that root.
						if child:
							edge = trail[-2]  # The last witness is the object filter, immediately after its incoming edge.
							if value.get("ref") != bindings[child] or edge.subjectRoleClaim is not roleClaim \
								or ("rel" in edge.claim or roleClaim is not None) and edge.claim is not c:
								continue
						if selected is not None:
							selected.update(id(claim) for claim in (c, roleClaim) if claim is not None)
							selected.update(id(claim) for w in trail for claim in (w.claim, w.subjectRoleClaim) if claim is not None)
							continue
						# An association's role claim states a link, not a member of the field.
						member = f.member if roleClaim is not None else c.get("p", f.member)
						facts.append({"field": spelling, "population": alias, "subject": h, "value": value, **row,
							"source": sourceToken(state, c), "path": [describeWitness(state, w) for w in trail],
							**({"member": member} if member != f.member else {}),
							**{k: c[k] for k in ("cur", "unit", "period", "scale", "valid", "at", "ctx", "conflict") if k in c},
							**describeAssociation(c, roleClaim), **({"conflict": True} if conflicted(c, roleClaim) else {})})
						seen.add("conflict" if conflicted(c, roleClaim) else "partial" if isinstance(value, dict) and value.get("partial") else observationStatus(value))
					if selected is None:
						coverage.append({"field": spelling, "population": alias, "subject": h, **row,
							"statuses": sorted(seen or {reason or "missing"}),
							**({} if "supplied" in seen else {"stoppedAt": f.path, "path": [describeWitness(state, w) for w in trail]})})
		return facts, coverage


__all__ = ["HexaViewOperator"]

# EOF
