"""Module: integrations.hexa.sessions — page views over a system's reads and an observation store, and changes routed to
each slot's holder (spec-09 Sessions).

A `SessionViewOperator` plans a view as `HexaViewOperator` does for its system, then gives the obligations on slots the
store holds to store reads of the partition kinds that reach them. A `Session` keeps the state of the view it opened and
routes store changes to home partitions and direct source changes to declared operations (spec-10).
"""

from __future__ import annotations

import copy
from copy import deepcopy
import json
import uuid
from collections import defaultdict
from dataclasses import replace
from typing import Any

from ...handles import derivedHandle, handleKey, sourceQualifiedHandle
from ...observations.model import Observations, claimSlot, referenceHandles
from ...observations.rooted import Evidence
from ...ontology.rooted import Field, RootedView
from ...store.origins import ORIGIN_SHARED, ORIGIN_STORE, RE_ELEMENT_KEY, elementPath, holds, isA, originOf, related
from ...store.runtime import StoreError
from .bundle import SESSION_BUNDLE_FORMAT, viewBundle
from .catalogue import ListFilter, ListKeys, ListRead
from .requests import requestFor
from .views import HexaViewOperator, ReadOutcome, ViewReadError, readWaves

# -----------------------------------------------------------------------------
#
# DEFINITIONS
#
# -----------------------------------------------------------------------------


type Json = dict[str, Any]
SLOT_KEYS = ("s", "p", "facet", "exists", "rel", "roles", "ctx")


def slotKey(item: Json) -> str:
	"""A slot's identity: subject, member and context (spec-02)."""
	return json.dumps(list(claimSlot({key: item[key] for key in SLOT_KEYS if key in item})))


# -----------------------------------------------------------------------------
#
# OPERATIONS
#
# -----------------------------------------------------------------------------


class SessionViewOperator(HexaViewOperator):
	"""Plan and retrieve page views over one system's reads and a store (spec-09 "Page views").

	`bundle` is the store's bundle (spec-08) and `scope` its scope. `access` adds two host operations to the view
	operator's: `storeRead(body)`, a batch read of partitions, and `storeAppend(partition, body)`, an append.
	"""

	def __init__(self, mapper, mapping, reads, access, bundle: Json, scope: str, operations: dict | None = None, lists: dict | None = None,
		writes: dict | None = None):
		# NOTE: The store comes first: compiling list views' queries asks which fields it holds and indexes.
		self.bundle, self.scope = bundle, scope
		self.system = mapping.fromNamespace
		self.storeName = bundle["store"]
		self.kinds = {kind["kind"]: kind for kind in bundle["kinds"]}
		super().__init__(mapper, mapping, reads, access, operations, lists, writes)

	# -- Holders -----------------------------------------------------------------

	def typeOrigin(self, type: str) -> str:
		"""The origin of the instances of `type` a view reaches: the system when it produces the type, else the store."""
		return self.system if self.system in self.bundle["origins"].get(type, {}).get("systems", []) else ORIGIN_STORE

	def fieldHolder(self, subjectType: str, field: Field) -> str:
		"""Who holds a field of instances of `subjectType` (spec-09 "Holders")."""
		claim = {"rel": field.relation} if field.relation else {"p": field.member}
		return self.storeName if holds(self.bundle, self.typeOrigin(subjectType), subjectType, claim) else self.system

	def keyedHolders(self, subjectType: str, field: Field) -> dict[str, str]:
		"""The keyed elements of a field the system fills for its instances, such as `Phones[Mobile].Number`, when the
		store holds the field's other elements (spec-09 "Keyed elements")."""
		if field.relation or self.typeOrigin(subjectType) != self.system:
			return {}
		found: dict[str, str] = {}
		for system in self.bundle["systems"]:
			if system["name"] != self.system:
				continue
			for target, filled in system["types"].items():
				if related(self.bundle, subjectType, target):
					found.update({path: self.system for path in map(elementPath, filled["attrs"])
						if "[" in path and RE_ELEMENT_KEY.sub("", path) == field.member})
		return dict(sorted(found.items()))

	def claimHolder(self, claim: Json, instances: dict) -> str | None:
		"""Who holds the slot a claim states, by its subject's origin; None when the subject has no origin."""
		subject = self.subjectOf(claim)
		type = instances.get(subject, {}).get("type")
		origin = originOf(self.bundle, subject, type, self.scope) if type else None
		if origin is None:
			return None
		return self.storeName if holds(self.bundle, origin, type, claim) else self.system if origin in (ORIGIN_SHARED, self.system) else origin

	def subjectOf(self, claim: Json) -> str:
		"""A statement's subject: its `s`, a binary relation's first participant, an identity link's first handle."""
		if "s" in claim:
			return claim["s"]
		if "rel" in claim:
			return claim["roles"][self.targetModel.get(claim["rel"]).participants[0].role]
		return (claim.get("same") or claim.get("distinct"))[0]

	# -- Planning ----------------------------------------------------------------

	def matched(self, rooted: RootedView) -> dict[str, tuple[str, str, str]]:
		"""The view's populations a store's partitions hold: alias -> (kind, the kind's population, the anchor's alias).

		A population of a kind's key entity anchors its partitions; a hop matches a kind's population by its link
		(owner, member and direction), not by its alias (spec-09 "Planning")."""
		found: dict[str, tuple[str, str, str]] = {}
		for alias, population in rooted.populations.items():
			kind = next((item for item in self.bundle["kinds"] if isA(self.bundle, population.type, item["root"]["type"])), None)
			if kind is not None:
				found[alias] = (kind["kind"], kind["root"]["name"], alias)
		changed = True
		while changed:
			changed = False
			for alias, path in rooted.paths.items():
				hop = next((item for item in path if item.population == alias and item.test is None), None)
				if alias in found or hop is None or hop.parent not in found:
					continue
				kindName, parentName, anchor = found[hop.parent]
				type = rooted.populations[alias].type
				for population in self.kinds[kindName]["populations"]:
					link = population["link"]
					follows = link.get("rel") == hop.field.relation if hop.field.relation else (
						link.get("slot") == hop.field.member and link.get("on") == ("member" if hop.reverse else "parent"))
					if population["parent"] == parentName and follows and (isA(self.bundle, type, population["type"]) or isA(self.bundle, population["type"], type)):
						found[alias] = (kindName, population["name"], anchor)
						changed = True
						break
		return found

	def storePlan(self, view: str, fields: list[str] | None, result: Json) -> Json:
		"""Give the store the obligations on slots it holds: store reads, holders and writability (spec-09 "Results")."""
		rooted = self.views[view]
		matched = self.matched(rooted)
		providers = {step["step"]: step["requires"] for step in result["steps"]}
		later = max(readWaves(list(providers), providers).values(), default=-1) + 1
		steps: dict[str, Json] = {}
		selections: dict[tuple[str, str], set[str]] = defaultdict(set)
		populations: dict[str, dict[str, str]] = defaultdict(dict)

		def storeStep(alias: str) -> str:
			kindName, populationName, anchor = matched[alias]
			name = f"store:{kindName}" if anchor == rooted.root else f"store:{kindName}:{anchor}"
			steps.setdefault(name, {"step": name, "kind": "store", "partitionKind": kindName, "anchor": anchor, "wave": 0 if anchor == rooted.root else later})
			populations[name][populationName] = alias
			return name

		def select(alias: str, member: str) -> str | None:
			if alias not in matched:
				return None
			name = storeStep(alias)
			selections[name, matched[alias][1]].add(member)
			return name

		holders, writable, unhomed, keyedHolders = {}, {}, set(), {}
		for spelling, key in rooted.select(fields).items():
			projection = rooted.selections[key]
			alias, field = projection.population, projection.field
			holder = holders[spelling] = self.fieldHolder(rooted.populations[alias].type, field)
			attr = None if field.relation else self.targetModel.lookup(field.owner, field.member)
			mixed = alias in matched and matched[alias][2] != alias and holder == self.system and holds(
				self.bundle, ORIGIN_STORE, rooted.populations[alias].type, {"rel": field.relation} if field.relation else {"p": field.member})
			writable[spelling] = (holder == self.storeName or mixed) and not (attr is not None and attr.derived)
			if holder != self.storeName and not mixed:
				continue
			if keyed := self.keyedHolders(rooted.populations[alias].type, field):
				keyedHolders[spelling] = keyed
			supplier = select(alias, field.member)
			path = result["paths"][spelling]
			for hop, route in zip(rooted.paths[path.get("objectPopulation") or alias], path["hops"], strict=True):
				if hop.test is not None:
					continue
				# NOTE: A member's own link is selected with it; a parent's link, with the parent.
				owner = hop.population if hop.reverse else hop.parent
				if route["supplier"] and owner in matched and matched[owner][2] != owner and hop.reverse:
					route["supplier"] = [route["supplier"], select(owner, hop.field.relation or hop.field.member)]
				elif route["supplier"] is None and self.fieldHolder(rooted.populations[owner].type, hop.field) == self.storeName:
					route["supplier"] = select(owner, hop.field.member if not hop.field.relation else hop.field.relation)
					if hop.population in matched:
						select(hop.population, "exists")
			# NOTE: A field whose keyed elements a system fills keeps that system's supplier beside the store's.
			systemSupplier = result["fields"][spelling] if mixed or spelling in keyedHolders else None
			result["fields"][spelling] = ([systemSupplier, supplier] if supplier else systemSupplier) if systemSupplier else supplier
			if supplier is None:
				unhomed.add(spelling)
		stored = {spelling for spelling, holder in holders.items() if holder == self.storeName and spelling not in keyedHolders}
		result["gaps"] = [gap for gap in result["gaps"] if gap.get("field") not in stored] + [
			{"field": spelling, "reason": "Store.Unhomed", "stoppedAt": rooted.selections[rooted.select(fields)[spelling]].field.path} for spelling in sorted(unhomed)]
		for (name, populationName), members in selections.items():
			step, alias = steps[name], populations[name][populationName]
			kind = self.kinds[step["partitionKind"]]
			slots = sorted(member for member in members if member != "exists")
			if populationName == kind["root"]["name"]:
				entry = {"s": "{anchor}", "slots": slots}
			else:
				entry = {"population": populationName, "slots": slots, **({"page": {"size": rooted.pages[alias]}} if alias in rooted.pages else {})}
			step.setdefault("select", []).append(entry)
		result["storeSteps"] = list(steps.values())
		result["holders"], result["writable"], result["keyedHolders"] = holders, writable, keyedHolders
		return result

	async def plan(self, view: str, seed: dict, fields: list[str] | None = None) -> dict:
		"""Plan a view's system reads and store reads, with each field's holder and writability."""
		result = await super().plan(view, seed, fields)
		self.populationReads(self.views[view], result, {})
		result = self.storePlan(view, fields, result)
		result["steps"] = result["steps"] + result.pop("storeSteps")
		return result

	# -- List views ---------------------------------------------------------------

	def listQuery(self, name: str, view: RootedView, step: str) -> Json:
		"""A list view's query table, with the store-held root fields an index of the root's partitions covers, and the
		list read's key parameters with where they go in its request (spec-09 "Key queries")."""
		table = super().listQuery(name, view, step)
		read = self.reads[step]
		keys = {item.mode: {"parameter": parameter, "limit": item.limit, "at": templatePath(read.request, parameter)}
			for parameter, item in read.parameters.items() if isinstance(item, ListKeys)}
		matched, stores = self.matched(view), {}
		spellings = {key: spelling for spelling, key in view.defaults.items()}
		for key, projection in view.selections.items():
			alias, field = projection.population, projection.field
			if alias not in matched or field.relation or matched[alias][2] != view.root:
				continue
			if self.fieldHolder(view.populations[alias].type, field) != self.storeName:
				continue
			column = f"{matched[alias][1]}.{field.member}"
			index = next((item for item in self.bundle["indexes"] if item["kind"] == matched[alias][0] and any(c["name"] == column for c in item["columns"])), None)
			if index is not None:
				stores[spellings.get(key, key)] = {"index": index["name"], "column": column}
		if keys and stores:
			table["keys"], table["stores"] = keys, stores
		return table

	# -- Retrieval ---------------------------------------------------------------

	@staticmethod
	def storeRequests(steps: list[Json], anchorsOf) -> tuple[list[Json], list[tuple[Json, str]]]:
		"""One wave's store reads, one per partition of each step's anchors, with the step and anchor of each."""
		reads, owners = [], []
		for step in steps:
			for anchor in anchorsOf(step):
				reads.append({"partition": f"{step['partitionKind']}/{anchor}",
					"select": [{**entry, "s": anchor} if entry.get("s") == "{anchor}" else entry for entry in step["select"]]})
				owners.append((step, anchor))
		return reads, owners

	def storeAnswers(self, reads, cache):
		"""Batch only missing selections; retain the answers in request order."""
		held = cache["store"] if cache is not None else {}
		keys = [json.dumps(read, sort_keys=True) for read in reads]
		if cache and "saved" in cache:
			held.update({k: cache["saved"][k] for k in keys if k in cache["saved"]})
		missing = [read for read, key in zip(reads, keys) if key not in held]
		if missing:
			answers = self.access.storeRead({"reads": missing})["results"]
			held.update(zip([k for k in keys if k not in held], answers, strict=True))
		return [held[key] for key in keys]

	def populationReads(self, rooted, planned, depths):
		"""Resolve a page hint through the hop that supplies its population."""
		suppliers, requests = defaultdict(dict), {}
		for path in planned["paths"].values():
			for hop, route in zip(rooted.paths[path.get("objectPopulation") or path["population"]], path["hops"]):
				name, alias = route["supplier"], hop.population
				if name and alias in rooted.pages and hop.test is None:
					suppliers[name][alias] = rooted.pages[alias]
		for step in planned["steps"]:
			name = step["step"]
			read = self.reads[name]
			if isinstance(read, ListRead) or not read.parameters:
				continue
			if len(suppliers[name]) != 1:
				raise ValueError(f"{name}: a paged request must supply one paged population")
			alias, size = next(iter(suppliers[name].items()))
			limit = next(p.max for p in read.parameters.values() if p.part == "size")
			size = suppliers[name][alias] = min(size, limit or size)
			requests[name] = [{k: p.first + i if p.part == "number" else size for k, p in read.parameters.items()}
				for i in range(depths.get((alias, name), 1))]
			if not step["requires"]:
				step.update(requestFor(read, planned["seed"][rooted.input.name], requests[name][0]))
		return suppliers, requests

	def pageOutput(self, rooted, suppliers, depths, pages, name, output, index):
		"""Keep the requested prefix of a whole system response before following its keys."""
		if output["status"] != "ok":
			return output
		for alias, size in suppliers.get(name, {}).items():
			sources = {s.scope.source for s in self.scopes if self.targetModel.isA(s.scope.target, rooted.populations[alias].type)}
			logs = output["logs"]
			rows = list(dict.fromkeys(c["s"] for log in logs for c in log.claims if c.get("s") and log.instances[c["s"]]["type"] in sources))
			depth = depths.get((alias, name), 1)
			end = depth * size
			read = self.reads[name]
			if not isinstance(read, ListRead) and read.parameters:
				if index % depth == depth - 1 and len(rows) == size:
					pages.setdefault(alias, {})[name] = {"step": name, "after": end}
				if len(rows) > size:
					raise ValueError(f"{name}: response exceeds requested page size")
				continue
			if len(rows) <= end:
				continue
			pages.setdefault(alias, {})[name] = {"step": name, "after": end}
			hidden = set(rows[end:])
			logs = [replace(log, instances={k: v for k, v in log.instances.items() if k not in hidden},
				claims=[c for c in log.claims if c.get("s") not in hidden], retractions=[c for c in log.retractions if c.get("s") not in hidden]) for log in logs]
			output = {**output, "logs": logs}
			if read.provides:
				state = self.sourceState(logs)
				discover = getattr(self.access, "discover", self.discoverKeys)
				output["discovered"] = list(discover(state, read.provides))
		return output

	async def runReads(self, view: str, seed: dict, fields: list[str] | None = None, now: str | None = None, **options):
		"""Run the store reads of the first wave, the system's reads, then the later store reads, and keep each claim
		from its slot's holder (spec-09 "Reads and waves")."""
		rooted = self.views[view]
		planned = await HexaViewOperator.plan(self, view, seed, fields)
		# NOTE: When `rootHandle` gives the root's handle from the seed, the root's store read needs no system read.
		early = planned["root"]["handle"]
		first = [step for step in self.storePlan(view, fields, copy.deepcopy(planned))["storeSteps"] if step["wave"] == 0] if early else []
		reads, owners = self.storeRequests(first, lambda step: [early])
		answers = self.storeAnswers(reads, options.get("cache"))
		pages, depths = {}, options.pop("depths", {})
		suppliers, requests = self.populationReads(rooted, planned, depths)
		page = lambda name, output, index: self.pageOutput(rooted, suppliers, depths, pages, name, output, index)
		result, state, outcomes = await super().runReads(view, seed, fields, now, planned=planned, pageOutput=page, requests=requests, **options)
		result = self.storePlan(view, fields, result)
		# NOTE: A list view's rows each anchor their partitions, read once its list read gave them (spec-09 "Rows").
		roots = [row["handle"] for row in result["rows"]] if "rows" in result else [result["root"]["handle"]] if result["root"]["handle"] else []
		graph: Evidence | None = None

		def anchorsOf(step: Json) -> list[str]:
			nonlocal graph
			if step["anchor"] == rooted.root:
				return roots
			graph = graph or Evidence(self.targetModel, state)
			return list(dict.fromkeys(bindings[step["anchor"]] for root in roots for bindings, _ in graph.walk(rooted, step["anchor"], root, lambda hop, bound: None)[0]))

		done = {step["step"] for step in first}
		later, laterOwners = self.storeRequests([step for step in result["storeSteps"] if step["step"] not in done], anchorsOf)
		answers += self.storeAnswers(later, options.get("cache"))
		reads, owners = reads + later, owners + laterOwners
		claims = [claim for claim in state.claims if self.claimHolder(claim, state.instances) in (self.system, None)]
		offAuthority = [claim for claim in state.claims if self.claimHolder(claim, state.instances) not in (self.system, None)]
		ordinal = max((claim["n"] for claim in state.claims), default=0)
		result["steps"] = result["steps"] + result.pop("storeSteps")
		result["store"] = {"versions": {}, "homes": {}, "ordinal": ordinal}
		result["pages"] = pages
		result["offAuthority"] = offAuthority
		state = Observations(state.obs, state.sources, dict(state.instances), claims, [], state.diagnostics)
		for (step, anchor), read, answer in zip(owners, reads, answers):
			self.addStore(result, state, outcomes, step, anchor, read, answer)
		return result, state, outcomes

	def addStore(self, result, state, outcomes, step, anchor, read, answer):
		"""Accumulate one selection, preserving its generation and snapshot for continuation."""
		call = {"step": step["step"], "partition": read["partition"]}
		status = "ok" if "error" not in answer else "empty" if answer.get("status") == 404 else "unavailable"
		outcomes[step["step"]].append(ReadOutcome({anchor}, status))
		if status != "ok":
			result["calls"].append({**call, "status": status})
			if status == "unavailable":
				result["gaps"].append({**call, "reason": f"Store.{answer['error']}"})
			return
		store, data = result["store"], answer["observations"]
		generation = answer.get("generation", 1)
		result["calls"].append({**call, "status": status, "head": answer["head"], "generation": generation})
		for handle, item in data["instances"].items():
			state.instances.setdefault(handle, {"type": item["type"]})
		for claim in data["claims"]:
			store["ordinal"] += 1
			claim = {**claim, "n": store["ordinal"]}
			store["homes"][self.subjectOf(claim)] = read["partition"]
			(state.claims if self.claimHolder(claim, state.instances) == self.storeName else result["offAuthority"]).append(claim)
		store["versions"].update({slotKey(slot): slot["version"] for slot in answer["versions"]})
		for population, after in answer.get("pages", {}).items():
			matched = self.matched(self.views[result["view"]])
			alias = next(alias for alias, (kind, name, _) in matched.items() if kind == step["partitionKind"] and name == population)
			pages = result["pages"].setdefault(alias, {})
			key = step["step"] if step["step"] not in pages else f"{step['step']}:{anchor}"
			pages[key] = {**call, "generation": generation, "asOf": read.get("asOf", answer["head"]), "after": after}

	async def open(self, view: str, seed: dict, fields: list[str] | None = None, now: str | None = None, **options) -> tuple[dict, Observations]:
		"""A view's report, with each fact's holder, partition and version, and the state it was projected from."""
		result, state, outcomes = await self.runReads(view, seed, fields, now, **options)
		return self.projectSession(result, state, outcomes), state

	def projectSession(self, result, state, outcomes):
		"""Project the held pages without changing reports already returned."""
		result = {**result, "pages": deepcopy(result["pages"]), "calls": list(result["calls"]), "gaps": list(result["gaps"]),
			"offAuthority": list(result["offAuthority"])}
		result["format"] = "onto.view-report/1"
		result["facts"], result["coverage"] = self.project(state, result, outcomes)
		rooted = self.views[result["view"]]
		store = result.pop("store")
		for fact in result["facts"]:
			field = rooted.selections[rooted.select([fact["field"]])[fact["field"]]].field
			member = fact.get("member", field.member)
			# NOTE: A fact's holder is its own slot's: a keyed field's elements may have different holders.
			fact["holder"] = result["holders"][fact["field"]] if field.relation else \
				self.claimHolder({"s": fact["subject"], "p": member}, state.instances) or result["holders"][fact["field"]]
			fact["writable"] = fact["holder"] == self.storeName and result["writable"][fact["field"]]
			if fact["holder"] == self.storeName:
				slot = {"s": fact["subject"], "p": member, **({"ctx": fact["ctx"]} if "ctx" in fact else {})}
				fact["partition"] = store["homes"].get(fact["subject"])
				fact["version"] = store["versions"].get(slotKey(slot), 0)
		return result

	async def report(self, view: str, seed: dict, fields: list[str] | None = None, now: str | None = None, **options) -> dict:
		"""Explain the reads and facts of a view, each fact with its holder, and the store's with partition and version."""
		return (await self.open(view, seed, fields, now, **options))[0]


def templatePath(template: Json, parameter: str) -> list[str]:
	"""Where a request template takes a parameter's value whole (`"{name}"`), as the keys from its root."""
	token = "{" + parameter + "}"

	def find(item, path):
		if item == token:
			return path
		if isinstance(item, dict):
			return next((found for key, entry in item.items() if (found := find(entry, [*path, key])) is not None), None)
		return None
	found = find(template, [])
	if found is None:
		raise ValueError(f"a list read's keys parameter {parameter} is a whole member of its request")
	return found


def keyQuery(store, request: Any, send, keyOf):
	"""A host's `KeyQuery` (spec-09 "Key queries"): query the store's index as the server (`request`), keep the keys
	`keyOf(anchor, read)` gives for the list read named `read` (None for an anchor of another origin), put them in the list read's request where its keys
	parameter goes, and send it with `send`, a `RequestSend`. Only the list read's answer leaves the host. An include
	no key matches reads nothing; more keys than the parameter takes fail the query."""
	def KeyQuery(query: Json, context: Any = None):
		keys, found, after = query["keys"], [], None
		while True:
			page = store.indexQuery(request, keys["index"], {"filter": keys["filter"], **({"after": after} if after else {})})
			found += [key for row in page["partitions"] if (key := keyOf(row["anchor"], query["read"])) is not None]
			if len(found) > keys["limit"]:
				raise KeySetTooLarge(f"more than {keys['limit']} keys match the query")
			if "next" not in page:
				break
			after = page["next"]
		if keys["mode"] == "include" and not found:
			return {"status": 200, "data": None, "empty": True}
		sent = deepcopy(query["request"])
		target = sent
		for step in keys["at"][:-1]:
			target = target.setdefault(step, {})
		target[keys["at"][-1]] = found
		return send(sent, context)
	return KeyQuery


class KeySetTooLarge(ViewReadError):
	"""An index answer with more keys than the list read's keys parameter takes (spec-09 "Key queries")."""

	reason = "KeySetTooLarge"


def sessionBundle(operator: SessionViewOperator) -> Json:
	"""A session's bundle (spec-09 "Bundles and runtimes"): the view bundle, with the store bundle it reads and appends to."""
	return viewBundle(operator) | {"format": SESSION_BUNDLE_FORMAT, "store": operator.bundle}


class Session:
	"""A client's session: the state of the view it opened, and changes routed to each slot's holder (spec-09 "Changes")."""

	def __init__(self, operator: SessionViewOperator):
		self.operator = operator
		self.report: dict | None = None
		self.state: Observations | None = None
		self.opened: tuple | None = None

	def newHandle(self, type: str) -> str:
		"""A handle for a new instance of `type`, source-qualified in the store's scope with a new UUID as its key, so
		that its origin is the store even when a system produces the type (spec-09 "Origins")."""
		return sourceQualifiedHandle(type, self.operator.scope, type, str(uuid.uuid7()))

	async def open(self, view: str, seed: dict, fields: list[str] | None = None, **options) -> dict:
		"""Read a view and keep its state."""
		cache = options.pop("cache", {"previous": {}, "store": {}, "system": {}})
		depths = options.get("depths", {})
		result, state, outcomes = await self.operator.runReads(view, seed, fields, cache=cache, **options)
		cache.pop("previous")
		self.cache, self.continued, self.depths = cache, [], depths
		self.report = self.operator.projectSession(result, state, outcomes)
		self.opened = (view, seed, fields, options)
		self.result, self.state, self.outcomes = result, state, outcomes
		return self.report

	def affected(self, name, value, output, records, kinds):
		"""List membership can change even when the changed record wasn't on the page."""
		read = self.operator.reads[name]
		if isinstance(read, ListRead):
			types = {read.rows} | {p.of for key, p in read.parameters.items() if isinstance(p, ListFilter) and key in value["parameters"]}
			index = value.get("keys", {}).get("index")
			return any(r["type"] in types for r in records) or any(i["name"] == index and i["kind"] in kinds for i in self.operator.bundle["indexes"])
		for record in records:
			type, key = record["type"], record["key"]
			if type == read.input.path and str(key) == str(value):
				return True
			handle = derivedHandle(type, str(key))
			if any(log.instances.get(handle, {}).get("type") == type for log in output.get("logs", [])):
				return True
		return False

	async def notice(self, notice: Json) -> Json:
		"""Invalidate affected reads, then rebuild the view up to its held page depths."""
		if "records" not in notice and "partitions" not in notice and callable(translate := getattr(self.operator.access, "noticeRecords", None)):
			notice = {"records": translate(notice)}
		records, partitions = notice.get("records", []), set(notice.get("partitions", []))
		kinds = {p.split("/", 1)[0] for p in partitions}
		system, store = self.cache["system"], self.cache["store"]
		previous = {k: v for k, v in system.items() if not self.affected(k[0], json.loads(k[1]), v, records, kinds)}
		held = {k: v for k, v in store.items() if json.loads(k)["partition"] not in partitions}
		if len(previous) == len(system) and len(held) == len(store):
			return self.report
		return await self.refresh(previous, held, self.depths)

	async def refresh(self, previous, held, depths):
		view, seed, fields, options = self.opened
		continued = self.continued
		await self.open(view, seed, fields, cache={"previous": previous, "saved": held, "store": {}, "system": {}}, **{**options, "depths": depths})
		for population, partition in continued:
			cursor = next((c for c in self.result["pages"].get(population, {}).values() if c.get("partition") == partition), None)
			if cursor:
				await self.more(population, cursor)
		self.cache.pop("saved")
		return self.report

	async def more(self, population: str, cursor: Json) -> Json:
		"""Continue one supplier, retaining the other pages already held."""
		pages = self.result["pages"].get(population, {}) if self.opened else {}
		key = next((key for key, held in pages.items() if held == cursor), None)
		if key is None:
			raise ValueError("Unknown or expired population cursor")
		if "partition" not in cursor:
			depths = {**self.depths, (population, key): self.depths.get((population, key), 1) + 1}
			return await self.refresh(self.cache["system"], self.cache["store"], depths)
		step = next(s for s in self.result["steps"] if s["step"] == cursor["step"])
		name = self.operator.matched(self.operator.views[self.result["view"]])[population][1]
		entry = next(item for item in step["select"] if item.get("population") == name)
		read = {k: cursor[k] for k in ("partition", "generation", "asOf")}
		read["select"] = [{**entry, "page": {**entry["page"], "after": cursor["after"]}}]
		answer, = self.operator.storeAnswers([read], self.cache)
		if "error" not in answer:
			self.continued.append((population, read["partition"]))
		else:
			self.cache["store"].pop(json.dumps(read, sort_keys=True))
		if "error" not in answer or answer.get("status") == 410:
			del pages[key]
			if not pages:
				del self.result["pages"][population]
		self.operator.addStore(self.result, self.state, self.outcomes, step, read["partition"].split("/", 1)[1], read, answer)
		self.report = self.operator.projectSession(self.result, self.state, self.outcomes)
		return self.report

	def homes(self, statements: list[Json], types: dict[str, str]) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, Json | None]]]:
		"""Each handle's home partition and population, from the change set's links and the state's; and for each handle
		homed by a link, its parent and the link when a system holds it, which an append must send (spec-08 "Homes")."""
		operator, bundle = self.operator, self.operator.bundle
		homes: dict[str, tuple[str, str]] = {}
		for handle, type in types.items():
			kind = next((item for item in bundle["kinds"] if isA(bundle, type, item["root"]["type"])), None)
			if kind is not None:
				homes[handle] = (f"{kind['kind']}/{handle}", kind["root"]["name"])
		state = list(self.state.claims) if self.state else []
		claims = [(item, False) for item in statements if not item.get("retract")] + [(item, True) for item in state]
		via: dict[str, tuple[str, Json | None]] = {}
		changed = True
		while changed:
			changed = False
			for handle, type in types.items():
				if handle in homes:
					continue
				for kind in bundle["kinds"]:
					for population in kind["populations"]:
						if not isA(bundle, type, population["type"]):
							continue
						for claim, fromState in claims:
							parent = self.linkParent(claim, handle, population)
							if parent is None or parent not in homes or homes[parent][1] != population["parent"] or not homes[parent][0].startswith(kind["kind"] + "/"):
								continue
							homes[handle] = (homes[parent][0], population["name"])
							held = fromState and operator.claimHolder(claim, {item: {"type": kind} for item, kind in types.items()}) != operator.storeName
							via[handle] = (parent, {key: claim[key] for key in ("s", "p", "v", "rel", "roles") if key in claim} if held else None)
							changed = True
							break
						if handle in homes:
							break
					if handle in homes:
						break
		return homes, via

	@staticmethod
	def homeLinks(subjects: list[str], via: dict[str, tuple[str, Json | None]]) -> list[Json]:
		"""The links a system holds that home `subjects`, and their parents up to the anchor, each once."""
		links: list[Json] = []
		for subject in subjects:
			handle, seen = subject, set()
			while handle in via and handle not in seen:
				seen.add(handle)
				parent, link = via[handle]
				if link is not None and link not in links:
					links.append(link)
				handle = parent
		return links

	@staticmethod
	def linkParent(claim: Json, handle: str, population: Json) -> str | None:
		"""The parent a claim links `handle` to along `population`'s link, if it states that link."""
		link = population["link"]
		if "rel" in link:
			roles = claim.get("roles", {})
			return roles.get(link["parentRole"]) if claim.get("rel") == link["rel"] and roles.get(link["memberRole"]) == handle else None
		if claim.get("p") != link["slot"]:
			return None
		targets = referenceHandles(claim.get("v"))
		if link["on"] == "member":
			return targets[0] if claim.get("s") == handle and targets else None
		return claim.get("s") if handle in targets else None

	def batch(self, statements: list[Json], types: dict[str, str], links: list[Json]) -> Json:
		"""An append of statements with the store file's edit source, their slots' versions and the home links."""
		bundle = self.operator.bundle
		claims, retractions, expect, mentioned = [], [], [], set()
		for n, statement in enumerate(statements, 1):
			entry = {key: value for key, value in statement.items() if key not in ("version", "was", "retract")}
			if "version" in statement:
				expect.append({key: entry[key] for key in SLOT_KEYS if key in entry} | {"version": statement["version"]})
			(retractions if statement.get("retract") else claims).append(entry | {"n": n, "src": "e"})
			mentioned.update(item for item in [entry.get("s"), *entry.get("roles", {}).values(), *referenceHandles(entry.get("v"))] if item)
		for link in links:
			mentioned.update(item for item in [link.get("s"), *link.get("roles", {}).values(), *referenceHandles(link.get("v"))] if item)
		return {"requestId": str(uuid.uuid4()), "expect": expect, **({"links": links} if links else {}),
			"observations": {"format": "onto.observations/1", "obs": {"ontology": self.operator.target.namespace, "scope": self.operator.scope},
				"sources": {"e": bundle["edit"]}, "instances": {handle: {"type": types[handle]} for handle in sorted(mentioned) if handle in types},
				"claims": claims, "retractions": retractions}}

	def append(self, partition: str, body: Json) -> Json:
		"""Append a batch; an append without an answer is retried once with the same request ID (spec-08 "Retries"),
		and is `uncertain` if that fails too."""
		access = self.operator.access
		try:
			access.storeAppend(partition, body)
		except OSError:
			try:
				access.storeAppend(partition, body)
			except OSError:
				return {"result": "uncertain", "partition": partition, "requestId": body["requestId"]}
		return {"result": "applied", "partition": partition}

	def moved(self, partition: str, expect: list[Json], versions: list[Json]) -> list[Json]:
		"""The slots that moved since a batch was prepared, each with its current version and value (`v`, none when the
		slot has no value now), read from the partition (spec-09 "Atomic per partition")."""
		moved = [current for wanted, current in zip(expect, versions) if wanted["version"] != current["version"]]
		subjects: dict[str, set[str]] = defaultdict(set)
		for slot in moved:
			subjects[self.operator.subjectOf(slot)].add(slot.get("p") or slot.get("rel") or (f"[{slot['facet']}]" if "facet" in slot else "exists"))
		answer, = self.operator.access.storeRead({"reads": [{"partition": partition,
			"select": [{"s": subject, "slots": sorted(slots)} for subject, slots in subjects.items()]}]})["results"]
		claims = answer.get("observations", {}).get("claims", [])
		values = {slotKey(claim): claim["v"] for claim in claims if "v" in claim}
		return [slot | ({"v": values[slotKey(slot)]} if slotKey(slot) in values else {}) for slot in moved]

	async def changeSource(self, change: Json, *, dryRun: bool = False) -> Json:
		"""Run a direct source change and refresh the cached reads it may have changed."""
		result = await self.operator.changeSource(change, dryRun=dryRun)
		if self.opened and not dryRun:
			subject = change.get("subject", {})
			key = handleKey(subject["handle"], change["type"]) if "handle" in subject else subject.get("key")
			records = [{"type": change["type"], "key": op.get("key", key)} for op in result["operations"]
				if op["status"] in ("applied", "uncertain", "unconfirmed")]
			if records:
				await self.notice({"records": records})
		return result

	async def change(self, changes: Json) -> Json:
		"""Route a change set (spec-09 "Changes"): store-held statements to their home partitions, one batch per partition;
		system-held slots use `changeSource` in the direct-write milestone (spec-10)."""
		operator, bundle = self.operator, self.operator.bundle
		state = self.state.instances if self.state else {}
		types = {handle: item["type"] for handle, item in state.items()} | {handle: item["type"] for handle, item in changes.get("instances", {}).items()}
		statements = [dict(item) for item in changes.get("claims", [])] + [dict(item, retract=True) for item in changes.get("retractions", [])]
		homes, via = self.homes(statements, types)
		results: list[Json] = [{} for _ in statements]
		groups: dict[str, list[int]] = defaultdict(list)
		for index, statement in enumerate(statements):
			subject = operator.subjectOf(statement)
			type = types.get(subject)
			origin = originOf(bundle, subject, type, operator.scope) if type else None
			if origin is None:
				results[index] = {"result": "rejected", "reason": "origin.unknown" if type else "type"}
			elif not holds(bundle, origin, type, statement):
				results[index] = {"result": "readonly"}
			elif subject not in homes:
				results[index] = {"result": "unhomed"}
			else:
				groups[homes[subject][0]].append(index)
		for partition, indexes in groups.items():
			subjects = list(dict.fromkeys(operator.subjectOf(statements[index]) for index in indexes))
			body = self.batch([statements[index] for index in indexes], types, self.homeLinks(subjects, via))
			for call in (self.report or {}).get("calls", []):
				if call.get("partition") == partition and "generation" in call:
					body["generation"] = call["generation"]
					break
			try:
				outcome = self.append(partition, body)
			except StoreError as error:
				if error.error == "precondition":
					outcome = {"result": "conflict", "partition": partition, "moved": self.moved(partition, body["expect"], error.details["versions"])}
				else:
					outcome = {"result": "rejected", "partition": partition, "reason": error.details.get("check", error.error)}
			for index in indexes:
				results[index] = outcome
		if self.opened and (partitions := [p for p, indexes in groups.items() if results[indexes[0]]["result"] == "applied"]):
			await self.notice({"partitions": partitions})
		return {"statements": [{key: statement[key] for key in SLOT_KEYS if key in statement} | result for statement, result in zip(statements, results)]}


__all__ = ["SESSION_BUNDLE_FORMAT", "KeySetTooLarge", "Session", "SessionViewOperator", "keyQuery", "sessionBundle"]

# EOF
