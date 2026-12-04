"""Module: integrations.hexa.catalogue — declared reads and the prerequisite graph a rooted view can use."""

from __future__ import annotations

from dataclasses import dataclass, field, replace

from ...binding.model import Binding
from ...conditions import conditionFromJson, parseCondition, testValues
from ...ontology.model import Model, ViewInput
from ...ontology.rooted import Field, RootedView, fieldFor
from ...text import annotation, isPath
from .compiler import isMulti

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
	ascending, when a query gives no sort, for an endpoint that requires one (DEC0038)."""

	spellings: dict[str, str]
	default: str | None = None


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
	provides: ViewInput | None = field(default=None, init=False)
	source: str | None = field(default=None, init=False)
	selects: dict | None = field(default=None, init=False)
	via: str | None = field(default=None, init=False)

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
			if isinstance(parameter, ListSort) and parameter.default is not None and parameter.default not in parameter.spellings:
				raise ValueError(f"{name}: a list sort's default is one of its attributes")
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
		read = ListRead(self.rows, self.bindings, self.request, parameters, self.total, self.absent)
		read.input = ViewInput("query", self.rows, key, many=True)
		return read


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
	while ready := [(name, read) for name, read in reads.items() if name not in reached and name not in lists and read.key in providers]:
		for name, read in ready:
			reached.add(name)
			if read.provides and (key := read.provides.key) != seedKey and admits(links.get(name)):
				others = providers.setdefault(key, [])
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


__all__ = ["LIST_OPERATORS", "ListDirection", "ListFilter", "ListKeys", "ListPage", "ListRead", "ListSearch", "ListSort", "ViewRead", "followedLinks", "planReadSteps",
	"readLink", "readSelection"]

# EOF
