"""Module: integrations.hexa.catalogue — a host's declared reads and operations: the prerequisite graph a rooted view
can use (spec-06) and the compiled source operations a change can choose from (spec-10)."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from itertools import combinations
from typing import TYPE_CHECKING

from ...binding.model import Binding
from ...conditions import conditionFromJson, parseCondition, testValues
from ...ontology.model import Model, ViewInput
from ...ontology.rooted import Field, RootedView, fieldFor
from ...text import annotation, isPath
from .compiler import isMulti
from .requests import RE_PLACEHOLDER, REQUEST_KEYS, templateStrings

if TYPE_CHECKING:
	from .model import BindingProgram
	from .operations import HexaBindingOperator
	from .writing import BindingWriteProgram

# -----------------------------------------------------------------------------
#
# DEFINITIONS
#
# -----------------------------------------------------------------------------


@dataclass(slots=True)
class ViewRead:
	"""A catalogue read with a source key, bindings and an optional key its output discovers.

	`request` is the effect template and `source` its provenance template; without a request the host fetches it.
	`selects` records the source rows' known attribute values, e.g. `{"Exchange/Listing": "Venue:XNYS"}`.
	`via` restricts key discovery to views that follow the named link or when that link is a composition.
	"""

	input: ViewInput
	bindings: list[Binding]
	provides: ViewInput | None = None
	request: dict | None = None
	source: str | None = None
	selects: dict[str, str | dict] | None = None
	via: str | None = None
	checks: dict | None = None
	parameters: dict[str, ListPage] = field(default_factory=dict)

	def __post_init__(self):
		if not self.parameters:
			return
		if not isinstance(self.request, dict) or self.input.name in self.parameters or len(self.parameters) != 2 or not all(
			isinstance(p, ListPage) for p in self.parameters.values()) or {p.part for p in self.parameters.values()} != {"number", "size"}:
			raise ValueError("a paged record request needs distinct number and size parameters")
		parts = [self.request.get(k) for k in ("query", "body", "headers")]
		names = {name for text in templateStrings(parts) for name in RE_PLACEHOLDER.findall(text)}
		if names - {self.input.name} != self.parameters.keys():
			raise ValueError("page parameters must match request placeholders")

	@property
	def key(self) -> str:
		return self.input.key


# NOTE: A list read's parameters (spec-09 "List reads"), each filling one `{name}` placeholder of its request.

RANGE_OPERATORS = ("gt", "gte", "lt", "lte")
RANGE_TYPES = ("Date", "DateTime", "Integer", "Number", "Amount", "Percent", "Duration")
LIST_OPERATORS = ("eq", "in", "exists", "contains", *RANGE_OPERATORS)


@dataclass(slots=True, frozen=True)
class ListFilter:
	"""A filter on a source attribute of the rows and the operator the endpoint applies.

	`of` names a related source type supplied by the list. `spelling`, when given, wraps the parameter at `{value}`.
	`absent` overrides the read's treatment of this placeholder when it has no value. `days` declares that the endpoint
	compares a date-time attribute by its day: its bounds are dates (DEC0045)."""

	attr: str
	operator: str
	spelling: object = None
	of: str | None = None
	absent: str | None = None
	days: bool = False


@dataclass(slots=True, frozen=True)
class ListKeys:
	"""The rows' keys to `include` or to `exclude`, at most `limit` of them."""

	mode: str
	limit: int


@dataclass(slots=True, frozen=True)
class ListSort:
	"""The source attributes the endpoint sorts by, with its spelling of each; `default`, the attribute it sorts by,
	when a query gives no sort. Only sourceFields can be requested directly by source name."""

	spellings: dict[str, str]
	default: str | None = None
	defaultDirection: str = "asc"
	sourceFields: tuple[str, ...] = ()
	multiple: bool = False


@dataclass(slots=True, frozen=True)
class ListDirection:
	"""The values the endpoint takes for an ascending and a descending sort (DEC0038)."""

	asc: object
	desc: object


@dataclass(slots=True, frozen=True)
class ListSearch:
	"""A text the endpoint matches across its rows, as it does: their names, numbers or any field (DEC0038)."""


@dataclass(slots=True, frozen=True)
class ListPage:
	"""The page `size`, at most `max` rows when the system bounds it, or the page `number`, counted from `first`."""

	part: str
	first: int = 0
	max: int | None = None

	def __post_init__(self):
		if self.max is not None and (self.part != "size" or type(self.max) is not int or self.max < 1):
			raise ValueError("a page's number takes no max; a page's size takes a positive one")


@dataclass(slots=True)
class ListRead:
	"""A system's list endpoint (spec-09 "List reads"): the source type of its rows, the bindings that read them, a
	request template with a placeholder per parameter, and where the response gives the number of matching rows.
	`absent` is how a request carries a parameter a query leaves out: its members are left out (`omit`), or are `null`
	(`null`) for an endpoint that requires every member (DEC0038).

	A view operator sets `input`, the rows' key, which a list view's parameter names."""

	rows: str
	bindings: list[Binding]
	request: dict
	parameters: dict[str, ListFilter | ListKeys | ListSort | ListDirection | ListPage | ListSearch]
	total: str | None = None
	absent: str = "omit"
	input: ViewInput | None = field(default=None, init=False)
	provides: ViewInput | None = None
	source: str | None = field(default=None, init=False)
	selects: dict | None = field(default=None, init=False)
	via: str | None = None
	checks: dict | None = None

	@property
	def key(self) -> str:
		return self.input.key

	def bound(self, model: Model) -> ListRead:
		"""A copy with a resolved row key and filter types, after checking its parameters."""
		key = sourceKey(model, self.rows)
		if key is None:
			raise ValueError(f"the rows of a list read are of a source type with one {{key}} attribute, not {self.rows}")
		kinds: dict[type, list[str]] = {}
		parameters = dict(self.parameters)
		boundTypes = {kind for binding in self.bindings for scope in binding.scopes for kind in model.lineage(scope.type)}
		for name, parameter in self.parameters.items():
			kinds.setdefault(type(parameter), []).append(name)
			owner = self.rows
			if isinstance(parameter, ListFilter) and parameter.of is not None:
				decl = model.get(parameter.of) or model.get(f"{model.ontology.namespace}/{parameter.of}")
				if decl is None or decl.path not in boundTypes:
					raise ValueError(f"{name}: related source type {parameter.of} is not bound by the list read")
				owner = decl.path
				parameters[name] = replace(parameter, of=owner)
			attrs = [parameter.attr] if isinstance(parameter, ListFilter) else list(parameter.spellings) if isinstance(parameter, ListSort) else []
			if isinstance(parameter, ListSort):
				if not isinstance(parameter.multiple, bool):
					raise ValueError(f"{name}: multiple must be a boolean")
				if parameter.default is not None and parameter.default not in parameter.spellings:
					raise ValueError(f"{name}: a list sort's default is one of its attributes")
				if parameter.defaultDirection not in ("asc", "desc"):
					raise ValueError(f"{name}: a sort direction is asc or desc")
				if parameter.defaultDirection == "desc" and (parameter.default is None or not any(isinstance(p, ListDirection) for p in parameters.values())):
					raise ValueError(f"{name}: a descending default requires an attribute and a direction parameter")
				if isinstance(parameter.sourceFields, str) or any(attr not in parameter.spellings for attr in parameter.sourceFields):
					raise ValueError(f"{name}: sourceFields must name declared sort attributes")
			if isinstance(parameter, ListFilter) and parameter.operator not in LIST_OPERATORS:
				raise ValueError(f"{name}: a list filter's operator is one of {', '.join(LIST_OPERATORS)}")
			if isinstance(parameter, ListFilter) and parameter.absent not in (None, "omit", "null"):
				raise ValueError(f"{name}: an absent filter is left out (omit) or null")
			if isinstance(parameter, ListPage) and parameter.part not in ("number", "size"):
				raise ValueError(f"{name}: a list page parameter is its number or its size")
			for attr in attrs:
				slot = model.lookup(owner, attr)
				if slot is None:
					raise ValueError(f"{name}: no attribute {attr} on {owner}")
				if not isinstance(parameter, ListFilter) or not (parameter.days or parameter.operator in RANGE_OPERATORS):
					continue
				kind = model.resolveType(slot.type, slot.ann)
				if parameter.days and (parameter.operator not in RANGE_OPERATORS or kind.builtin != "DateTime"):
					raise ValueError(f"{name}: a day filter is a range filter on a date-time, not {parameter.operator} on {owner}.{attr}")
				if kind.builtin not in RANGE_TYPES or isMulti(model, slot):
					raise ValueError(f"{name}: a range filter needs one date, date-time or numeric value on {owner}.{attr}")
		if len(kinds.get(ListSort, [])) > 1 or len(kinds.get(ListDirection, [])) > 1 or kinds.get(ListDirection) and not kinds.get(ListSort):
			raise ValueError("a list read has at most one sort parameter, and a direction only with it")
		if len(kinds.get(ListSearch, [])) > 1:
			raise ValueError("a list read has at most one search parameter")
		if self.absent not in ("omit", "null"):
			raise ValueError("a list read's absent parameters are left out (omit) or null")
		parts = [parameter.part for parameter in self.parameters.values() if isinstance(parameter, ListPage)]
		if len(parts) != len(set(parts)):
			raise ValueError("a list read has at most one page number and one page size")
		if self.provides and (self.provides.path == self.rows or self.provides.many):
			raise ValueError("a list read provides a scalar key of a related type")
		read = replace(self, parameters=parameters)
		read.input = ViewInput("query", self.rows, key, many=True)
		return read


# NOTE: Source operations (spec-10 "Declaration"), declared beside the reads.


@dataclass(slots=True)
class Operation:
	"""A host declaration alongside its reads. Arguments map names to defaults."""

	effect: str
	subject: str
	body: list[Binding]
	request: dict
	read: str | None = None
	arguments: dict = field(default_factory=dict)
	response: list[Binding] = field(default_factory=list)
	key: str | None = None
	conflict: int | None = None
	preserveWire: bool = False
	nullableParents: tuple[str, ...] = ()
	version: tuple[str, str] | None = None


@dataclass(slots=True)
class CompiledOperation:
	"""An operation's write and response programs, the subject `slots` its body writes and those its read leaves `unread`."""

	declaration: Operation
	body: list[BindingWriteProgram]
	response: list[BindingProgram]
	slots: set[str]
	unread: set[str]
	wire: dict | None = None


# -----------------------------------------------------------------------------
#
# OPERATIONS
#
# -----------------------------------------------------------------------------


def sourceKey(model: Model, owner: str) -> str | None:
	"""The type's single declared key, or none."""
	if model.get(owner) is None:
		return None
	keys = [name for name, attr in model.entityAttrs(owner).items() if annotation(attr.ann, "key") is True]
	return keys[0] if len(keys) == 1 else None


def readSelection(model: Model, selects: dict[str, str | dict]) -> dict[tuple[str, str], frozenset[str]]:
	"""What a read selects as `{(source type, member): allowed values}`."""
	fixed = {}
	for kind, condition in selects.items():
		decl = model.get(kind)
		if decl is None or decl.kind != "entity":
			raise ValueError(f"a read selects the rows of a source entity, not {kind}")
		parsed = parseCondition(condition, binding=False) if isinstance(condition, str) else conditionFromJson(condition, binding=False)
		for test in parsed["all"] if "all" in parsed else [parsed]:
			steps = test.get("path", [])
			member = ".".join(steps) if steps and all(isinstance(step, str) for step in steps) else ""
			if not member or not testValues(test) or model.lookup(kind, member) is None:
				raise ValueError(f"{kind}: a read selects rows by values of their own attributes, joined by &")
			if any((attr := model.lookup(kind, ".".join(steps[:end]))) and isMulti(model, attr) for end in range(1, len(steps) + 1)):
				raise ValueError(f"{kind}: a read selects by single-valued attributes, not {member}")
			if (kind, member) in fixed:
				raise ValueError(f"{kind}: a read selects {member} once")
			fixed[kind, member] = frozenset(testValues(test))
	return fixed


def readLink(model: Model, inputTargets: dict[str, set[str]], step: str, read: ViewRead) -> Field:
	"""Resolve the binary link from the read's input to the key it discovers."""
	owner, _, spelling = read.via.partition(".")
	member, colon, target = (part.strip() for part in spelling.partition(":"))

	def endMatches(key: str, end: str) -> bool:
		return any(model.isA(kind, end) or model.isA(end, kind) for kind in inputTargets[key])

	try:
		if read.provides is None:
			raise ValueError("a link discovers a provided key")
		if colon and not isPath(target):
			raise ValueError("a link qualifier must be a target type path")
		verbs = model.verbs(owner, member)
		if not colon and len(verbs) > 1:
			ends = {relation.participants[int(not inverse)].type for relation, inverse in verbs}
			fitting = [end for end in ends if endMatches(read.provides.key, end)]
			if len(fitting) == 1:
				target, = fitting
			elif len(fitting) > 1:
				raise ValueError("expected one directed relation; qualify the link with ': Target/Type'")
		link = fieldFor(model, owner, member, target=target or None)
		if not link.relation or not model.get(link.relation).arrow:
			raise ValueError("a link is a binary relation")
		for key, end in ((read.key, link.owner), (read.provides.key, link.other)):
			if not endMatches(key, end):
				raise ValueError(f"does not lead from {read.input.path} to {read.provides.path}")
	except ValueError as error:
		raise ValueError(f"{step}: via {read.via}: {error}") from None
	return link


def followedLinks(hops) -> tuple[set[str], set[tuple[str, str, str]]]:
	"""The relations a view's binding hops follow, and the associations it goes through, in by one role and out by
	another, as `(association, role in, role out)`."""
	hops = {hop for hop in hops if hop.test is None}
	relations = {hop.field.relation for hop in hops if hop.field.relation}
	# An association can prove a link when the view follows both selected roles.
	roles = {(a.field.owner, a.field.member, b.field.member) for a in hops for b in hops
		if a.reverse and not b.reverse and b.parent == a.population and a.field.owner == b.field.owner}
	return relations, roles


def planReadSteps(model: Model, view: RootedView, reads: dict[str, ViewRead], links: dict[str, Field]) -> dict:
	"""Order the catalogue reachable along the view's links and compositions, or from unrestricted providers."""
	seedKey = view.input.key
	followedRelations, followedRoles = followedLinks(hop for path in view.paths.values() for hop in path)

	def admits(link: Field | None) -> bool:
		if link is None or link.relation in followedRelations or annotation(model.get(link.relation).ann, "part"):
			return True
		if link.association:
			association, start, end = link.association
			return link.association in followedRoles or (association, end, start) in followedRoles
		return False

	lists = {name for name, read in reads.items() if isinstance(read, ListRead)}
	# NOTE: A list view's list read is its first read, and provides the keys its rows' reads take (DEC0038).
	first = [name for name in lists if reads[name].key == seedKey] if view.many else []
	if len(first) > 1:
		raise ValueError(f"several list reads of {view.input.path}: {', '.join(sorted(first))}")
	# NOTE: Several reads may provide a key along links the view takes it along: the reads keyed by it take every key
	# they discover. A read providing its key without a link would give every view its keys: it provides one alone.
	providers, reached = {seedKey: first[:1]}, set(first)
	if first and (provided := reads[first[0]].provides) and admits(links.get(first[0])):
		providers[provided.key] = first
	while ready := [(name, read) for name, read in reads.items() if name not in reached and name not in lists and read.key in providers]:
		for name, read in ready:
			reached.add(name)
			if read.provides and (key := read.provides.key) != seedKey and admits(links.get(name)):
				others = providers.setdefault(key, [])
				if others and others[0] in lists and read.key == seedKey:
					continue
				if others and (name not in links or any(other not in links for other in others)):
					raise ValueError(f"ambiguous providers of {key}: {', '.join(others)}, {name} (a provider without via must be the only one)")
				others.append(name)
	requires = {name: [] if name in first else providers[reads[name].key] for name in reached}
	# Providers precede consumers: each read in the first wave after all of its providers, in catalogue order within one.
	steps, pending = {}, [name for name in reads if name in requires]
	while pending:
		if not (ready := [name for name in pending if all(provider in steps for provider in requires[name])]):
			keys = sorted({reads[name].key for name in pending})
			raise ValueError(f"cyclic providers prevent ordering {', '.join(pending)} (waiting for {', '.join(keys)})")
		steps.update((name, {"requires": list(requires[name]), "capability": name}) for name in ready)
		pending = [name for name in pending if name not in steps]
	return steps


def originalPaths(binding: Binding) -> dict:
	"""Raw fields for a source slot with an unambiguous record scope and path."""
	paths = {}
	for scope in binding.scopes:
		if sum(s.type == scope.type for s in binding.scopes) != 1:
			continue
		fields = paths.setdefault(scope.type, {})
		for line in scope.lines:
			expr = line.expr or {}
			while "call" in expr and len(expr["args"]) == 1:
				expr = expr["args"][0]
			path = expr.get("path")
			if line.target and path and all(isinstance(step, (str, int)) for step in path):
				fields[line.target] = path
	return paths


def replacementWire(op: Operation, reads: dict, body: list) -> dict | None:
	"""Join direct leaves of a single JSON replacement to their original read paths."""
	if not op.preserveWire and not op.nullableParents and op.version is None:
		return None
	if not op.preserveWire or op.effect != "update" or len(body) != 1 or len(body[0].scopes) != 1:
		raise ValueError("operation.wire: expected one replacement binding")
	scopes = [s for b in reads[op.read].bindings for s in b.scopes if s.type == op.subject]
	writer = body[0].scopes[0]
	if len(scopes) != 1 or scopes[0].path.get("path") != [{"root": True}] or writer.steps != [{"root": True}]:
		raise ValueError("operation.wire: expected a root record")
	expressions = {line.target: line.expr or {} for line in scopes[0].lines}
	leaves = []
	for leaf in writer.leaves:
		expr = expressions.get(leaf.key, {})
		reference = leaf.kind == "key" and expr.get("call") == "ref"
		path = (expr["args"][1] if reference else expr).get("path")
		if not path or not (reference or leaf.kind == "value") or not all(isinstance(s, str) for s in [*path, *leaf.steps]):
			raise ValueError(f"operation.wire: expected direct fields for {leaf.key}")
		parent = leaf.key in op.nullableParents
		if parent and (len(path) < 2 or len(leaf.steps) < 2 or any(other is not leaf and
			other.steps[:len(leaf.steps)-1] == leaf.steps[:-1] for other in writer.leaves)):
			raise ValueError(f"operation.wire: expected an exclusive parent for {leaf.key}")
		leaves.append([leaf.key, path, leaf.steps, parent, reference])
	if set(op.nullableParents) - {leaf.key for leaf in writer.leaves}:
		raise ValueError("operation.wire: unknown nullable parent")
	result = {"leaves": leaves, "numbers": [leaf.key for leaf in writer.leaves if leaf.numeric]}
	if op.version is not None:
		source, target = op.version
		if not all(part.isidentifier() for part in [*source.split("."), target]) or any(l.steps[0] == target for l in writer.leaves):
			raise ValueError("operation.wire: invalid or overlapping version field")
		result["version"] = [source.split("."), target]
	return result


def supplied(bindings: list[Binding], subject: str) -> set[tuple[str, str]]:
	"""Source slots supplied by bindings that select the record."""
	return {(scope.type, line.target) for binding in bindings if any(scope.type == subject for scope in binding.scopes)
		for scope in binding.scopes for line in scope.lines if line.target}


class OperationCatalogue:
	"""Compile once, then choose operations in declaration order without invoking the host."""

	def __init__(self, binder: HexaBindingOperator, reads: dict[str, ViewRead], declarations: dict[str, Operation]):
		self.binder, self.reads = binder, reads
		self.readPrograms = {}
		self.model = Model(binder.ontology)
		self.programs: dict[str, CompiledOperation] = {}
		for name, op in declarations.items():
			if not name or name in reads:
				raise ValueError(f"operation.name: invalid or duplicate operation name '{name}'")
			try:
				self.programs[name] = self.compile(binder, reads, op)
			except ValueError as error:
				raise ValueError(f"{name}: {error}") from None

	async def changeSource(self, change: dict, *, operations: dict, dryRun: bool = False) -> dict:
		"""Plan or execute a direct source change with the host's `operations` effects (spec-10)."""
		# NOTE: Imported here since `changes` builds on this catalogue.
		from .changes import SourceChange

		return await SourceChange(self, change, operations).apply(dryRun)

	def compile(self, binder: HexaBindingOperator, reads: dict[str, ViewRead], op: Operation) -> CompiledOperation:
		"""Check `op` against the source ontology and `reads`, compiling its body and response bindings."""
		if op.effect not in ("create", "update", "delete"):
			raise ValueError("operation.effect: expected create, update or delete")
		subject = op.subject
		owner = self.model.get(subject)
		if not owner or owner.kind != "entity":
			raise ValueError(f"operation.subject: unknown source entity {subject}")
		attrs = self.model.entityAttrs(subject)
		key = sourceKey(self.model, subject)
		if not key:
			raise ValueError(f"operation.key: {subject} needs a single key")
		if op.conflict is not None and (type(op.conflict) is not int or not 400 <= op.conflict < 500):
			raise ValueError("operation.conflict: expected a client error status")
		create = op.effect == "create"
		if not create:
			read = reads.get(op.read)
			if not isinstance(read, ViewRead) or read.input.many or read.input.key != f"{subject}.{key}":
				raise ValueError(f"operation.read: expected a record read keyed by {subject}.{key}")
			if op.key is not None or op.response:
				raise ValueError("operation.effect: key and response belong to creates")
		elif op.read is not None:
			raise ValueError("operation.read: creates have no preparatory read")

		request = op.request
		if (not isinstance(request, dict) or set(request) - set(REQUEST_KEYS) or request.get("method") not in ("POST", "PUT", "PATCH", "DELETE")
			or not isinstance(request.get("path"), str) or not request["path"].startswith("/") or not isinstance(request.get("api", ""), str)
			or set(request.get("api", "")) & {"{", "}"}):
			raise ValueError("operation.request: invalid write request template")
		if not isinstance(op.arguments, dict) or "body" in op.arguments or attrs.keys() & op.arguments.keys():
			raise ValueError("operation.arguments: arguments must be distinct from attributes and body")
		names = []
		for part in ("path", "query", "headers", "body"):
			for text in templateStrings(request.get(part)):
				names.extend(RE_PLACEHOLDER.findall(text))
				if set(RE_PLACEHOLDER.sub("", text)) & {"{", "}"}:
					raise ValueError("operation.request: malformed placeholder")
		if op.arguments.keys() - set(names):
			raise ValueError("operation.arguments: each argument needs a request placeholder")
		unknown = set(names) - attrs.keys() - op.arguments.keys() - {"body"}
		if unknown:
			raise ValueError(f"operation.request: unknown placeholders {sorted(unknown)}")
		if (not op.body and op.effect != "delete" or names.count("body") != int(bool(op.body))
			or op.body and "{body}" not in templateStrings(request.get("body"))):
			raise ValueError("operation.body: request must carry the declared body exactly once")

		body = [binder.compileWrite(binding) for binding in op.body]
		written = set()
		for program in body:
			if program.lossy:
				raise ValueError(f"operation.body: lossy binding {program.lossy}")
			roots = [scope.type for scope in program.scopes if scope.parent is None]
			if roots != [subject]:
				raise ValueError("operation.body: bind one subject and only its dependent rows")
			written.update((scope.type, leaf.key) for scope in program.scopes for leaf in scope.leaves if leaf.key)
		slots = {slot for kind, slot in written if kind == subject}
		response = [binder.compile(binding) for binding in op.response]
		unread = set()
		if create:
			if (subject, key) not in supplied(op.response, subject):
				raise ValueError(f"operation.response: create must return {subject}.{key}")
			if op.key is not None and (op.key not in attrs or op.key not in slots | set(names)):
				raise ValueError("operation.key: request must carry the client key")
			required = {name for name, attr in attrs.items() if (attr.card or self.model.defaultCard) == "1" and not attr.derived}
			missing = required - {slot.partition(".")[0] for slot in slots} - {key} - set(names)
			if missing:
				raise ValueError(f"operation.required: missing {sorted(missing)}")
		else:
			if key not in slots and key not in RE_PLACEHOLDER.findall(request["path"]):
				raise ValueError(f"operation.key: request path or body must carry {key}")
			if op.read not in self.readPrograms:
				self.readPrograms[op.read] = [binder.compile(binding) for binding in read.bindings]
			available = supplied(read.bindings, subject) | {(subject, key)}
			needed = written | {(subject, name) for name in names if name in attrs}
			for kind, slot in needed - available:
				if kind != subject:
					raise ValueError(f"operation.unread: {kind}.{slot}")
				unread.add(slot)
		return CompiledOperation(op, body, response, slots - {key}, unread, replacementWire(op, reads, body))

	def choose(self, subject: str, effect: str, slots: list[str], operation: str | None = None) -> list[str]:
		"""Minimum cover of an assignment, breaking ties by catalogue order."""
		wanted = set(slots)
		if len(wanted) != len(slots):
			raise ValueError("operation.duplicate: duplicate assignment")
		if self.model.get(subject) is None or any(self.model.lookupAttributePath(subject, slot) is None for slot in wanted):
			raise ValueError("operation.unknown: unknown subject or slot")
		if effect == "create" and operation is None:
			raise ValueError("operation.name: name the creation operation")
		if effect == "delete" and wanted or effect == "update" and not wanted:
			raise ValueError("operation.effect: only updates require changed slots")
		candidates = []
		blocked = {}
		covered = set()
		for name, program in self.programs.items():
			op = program.declaration
			if (operation is not None and name != operation) or (op.subject, op.effect) != (subject, effect):
				continue
			if wanted and not wanted.intersection(program.slots):
				continue
			if program.unread - wanted:
				for slot in wanted & program.slots:
					blocked.setdefault(slot, set()).update(program.unread - wanted)
				continue
			candidates.append(name)
			covered.update(program.slots)
		missing = wanted - covered
		if missing - blocked.keys():
			raise ValueError(f"readonly: unsupported slots {sorted(missing - blocked.keys())}")
		if missing:
			needed = set().union(*(blocked[slot] for slot in missing))
			raise ValueError(f"operation.unread: missing {sorted(needed)}")
		for count in range(1, min(len(candidates), max(1, len(wanted))) + 1):
			for choice in combinations(candidates, count):
				if wanted.issubset(set().union(*(self.programs[name].slots for name in choice))):
					return list(choice)
		raise ValueError(f"readonly: no {effect} operation covers {subject} {sorted(wanted)}")


__all__ = ["LIST_OPERATORS", "CompiledOperation", "ListDirection", "ListFilter", "ListKeys", "ListPage", "ListRead", "ListSearch", "ListSort", "Operation",
	"OperationCatalogue", "ViewRead", "followedLinks", "originalPaths", "planReadSteps", "readLink", "readSelection", "sourceKey", "supplied"]

# EOF
