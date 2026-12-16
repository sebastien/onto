"""Module: integrations.hexa.views — plan and retrieve a declared rooted view over a host read catalogue.

A retrieval is one hexa run. A read with a request template is a `RequestSend` effect (an HTTP request, see
`hexa.http`); any other read is a `DocumentFetch` effect answered by the host. Effects are journaled and
replayable, and the reads whose input is known run concurrently.
"""

from __future__ import annotations

from collections import defaultdict
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, DecimalException, InvalidOperation
from fractions import Fraction
from functools import cached_property
from hashlib import sha256
import inspect
import json
from math import isfinite
import re

from hexa.combinators import parallel, pipe, plan, validate
from hexa.core import REGISTRY, member
from hexa.runtime import run
from hexa.shapes import Failure, SelectionRequest, codes, profile
from ...conditions import conditionOutcome, conditionPaths, testValues
from ...expressions import Expression
from ...functions.runtime import arithmetic, numeric
from ...mapping.model import Mapping, MappingLine, MappingScope
from ...mapping.operations import acceptedTypes, correspondenceScopes, correspondenceTarget, namedCorrespondenceScope
from ...observations.model import Observations, activeHandles, canonicalNumber, observationStatus, referenceHandles, timestampValue
from ...observations.operations import mergeObservationLogs, observationsFromJson, observationsToJson, reconcileObservations, sourceToken
from ...observations.rooted import Evidence, Witness, conflicted, inContext, roleValidity
from ...ontology.model import Decl, Model, ResolvedType, ViewInput, ViewLine, ViewPopulation, isSetValued, isSymmetric, unkeyed
from ...ontology.rooted import Field, Hop, RootedView, fieldFor, memberMatches, viewFields, viewLinks
from ...text import FormatError, isName, isPath
from .catalogue import (
	RANGE_OPERATORS, RANGE_TYPES, ListDirection, ListFilter, ListPage, ListRead, ListSearch, ListSort, Operation, OperationCatalogue, ViewRead, followedLinks,
	planReadSteps, readLink, readSelection, sourceKey,
)
from .changes import SourceChange
from .compiler import SELF, MappingCompiler, isMulti
from .operations import HexaBindingOperator, HexaMappingOperator
from .requests import checkListRequest, checkRequest, listRequestFor, requestFor, requestSource, requestTemplate
from .vocabulary import DURATION_MONTHS, DURATION_SECONDS

# -----------------------------------------------------------------------------
#
# DEFINITIONS
#
# -----------------------------------------------------------------------------


@dataclass(slots=True)
class ViewDocument:
	"""One fetched document, its provenance, and collections/keys the source establishes as empty."""

	document: dict
	source: str
	emptyTypes: tuple[str, ...] = ()
	emptyInputs: tuple[str, ...] = ()


class ViewReadError(ValueError):
	"""A source-specific read outcome to record in the report: the read fails with the code `ViewRead.<reason>`."""

	reason = "UnreadableResponse"


RE_REASON = re.compile(r"[A-Za-z][A-Za-z0-9]*")
codes("ViewRead", "UnreadableResponse")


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


def writesViewField(model: Model, scope: MappingScope, line: MappingLine, field: Field) -> bool:
	"""Whether this mapping line writes the directed relation or member of a view field."""
	if not field.relation:
		return bool(line.target and model.isA(scope.target, field.owner) and memberMatches(line.target, field.member))
	for relation, inverse in model.verbs(scope.target, line.verb) if line.verb else ():
		if relation.path == field.relation:
			role = relation.participants[int(inverse)].role
			return model.isA(scope.target, field.owner if role == field.roles[0] else field.other)
	return False


def segmentNeeds(segment) -> set[tuple[str, str]]:
	"""The source rows and members a read supplies for one path step: a lookup needs the rows it looks up and the compared
	attributes of both types (spec-04 Lookups)."""
	if segment.kind == "lookup":
		lookup = segment.lookup
		needs = {(lookup.type, "")} | {(lookup.type, unkeyed(line.attr)) for line in lookup.lines} | {(segment.owner, unkeyed(line.source)) for line in lookup.lines}
		if lookup.min is not None:
			needs.add((lookup.type, unkeyed(lookup.min)))
		return needs
	return {(segment.owner, unkeyed(segment.key))}


def calledValueMap(maps: dict[str, Decl], expr: Expression | None) -> Decl | None:
	"""The value map a single-argument expression calls, if any."""
	return maps.get(expr["call"]) if expr is not None and "call" in expr and len(expr["args"]) == 1 else None


def lineValues(reader, line) -> frozenset | None:
	"""The values a mapping line can give, as a filter compares them: a literal's own, a value map's targets; None for any."""
	expr = line.expr
	if expr is None:
		return None
	for kind in ("text", "number", "boolean"):
		if kind in expr:
			return frozenset([expr[kind]])
	if (decl := calledValueMap(reader.owner.calls.evaluator.maps, expr)) is not None:
		return frozenset(item.toValue for item in decl.mapLines if item.toValue is not None)
	return None


def pathText(expr: dict | None) -> str | None:
	"""The source attribute an expression reads unchanged, as a dotted path; None for any other expression."""
	steps = expr.get("path") if isinstance(expr, dict) else None
	return ".".join(steps) if steps and all(isinstance(step, str) for step in steps) else None


def rangeReversal(source: ResolvedType, target: ResolvedType) -> dict | None:
	"""A plain path's bound type and inverse factor, if the forward conversion preserves exact comparisons."""
	kind = target.builtin
	if kind not in RANGE_TYPES or source.builtin != kind:
		return None
	left, right = source.qualifiers, target.qualifiers
	if any(left.get(name, "?") != right.get(name, "?") for name in ("cur", "period")):
		return None
	if kind == "Percent" and left.get("scale", "?") != right.get("scale", "?"):
		a, b = left.get("scale"), right.get("scale")
		if a not in ("1", "100") or b not in ("1", "100"):
			return None
		factor = Fraction(int(a), int(b))
	elif kind == "Duration" and left.get("unit", "?") != right.get("unit", "?"):
		a, b = left.get("unit"), right.get("unit")
		units = next((table for table in (DURATION_SECONDS, DURATION_MONTHS) if a in table and b in table), None)
		if units is None:
			return None
		factor = Fraction(units[b], units[a])
	else:
		factor = Fraction(1)
	if factor == 1:
		return {"type": kind}
	numerator, denominator = str(factor.numerator), str(factor.denominator)
	# NOTE: A non-terminating forward factor (e.g. months to years) can round a projected value across a bound.
	try:
		arithmetic("divide", [denominator, numerator], exact=True)
	except ValueError:
		return None
	return {"type": kind, "factor": [numerator, denominator]}


def reverseBound(value: object, bound: dict) -> str:
	"""Check the observations encoding and convert the bound without rounding."""
	kind = bound["type"]
	if not isinstance(value, str):
		raise ValueError("a bound is a string-encoded scalar")
	if kind in ("Date", "DateTime"):
		timestampValue(value)
		if ("T" in value) != (kind == "DateTime"):
			raise ValueError(f"expected a {kind}")
		return value
	value = canonicalNumber(value)
	if kind == "Integer" and (number := numeric(value)) != number.to_integral_value():
		raise ValueError("expected an integer")
	if "factor" in bound:
		numerator, denominator = bound["factor"]
		return arithmetic("divide", [arithmetic("multiply", [value, numerator]), denominator], exact=True)
	return value


def readCode(reason: object):
	"""The code of a read unavailable for `reason`: `ViewRead.<reason>`, or `ViewRead.UnreadableResponse`; declared on first use."""
	name = "ViewRead." + (reason if isinstance(reason, str) and RE_REASON.fullmatch(reason) else "UnreadableResponse")
	return REGISTRY[name] if name in REGISTRY else member(name)


def readReason(error: BaseException) -> str:
	"""How a report names a failed read: a `ViewReadError` or `ViewRead` code by its reason, another hexa code
	(a failed request, say) by its qualified name, anything else as `UnreadableResponse`."""
	if isinstance(error, ViewReadError):
		return error.reason if isinstance(error.reason, str) and RE_REASON.fullmatch(error.reason) else "UnreadableResponse"
	if not isinstance(error, Failure) or error.kind not in (Failure.Effect, Failure.Contract):
		return "UnreadableResponse"
	return str(error.code).removeprefix("ViewRead.")


def readDetail(error: BaseException) -> dict:
	"""The message of a failed read, as a report gives it to help resolve the failure: a hexa failure's host cause
	(spelled as its journal records it), or the error itself; none when there is no message."""
	cause = error.__cause__ if isinstance(error, Failure) else error
	return {} if cause is None else {"detail": str(cause) or type(cause).__name__}


def readClassify(error: BaseException) -> dict:
	"""`FailureClassify` for reads: a `ViewReadError` fails with its reason's code, any other error as unreadable."""
	return {"code": readCode(error.reason if isinstance(error, ViewReadError) else None), "transient": getattr(error, "transient", False) is True}


def documentDict(document: ViewDocument) -> dict:
	return {"document": document.document, "source": document.source, "emptyTypes": list(document.emptyTypes), "emptyInputs": list(document.emptyInputs)}


def documentFetch(fetch):
	"""The `DocumentFetch` operation over a host `fetch`; what it raises is classified by `readClassify`."""
	async def DocumentFetch(step, value, context):
		response = fetch(step, value)
		if inspect.isawaitable(response):
			response = await response
		return documentDict(response)
	return DocumentFetch


def keyValue(value: object, builtin: str | None) -> object:
	"""A claim value as a key value: canonical decimal text is a JSON number for numeric keys."""
	if isinstance(value, str) and builtin in ("Integer", "Number"):
		try:
			number = Decimal(value)
		except InvalidOperation:
			return value
		return int(number) if builtin == "Integer" or number == number.to_integral_value() else float(number)
	return value


def responseValue(data: object, path: str) -> object:
	"""The value at a dotted path of a response, or None."""
	for step in path.split("."):
		data = data.get(step) if isinstance(data, dict) else None
	return data


def checkDeclaration(read):
	"""Validate the response checks before exporting a catalogue."""
	checks = read.checks
	def path(value):
		return isinstance(value, str) and all(value.split("."))
	if read.request is None or not isinstance(checks, dict) or set(checks) - {"id", "deleted", "collections"}:
		raise ValueError("expected response checks on a request")
	if "id" in checks and isinstance(read, ListRead):
		raise ValueError("a list query has no requested record id")
	collections = checks.get("collections", {})
	if not isinstance(collections, dict) or not all(map(path, collections)):
		raise ValueError("collections must map response paths to checks")
	for rule in collections.values():
		if not isinstance(rule, dict) or set(rule) - {"deleted", "emptyInputs", "emptyTypes"}:
			raise ValueError("invalid collection checks")
		for key in ("emptyInputs", "emptyTypes"):
			if key in rule and (not isinstance(rule[key], list) or not all(map(path, rule[key]))):
				raise ValueError(f"{key} must list names")
	if "id" in checks and not path(checks["id"]) or any("deleted" in rule and not path(rule["deleted"]) for rule in (checks, *collections.values())):
		raise ValueError("id and deleted must name response paths")


def checkedResponse(data, value, checks):
	"""Apply declared checks to a private response copy before the host sees it."""
	def deleted(record, rule):
		flag = responseValue(record, rule["deleted"]) if "deleted" in rule else None
		if not isinstance(record, dict) or flag is not None and not isinstance(flag, bool):
			raise ViewReadError("Expected a record with an optional boolean deletion flag")
		return flag

	if "id" in checks:
		actual = responseValue(data, checks["id"])
		if isinstance(actual, bool) or actual != value:
			error = ViewReadError("Response id does not match the requested key")
			error.reason = "IdentityMismatch"
			raise error
	if deleted(data, checks):
		error = ViewReadError("The requested record was deleted")
		error.reason = "Deleted"
		raise error
	empty = {"emptyTypes": [], "emptyInputs": []}
	for path, rule in checks.get("collections", {}).items():
		rows = responseValue(data, path)
		if not isinstance(rows, list):
			raise ViewReadError(f"Expected a collection at {path}")
		rows[:] = [row for row in rows if not deleted(row, rule)]
		if not rows:
			for key in empty:
				empty[key].extend(rule.get(key, []))
	return empty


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
		# The mapping lines by what they write, and what each needs and gives (`fieldCandidates`), computed once.
		self.linesByMember: dict | None = None
		self.linesByRelation: dict | None = None
		self.fieldLinesCache, self.lineFactsCache, self.lineReferenceCache, self.lineOriginsCache = {}, {}, {}, {}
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
		# Each list view's list read, and the query table compiled from it (DEC0038).
		self.listQueries = {name: self.listQuery(name, view, step) for name, view in self.views.items() if view.many
			for step in self.steps[name] if isinstance(self.reads[step], ListRead)}

	# -- List views ---------------------------------------------------------------

	def listQuery(self, name: str, view: RootedView, step: str) -> dict:
		"""Build the list view's query table: its filters and sorts and how they reach the list read (spec-09)."""
		read = self.reads[step]
		table = {"read": step, "filters": {}, "sorts": {}}
		spellings = {key: spelling for spelling, key in view.defaults.items()}
		page = {}
		for parameter, item in read.parameters.items():
			if isinstance(item, ListSort):
				table["sort"] = parameter
				if item.multiple:
					table["multipleSort"] = True
				if item.default is not None:
					table["sortDefault"] = item.spellings[item.default]
					if item.defaultDirection != "asc":
						table["sortDefaultDirection"] = item.defaultDirection
				if item.sourceFields:
					table["sourceSorts"] = {attr: item.spellings[attr] for attr in item.sourceFields}
			elif isinstance(item, ListDirection):
				table["direction"] = parameter
			elif isinstance(item, ListSearch):
				table["search"] = parameter
			elif isinstance(item, ListPage):
				page[item.part] = parameter
				if item.part == "number":
					page["first"] = item.first
				elif item.max is not None:
					page["max"] = item.max
		if page:
			table["page"] = page
		rootScopes = [scope for scope in correspondenceScopes(self.sourceModel, self.mapping, read.rows)
			if scope.target == self.rootTargets[name] or self.targetModel.isA(self.rootTargets[name], scope.target)]
		sources, matches, routes = {}, None, defaultdict(set)
		filterOwners = {item.of or read.rows for item in read.parameters.values() if isinstance(item, ListFilter)}
		for key, projection in view.selections.items():
			field, population = projection.field, projection.population
			root = population == view.root
			if root and not field.other:
				owner, scopes = read.rows, rootScopes
			else:
				if not filterOwners or projection.contextPopulation:
					continue
				if matches is None:
					matches = self.correspondences(view, self.steps[name], sources)
					for path in view.paths.values():
						hops = [hop for hop in path if hop.test is None]
						if hops:
							hop = hops[-1]
							for a, b, _ in sources.get(hop.key, ()):
								routes[a if hop.reverse else b].add(tuple((h.field, h.reverse) for h in hops))
				guarded = view.guardedLinks.get((population, field.relation, field.roles))
				if any(hop.test is not None or not matches[hop.key] or matches[hop.key][0]["supplier"] != step
					for hop in view.paths[guarded or population]):
					continue
				owners = {subject for subject, _, _ in sources.get(key, ())}
				if not matches[key] or matches[key][0]["supplier"] != step or len(owners) != 1:
					continue
				owner, = owners
				if owner not in filterOwners:
					continue
				# NOTE: Root predicates may follow `$` to another projection of this record, not a reference to another record.
				if owner == read.rows and any(not all(same for _, _, same in sources[hop.key]) for hop in view.paths[population]):
					continue
				if owner != read.rows and len(routes[owner]) > 1:
					continue
				scopes = rootScopes if root else correspondenceScopes(self.sourceModel, self.mapping, owner)
			groups = [[line for line in scope.lines if not line.candidate
				and (line.verb == field.member and writesViewField(self.targetModel, scope, line, field) if field.relation
					else line.target and unkeyed(line.target) == field.member and self.targetModel.isA(scope.target, field.owner))]
				for scope in scopes]
			groups = [group for group in groups if group]
			if (not root or field.other) and len(groups) != 1:
				continue
			lines = [line for group in groups for line in group]
			requires = {}
			source, values = self.fieldSource(owner, lines)
			if source is None and len(lines) == 1 and lines[0].when and not field.other:
				source, values = self.fieldSource(owner, [replace(lines[0], when=None)])
				requires = self.requiredFilters(read, owner, source, lines[0].when)
				if not requires:
					continue
			if source is None or values == {}:
				continue
			spelling = spellings.get(key, key)
			location = {"of": owner, "population": population} if not root else {}
			filters = {}
			for parameter, item in read.parameters.items():
				if isinstance(item, ListFilter) and (item.of or read.rows) == owner and item.attr == source:
					entry = {"parameter": parameter, **location, **({"requires": requires} if requires else {})}
					if values is not None:
						if item.operator not in ("eq", "in"):
							continue
						entry["values"] = values
					elif field.other:
						if item.operator not in ("eq", "in", "exists") or len(lines) != 1:
							continue
						attr = self.sourceModel.lookup(owner, source)
						reference = self.sourceModel.resolveType(attr.type, attr.ann)
						keyAttr = sourceKey(self.sourceModel, reference.path) if reference.kind in ("entity", "relation") else None
						if keyAttr is None:
							continue
						entry["reference"] = {"path": reference.path, "attr": keyAttr}
					elif item.operator in RANGE_OPERATORS:
						if len(lines) != 1 or lines[0].qualifiers or projection.contextPopulation:
							continue
						sourceAttr = self.sourceModel.lookup(owner, source)
						targetAttr = self.targetModel.lookup(field.owner, field.member)
						if isMulti(self.targetModel, targetAttr):
							continue
						bound = rangeReversal(self.sourceModel.resolveType(sourceAttr.type, sourceAttr.ann),
							self.targetModel.resolveType(targetAttr.type, targetAttr.ann))
						if not bound:
							continue
						# NOTE: An endpoint comparing a date-time by day takes the day as the bound (DEC0045).
						entry["bound"] = {"type": "Date"} if item.days else bound
					filters[item.operator] = entry
				elif not requires and root and not field.other and isinstance(item, ListSort) and source in item.spellings and values is None:
					table["sorts"][spelling] = item.spellings[source]
			if values is not None and any(isinstance(sources, list) for sources in values.values()):
				# NOTE: A target value standing for several source values filters by the list read's `in`; without one,
				# `eq` takes the values that stand for one (spec-09 "Key queries", DEC0039).
				if "in" in filters:
					filters["eq"] = filters["in"]
				elif "eq" in filters:
					singletons = {value: sources[0] for value, sources in values.items() if len(sources) == 1}
					if singletons:
						filters["eq"]["values"] = singletons
					else:
						del filters["eq"]
			if filters:
				table["filters"][spelling] = filters
		return table

	def requiredFilters(self, read: ListRead, owner: str, source: str | None, condition: dict) -> dict:
		"""Translate a conjunction of tests on other attributes to source filters, or refuse the whole line."""
		if not source or "." in source:
			return {}
		slot = self.sourceModel.lookup(owner, source)
		if slot is None or isMulti(self.sourceModel, slot):
			return {}
		required = {}
		for test in condition.get("all", [condition]):
			attr, values = pathText(test), testValues(test)
			if not attr or "." in attr or attr == source or not values:
				return {}
			slot = self.sourceModel.lookup(owner, attr)
			if slot is None or isMulti(self.sourceModel, slot):
				return {}
			kind = self.sourceModel.resolveType(slot.type, slot.ann)
			if kind.kind != "vocab" and kind.builtin != "Text":
				return {}
			options = {item.operator: key for key, item in read.parameters.items()
				if isinstance(item, ListFilter) and (item.of or read.rows) == owner and item.attr == attr}
			if len(values) == 1 and "eq" in options:
				key, value = options["eq"], values[0]
			elif "in" in options:
				key, value = options["in"], values
			else:
				return {}
			if key in required:
				return {}
			required[key] = value
		return required

	def fieldSource(self, owner: str, lines: list[MappingLine]) -> tuple[str | None, dict | None]:
		"""The source attribute a field's mapping lines read, and, unless one line passes its value unchanged, each target
		value's source value or values; none if the attribute alone does not give the target value (spec-09 "Key queries")."""
		literals = [line for line in lines if isinstance(line.expr, dict) and isinstance(line.expr.get("text"), str)]
		readers = [line for line in lines if line not in literals]
		if len(readers) > 1:
			return None, None
		reader = readers[0] if readers else None
		expr = reader.expr if reader is not None else None
		decl = calledValueMap(self.valueMaps, expr)
		if reader is not None and reader.when is None and not literals and decl is None:
			return pathText(expr), None
		# NOTE: Repeated lines test one path, sharing no value, at most one without `when` (spec-04 Mappings): when that
		# path is the attribute the field's line reads, or the literal lines alone test, its value alone gives the field's.
		read = expr["args"][0] if decl is not None else expr
		path = read.get("path") if isinstance(read, dict) else next((line.when.get("path") for line in literals if line.when), None)
		source = pathText({"path": path}) if isinstance(path, list) else None
		if source is None:
			return None, None
		listed = {id(line): testValues(line.when) if line.when.get("path") == path else [] for line in lines if line.when is not None}
		if not all(listed.values()):
			return None, None
		if decl is not None:
			if isSetValued(decl):
				return None, None
			forward = {item.fromValue: item.toValue for item in decl.mapLines}
			domain = list(forward)
		else:
			# NOTE: A value passing unchanged, or given by a default literal, is one of the attribute's closed vocabulary.
			forward, domain = None, self.sourceVocabulary(owner, source)
			if domain is None and (reader is not None or any(line.when is None for line in literals)):
				return None, None
		gives = lambda line, value: line.expr["text"] if line in literals else forward.get(value) if forward is not None else value
		default = next((line for line in lines if line.when is None), None)
		values: dict[str, list[str]] = {}
		for value in dict.fromkeys([*(domain or []), *(item for items in listed.values() for item in items)]):
			line = next((line for line in lines if line.when is not None and value in listed[id(line)]), default)
			target = gives(line, value) if line is not None else None
			if target is not None:
				values.setdefault(target, []).append(value)
		if all(len(sources) == 1 for sources in values.values()):
			return source, {target: sources[0] for target, sources in values.items()}
		return source, values

	def sourceVocabulary(self, owner: str, source: str) -> list[str] | None:
		"""The values of the closed vocabulary attribute `source` on its source type `owner`, if any."""
		attr = self.sourceModel.lookupAttributePath(owner, source)
		resolved = self.sourceModel.resolveType(attr.type, attr.ann) if attr is not None else None
		return list(resolved.values or []) if resolved is not None and resolved.kind == "vocab" and not resolved.open else None

	def compileQuery(self, view: str, query: object) -> dict:
		"""A list view's query as its list read's parameters, with the page it asks for (spec-09 "Key queries")."""
		rooted, table = self.views[view], self.listQueries.get(view)
		if table is None:
			raise ValueError(f"{view}: no list read of {rooted.input.path}")
		if not isinstance(query, dict) or set(query) - {"filter", "search", "sort", "page"}:
			raise ValueError(f"{view}: a query is {{filter?, search?, sort?, page?}}")
		parameters, stored, modes, empty = {}, [], set(), False
		search = query.get("search")
		if search is not None and not isinstance(search, str):
			raise ValueError(f"{view}: a search is text")
		if search:
			if "search" not in table:
				raise ValueError(f"Session.Unsearchable: {view}'s list read takes no search")
			parameters[table["search"]] = search
		filter = query.get("filter")
		predicates = [] if filter is None else filter["and"] if isinstance(filter, dict) and set(filter) == {"and"} else [filter]
		if not isinstance(predicates, list):
			raise ValueError(f"{view}: and lists predicates")
		requirements = []
		for predicate in predicates:
			if isinstance(predicate, dict) and set(predicate) == {"not"}:
				# NOTE: A store-held predicate under `not` excludes the keys an index finds (spec-09 "Key queries").
				stored.append(self.storePredicate(view, table, predicate["not"]))
				modes.add("exclude")
				continue
			field = predicate.get("field") if isinstance(predicate, dict) else None
			if isinstance(field, str) and field in table.get("stores", {}):
				stored.append(self.storePredicate(view, table, predicate))
				modes.add("include")
				continue
			operators = [key for key in predicate if key != "field"] if isinstance(predicate, dict) else []
			if len(operators) != 1 or not isinstance(field, str):
				raise ValueError(f"{view}: a predicate names a field and one operator")
			operator, value = operators[0], predicate[operators[0]]
			entry = table["filters"].get(field, {}).get(operator)
			if entry is None:
				raise ValueError(f"Session.Unfilterable: {view} cannot filter {field} by {operator}")
			requirements.extend(entry.get("requires", {}).items())
			parameter = entry["parameter"]
			if "bound" in entry:
				try:
					value = reverseBound(value, entry["bound"])
				except (ValueError, DecimalException) as error:
					raise ValueError(f"Session.Unfilterable: {field}: {error}") from None
			elif "reference" in entry:
				value = self.referenceFilter(field, operator, value, entry["reference"])
				if value is None or value == []:
					empty = True
			elif "values" in entry:
				items = value if operator == "in" else [value]
				if not isinstance(items, list) or any(not isinstance(item, str) or item not in entry["values"] for item in items):
					raise ValueError(f"Session.Unfilterable: {field} has no source value for {value!r}")
				# NOTE: A target value may stand for several source values, which the list read's `in` takes (DEC0039).
				listed = operator == "in" or any(isinstance(entry["values"][item], list) for item in items)
				sources = [source for item in items for source in (entry["values"][item] if isinstance(entry["values"][item], list) else [entry["values"][item]])]
				value = list(dict.fromkeys(sources)) if listed else sources[0]
			if parameter not in parameters:
				parameters[parameter] = value
			elif "bound" in entry:
				key = timestampValue if entry["bound"]["type"] in ("Date", "DateTime") else Decimal
				tighter = max if operator in ("gt", "gte") else min
				parameters[parameter] = tighter(parameters[parameter], value, key=key)
			elif operator == "contains" and parameters[parameter] != value:
				raise ValueError(f"Session.Unfilterable: {field} needs two substring filters")
			else:
				requirements.append((parameter, value))
		for key, required in requirements:
			actual = parameters.get(key, required)
			if isinstance(required, list):
				if not isinstance(actual, list):
					raise ValueError(f"Session.Unfilterable: {key} expects a list")
				parameters[key] = [v for v in actual if v in required]
				empty |= not parameters[key]
			elif actual != required:
				empty = True
			else:
				parameters[key] = required
		sort = query.get("sort", [])
		multiple = table.get("multipleSort", False)
		if not isinstance(sort, list) or not multiple and len(sort) > 1:
			raise ValueError(f"Session.Unsortable: {view} sorts by one field")
		orders = []
		if not sort and "sortDefault" in table:
			orders.append((table["sortDefault"], table.get("sortDefaultDirection", "asc")))
		for item in sort:
			if not isinstance(item, dict) or ("field" in item) == ("source" in item):
				raise ValueError(f"Session.Unsortable: {view} cannot sort by {item!r}")
			names = table.get("sourceSorts", {}) if "source" in item else table["sorts"]
			attr = item.get("source", item.get("field"))
			spelling = names.get(attr) if isinstance(attr, str) else None
			direction = item.get("direction", "asc")
			if spelling is None or direction not in ("asc", "desc") or direction == "desc" and "direction" not in table:
				raise ValueError(f"Session.Unsortable: {view} cannot sort by {item!r}")
			orders.append((spelling, direction))
		if orders:
			parameters[table["sort"]] = [name for name, _ in orders] if multiple else orders[0][0]
			if "direction" in table:
				directions = self.reads[table["read"]].parameters[table["direction"]]
				values = [getattr(directions, direction) for _, direction in orders]
				parameters[table["direction"]] = values if multiple else values[0]
		page = query.get("page") or {}
		# NOTE: A page is no larger than the view's limit hint nor than the system's list answers (spec-09 "List reads").
		limit = rooted.max or 100
		limit = min(limit, table.get("page", {}).get("max", limit))
		size, number = page.get("size", rooted.page or limit), page.get("number", 1)
		if type(size) is not int or type(number) is not int or size < 1 or number < 1:
			raise ValueError(f"{view}: a page has a number from 1 and a positive size")
		if size > limit:
			raise ValueError(f"Session.PageTooLarge: {view} reads at most {limit} rows a page")
		if "number" in table.get("page", {}):
			parameters[table["page"]["number"]] = number - 1 + table["page"]["first"]
		if "size" in table.get("page", {}):
			parameters[table["page"]["size"]] = size
		compiled = {"parameters": parameters, "page": {"number": number, "size": size}, **({"empty": True} if empty else {})}
		if stored:
			indexes = {index for index, _ in stored}
			keys = table.get("keys", {}).get(next(iter(modes))) if len(modes) == 1 else None
			if len(indexes) > 1 or keys is None:
				raise ValueError(f"Session.Unfilterable: {view} filters its store-held fields with one index, all included or all excluded")
			filters = [item for _, item in stored]
			compiled["keys"] = {"index": next(iter(indexes)), "filter": filters[0] if len(filters) == 1 else {"and": filters},
				"mode": next(iter(modes)), **keys}
		return compiled

	def referenceFilter(self, field: str, operator: str, value: object, reference: dict) -> object:
		"""Reverse reference values to source keys. `None` or `[]` means the predicate can match no row."""
		if operator == "exists" and value is True:
			return True
		items = value if operator == "in" else [value]
		if operator == "exists" or not isinstance(items, list) or any(
			not isinstance(item, dict) or set(item) != {"ref"} or not isinstance(item["ref"], str) or not isName(item["ref"]) for item in items):
			raise ValueError(f"Session.Unfilterable: {field} needs a reference, references for in, or exists: true")
		input = ViewInput("reference", reference["path"], reference["attr"])
		reverse = getattr(self.access, "rootValue", None)
		if items and not callable(reverse):
			raise ValueError(f"Session.Unfilterable: {field} needs the host's rootValue")
		keys = list(dict.fromkeys(key for item in items if (key := reverse(input, item["ref"])) is not None))
		return keys if operator == "in" else next(iter(keys), None)

	@staticmethod
	def storePredicate(view: str, table: dict, predicate: object) -> tuple[str, dict]:
		"""A predicate on a store-held field as its index's filter: `eq`, `in`, or `exists` (spec-08 "Indexes")."""
		entry = table.get("stores", {}).get(predicate.get("field")) if isinstance(predicate, dict) else None
		operators = [key for key in predicate if key != "field"] if isinstance(predicate, dict) else []
		if entry is None or len(operators) != 1 or operators[0] not in ("eq", "in", "exists") or operators[0] == "exists" and predicate["exists"] is not True:
			raise ValueError(f"Session.Unfilterable: {view} cannot filter {predicate!r} through an index")
		operator = operators[0]
		return entry["index"], {"exists": entry["column"]} if operator == "exists" else {operator: [entry["column"], predicate[operator]]}

	@cached_property
	def mapProgram(self):
		return self.mapper.compile(self.mapping)

	def refutes(self, step: str, conditions: tuple) -> bool:
		"""Whether the rows a read selects fail one of a mapping line's `(reader, condition)` conditions."""
		fixed = self.rowValues.get(step)
		if not fixed:
			return False
		for reader, condition in conditions:
			def known(steps: list, reader=reader) -> frozenset[str] | None:
				segments = [] if steps == SELF else reader.segments(steps)
				last = segments[-1] if segments else None
				if last is None or not last.owner:
					return None
				return next((values for (kind, member), values in fixed.items()
					if member == last.key and self.sourceModel.isA(last.owner, kind)), None)
			if conditionOutcome(condition, known) is False:
				return True
		return False

	# -- Mapping lines by the fields they write ----------------------------------------

	def linesIndexed(self) -> None:
		"""Index the mapping lines once by what they write: each member path and its dotted prefixes (as `memberMatches`
		reads a line's target), and each relation a line's verb resolves to, with its direction."""
		if self.linesByMember is not None:
			return
		self.linesByMember, self.linesByRelation = defaultdict(list), defaultdict(list)
		for s, reader in enumerate(self.scopes):
			scope = reader.scope
			for l, line in enumerate(scope.lines):
				if line.candidate:
					continue
				if line.target:
					parts = unkeyed(line.target).split(".")
					for end in range(1, len(parts) + 1):
						self.linesByMember[".".join(parts[:end])].append((s, l))
				if line.verb:
					# NOTE: `writesViewField` reads the first of a line's resolved relations with a field's path.
					for relation, inverse in dict((r.path, (r, i)) for r, i in reversed(self.targetModel.verbs(scope.target, line.verb))).values():
						self.linesByRelation[relation.path].append((s, l, relation, inverse))

	def fieldLines(self, field: Field) -> list[tuple[int, int]]:
		"""The mapping lines that write `field` (`writesViewField`), as `(scope, line)` positions in mapping order."""
		found = self.fieldLinesCache.get(field)
		if found is None:
			self.linesIndexed()
			if not field.relation:
				found = [(s, l) for s, l in self.linesByMember.get(field.member, ())
					if self.targetModel.isA(self.scopes[s].scope.target, field.owner)]
			else:
				found = [(s, l) for s, l, relation, inverse in self.linesByRelation.get(field.relation, ())
					if self.targetModel.isA(self.scopes[s].scope.target, field.owner if relation.participants[int(inverse)].role == field.roles[0] else field.other)]
			found = self.fieldLinesCache[field] = sorted(found)
		return found

	def lineFacts(self, s: int, l: int) -> tuple:
		"""What a mapping line needs and gives, whatever field it writes: its subject row type, its conditions, the source
		rows and members it requires, whether it maps its row itself, and the values it can give."""
		key = (s, l)
		facts = self.lineFactsCache.get(key)
		if facts is None:
			reader = self.scopes[s]
			scope, line = reader.scope, reader.scope.lines[l]
			guards = [scope.into, scope.present, scope.ctx, scope.valid]
			# An update scope supplies claims on the referenced instance, not on the update row itself.
			subjectType = reader.exprType(scope.into).path if scope.into else scope.source
			conditions = tuple((reader, condition) for condition in (scope.when, line.when) if condition)
			paths = [path for expr in [*guards, line.expr, *line.qualifiers.values()] for path in reader.paths(expr)]
			paths += [path for _, condition in conditions for path in conditionPaths(condition) if path != SELF]
			required = frozenset({(scope.source, "")} | {need for path in paths for part in reader.segments(path) for need in segmentNeeds(part)})
			facts = self.lineFactsCache[key] = (subjectType, conditions, required, not scope.into and line.expr == {"path": SELF}, lineValues(reader, line))
		return facts

	def lineReference(self, s: int, l: int) -> tuple[str | None, str | None]:
		"""A reference line's source row type behind the referenced instance, and the target type it translates to."""
		key = (s, l)
		if key not in self.lineReferenceCache:
			reader = self.scopes[s]
			scope, line = reader.scope, reader.scope.lines[l]
			kind = reader.exprType(line.expr)
			objectType = kind.path if kind and kind.kind in ("entity", "relation") else None
			dest = line.asType
			if self.mapping.isTargetType(objectType):
				dest, objectType = objectType, None  # No source row stands behind an already-target reference.
			elif not dest and objectType:
				attr = self.targetModel.lookup(scope.target, line.target) if line.target else None
				accepted = acceptedTypes(self.targetModel, scope.target, line.target or line.verb, attr)
				# `{name=N}`: the target type of the scope it names, where several fit the receiver
				dest = (namedCorrespondenceScope(reader.source, self.targetModel, self.mapping, objectType, line.name, accepted).target if line.name
					else correspondenceTarget(reader.source, self.targetModel, self.mapping, objectType, accepted))
			self.lineReferenceCache[key] = (objectType, dest)
		return self.lineReferenceCache[key]

	def lineOrigins(self, s: int) -> list[MappingScope]:
		"""The scopes giving the handle a scope's claims are on: its own, or for an update scope, those of the instance it
		updates, which named scopes can mint separately."""
		if s not in self.lineOriginsCache:
			reader = self.scopes[s]
			scope = reader.scope
			self.lineOriginsCache[s] = [scope] if not scope.into else [origin for origin in
				correspondenceScopes(self.sourceModel, self.mapping, reader.exprType(scope.into).path) if origin.target == scope.target]
		return self.lineOriginsCache[s]

	def fieldCandidates(self, fields: set[Field]) -> tuple[dict, dict]:
		"""Per field, the candidate rows of each mapping line writing it, `(a, b, required, conditions, same)`, and each
		line's subject row type with the values it can give (None: any), for population filters."""
		# A link whose relation has a context can also be written by both roles of the same mapped association.
		roleFields = {f: tuple(fieldFor(self.targetModel, f.association[0], role) for role in f.association[1:])
			for f in fields if f.association and f.association[1] != f.association[2]}
		associationFields = {role for pair in roleFields.values() for role in pair}
		written = fields | associationFields
		lines = {f: self.fieldLines(f) for f in written}
		# NOTE: A line one of the fields written with a reference matches gives every field it writes only the instances its
		# reference translates to: a value field it also writes takes none of its rows.
		referencing = {position for f in written if f.other for position in lines[f]}
		inputs, produces = defaultdict(list), defaultdict(list)
		# Named scopes can mint separate association handles even when their source and target types match.
		rolesWritten = defaultdict(lambda: defaultdict(list))
		writers = defaultdict(list)
		for f in written:
			for position in lines[f]:
				writers[position].append(f)
		for s, l in sorted(writers):
			line = self.scopes[s].scope.lines[l]
			subjectType, conditions, required, same, values = self.lineFacts(s, l)
			objectType, dest = self.lineReference(s, l) if (s, l) in referencing else (None, None)
			for f in writers[s, l]:
				if (s, l) in referencing and not (dest and self.targetModel.isA(dest, f.owner if line.verb and line.verb != f.member else f.other)):
					continue
				a, b = (objectType, subjectType) if line.verb and line.verb != f.member else (subjectType, objectType)
				if f in fields:
					inputs[f].append((a, b, required, conditions, same))
					produces[f].append((subjectType, values))
				if f in associationFields:
					for origin in self.lineOrigins(s):
						rolesWritten[id(origin)][f].append((objectType, dest, required | {(origin.source, "")}, conditions))
		for f, (owner, other) in roleFields.items():
			directions = [(owner, other)]
			if isSymmetric(self.targetModel.get(f.relation)):
				directions.append((other, owner))
			for roles in rolesWritten.values():
				for start, end in directions:
					inputs[f].extend((a, b, ra | rb, ca + cb, False)
						for a, ta, ra, ca in roles.get(start, ()) if self.targetModel.isA(ta, f.owner)
						for b, tb, rb, cb in roles.get(end, ()) if self.targetModel.isA(tb, f.other))
		return inputs, produces

	def correspondences(self, view: RootedView, steps: dict, sources: dict | None = None, rows: dict | None = None) -> dict:
		"""Find each field's supplying read and, when requested, its source row types and same-record links (`sources`),
		and each population's source row types and the read of its rows (`rows`)."""
		fields = {projection.field for projection in view.selections.values()} | {h.field for path in view.paths.values() for h in path}
		inputs, produces = self.fieldCandidates(fields)

		matches = {}
		def admitted(step, candidates):
			return ((a, b, same) for a, b, deps, conditions, same in candidates
				if deps <= self.footprints[step] and not self.refutes(step, conditions))

		def keyedBy(step: str, type: str) -> bool:
			"""Whether a read's input corresponds to instances of `type`: the read of a group for a group's rows."""
			return any(self.targetModel.isA(target, type) or self.targetModel.isA(type, target) for target in self.inputTargets[self.reads[step].key])

		# Backward hops read rows filed under their parent; forward hops name the rows through their incoming link.
		rowTypes = {view.root: set(self.sourceModel.lineage(view.input.path))}
		rowReads, linkReads = {}, {}

		def register(key, candidates, alias, *, reverse=False):
			"""Choose the first eligible supplier, using the population's row origin before step order."""
			kind = view.populations[alias].type
			rowRead = rowReads.get(alias)

			def priority(step):
				if reverse:
					return 0 if keyedBy(step, kind) else 1
				if rowRead is not None:
					return 0 if self.reads[step].key == self.reads[rowRead].key else 1
				if alias in linkReads:
					if step == linkReads[alias]:
						return 0
					return 1 if keyedBy(step, kind) else 2
				return 0

			order = sorted(steps, key=priority)
			supplier = next((s for s in order if any(admitted(s, candidates))), None)
			matches[key] = [{"resolved": True, "supplier": supplier}] if candidates else []
			if sources is not None and supplier is not None:
				sources[key] = set(admitted(supplier, candidates))
			return supplier

		# A population's filters narrow its rows to the types a line can give the tested value (`passing`), before the read
		# of its link is chosen: rows that cannot pass the filter do not decide which read gives the population its rows.
		for alias, path in view.paths.items():
			filters = [h for h in path if h.population == alias and h.test is not None]
			for hop in (h for h in path if h.population == alias):
				candidates = inputs[hop.field]
				if hop.test is None:
					candidates = [c for c in candidates if c[int(hop.reverse)] in rowTypes[hop.parent]]
					passing = self.passing({c[int(not hop.reverse)] for c in candidates}, filters, produces)
					candidates = [c for c in candidates if c[int(not hop.reverse)] in passing]
					rowTypes[alias] = passing
					supplier = register(hop.key, candidates, hop.parent, reverse=hop.reverse)
					(rowReads if hop.reverse else linkReads)[alias] = supplier
				else:
					candidates = [c for c in candidates if c[0] in rowTypes[alias] and (
						not hop.ancestor or c[1] in rowTypes[hop.ancestor])]
					register(hop.key, candidates, alias)
		for key, projection in view.selections.items():
			alias = projection.population
			register(key, [c for c in inputs[projection.field] if c[0] in rowTypes[alias]], alias)
		if rows is not None:
			rows.update(types=rowTypes, reads=rowReads, links=linkReads)
		return matches

	def passing(self, types: set, filters: list, produces: dict) -> set:
		"""The row types some line of which can give each value filter's tested value (spec-06 Rooted retrieval).

		A filter tests a value exactly, and missing evidence cannot satisfy it: a type no line writes the member for, or
		whose lines give only other values, cannot pass. Ancestor tests are not values."""
		for hop in filters:
			if hop.ancestor or not isinstance(hop.test, (str, bool)):
				continue
			lines = produces.get(hop.field, ())
			types = {t for t in types if t is None or any((t == a or self.sourceModel.isA(t, a)) and (values is None or hop.test in values)
				for a, values in lines)}
		return types

	# -- View reach ---------------------------------------------------------------

	def reachRoots(self, input: ViewInput) -> list[str]:
		"""The target types a source key corresponds to: each target of its scope lines that `correspondenceTarget`
		resolves for it."""
		roots = []
		for target in sorted({scope.target for scope in correspondenceScopes(self.sourceModel, self.mapping, input.path)}):
			try:
				resolved = correspondenceTarget(self.sourceModel, self.targetModel, self.mapping, input.path, [target])
			except ValueError:
				continue
			if resolved and self.targetModel.isA(resolved, target):
				roots.append(target)
		return roots

	def reachPlan(self, input: ViewInput, populations: list[ViewPopulation], projections: list[ViewLine]) -> tuple | None:
		"""Plan a path view in memory: its resolved view, each obligation's supplier, and each population's source row types
		and row origin; None when the operator would reject the view."""
		decl = Decl("view", f"{self.target.namespace}/Reach", viewInput=input, viewPopulations=populations,
			viewLines=projections)
		try:
			view = RootedView(self.targetModel, decl)
			steps = planReadSteps(self.targetModel, view, self.reads, self.links)
		except ValueError:
			return None
		rows = {}
		matches = self.correspondences(view, steps, rows=rows)
		return view, {key: entries[0]["supplier"] if entries else None for key, entries in matches.items()}, rows

	def reach(self, input: ViewInput, depth: int = 4) -> dict:
		"""What views seeded by `input` can retrieve, before any is written (`onto.view-reach/1`, spec-06 View reach): the
		links and fields that path views, one chain of links from a root, are supplied by their plans."""
		input.resolve(self.sourceModel)
		if input.many and not any(isinstance(read, ListRead) and read.key == input.key for read in self.reads.values()):
			raise ValueError(f"no list read of {input.path}")
		model, short = self.targetModel, lambda path: path.removeprefix(self.target.namespace + "/")
		order = {name: index for index, name in enumerate(self.reads)}
		roots = self.reachRoots(input)
		memberCache, linkCache = {}, {}

		def fieldsOf(kind: str) -> list[str]:
			if kind not in memberCache:
				memberCache[kind] = viewFields(model, kind)
			return memberCache[kind]

		def linksFrom(kind: str) -> list[tuple[str, str, str]]:
			if kind not in linkCache:
				linkCache[kind] = viewLinks(model, kind)
			return linkCache[kind]

		viaRelations = {link.relation for link in self.links.values()}
		viaRoles = {item for link in self.links.values() if link.association for item in (link.association,
			(link.association[0], link.association[2], link.association[1]))}
		viaAssociations = {association for association, _, _ in viaRoles}
		links, fields = {}, {}

		def note(table: dict, key, supplier: str) -> None:
			suppliers = table.setdefault(key, [])
			if supplier not in suppliers:
				suppliers.append(supplier)
				suppliers.sort(key=order.__getitem__)

		def projections(alias: str, kind: str, every: bool) -> list[ViewLine]:
			members = fieldsOf(kind)
			return [ViewLine(alias, member=member) for member in (members if every else members[:1])]

		def follows(chain: list[ViewPopulation], candidates: list[tuple], every: bool) -> list[tuple]:
			"""Plan the candidate links from a path's last population together, each projecting one field or all; a group
			the operator rejects is split, and a candidate rejected alone is dropped. Gives `(candidate, plan, alias)`."""
			last = chain[-1]
			children = [ViewPopulation(f"c{j}", kind, last.name, member, direction == "<-") for j, (direction, member, kind) in enumerate(candidates)]
			lines = [line for child in children for line in projections(child.name, child.type, every)]
			if not lines:
				# A link itself can be the required default projection, even for a backwards traversal.
				child = children[0]
				subject, other = (child, last) if child.reverse else (last, child)
				field = fieldFor(model, subject.type, child.via, endpoint=other.type)
				lines = [ViewLine(subject.name, member=field.member, target=field.other if field.relation else None)]
			planned = self.reachPlan(input, [*chain, *children], lines)
			if planned is not None:
				return [(candidate, planned, f"c{j}") for j, candidate in enumerate(candidates)]
			if len(candidates) == 1:
				return []
			half = len(candidates) // 2
			return follows(chain, candidates[:half], every) + follows(chain, candidates[half:], every)

		def discovers(owner: str, candidate: tuple) -> bool:
			"""Whether following a link can change the reads a view may take: a link a read discovers keys along, or a role
			of an association such a link goes through."""
			direction, member, kind = candidate
			subject, other = (kind, owner) if direction == "<-" else (owner, kind)
			field = fieldFor(model, subject, member, endpoint=other)
			return field.relation in viaRelations or field.owner in viaAssociations

		def state(view: RootedView, rows: dict, alias: str) -> tuple:
			"""What a population reaches depends on its type, its source row types and origin, and the discovery links
			followed to it."""
			relations, roles = followedLinks(view.paths[alias])
			return (view.populations[alias].type, frozenset(rows["types"][alias]), rows["reads"].get(alias), rows["links"].get(alias),
				frozenset(relations & viaRelations), frozenset(roles & viaRoles))

		frontier, seen = [], set()
		for root in roots:
			chain = [ViewPopulation("p0", root)]
			lines = projections("p0", root, True)
			if not lines:
				# Nothing to project at depth zero, but the root can still seed a path.
				fields.setdefault(short(root), {})
				frontier.append(chain)
				continue
			planned = self.reachPlan(input, chain, lines)
			if planned is None:
				continue
			view, suppliers, rows = planned
			fields.setdefault(short(root), {})
			for member in fieldsOf(root):
				if supplier := suppliers.get(f"p0.{member}"):
					note(fields[short(root)], member, supplier)
			if (key := state(view, rows, "p0")) not in seen:
				seen.add(key)
				frontier.append(chain)
		for _ in range(depth):
			following = []
			for chain in frontier:
				last = chain[-1]
				candidates = linksFrom(last.type)
				grouped = [candidate for candidate in candidates if not discovers(last.type, candidate)]
				# NOTE: Only a discovery link changes the reads a view may take: the other links of a population cannot
				# change each other's plans, and are planned together; the former each alone.
				screened = (follows(chain, grouped, False) if grouped else []) + [found for candidate in candidates
					if candidate not in grouped for found in follows(chain, [candidate], False)]
				supplied = [candidate for candidate, (_, suppliers, _), alias in screened if suppliers.get(alias)]
				planned = (follows(chain, [c for c in supplied if c in grouped], True) if any(c in grouped for c in supplied) else []) + \
					[found for candidate in supplied if candidate not in grouped for found in follows(chain, [candidate], True)]
				for (direction, member, kind), (view, suppliers, rows), alias in planned:
					if not (supplier := suppliers.get(alias)):
						continue
					note(links, (short(last.type), f"{direction} {member}", short(kind)), supplier)
					table = fields.setdefault(short(kind), {})
					for field in fieldsOf(kind):
						if found := suppliers.get(f"{alias}.{field}"):
							note(table, field, found)
					if (key := state(view, rows, alias)) not in seen:
						seen.add(key)
						following.append([*chain, ViewPopulation(f"p{len(chain)}", kind, last.name, member, direction == "<-")])
			frontier = following
			if not frontier:
				break
		return {"format": "onto.view-reach/1",
			"input": {"name": input.name, "path": input.path, "attr": input.attr, **({"many": True} if input.many else {})},
			"roots": [short(root) for root in roots],
			"links": [{"from": a, "link": link, "to": b, "suppliers": suppliers} for (a, link, b), suppliers in sorted(links.items())],
			"fields": {kind: dict(sorted(members.items())) for kind, members in sorted(fields.items())}}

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
		matches = self.correspondences(rooted, steps)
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
						if cache is not None and key in cache["previous"]:
							items.append((name, value, key, {"held": cache["previous"][key]}))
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
						cache["system"][key] = output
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


__all__ = ["HexaViewOperator", "ViewDocument", "ViewRead", "ViewReadError"]

# EOF
