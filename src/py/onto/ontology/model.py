"""Module: ontology.model — declarations, grammar tables and semantic ontology lookups."""

from __future__ import annotations

from collections.abc import Callable
import re
from dataclasses import (
	dataclass,
	field,
)
from ..text import (
	Annotations,
	Diagnostic,
	Loc,
	annotation,
	isPath,
	lastSegment,
)

# -----------------------------------------------------------------------------
#
# DEFINITIONS
#
# -----------------------------------------------------------------------------


ONTOLOGY_FORMAT = "onto.ontology/1"
BUILTINS = ("Text", "Integer", "Number", "Boolean", "Date", "DateTime", "Duration", "Amount", "Percent")
# NOTE: Built-ins whose values have an order, so that `Range<T>` can state `Low <= High`; an `{ordered}` flat vocabulary also has one.
ORDERABLE = ("Integer", "Number", "Amount", "Percent", "Date", "DateTime", "Duration")

# NOTE: Where each annotation applies (None: anywhere); the key order is the normal-form order.
ANNOTATION_PLACES: dict[str, set[str] | None] = {
	"key": {"attribute"},
	"id": {"attribute"},
	"privacy": {"attribute"},
	"default": {"attribute"},
	"kind": {"relation"},
	"part": {"binary"},
	"layer": {"entity", "relation"},
	"context": {"binary"},
	"subjectRole": {"binary"},
	"objectRole": {"binary"},
	"ctx": {"facet"},
	"when": {"facet"},
	"extensible": {"facet"},
	"extends": {"vocabulary", "facet"},
	"ordered": {"vocabulary"},
	"hierarchical": {"vocabulary"},
	"cur": {"type", "attribute"},
	"unit": {"type", "attribute"},
	"period": {"type", "attribute"},
	"scale": {"type", "attribute"},
	"precision": {"type", "attribute"},
	"status": None,
	"cards": {"attribute"},
	"history": {"attribute"},
	"one": {"attribute"},
	"deps": {"derived"},
	"single": {"map"},
	"rule": {"derived", "map"},
	"src": None,
	"check": None,
	"elided": {"vocabulary"},
	# Limit hints of rooted views (spec-09 "Limits and pages"): a list view's page size and largest page, a population's page.
	"page": {"view", "population"},
	"max": {"view"},
}
ANNOTATION_KEYS = list(ANNOTATION_PLACES)
HEADER_KEYS = ["rev", "src", "card", "cards", "rel", "layering"]
LAYERINGS = ("declared",)
HEADER_DEFAULTS = {"card": "?", "cards": "stated", "rel": "*:*"}
IDENTIFIERS = ("key", "narrow", "broad", "none")
MATCHES = ("exact", "broader", "narrower", "related")
QUALIFIERS = ("cur", "unit", "period", "scale", "precision")
CARDS = ("1", "?", "+", "*")
STATUSES = ("stated", "inferred", "assumed")
PATH_KEYS = ("context", "ctx", "extends")
MULTI = ("+", "*")
SECTIONS = {"domain": 0, "type": 1, "entity": 2, "facet": 2, "relation": 3, "map": 4, "view": 5}

# NOTE: Members of each declaration kind beyond `kind` and `path`: (required, optional).
DECL_MEMBERS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
	"type": ((), ("def", "fields", "ann", "doc")),
	"entity": ((), ("base", "attrs", "ann", "doc")),
	"facet": (("subject",), ("additionalSubjects", "attrs", "ann", "doc")),
	"relation": (("participants",), ("arrow", "attrs", "ann", "doc")),
	"domain": ((), ("doc",)),
	"map": (("from", "to", "lines"), ("ann", "doc")),
	"view": (("lines",), ("doc", "input", "populations", "ann")),
}

RE_COUNTS = re.compile(r"[?1*+]:[?1*+]")
RE_ONTOLOGY = re.compile(r"@ontology\s+(\S+)(.*)")
RE_USE = re.compile(r"@use\s+(\S+)\s+as\s+(\S+)")
# NOTE: Groups: the view, its parameter, `*` for a list view, the source key's owner and attribute.
RE_VIEW = re.compile(r"@view\s+([^\s()]+)(?:\(([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(\*)?\s*([^\s().*]+)\.([A-Za-z_][A-Za-z0-9_]*)\))?")
RE_DOMAIN = re.compile(r"@domain\s+(\S+)")
RE_MAP = re.compile(r"@map\s+(\S+)\s+(\S+)\s+->\s+(\S+)")
RE_MAP_LINE = re.compile(r"([A-Za-z_][A-Za-z0-9_]*(?:/[A-Za-z_][A-Za-z0-9_]*)*)\s+([a-z]+)\s+([A-Za-z_][A-Za-z0-9_]*(?:/[A-Za-z_][A-Za-z0-9_]*)*)")
RE_MAP_EXCLUSION = re.compile(r"-\s+([A-Za-z_][A-Za-z0-9_]*(?:/[A-Za-z_][A-Za-z0-9_]*)*)")
RE_TYPE_DECL = re.compile(r"([^\s=(]+)\s*=\s*(.*)")
RE_FACET_DECL = re.compile(r"(\S+)\s+of\s+([^\s,]+(?:\s*,\s*[^\s,]+)*)")
RE_ARROW_DECL = re.compile(
	r"(\S+)\s+-([A-Za-z_][A-Za-z0-9_]*)(?:/([A-Za-z_][A-Za-z0-9_]*))?->\s+(\S+)(?:\s+(\S+))?"
)
RE_RELATION_DECL = re.compile(r"([^\s(]+)\((.*)\)")
RE_PARTICIPANT = re.compile(r"(?:([A-Za-z_][A-Za-z0-9_]*)\s*:\s*)?(?:([1?+*])\s+)?(\S+)")
RE_ENTITY_DECL = re.compile(r"(\S+)(?:\s+<\s+(\S+))?")
RE_ATTRIBUTE = re.compile(r"(?:([1?+*])\s+)?(?:(~)\s+)?([A-Za-z_][A-Za-z0-9_]*)(?:\s+(.*))?")
RE_ATTR_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")
# NOTE: An attribute path naming elements of keyed structures: `Phones[Mobile].Number` (spec-01 keyed structures).
RE_ELEMENT_PATH = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\[[A-Za-z_][A-Za-z0-9_]*(?:/[A-Za-z_][A-Za-z0-9_]*)*\])?(?:\.[A-Za-z_][A-Za-z0-9_]*(?:\[[A-Za-z_][A-Za-z0-9_]*(?:/[A-Za-z_][A-Za-z0-9_]*)*\])?)*")
RE_ELEMENT_KEY = re.compile(r"\[[^\]]*\]")
RE_INPUT = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*")
RE_VIEW_ARROW = re.compile(r"([A-Za-z_][A-Za-z0-9_/]*)\.([a-z][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_/]*)")
RE_VIEW_LINE = re.compile(
	r"([A-Za-z_][A-Za-z0-9_/]*)(?:\[([^\]]*)\])?(?:\.([A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)?))?"
)


@dataclass(slots=True)
class TypeExpr:
	"""A type expression: built-in, path (with optional attribute reuse), vocabulary, `...` or `Range<T>`."""

	builtin: str | None = None
	path: str | None = None
	attr: str | None = None
	values: list[str] | None = None
	open: bool = False
	unknown: bool = False
	range: TypeExpr | None = None


@dataclass(slots=True)
class Dep:
	"""A derived attribute dependency: local name, `$input`, `Owner.Attr` or `...`."""

	local: str | None = None
	input: str | None = None
	path: str | None = None
	attr: str | None = None
	ellipsis: bool = False


@dataclass(slots=True)
class Attr:
	"""An attribute of an entity, facet, relation or structure."""

	name: str
	card: str | None = None
	derived: bool = False
	type: TypeExpr | None = None
	deps: list[Dep] | None = None
	ann: Annotations = field(default_factory=list)
	doc: str | None = None
	loc: Loc | None = None


@dataclass(slots=True)
class Participant:
	"""A relation participant: role, cardinality per instance, type path."""

	role: str
	card: str | None
	type: str


@dataclass(slots=True)
class Arrow:
	"""The binary shorthand of a relation: verbs and participation counts."""

	verb: str
	inverse: str | None = None
	counts: str | None = None


@dataclass(slots=True)
class ViewLine:
	"""A flat selection by ontology path, or a rooted projection by population and member."""

	path: str
	facets: str | list[str] | None = None
	member: str | None = None
	loc: Loc | None = None
	optional: bool = False
	target: str | None = None  # Explicit endpoint of an overloaded verb in a rooted selection.


@dataclass(slots=True, frozen=True)
class ViewInput:
	"""A caller's argument name and the source key it denotes, independent of the target identity; `many` for a list
	view's parameter, every key a query selects."""

	name: str
	path: str
	attr: str
	many: bool = False

	@property
	def key(self) -> str:
		return f"{self.path}.{self.attr}"

	def resolve(self, model: Model) -> ResolvedType:
		owner = model.get(self.path)
		if not owner or not (owner.kind == "entity" or isAssociation(owner)):
			raise ValueError(f"unknown source entity or association for {self.key}")
		attr = model.entityAttrs(self.path).get(self.attr)
		if not attr:
			raise ValueError(f"unknown source key attribute {self.key}")
		if annotation(attr.ann, "key") is not True:
			raise ValueError(f"source attribute {self.key} must be marked {{key}}")
		kind = model.resolveType(attr.type, attr.ann)
		if (attr.card or model.defaultCard) in MULTI or not (kind.kind == "vocab" or kind.builtin in ("Text", "Integer", "Number")):
			raise ValueError(f"{self.key} must be a single text, numeric or vocabulary key")
		return kind


@dataclass(slots=True, frozen=True)
class ViewPopulation:
	"""A named population with an instance type; only the root has no parent."""

	name: str
	type: str
	parent: str = ""
	via: str = ""
	reverse: bool = False
	through: str = ""
	where: str = ""
	equals: str | bool | None = None
	ann: tuple[tuple[str, str | bool], ...] = ()

	@property
	def page(self) -> int | None:
		"""The limit hint `{page=N}`: the population is read `N` instances at a time."""
		value = next((value for key, value in self.ann if key == "page"), None)
		return int(value) if isinstance(value, str) and value.isdigit() else None


@dataclass(slots=True)
class MapLine:
	"""A value map line: `FromValue match ToValue`, or `- FromValue` for a value with no counterpart."""

	fromValue: str
	match: str | None = None
	toValue: str | None = None
	doc: str | None = None
	loc: Loc | None = None


def isSetValued(decl: "Decl") -> bool:
	"""Explicit single maps return an optional scalar even with exclusions (spec-01 Maps)."""
	if annotation(decl.ann, "single") is True:
		return False
	froms = [line.fromValue for line in decl.mapLines]
	return any(line.toValue is None for line in decl.mapLines) or len(set(froms)) != len(froms)


@dataclass(slots=True)
class Decl:
	"""A declaration; `kind` selects which fields are meaningful."""

	kind: str
	path: str
	ann: Annotations = field(default_factory=list)
	doc: str | None = None
	loc: Loc | None = None
	base: str | None = None
	subject: str | None = None
	attrs: list[Attr] = field(default_factory=list)
	definition: TypeExpr | None = None
	fields: list[Attr] | None = None
	participants: list[Participant] = field(default_factory=list)
	arrow: Arrow | None = None
	viewLines: list[ViewLine] = field(default_factory=list)
	viewInput: ViewInput | None = None
	viewPopulations: list[ViewPopulation] = field(default_factory=list)
	mapLines: list[MapLine] = field(default_factory=list)
	mapFrom: str | None = None
	mapTo: str | None = None
	# NOTE: Derived from a `{history}` attribute when the ontology is validated; never written in normal form or JSON.
	generated: bool = False
	additionalSubjects: list[str] = field(default_factory=list)

	@property
	def subjects(self) -> list[str]:
		return [self.subject, *self.additionalSubjects] if self.subject else []


@dataclass(frozen=True, slots=True)
class FacetCondition:
	"""One `&`-joined term of a facet's `{when=...}` on one subject (spec-01): `Attr:Value` tests the subject's attribute,
	`Role:Type` the type of an association's participant, `value` then holding the type's full path."""

	name: str
	value: str
	role: bool = False


@dataclass(slots=True)
class Ontology:
	"""An ontology with fully qualified paths."""

	namespace: str | None = None
	header: list[tuple[str, str]] = field(default_factory=list)
	uses: list[tuple[str, str]] = field(default_factory=list)
	decls: list[Decl] = field(default_factory=list)
	diagnostics: list[Diagnostic] = field(default_factory=list)
	ids: dict[str, str] | None = None


@dataclass(slots=True)
class ResolvedType:
	"""A type expression resolved through aliases: its final kind and qualifiers."""

	kind: str
	path: str | None = None
	builtin: str | None = None
	values: list[str] | None = None
	open: bool = False
	ordered: bool = False
	hierarchical: bool = False
	qualifiers: dict[str, str] = field(default_factory=dict)
	qualifierVocabularies: dict[str, str] = field(default_factory=dict)
	conflicts: list[str] = field(default_factory=list)
	element: ResolvedType | None = None


# -----------------------------------------------------------------------------
#
# UTILITIES
#
# -----------------------------------------------------------------------------


def typeKey(type: TypeExpr) -> str:
	return f"{type.path}.{type.attr}" if type.attr else str(type.path)


def vocabularyValues(values: list[str], ordered: bool = False) -> list[str]:
	"""Expand taxonomy ancestors and return depth-first paths, sorting siblings unless `ordered`."""
	# NOTE: Preserve malformed input for validation rather than building cyclic empty paths.
	if not all(isPath(value) for value in values):
		return list(values)
	children: dict[str, dict[str, None]] = {"": {}}
	for value in values:
		parent = ""
		for segment in value.split("/"):
			path = f"{parent}/{segment}" if parent else segment
			children.setdefault(parent, {})[path] = None
			children.setdefault(path, {})
			parent = path
	result: list[str] = []
	pending = list(reversed(list(children[""]) if ordered else sorted(children[""])))
	while pending:
		path = pending.pop()
		result.append(path)
		pending.extend(reversed(list(children[path]) if ordered else sorted(children[path])))
	return result


# -----------------------------------------------------------------------------
#
# OPERATIONS
#
# -----------------------------------------------------------------------------


def conditionTerms(text: str) -> list[tuple[str, str]]:
	"""The terms of a facet's `{when=A:V&B:W}` as `[(A, V), (B, W)]`; a term without `:` has an empty value."""
	return [(name, value) for name, _, value in (term.partition(":") for term in text.split("&"))]


def associationRoles(decls: list[Decl]) -> dict[str, set[str]]:
	"""Each association's role names, by path."""
	return {decl.path: {participant.role for participant in decl.participants} for decl in decls if isAssociation(decl)}


def withRoleTypes(decl: Decl, roles: dict[str, set[str]], convert: Callable[[str], str]) -> Annotations:
	"""`decl`'s annotations, `convert` applied to the type of each `Role:Type` term of its `{when=...}`; `roles` gives
	each association's role names. Used to store those types as full paths and to print them shortest."""
	condition = annotation(decl.ann, "when")
	if decl.kind != "facet" or not isinstance(condition, str):
		return decl.ann
	terms = [
		f"{name}:{convert(value) if isPath(value) and any(name in roles.get(subject, ()) for subject in decl.subjects) else value}"
		for name, value in conditionTerms(condition)
	]
	return [(key, "&".join(terms) if key == "when" else value) for key, value in decl.ann]


def unkeyed(path: str) -> str:
	"""An attribute path without its element keys: `Phones[Mobile].Number` is `Phones.Number`."""
	return RE_ELEMENT_KEY.sub("", path) if "[" in path else path


class Model:
	"""Lookups over an ontology: declarations, lineage, attributes, facets and types."""

	def __init__(self, ontology: Ontology):
		self.ontology = ontology
		self.index: dict[str, Decl] = {decl.path: decl for decl in ontology.decls}
		self.facetsBySubject: dict[str, list[Decl]] = {}
		# NOTE: Every facet, shared or not, maps to its eligible subjects (extensions included): any facet may type a
		# reference, a participant or a relation end (spec-01 "Shared subjects"), and `isA` reads eligibility from here.
		self.subjectsByFacet: dict[str, list[str]] = {}
		for decl in ontology.decls:
			if decl.kind != "facet":
				continue
			target = annotation(decl.ann, "extends")
			facet = self.get(target) if isinstance(target, str) else decl
			if facet and facet.kind == "facet":
				self.subjectsByFacet.setdefault(facet.path, []).extend(decl.subjects)
				for subject in decl.subjects:
					self.facetsBySubject.setdefault(subject, []).append(facet)
		header = dict(ontology.header)
		self.defaultCard = header.get("card", "?")
		self.defaultCounts = header.get("rel", "*:*")
		self.lookupInProgress: set[str] = set()
		self.extensionsByTarget: dict[str, list[Decl]] | None = None
		# NOTE: Lineages and verbs are asked for over and over (planning a view matches each mapping line against each
		# field); like `index`, they are computed once from the declarations the model was built from.
		self.lineages: dict[str, tuple[str, ...]] = {}
		self.ancestors: dict[str, frozenset[str]] = {}
		self.relationsByVerb: dict[str, list[Decl]] | None = None
		self.verbsFrom: dict[tuple[str, str], tuple[tuple[Decl, bool], ...]] = {}
		self.attrsOf: dict[str, dict[str, Attr]] = {}
		self.facetsFor: dict[str, dict[str, Decl]] = {}
		self.lookups: dict[tuple[str, str], Attr | None] = {}
		# Fields of rooted views by `(owner, member, target, endpoint)`, which `fieldFor` resolves.
		self.viewFieldCache: dict[tuple, object] = {}

	def get(self, path: str | None) -> Decl | None:
		"""Find declaration `path`, or return None when absent."""
		return self.index.get(path) if path else None

	def moduleOf(self, path: str) -> str:
		"""The declared domain containing `path`, or its namespace for ungrouped declarations."""
		parent = path
		while "/" in parent:
			parent = parent.rsplit("/", 1)[0]
			if (decl := self.get(parent)) and decl.kind == "domain":
				return parent
		return self.ontology.namespace if path.startswith(f"{self.ontology.namespace}/") else path.rpartition("/")[0]

	def namespaces(self) -> set[str]:
		"""Known namespace prefixes, including imported declarations carried by this ontology."""
		result = {self.ontology.namespace} if self.ontology.namespace else set()
		for path in self.index:
			parts = path.split("/")
			result.update("/".join(parts[:index]) for index in range(1, len(parts)) if "." not in "/".join(parts[:index]))
		return result

	def extensionsOf(self, path: str) -> list[Decl]:
		"""Vocabularies declaring `{extends=...}` the vocabulary `path` (after aliases), sorted by path."""
		if self.extensionsByTarget is None:
			self.extensionsByTarget = {}
			for decl in sorted(self.ontology.decls, key=lambda item: item.path):
				target = annotation(decl.ann, "extends")
				final = self.typeDecl(TypeExpr(path=target)) if decl.kind == "type" and isinstance(target, str) else None
				if final and final is not decl:
					self.extensionsByTarget.setdefault(final.path, []).append(decl)
		return self.extensionsByTarget.get(path, [])

	def vocabularyOf(self, decl: Decl) -> list[str]:
		"""Values of vocabulary declaration `decl` followed by those its extensions add, in declaration order."""
		values = list(decl.definition.values or []) if decl.definition else []
		for extension in self.extensionsOf(decl.path):
			values += extension.definition.values or [] if extension.definition else []
		return list(dict.fromkeys(values))

	def lineage(self, path: str) -> list[str]:
		"""Entity `path` and its bases, nearest first; an association is its own lineage."""
		chain = self.lineages.get(path)
		if chain is None:
			chain = self.lineages[path] = tuple(self.computeLineage(path))
		return list(chain)

	def computeLineage(self, path: str) -> list[str]:
		if isAssociation(self.get(path)):
			return [path]
		chain: list[str] = []
		current: str | None = path
		while current and current not in chain:
			decl = self.get(current)
			if not decl or decl.kind != "entity":
				break
			chain.append(current)
			current = decl.base
		return chain

	def isA(self, path: str, ancestor: str) -> bool:
		"""Whether `path` is `ancestor` or specializes it."""
		known = self.ancestors.get(path)
		if known is None:
			known = self.ancestors[path] = frozenset(self.lineage(path))
		if ancestor in self.subjectsByFacet:
			return path == ancestor or any(subject in known for subject in self.subjectsByFacet[ancestor])
		return ancestor in known

	def isRole(self, subject: str, name: str) -> bool:
		"""Whether `name` is a role of association `subject`; a role and an attribute never share a name."""
		decl = self.get(subject)
		return isAssociation(decl) and any(participant.role == name for participant in decl.participants)

	def facetConditions(self, facet: Decl, subject: str) -> list[FacetCondition]:
		"""The terms of `facet`'s `{when=...}` on `subject`: a role's name makes a type test, any other a value test."""
		condition = annotation(facet.ann, "when")
		if not isinstance(condition, str):
			return []
		return [FacetCondition(name, value, self.isRole(subject, name)) for name, value in conditionTerms(condition)]

	def entityAttrs(self, path: str) -> dict[str, Attr]:
		"""Attributes of entity `path` by name, including inherited ones."""
		attrs = self.attrsOf.get(path)
		if attrs is None:
			attrs = self.attrsOf[path] = {}
			for entity in reversed(self.lineage(path)):
				for attr in self.index[entity].attrs:
					attrs[attr.name] = attr
		return dict(attrs)

	def ownNames(self, path: str) -> set[str]:
		"""Attribute and role names of `path`, which facet names must not shadow."""
		decl = self.get(path)
		if isAssociation(decl):
			return {item.role for item in decl.participants} | {attr.name for attr in decl.attrs}
		if decl and decl.kind == "entity":
			return set(self.entityAttrs(path))
		return set()

	def facetsOf(self, path: str) -> list[Decl]:
		"""Return facets declared directly on `path`."""
		return self.facetsBySubject.get(path, [])

	def facets(self, path: str) -> dict[str, Decl]:
		"""Facets applicable to `path` (including inherited ones), by addressing name."""
		facets = self.facetsFor.get(path)
		if facets is None:
			facets = self.facetsFor[path] = {}
			for entity in reversed(self.lineage(path)):
				for facet in self.facetsOf(entity):
					facets[lastSegment(facet.path)] = facet
		return dict(facets)

	def facetOf(self, ownerPath: str, attrPath: str) -> Decl | None:
		"""The facet that `attrPath` goes through on `ownerPath`, if any."""
		name = attrPath.split(".")[0]
		if name in self.ownNames(ownerPath):
			return None
		return self.facets(ownerPath).get(name)

	def lookup(self, ownerPath: str, attrPath: str) -> Attr | None:
		"""Attribute `attrPath` of `ownerPath`, through facets and structures; roles act as attributes."""
		# NOTE: A structure reached through attribute reuse may lead back here (`A P.A.X`): the guard stops it. Only a
		# lookup started outside any other is kept: one inside may have met the guard.
		outermost = not self.lookupInProgress
		if outermost and (ownerPath, attrPath) in self.lookups:
			return self.lookups[ownerPath, attrPath]
		key = f"{ownerPath}.{attrPath}"
		if key in self.lookupInProgress:
			return None
		self.lookupInProgress.add(key)
		try:
			found = self.lookupAttributePath(ownerPath, attrPath)
		finally:
			self.lookupInProgress.discard(key)
		if outermost:
			self.lookups[ownerPath, attrPath] = found
		return found

	def lookupAttributePath(self, ownerPath: str, attrPath: str) -> Attr | None:
		attrPath = unkeyed(attrPath)
		decl = self.get(ownerPath)
		if not decl:
			return None
		segments = attrPath.split(".")
		attr: Attr | None = None
		rest = segments[1:]
		facet = self.facetOf(ownerPath, attrPath)
		if facet:
			if len(segments) < 2:
				return None
			attr = next((item for item in facet.attrs if item.name == segments[1]), None)
			rest = segments[2:]
		elif decl.kind == "entity":
			attr = self.entityAttrs(ownerPath).get(segments[0])
		elif decl.kind in ("facet", "relation"):
			attr = next((item for item in decl.attrs if item.name == segments[0]), None)
			if not attr and decl.kind == "relation":
				role = next((item for item in decl.participants if item.role == segments[0]), None)
				if role:
					attr = Attr(name=role.role, card=role.card or "1", type=TypeExpr(path=role.type))
		elif decl.kind == "type":
			attr = next((item for item in decl.fields or [] if item.name == segments[0]), None)
		for name in rest:
			struct = self.structOf(attr.type) if attr else None
			if struct:
				attr = next((item for item in struct.fields or [] if item.name == name), None)
			elif attr and name in ("Low", "High") and (attr.card or self.defaultCard) not in MULTI:
				element = self.resolveType(attr.type, attr.ann).element
				if not element:
					return None
				# Bounds are independent scalar slots with the qualifiers of the range use.
				ann = [(k, "?:" + element.qualifierVocabularies[k] if v == "?" and k in element.qualifierVocabularies else v)
					for k, v in element.qualifiers.items()]
				attr = Attr(name, card="?", type=TypeExpr(builtin=element.builtin, path=element.path),
					derived=attr.derived, ann=ann, loc=attr.loc)
			else:
				return None
		return attr

	def elementKey(self, attr: Attr | None) -> Attr | None:
		"""The `{key}` field keying the elements of a multi-valued structure attribute, if any."""
		struct = self.structOf(attr.type) if attr and (attr.card or self.defaultCard) in MULTI else None
		return next((field for field in struct.fields or [] if annotation(field.ann, "key")), None) if struct else None

	def elementPathError(self, ownerPath: str, attrPath: str) -> str | None:
		"""Why `attrPath` misnames keyed elements: a missing, unknown or misplaced `[Key]`; None when it is well formed."""
		if not RE_ELEMENT_PATH.fullmatch(attrPath):
			return f"Invalid attribute path '{attrPath}'"
		parts = attrPath.split(".")
		facet = self.facetOf(ownerPath, unkeyed(attrPath))
		if facet and "[" in parts[0]:
			return f"'{unkeyed(parts[0])}' is a facet and has no keyed elements"
		start = 1 if facet else 0
		for index in range(start, len(parts)):
			name, _, key = parts[index].partition("[")
			prefix = ".".join(unkeyed(part) for part in parts[:index] + [name])
			attr = self.lookup(ownerPath, prefix)
			if attr is None:
				return None  # unknown attributes are reported by the caller
			field = self.elementKey(attr)
			if field is None:
				if key:
					return f"'{prefix}' has no keyed elements"
				continue
			if not key:
				if index + 1 == len(parts):
					continue  # the whole attribute: `- h.Phones` withdraws every element
				return f"'{prefix}' needs an element key: {prefix}[Key]"
			key = key[:-1]
			resolved = self.resolveType(field.type, field.ann)
			if resolved.kind == "vocab" and not resolved.open and key not in (resolved.values or []):
				return f"'{key}' is not a value of '{prefix}' keys ({field.name})"
			if index + 1 < len(parts) and parts[index + 1] == field.name and index + 2 == len(parts):
				return f"'{prefix}[{key}].{field.name}' is implied by the key"
		return None

	def structOf(self, type: TypeExpr | None) -> Decl | None:
		"""The structure declaration a type expression denotes, following aliases."""
		target = self.typeDecl(type)
		return target if target and target.fields is not None else None

	def typeDecl(self, type: TypeExpr | None, seen: set[str] | None = None) -> Decl | None:
		"""The final type declaration of a type expression, following aliases and reuse."""
		seen = set() if seen is None else seen
		if not type or not type.path:
			return None
		key = typeKey(type)
		if key in seen:
			return None
		seen.add(key)
		if type.attr:
			attr = self.lookup(type.path, type.attr)
			return self.typeDecl(attr.type, seen) if attr else None
		decl = self.get(type.path)
		if not decl or decl.kind != "type":
			return None
		if decl.definition and decl.definition.path:
			return self.typeDecl(decl.definition, seen) or decl
		return decl

	def resolveType(self, type: TypeExpr | None, ann: Annotations | None = None, observed: Annotations | None = None) -> ResolvedType:
		"""Resolves a type expression to its final kind; qualifiers come from `observed` values, `ann`, then reused attributes and aliases."""
		return self.resolveTypeSources(type, ([observed] if observed else []) + [ann or []], set(), set())

	def resolveTypeSources(self, type: TypeExpr | None, sources: list[Annotations], seen: set[str], qualifierPath: set[str]) -> ResolvedType:
		# NOTE: Qualifier sources are listed nearest first: a nearer fixed value wins, `?` never overrides.
		resolved = ResolvedType("unspecified")
		current = type
		while current:
			if current.range:
				# NOTE: The qualifiers of a range, and of its aliases and uses, are those of both bounds.
				element = self.resolveTypeSources(current.range, sources, seen, qualifierPath)
				return ResolvedType(
					"range", element=element, qualifiers=element.qualifiers,
					qualifierVocabularies=element.qualifierVocabularies, conflicts=element.conflicts,
				)
			if current.builtin:
				resolved = ResolvedType("builtin", builtin=current.builtin)
				break
			if current.values is not None or current.unknown:
				resolved = ResolvedType("vocab", values=list(current.values or []), open=current.open or current.unknown)
				break
			key = typeKey(current)
			if not current.path or key in seen:
				break
			seen.add(key)
			if current.attr:
				attr = self.lookup(current.path, current.attr)
				if not attr:
					break
				sources = sources + [attr.ann]
				current = attr.type
				continue
			decl = self.get(current.path)
			if decl and (decl.kind == "entity" or decl.path in self.subjectsByFacet):
				resolved = ResolvedType("entity", path=decl.path)
				break
			if decl and decl.kind == "relation":
				resolved = ResolvedType("relation", path=decl.path)
				break
			if not decl or decl.kind != "type":
				break
			sources = sources + [decl.ann]
			if decl.fields is not None:
				resolved = ResolvedType("struct", path=decl.path)
				break
			definition = decl.definition
			if definition and (definition.values is not None or definition.unknown):
				resolved = ResolvedType(
					"vocab", path=decl.path, values=self.vocabularyOf(decl),
					open=definition.open or definition.unknown, ordered=annotation(decl.ann, "ordered") is True,
				)
				break
			current = definition
		if resolved.kind == "vocab":
			resolved.ordered = any(annotation(pairs, "ordered") is True for pairs in sources)
			resolved.hierarchical = any(annotation(pairs, "hierarchical") is True for pairs in sources)
			if resolved.hierarchical:
				resolved.values = vocabularyValues(resolved.values or [], resolved.ordered)
		for name in QUALIFIERS:
			values = [value for pairs in sources if isinstance(value := annotation(pairs, name), str)]
			fixed = [value for value in values if not value.startswith("?")]
			if name == "precision" and values and resolved.builtin != "Date":
				resolved.conflicts.append("precision requires Date")
			if values:
				resolved.qualifiers[name] = fixed[0] if fixed else "?"
			if other := next((value for value in fixed if value != fixed[0]), None):
				resolved.conflicts.append(f"{name}={fixed[0]} contradicts inherited {name}={other}")
			# NOTE: `?:V` leaves the qualifier to each value, taken from vocabulary `V`; the nearest one applies.
			if vocabulary := next((value[2:] for value in values if value.startswith("?:")), None):
				resolved.qualifierVocabularies[name] = vocabulary
				if vocabulary in qualifierPath:
					resolved.conflicts.append(f"{name} references a qualifier vocabulary cycle through '{vocabulary}'")
					continue
				allowed = self.resolveTypeSources(TypeExpr(path=vocabulary), [[]], set(), qualifierPath | {vocabulary})
				resolved.conflicts.extend(allowed.conflicts)
				for value in dict.fromkeys(fixed):
					if allowed.kind == "vocab" and not allowed.open and value not in (allowed.values or []):
						resolved.conflicts.append(f"{name}={value} is not a value of '{vocabulary}'")
		return resolved

	def verbs(self, path: str, verb: str) -> list[tuple[Decl, bool]]:
		"""Binary relations usable from `path` with `verb` → `(relation, inverse)` pairs."""
		found = self.verbsFrom.get((path, verb))
		if found is None:
			if self.relationsByVerb is None:
				# Binary relations by each of their verbs, in declaration order.
				self.relationsByVerb = {}
				for decl in self.ontology.decls:
					if decl.kind == "relation" and decl.arrow:
						for name in dict.fromkeys((decl.arrow.verb, decl.arrow.inverse)):
							if name:
								self.relationsByVerb.setdefault(name, []).append(decl)
			pairs: list[tuple[Decl, bool]] = []
			for decl in self.relationsByVerb.get(verb, ()):
				if decl.arrow.verb == verb and self.isA(path, decl.participants[0].type):
					pairs.append((decl, False))
				elif decl.arrow.inverse == verb and self.isA(path, decl.participants[1].type):
					pairs.append((decl, True))
			found = self.verbsFrom[path, verb] = tuple(pairs)
		return list(found)


# -----------------------------------------------------------------------------
#
# HIGH-LEVEL API
#
# -----------------------------------------------------------------------------


def arrowPath(subject: str, verb: str, obj: str) -> str:
	"""Return the binary relation path `subject.verb.obj`."""
	return f"{subject}.{verb}.{obj}"


def isAssociation(decl: Decl | None) -> bool:
	"""Whether `decl` is an identity-bearing n-ary relation, usable as a participant."""
	return decl is not None and decl.kind == "relation" and decl.arrow is None


def isSymmetric(decl: Decl) -> bool:
	"""Whether binary relation `decl` reads the same in both directions."""
	return (
		decl.arrow is not None
		and decl.arrow.inverse == decl.arrow.verb
		and decl.participants[0].type == decl.participants[1].type
	)


# EOF
