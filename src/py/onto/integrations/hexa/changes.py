"""Module: integrations.hexa.changes — spec-10 direct source changes, run through hexa request effects."""

from __future__ import annotations

from typing import Any as AnyValue
from uuid import uuid4

from hexa.combinators import stage
from hexa.core import Failure
from hexa.http import CODES
from hexa.runtime import run

from ...handles import derivedHandle, handleKey
from ...observations.model import canonicalNumber
from ...observations.operations import observationsFromJson
from ...ontology.model import Ontology
from ...text import FormatError
from .catalogue import CompiledOperation, Operation, OperationCatalogue, originalPaths, readSelection, sourceKey
from .model import BindingProgram
from .requests import requestFor, parameterText, writeRequest
from .stages import cleanValue
from .vocabulary import isAbsent
from .writing import BindingWriteProgram, at, pointerSteps, restoreWire

# -----------------------------------------------------------------------------
#
# DEFINITIONS
#
# -----------------------------------------------------------------------------

# A source record by handle: `{"type", "values", "raw"}`, with the raw wire value of each bound slot.
Records = dict[str, dict]

# The provenance token of the documents a change reads and writes.
CHANGE_SOURCE = "api:change"
EFFECTS = ("update", "create", "delete")


# -----------------------------------------------------------------------------
#
# UTILITIES
#
# -----------------------------------------------------------------------------


@stage
def send(env: AnyValue, request: dict) -> AnyValue:
	return (yield env.RequestSend(request))


@stage
def fetch(env: AnyValue, name: str, key: AnyValue) -> AnyValue:
	return (yield env.DocumentFetch(name, key))


async def exchange(effects: dict, request: dict) -> dict:
	"""One attempt. Only the operation protocol may retry a mutation."""
	try:
		return await run(effects, send, request)
	except Failure as error:
		if error.kind != Failure.Effect:
			raise
		code = str(error.code).removeprefix("Request.")
		status = next((number for number, name in CODES.items() if name == code and name != "Timeout"), None)
		return {"status": status or (400 if code == "Rejected" else 0), "data": None, "message": code}


def stateFor(records: Records) -> dict:
	"""The observation state of `records`: each exists and claims its values."""
	instances, claims = {}, []
	for handle, record in records.items():
		instances[handle] = {"type": record["type"]}
		claims.append({"s": handle, "exists": True})
		claims.extend({"s": handle, "p": name, "v": value} for name, value in record["values"].items())
	return {"instances": instances, "claims": claims}


def validateValues(ontology: Ontology, subject: str, handle: str, values: dict) -> None:
	"""Check `values` as observations of `subject`, so that a malformed change fails before any effect."""
	state = stateFor({handle: {"type": subject, "values": values}})
	for n, claim in enumerate(state["claims"], 1):
		claim.update(n=n, src="d1", by="app:change")
	try:
		observationsFromJson(ontology, state | {"format": "onto.observations/1", "obs": {"ontology": ontology.namespace},
			"sources": {"d1": CHANGE_SOURCE}, "retractions": []})
	except FormatError as error:
		raise ValueError(str(error)) from None


async def recordsFor(effects: dict, programs: list[BindingProgram], document: AnyValue) -> Records:
	"""Keep each bound value alongside its original wire value, keyed by source handle and attribute."""
	records = {}
	for program in programs:
		items = await run(effects, program.stages.DocumentsRead, [{"src": CHANGE_SOURCE, "document": document}])
		if len(items) != 1 or items[0]["gaps"]:
			raise ValueError("operation.read: incomplete record")
		paths = originalPaths(program.binding)
		seen = set()
		for row in items[0]["records"]:
			if row.get("deleted"):
				continue
			if row["handle"] in seen:
				raise ValueError("operation.read: duplicate source handle")
			seen.add(row["handle"])
			values = {key: cleanValue(value, {}) for key, value in row["values"].items() if not isAbsent(value)}
			handle, kind = row["handle"], row["type"]
			record = records.setdefault(handle, {"type": kind, "values": {}, "raw": {}})
			if record["type"] != kind or any(k in record["values"] and record["values"][k] != v for k, v in values.items()):
				raise ValueError("operation.read: ambiguous record")
			record["values"].update(values)
			for slot, path in paths.get(kind, {}).items():
				if slot in values:
					found, value = at(document, pointerSteps(row["source"]) + path)
					if found:
						record["raw"][slot] = value
	return records


async def bodyFor(effects: dict, programs: list[BindingWriteProgram], records: Records, handle: str, changes: dict) -> AnyValue:
	"""Restore originals by slot even when the body and the read name fields differently."""
	current = records[handle]
	state = stateFor(records | {handle: current | {"values": current["values"] | changes}})
	body = {}
	bound = {leaf.key for program in programs for scope in program.scopes if scope.type == current["type"] for leaf in scope.leaves}
	emitted = set()
	for program in programs:
		originals = [{"scope": scope.name, "handle": h, **record} for scope in program.scopes
			for h, record in records.items() if record["type"] == scope.type]
		item = {"src": CHANGE_SOURCE, "state": state, "records": originals, "previous": None}
		for name in ("InstancesUnfold", "FragmentsProject", "OriginalsRestore"):
			item = await run(effects, getattr(program.stages, name), item)
		for scope in program.scopes:
			for fragment in item["fragments"][scope.name]:
				if fragment.get("handle") == handle:
					emitted.update(leaf.key for leaf in scope.leaves if at(fragment["fields"], leaf.steps)[0])
		item = await run(effects, program.stages.DocumentMaterialize, item)
		if item["report"]["gaps"]:
			raise ValueError("operation.body: incomplete write")
		document = item["documents"][0]["document"]
		if len(programs) == 1:
			body = document
			break
		if not isinstance(document, dict) or body.keys() & document.keys():
			raise ValueError("operation.body: overlapping body bindings")
		body.update(document)
	if missing := (changes.keys() & bound) - emitted:
		raise ValueError(f"operation.body: cannot encode {sorted(missing)}")
	return body


# -----------------------------------------------------------------------------
#
# OPERATIONS
#
# -----------------------------------------------------------------------------


class SourceChange:
	"""Validate the entire change before the first host effect."""

	def __init__(self, catalogue: OperationCatalogue, change: dict, effects: dict, readDocument: AnyValue = None):
		self.catalogue, self.readDocument = catalogue, readDocument
		# A transport-level retry could duplicate an uncertain mutation.
		self.effects = effects | {"policy": effects.get("policy", {}) | {"retry": {"default": False}}}
		if not isinstance(change, dict) or not isinstance(change.get("type"), str) or change.get("effect") not in EFFECTS:
			raise ValueError("operation.change: expected source type and effect")
		self.subject, self.effect = change["type"], change["effect"]
		self.key = sourceKey(catalogue.model, self.subject)
		items = change.get("changes", [])
		self.arguments = change.get("arguments", {})
		if not isinstance(items, list) or any(not isinstance(i, dict) or not isinstance(i.get("p"), str) or "v" not in i for i in items):
			raise ValueError("operation.change: expected source slot assignments")
		self.names = catalogue.choose(self.subject, self.effect, [i["p"] for i in items], change.get("operation"))
		declared = set().union(*(catalogue.programs[name].declaration.arguments for name in self.names))
		if not isinstance(self.arguments, dict) or self.arguments.keys() - declared:
			raise ValueError("operation.arguments: undeclared arguments")
		self.changes = {i["p"]: i["v"] for i in items}
		self.spellings = {}
		for name in self.names:
			wire = catalogue.programs[name].wire
			for slot in wire["numbers"] if wire else ():
				if isinstance(value := self.changes.get(slot), str):
					self.changes[slot] = canonicalNumber(value)
					self.spellings[slot] = value
		self.seen = {i["p"]: i["was"] for i in items if "was" in i}
		if self.effect == "create":
			if "subject" in change or self.seen:
				raise ValueError("operation.create: expected initial values only")
			self.value = str(uuid4())
		else:
			identity = change.get("subject")
			if not isinstance(identity, dict) or set(identity) not in ({"handle"}, {"key"}):
				raise ValueError("operation.subject: expected one source handle or key")
			if "key" in identity:
				for name in self.names:
					read = catalogue.reads[catalogue.programs[name].declaration.read]
					if any(scope.type == self.subject and {"each": True} in scope.path.get("path", [])
						for binding in read.bindings for scope in binding.scopes):
						raise ValueError("operation.subject: nested rows require a source handle")
			self.value = identity.get("key")
			if "handle" in identity:
				h = identity["handle"]
				self.value = handleKey(h, self.subject) if isinstance(h, str) else None
				if not self.value or derivedHandle(self.subject, self.value) != h:
					raise ValueError("operation.subject: invalid source handle")
			if type(self.value) not in (str, int) or self.value == "":
				raise ValueError("operation.subject: invalid key")
			attr = catalogue.model.entityAttrs(self.subject)[self.key]
			if catalogue.model.resolveType(attr.type, attr.ann).builtin == "Integer":
				self.value = int(self.value)
				if "handle" in identity and identity["handle"] != derivedHandle(self.subject, str(self.value)):
					raise ValueError("operation.subject: noncanonical numeric handle")
		self.handle = derivedHandle(self.subject, str(self.value))
		for values in (self.changes, self.seen):
			validateValues(catalogue.binder.ontology, self.subject, self.handle, values)

	async def read(self, op: Operation) -> Records | None:
		"""The subject's records from `op`'s preparatory read; none when the read cannot tell."""
		try:
			return await self.readRecords(op)
		except Failure as error:
			if error.kind != Failure.Effect:
				raise
			return None
		except ValueError:
			return None

	async def readRecords(self, op: Operation) -> Records | None:
		"""Run `op`'s read afresh and bind it: empty for an absent record, none for any other refusal."""
		read = self.catalogue.reads[op.read]
		if read.request is None:
			answer = await run(self.effects, fetch, op.read, self.value)
			document = answer["document"]
		else:
			request = requestFor(read, self.value)
			answer = await exchange(self.effects, request)
			if answer["status"] == 404:
				return {}
			if not 200 <= answer["status"] < 300:
				return None
			document = (self.readDocument(op.read, self.value, ["RequestSend", request], answer)["document"]
				if self.readDocument else answer["data"])
		try:
			records = await recordsFor(self.effects, self.catalogue.readPrograms[op.read], document)
			if op.preserveWire and self.handle in records:
				records[self.handle]["original"] = document
			return records
		except Failure as error:
			if error.kind in (Failure.Cancel, Failure.Defect):
				raise
			return None

	async def execute(self, name: str, changes: dict, dry: bool) -> dict:
		"""Run operation `name` for `changes` (spec-10 "Running an update"): read, check, write, send and confirm."""
		program: CompiledOperation = self.catalogue.programs[name]
		op = program.declaration
		entry = {"operation": name, "slots": list(changes)}
		create, delete = self.effect == "create", self.effect == "delete"
		for attempt in range(2):
			if create:
				records = {self.handle: {"type": self.subject, "values": {}, "raw": {}}}
			else:
				records = await self.read(op)
				if records is None:
					return entry | {"status": "uncertain"}
				row = records.get(self.handle)
				if not row or row["type"] != self.subject or str(row["values"].get(self.key, self.value)) != str(self.value):
					return entry | {"status": "conflict", "current": {}}
				records = {h: r for h, r in records.items() if h == self.handle or r["type"] != self.subject}
				current = row["values"]
				read = self.catalogue.reads[op.read]
				for (kind, member), allowed in readSelection(self.catalogue.model, read.selects or {}).items():
					if kind == self.subject and (member not in current or parameterText(current[member]) not in allowed):
						return entry | {"status": "conflict", "current": {member: current.get(member)}}
				if any((slot in current) != (slot in self.seen) or current.get(slot) != self.seen.get(slot) for slot in changes):
					return entry | {"status": "conflict", "current": {k: current[k] for k in changes if k in current}}
			assigned = changes | ({op.key: self.value} if create and op.key else {})
			values = op.arguments | self.arguments | records[self.handle]["values"] | assigned
			if not create:
				values[self.key] = self.value
			if program.body:
				values["body"] = await bodyFor(self.effects, program.body, records, self.handle, assigned)
				if program.wire:
					restoreWire(program.wire, row["original"], values["body"], assigned, self.spellings)
			request = writeRequest(op.request, values)
			if dry:
				return entry | {"status": "planned", "request": request}
			answer = await exchange(self.effects, request)
			status = answer["status"]
			if status == op.conflict:
				if not attempt and self.effect == "update":
					continue
				return entry | {"status": "conflict"}
			if 400 <= status < 500:
				return entry | {"status": "rejected", "message": answer.get("message") or answer.get("data")}
			success = 200 <= status < 300
			if create:
				if not success:
					if op.key and not attempt:
						continue
					return entry | {"status": "uncertain"}
				try:
					rows = await recordsFor(self.effects, program.response, answer["data"])
				except (ValueError, Failure) as error:
					if isinstance(error, Failure) and error.kind in (Failure.Cancel, Failure.Defect):
						raise
					rows = {}
				keys = [r["values"][self.key] for r in rows.values() if r["type"] == self.subject and self.key in r["values"]]
				return entry | ({"status": "applied", "key": keys[0]} if len(keys) == 1 else {"status": "unconfirmed"})
			if delete and success:
				return entry | {"status": "applied"}
			after = await self.read(op)
			if after is None:
				return entry | {"status": "uncertain"}
			if delete:
				confirmed = not after
			else:
				saved = after.get(self.handle, {})
				confirmed = saved.get("type") == self.subject and changes.items() <= saved["values"].items()
			return entry | {"status": "applied" if confirmed else "unconfirmed" if success else "uncertain"}

	async def apply(self, dry: bool) -> dict:
		"""Run the chosen operations in order, each with the changed slots its body writes."""
		remaining, results = dict(self.changes), []
		for name in self.names:
			slots = self.catalogue.programs[name].slots
			assigned = {k: remaining.pop(k) for k in list(remaining) if k in slots}
			results.append(await self.execute(name, assigned, dry))
		return {"operations": results}


__all__ = ["SourceChange"]

# EOF
