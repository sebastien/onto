"""Module: ontology.operations — semantic validation, loading and ontology interchange."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import (
	Any,
)
from ..text import (
	Annotations,
	Diagnostics,
	FormatError,
	Loc,
	Source,
	annotation,
	isName,
	isPath,
	lastSegment,
)
from .formatter import (
	encodeOntology,
	normaliseOntology,
	printOntology,
)
from .model import (
	ANNOTATION_PLACES,
	Arrow,
	Participant,
	arrowPath,
	LAYERINGS,
	Attr,
	Decl,
	FacetCondition,
	IDENTIFIERS,
	MULTI,
	Model,
	ORDERABLE,
	PATH_KEYS,
	QUALIFIERS,
	Ontology,
	STATUSES,
	TypeExpr,
	ViewLine,
	typeKey,
	isAssociation,
	isSymmetric,
	vocabularyValues,
)
from .parser import (
	decodeOntology,
	parseOntology,
)
from .rooted import RootedView

# Extra source ontologies for view keys, supplied directly or discovered from the parsed view declarations.
type KeyOntologies = Sequence[Ontology] | Callable[[Ontology], Sequence[Ontology]]

# -----------------------------------------------------------------------------
#
# UTILITIES
#
# -----------------------------------------------------------------------------


def checkAnnotations(model: Model, ann: Annotations, places: set[str], loc: Loc | None, diag: Diagnostics) -> None:
	for key, value in ann:
		allowed = ANNOTATION_PLACES.get(key, set())
		if key not in ANNOTATION_PLACES:
			diag.error("annotation", f"Unknown annotation '{key}'", loc)
		elif allowed is not None and not allowed & places:
			diag.error("annotation", f"'{key}' applies to {' or '.join(sorted(allowed))}, not here", loc)
		elif key == "kind" and value not in ("event", "state"):
			diag.error("annotation", "kind must be event or state", loc)
		elif key in ("status", "cards") and value not in STATUSES:
			diag.error("annotation", f"{key} must be stated, inferred or assumed", loc)
		elif key == "precision" and value not in ("Year", "Month", "Day", "?"):
			diag.error("annotation", "precision must be Year, Month, Day or ?", loc)
		elif key == "scale" and value not in ("1", "100", "?"):
			diag.error("annotation", "scale must be 1, 100 or ?", loc)
		elif key in QUALIFIERS and isinstance(value, str) and value.startswith("?:"):
			vocabulary = model.get(value[2:])
			resolved = model.resolveType(TypeExpr(path=value[2:])) if vocabulary and vocabulary.kind == "type" else None
			if not resolved or resolved.kind != "vocab" or resolved.hierarchical:
				diag.error("reference", f"{key}=?:V must name a flat vocabulary: '{value[2:]}'", loc)
		elif key == "deps" and value != "candidate":
			diag.error("annotation", "deps must be candidate", loc)
		elif key == "elided" and not (isinstance(value, str) and value.isdigit()):
			diag.error("annotation", "elided must be a count", loc)
		elif key in ("page", "max") and not (isinstance(value, str) and value.isdigit() and int(value) > 0):
			diag.error("annotation", "page and max are positive integers", loc)
		elif key in ("key", "part", "ordered", "hierarchical", "history") and value is not True:
			diag.error("annotation", f"{key} is a flag", loc)
		elif key == "id" and value not in IDENTIFIERS:
			diag.error("annotation", f"id must be {', '.join(IDENTIFIERS)}", loc)
		elif key == "one" and not (isinstance(value, str) and isName(value)):
			diag.error("annotation", "one must name a group", loc)
		elif key in ("subjectRole", "objectRole") and not (isinstance(value, str) and isName(value)):
			diag.error("annotation", f"{key} must name a role", loc)
		elif key == "layer" and not (isinstance(value, str) and isName(value)):
			diag.error("annotation", "layer must be a name", loc)
		elif key == "default" and not isinstance(value, str):
			diag.error("annotation", "default needs a value", loc)
		elif key == "privacy":
			names = value.split("+") if isinstance(value, str) else []
			if not names or not all(isName(name) for name in names) or len(set(names)) != len(names):
				diag.error("annotation", "privacy must be distinct audience names joined with +", loc)
		elif key == "context" and not isAssociation(model.get(value if isinstance(value, str) else None)):
			diag.error("reference", f"context must name an n-ary relation: '{value}'", loc)
		elif key == "extends" and "attribute" in places:
			diag.error("annotation", "extends applies to a named vocabulary, not one written in an attribute", loc)
		elif key == "ctx":
			target = model.get(value if isinstance(value, str) else None)
			if not target or (target.kind != "entity" and not isAssociation(target)):
				diag.error("reference", f"ctx must name an entity or an n-ary relation: '{value}'", loc)


def checkFacetCondition(model: Model, subject: str, decl: Decl, condition: FacetCondition, diag: Diagnostics) -> None:
	"""One term of a facet's `{when=...}` on `subject`: `Role:Type` names a type specialising the role's; `Attr:Value` a
	single-valued, non-derived scalar attribute of the subject, and a value of its type."""
	name, value = condition.name, condition.value
	if condition.role:
		role = next(participant for participant in model.get(subject).participants if participant.role == name)
		if not model.get(value) or not model.isA(value, role.type):
			diag.error("annotation", f"Role '{name}' requires a subtype of '{role.type}', got '{value}'", decl.loc)
		return
	attr = model.lookup(subject, name) if name and value else None
	if attr is None or name.split(".")[0] in model.facets(subject):
		diag.error("annotation", f"when must be Attr:Value or Role:Type, Attr an attribute of '{subject}': '{name}:{value}'", decl.loc)
		return
	resolved = model.resolveType(attr.type, attr.ann)
	if attr.derived or (attr.card or model.defaultCard) in MULTI or resolved.kind not in ("builtin", "vocab"):
		diag.error("annotation", f"when needs a single-valued, observed scalar attribute: '{name}'", decl.loc)
	elif resolved.kind == "vocab" and not resolved.open and value not in (resolved.values or []):
		diag.error("annotation", f"when value '{value}' is not a value of '{name}'", decl.loc)
	elif resolved.kind == "builtin" and resolved.builtin == "Boolean" and value not in ("true", "false"):
		diag.error("annotation", f"when value '{value}' is not a boolean", decl.loc)


def checkKeyedStructures(model: Model, diag: Diagnostics) -> None:
	"""A structure keys its elements by at most one required, observed vocabulary field marked `{key}`; a multi-valued
	structure attribute without one cannot tell its elements apart (a warning)."""
	for decl in model.ontology.decls:
		if decl.kind == "type" and decl.fields:
			keys = [field for field in decl.fields if annotation(field.ann, "key")]
			if len(keys) > 1:
				diag.error("key", f"Structure '{decl.path}' has several key fields: {', '.join(field.name for field in keys)}", keys[1].loc or decl.loc)
			for field in keys[:1]:
				resolved = model.resolveType(field.type, field.ann)
				if resolved.kind != "vocab" or field.derived or (field.card or model.defaultCard) != "1":
					diag.error("key", f"Key field '{decl.path}.{field.name}' must be a required, observed vocabulary (its values are the element keys)", field.loc or decl.loc)
		for attr in decl.attrs if decl.kind in ("entity", "facet", "relation") else decl.fields or [] if decl.kind == "type" else []:
			# `{check=unkeyed}` records a deliberate exception (a source's shape kept as it is)
			if (attr.card or model.defaultCard) in MULTI and model.structOf(attr.type) and model.elementKey(attr) is None and annotation(attr.ann, "check") != "unkeyed":
				diag.warn("key", f"'{decl.path}.{attr.name}' holds several structures without a key field: its elements cannot be told apart", attr.loc or decl.loc)


def typeCycle(model: Model, type: TypeExpr | None) -> bool:
	"""True when following aliases and attribute reuse from `type` comes back to a visited type."""
	seen: set[str] = set()
	while type and type.path:
		key = typeKey(type)
		if key in seen:
			return True
		seen.add(key)
		if type.attr:
			attr = model.lookup(type.path, type.attr)
			type = attr.type if attr else None
		else:
			decl = model.get(type.path)
			type = decl.definition if decl and decl.kind == "type" else None
	return False


def checkType(model: Model, type: TypeExpr | None, ann: Annotations, loc: Loc | None, what: str, diag: Diagnostics) -> None:
	if type and type.values is not None:
		valid = isPath if annotation(ann, "hierarchical") is True else isName
		if not type.values or not all(valid(value) for value in type.values):
			diag.error("vocabulary", f"{what}: invalid vocabulary values", loc)
		if len(set(type.values)) != len(type.values):
			diag.error("vocabulary", f"{what}: duplicate vocabulary values", loc)
	for conflict in model.resolveType(type, ann).conflicts:
		diag.error("qualifier", f"{what}: {conflict}", loc)
	if type and type.range:
		checkType(model, type.range, [], loc, what, diag)
		element = model.resolveType(type, ann).element
		orderable = element and (element.builtin in ORDERABLE or element.kind == "vocab" and element.ordered and not element.hierarchical)
		if element and element.kind != "unspecified" and not orderable:
			diag.error("range", f"{what}: Range<T> needs an orderable T (a number, amount, percent, date, duration or ordered flat vocabulary)", loc)
		return
	if not type or type.builtin or type.values is not None or type.unknown:
		return
	if typeCycle(model, type):
		diag.error("cycle", f"{what}: type alias or attribute reuse cycle through '{typeKey(type)}'", loc)
		return
	decl = model.get(type.path)
	if not decl:
		diag.error("reference", f"{what}: unknown '{type.path}'", loc)
	elif type.attr:
		if not model.lookup(type.path, type.attr):
			diag.error("reference", f"{what}: unknown attribute '{type.path}.{type.attr}'", loc)
	elif decl.kind not in ("type", "entity") and not isAssociation(decl) and decl.path not in model.subjectsByFacet:
		kind = "binary relation" if decl.arrow else decl.kind
		diag.error("reference", f"{what}: '{type.path}' is a {kind}, not a type, entity or association", loc)


def checkDefault(model: Model, attr: Attr, what: str, diag: Diagnostics) -> None:
	"""A default on a closed vocabulary must be one of its values; other types are not checked."""
	default = next((value for key, value in attr.ann if key == "default"), None)
	if not isinstance(default, str):
		return
	if attr.derived:
		diag.error("annotation", f"{what}: a derived attribute has no default", attr.loc)
		return
	resolved = model.resolveType(attr.type, attr.ann)
	if resolved.kind == "vocab" and not resolved.open and default not in (resolved.values or []):
		diag.error("annotation", f"{what}: default '{default}' is not a value of its vocabulary", attr.loc)


def checkAttrs(model: Model, owner: Decl, attrs: list[Attr], localNames: Callable[[], set[str]], diag: Diagnostics) -> None:
	names: set[str] = set()
	for attr in attrs:
		if attr.name in names:
			diag.error("duplicate", f"Duplicate attribute '{owner.path}.{attr.name}'", attr.loc)
		names.add(attr.name)
		checkType(model, attr.type, attr.ann, attr.loc, f"{owner.path}.{attr.name}", diag)
		checkAnnotations(model, attr.ann, placesOf(attr), attr.loc, diag)
		checkDefault(model, attr, f"{owner.path}.{attr.name}", diag)
		for dep in attr.deps or []:
			if dep.local and dep.local not in localNames():
				diag.error("reference", f"Unknown dependency '{dep.local}' of '{owner.path}.{attr.name}'", attr.loc)
			if dep.path and not model.lookup(dep.path, dep.attr):
				diag.error("reference", f"Unknown dependency '{dep.path}.{dep.attr}'", attr.loc)
	# NOTE: `{one=G}` makes the attributes of `owner` sharing `G` mutually exclusive: at most one has a value.
	groups: dict[str, list[Attr]] = {}
	for attr in attrs:
		if isinstance(group := annotation(attr.ann, "one"), str):
			groups.setdefault(group, []).append(attr)
	for group, members in groups.items():
		where = f"'{owner.path}' group '{group}'"
		if len(members) < 2:
			diag.error("one", f"{where} has one member; a group needs at least two", members[0].loc)
		for attr in members:
			if attr.derived or (attr.card or model.defaultCard) in ("1", "+"):
				diag.error("one", f"{where}: '{attr.name}' is required or derived and cannot be exclusive", attr.loc)


def validateMap(model: Model, decl: Decl, diag: Diagnostics, targetModel: Model | None = None) -> None:
	def vocabulary(path: str, using: Model) -> set[str] | None:
		target = using.get(path)
		resolved = using.resolveType(TypeExpr(path=path)) if target and target.kind == "type" else None
		if not resolved or resolved.kind != "vocab":
			diag.error("reference", f"Map '{decl.path}': '{path}' is not a vocabulary type", decl.loc)
			return None
		return set(resolved.values or [])

	fromValues, toValues = vocabulary(decl.mapFrom, model), vocabulary(decl.mapTo, targetModel or model)
	single = annotation(decl.ann, "single")
	if single is not None and single is not True:
		diag.error("annotation", "single is a flag", decl.loc)
	if single is True and len({line.fromValue for line in decl.mapLines}) != len(decl.mapLines):
		diag.error("duplicate", "A single map allows at most one line per source value", decl.loc)
	pairs: set[tuple[str, str | None]] = set()
	excluded = {line.fromValue for line in decl.mapLines if line.toValue is None}
	for line in decl.mapLines:
		if fromValues is not None and line.fromValue not in fromValues:
			diag.error("reference", f"Unknown value '{line.fromValue}' of '{decl.mapFrom}'", line.loc)
		if toValues is not None and line.toValue is not None and line.toValue not in toValues:
			diag.error("reference", f"Unknown value '{line.toValue}' of '{decl.mapTo}'", line.loc)
		if line.toValue is not None and line.fromValue in excluded:
			diag.error("duplicate", f"Map value '{line.fromValue}' is both excluded and mapped", line.loc)
		pair = (line.fromValue, line.toValue)
		if pair in pairs:
			label = f"- {line.fromValue}" if line.toValue is None else f"{line.fromValue} {line.toValue}"
			diag.error("duplicate", f"Duplicate map line '{label}'", line.loc)
		pairs.add(pair)


def validateExtensions(model: Model, diag: Diagnostics) -> None:
	"""An `{extends=T}` vocabulary adds values to open vocabulary `T`; each value it lists must be new (spec-01 "Extensions")."""
	for decl in model.ontology.decls:
		target = annotation(decl.ann, "extends")
		if decl.kind != "type" or not isinstance(target, str) or not decl.definition or decl.definition.values is None:
			continue
		final = model.typeDecl(TypeExpr(path=target))
		base = model.resolveType(TypeExpr(path=target)) if final else None
		if not final or not base or base.kind != "vocab" or not final.definition or final.definition.values is None:
			diag.error("reference", f"'{decl.path}' extends '{target}', which is not a named vocabulary", decl.loc)
			continue
		if final is decl or annotation(final.ann, "extends") is not None:
			diag.error("extends", f"'{decl.path}' extends '{target}', which is itself an extension", decl.loc)
			continue
		if not (final.definition.open or final.definition.unknown):
			diag.error("extends", f"'{decl.path}' extends '{target}', which is closed: only an open vocabulary (|...) accepts extensions", decl.loc)
		if decl.definition.open:
			diag.error("extends", f"'{decl.path}' extends '{target}' and must list its values: it cannot be open", decl.loc)
		if (annotation(decl.ann, "hierarchical") is True) != base.hierarchical:
			diag.error("extends", f"'{decl.path}' and '{target}' must both be hierarchical or both flat", decl.loc)
	# NOTE: Each value an extension states (not an ancestor it repeats to place a child) must be new to its vocabulary.
	for final in (decl for decl in model.ontology.decls if model.extensionsOf(decl.path)):
		hierarchical = model.resolveType(TypeExpr(path=final.path)).hierarchical
		expand = vocabularyValues if hierarchical else list
		seen = set(expand(list(final.definition.values or []) if final.definition else []))
		for extension in model.extensionsOf(final.path):
			values = expand(list(extension.definition.values or []) if extension.definition else [])
			for value in values:
				if value in seen and not any(other.startswith(f"{value}/") for other in values):
					diag.error("extends", f"'{extension.path}' adds '{value}', already a value of '{final.path}'", extension.loc)
			seen.update(values)


def validateViewLine(model: Model, line: ViewLine, diag: Diagnostics) -> None:
	relations = viewRelations(model, line)
	if relations is not None:
		if not relations or line.facets is not None:
			name = line.path + (f".{line.member}" if line.member else "")
			diag.error("reference", f"View selects unknown binary relation '{name}'", line.loc)
		return
	decl = model.get(line.path)
	if not decl:
		diag.error("reference", f"View selects unknown '{line.path}'", line.loc)
		return
	if decl.kind == "view":
		if decl.viewInput:
			diag.error("view", f"Rooted view '{line.path}' requires a seed and cannot be included by a flat view", line.loc)
		elif line.facets is not None or line.member:
			diag.error("reference", f"View '{line.path}' is selected whole: no facets or members", line.loc)
		return
	if line.facets:
		if decl.kind != "entity" and not isAssociation(decl):
			diag.error("reference", f"Facets selected on '{line.path}', which is not an entity or association", line.loc)
			return
		if line.facets != "*":
			facets = model.facets(line.path)
			for name in line.facets:
				if name not in facets:
					diag.error("reference", f"Unknown facet '{name}' on '{line.path}'", line.loc)
	if line.member and not model.lookup(line.path, line.member):
		diag.error("reference", f"View selects unknown '{line.path}.{line.member}'", line.loc)
	if decl.kind not in ("entity", "relation", "view"):
		diag.error("reference", f"View cannot select {decl.kind} '{line.path}'", line.loc)


def validateRelation(model: Model, decl: Decl, diag: Diagnostics) -> None:
	if len(decl.participants) < 2:
		diag.error("relation", f"Relation '{decl.path}' needs at least two participants", decl.loc)
	roles: set[str] = set()
	for participant in decl.participants:
		target = model.get(participant.type)
		if not target or (target.kind != "entity" and not isAssociation(target) and target.path not in model.subjectsByFacet):
			diag.error("reference", f"Participant of '{decl.path}' is not an entity or association: '{participant.type}'", decl.loc)
		if participant.role in roles:
			diag.error("duplicate", f"Duplicate role '{participant.role}' in '{decl.path}'", decl.loc)
		roles.add(participant.role)
	for attr in decl.attrs:
		if attr.name in roles:
			diag.error("collision", f"Attribute '{attr.name}' collides with a role of '{decl.path}'", attr.loc)
	context = model.get(annotation(decl.ann, "context"))
	contextRoles = {item.role: item for item in context.participants} if context else {}
	for index, key in enumerate(("subjectRole", "objectRole")):
		role = annotation(decl.ann, key)
		if role is None:
			continue
		participant = contextRoles.get(role)
		if not decl.arrow or not participant or not model.isA(decl.participants[index].type, participant.type):
			diag.error("reference", f"{key} '{role}' must select a compatible role on the relation context", decl.loc)
	# A part goes with one whole: each object relates to at most one subject.
	if decl.arrow and annotation(decl.ann, "part") and (decl.arrow.counts or model.defaultCounts).partition(":")[0] not in ("1", "?"):
		diag.error("annotation", f"A part has one whole: '{decl.path}' needs 1 or ? before ':'", decl.loc)
	subjectRole, objectRole = annotation(decl.ann, "subjectRole"), annotation(decl.ann, "objectRole")
	if subjectRole is not None and subjectRole == objectRole:
		shared = contextRoles.get(subjectRole)
		if not shared or shared.card not in MULTI:
			diag.error("reference", "A role selected for both subject and object must be multi-valued", decl.loc)
	checkAttrs(model, decl, decl.attrs, lambda: roles | {attr.name for attr in decl.attrs}, diag)


def checkViewCycles(model: Model, diag: Diagnostics) -> None:
	# NOTE: A view including itself, directly or through other views, selects nothing definite: an error.
	def includes(view: Decl) -> list[str]:
		if view.viewInput:
			return []
		return [line.path for line in view.viewLines if (target := model.get(line.path)) and target.kind == "view"]

	for view in (decl for decl in model.ontology.decls if decl.kind == "view"):
		pending, seen = includes(view), set()
		while pending:
			path = pending.pop()
			if path == view.path:
				diag.error("cycle", f"View '{view.path}' includes itself", view.loc)
				break
			if path not in seen:
				seen.add(path)
				pending += includes(model.index[path])


def typeRefs(type: TypeExpr | None) -> list[str]:
	"""Declaration paths a type expression refers to: a named type, the owner of a reused attribute, or a range's element."""
	if type and type.range:
		return typeRefs(type.range)
	return [type.path] if type and type.path else []


def annRefs(ann: Annotations) -> list[str]:
	"""Declaration paths annotations refer to: path keys and the vocabularies of `?:V` qualifiers."""
	refs = [value for key, value in ann if key in PATH_KEYS and isinstance(value, str)]
	return refs + [value[2:] for key, value in ann if key in QUALIFIERS and isinstance(value, str) and value.startswith("?:")]


def attrRefs(attrs: list[Attr] | None) -> list[tuple[str, Loc | None]]:
	"""Declaration paths attributes refer to, through their types, derived inputs and annotations."""
	refs: list[tuple[str, Loc | None]] = []
	for attr in attrs or []:
		refs += [(path, attr.loc) for path in typeRefs(attr.type) + annRefs(attr.ann)]
		refs += [(dep.path, attr.loc) for dep in attr.deps or [] if dep.path]
	return refs


def declRefs(decl: Decl) -> list[tuple[str, Loc | None]]:
	"""Declaration paths `decl` refers to. Vocabulary values, map line values and docs are not references."""
	refs: list[tuple[str, Loc | None]] = []
	if decl.kind == "type":
		refs += [(path, decl.loc) for path in typeRefs(decl.definition)]
		refs += attrRefs(decl.fields)
	elif decl.kind == "map":
		refs += [(path, decl.loc) for path in (decl.mapFrom, decl.mapTo) if path]
	else:
		refs += [(path, decl.loc) for path in (decl.base, *decl.subjects) if path]
		refs += [(participant.type, decl.loc) for participant in decl.participants]
		refs += attrRefs(decl.attrs)
	refs += [(path, decl.loc) for path in annRefs(decl.ann)]
	return refs


def checkLayering(model: Model, diag: Diagnostics) -> None:
	"""Under `layering=declared`, an element refers only to its own domain and the domains declared before it."""
	ontology = model.ontology
	layering = dict(ontology.header).get("layering")
	if layering is None:
		return
	if layering not in LAYERINGS:
		diag.error("header", f"Invalid layering '{layering}'", None)
		return
	# NOTE: The Meta domain (spec-01) is generated, refers to no other domain, and ranks first wherever it is declared.
	meta = f"{ontology.namespace}/Meta"
	domains = [decl for decl in ontology.decls if decl.kind == "domain" and decl.path != meta]
	files = {decl.loc.file for decl in domains if decl.loc}
	if len(files) > 1:
		diag.error("layering", "Under layering=declared, all @domain lines must be in one file: " + ", ".join(sorted(str(name) for name in files)), domains[-1].loc)
		return
	rank = {decl.path: index for index, decl in enumerate(domains)}
	if model.get(meta):
		rank[meta] = -1
	prefix = f"{ontology.namespace}/"

	def domainOf(path: str | None) -> str | None:
		if not path or not path.startswith(prefix):
			return None
		head = f"{prefix}{path[len(prefix):].split('/')[0].split('.')[0]}"
		return head if head in rank else None

	def later(*paths: str | None) -> str | None:
		known = [domain for domain in map(domainOf, paths) if domain]
		return max(known, key=rank.__getitem__) if known else None

	for decl in ontology.decls:
		if decl.kind in ("domain", "view"):
			continue
		# NOTE: A binary relation is contributed by the latest of its two ends and its context, whatever its `S.verb.T` path starts with.
		context = annotation(decl.ann, "context")
		ends = [item.type for item in decl.participants] + ([context] if isinstance(context, str) else [])
		own = later(*ends) if decl.kind == "relation" and decl.arrow else domainOf(decl.path)
		if not own:
			continue
		refs = declRefs(decl)
		if decl.kind == "facet":
			# A role condition's type is a reference too: a facet must not reach into a later domain through it.
			refs += [(path, decl.loc) for path in dict.fromkeys(
				condition.value for subject in decl.subjects for condition in model.facetConditions(decl, subject) if condition.role)]
		for path, loc in refs:
			target = domainOf(path)
			if target and rank[target] > rank[own]:
				diag.error(
					"layering",
					f"'{lastSegment(own)}' is declared before '{lastSegment(target)}': '{decl.path}' cannot refer to '{path}'",
					loc or decl.loc,
				)


def checkOntology(model: Model, diag: Diagnostics, keyModels: Sequence[Model] = ()) -> None:
	ontology = model.ontology
	for decl in ontology.decls:
		checkAnnotations(model, decl.ann, placesOf(decl), decl.loc, diag)
		if decl.kind == "type":
			checkType(model, decl.definition, decl.ann, decl.loc, decl.path, diag)
			if decl.fields is not None:
				fieldNames = {item.name for item in decl.fields}
				checkAttrs(model, decl, decl.fields, lambda names=fieldNames: names, diag)
		elif decl.kind == "entity":
			if decl.base:
				base = model.get(decl.base)
				if not base or base.kind != "entity":
					diag.error("reference", f"Base of '{decl.path}' is not an entity: '{decl.base}'", decl.loc)
				elif decl.path in model.lineage(decl.base):
					diag.error("cycle", f"Specialisation cycle through '{decl.path}'", decl.loc)
				else:
					inherited = model.entityAttrs(decl.base)
					for attr in decl.attrs:
						if attr.name in inherited:
							diag.error("duplicate", f"'{decl.path}.{attr.name}' redeclares an inherited attribute", attr.loc)
			checkAttrs(model, decl, decl.attrs, lambda path=decl.path: set(model.entityAttrs(path)), diag)
			# NOTE: Facets of a base apply here too, so their names must not equal this entity's attributes.
			for attr in decl.attrs:
				facet = model.facets(decl.path).get(attr.name)
				if facet and facet.subject != decl.path:
					diag.error("collision", f"'{decl.path}.{attr.name}' collides with inherited facet '{facet.path}'", attr.loc)
		elif decl.kind == "facet":
			extends = annotation(decl.ann, "extends")
			if extends is not None:
				target = model.get(extends) if isinstance(extends, str) else None
				if not target or target.kind != "facet" or annotation(target.ann, "extensible") is not True:
					diag.error("extends", f"'{decl.path}' must extend an extensible facet", decl.loc)
				if decl.attrs or any(k in ("when", "ctx", "extensible") for k, _ in decl.ann):
					diag.error("extends", "A facet extension adds only subjects", decl.loc)
				continue
			if annotation(decl.ann, "extensible") not in (None, True):
				diag.error("annotation", "extensible is a flag", decl.loc)
			subjects = model.subjectsByFacet.get(decl.path, [])
			if len(set(subjects)) != len(subjects):
				diag.error("duplicate", f"Repeated subject of '{decl.path}'", decl.loc)
			condition = annotation(decl.ann, "when")
			if condition is not None and not isinstance(condition, str):
				diag.error("annotation", "when must be Attr:Value or Role:Type, joined by &", decl.loc)
			name = lastSegment(decl.path)
			valid = []
			for path in subjects:
				subject = model.get(path)
				if not subject or (subject.kind != "entity" and not isAssociation(subject)):
					diag.error("reference", f"Facet subject is not an entity or association: '{path}'", decl.loc)
					continue
				valid.append(path)
				for term in model.facetConditions(decl, path):
					checkFacetCondition(model, path, decl, term, diag)
				if name in model.ownNames(path):
					diag.error("collision", f"Facet '{name}' collides with an attribute or role of '{path}'", decl.loc)
				if any(other is not decl and lastSegment(other.path) == name
						for base in model.lineage(path) for other in model.facetsOf(base)):
					diag.error("collision", f"Facet name '{name}' is used twice on '{path}'", decl.loc)
			# NOTE: Attributes are checked once, whatever the number of subjects; a dependency may name only what every
			# subject has.
			shared = set.intersection(*(model.ownNames(path) for path in valid)) if valid else set()
			checkAttrs(model, decl, decl.attrs, lambda: {attr.name for attr in decl.attrs} | shared, diag)
		elif decl.kind == "relation":
			validateRelation(model, decl, diag)
		elif decl.kind == "view":
			for population in decl.viewPopulations:
				checkAnnotations(model, list(population.ann), {"population"}, decl.loc, diag)
			if decl.viewInput is not None:
				try:
					RootedView(model, decl)
					param = decl.viewInput
					param.resolve(next((m for m in (model, *keyModels) if m.get(param.path)), model))
				except ValueError as error:
					diag.error("view", f"{decl.path}: {error}", decl.loc)
			else:
				for line in decl.viewLines:
					validateViewLine(model, line, diag)
		elif decl.kind == "map":
			validateMap(model, decl, diag)
	validateExtensions(model, diag)
	checkKeyedStructures(model, diag)
	checkViewCycles(model, diag)
	checkLayering(model, diag)
	# NOTE: A verb read from an entity must identify one relation for any compatible object type.
	uses: list[tuple[str, str, str, Decl]] = []
	for decl in ontology.decls:
		if decl.kind != "relation" or not decl.arrow:
			continue
		subject, obj = decl.participants[0].type, decl.participants[1].type
		uses.append((subject, decl.arrow.verb, obj, decl))
		if decl.arrow.inverse and not isSymmetric(decl):
			uses.append((obj, decl.arrow.inverse, subject, decl))

	def related(a: str, b: str) -> bool:
		return any(model.isA(left, right) or model.isA(right, left)
			for left in model.subjectsByFacet.get(a, [a]) for right in model.subjectsByFacet.get(b, [b]))

	for i, (fromA, verbA, toA, declA) in enumerate(uses):
		for fromB, verbB, toB, declB in uses[i + 1 :]:
			if verbA == verbB and related(fromA, fromB) and related(toA, toB):
				diag.error(
					"collision",
					f"Verb '{verbA}' is ambiguous from '{fromA}' to '{toA}' ('{declA.path}', '{declB.path}')",
					declB.loc,
				)


# -----------------------------------------------------------------------------
#
# OPERATIONS
#
# -----------------------------------------------------------------------------


class Operator:
	"""Operations sharing an ontology; functions remain available for one-off calls."""

	def __init__(self, ontology: Ontology):
		self.ontology = ontology

	def validate(self, ontologies: KeyOntologies = ()) -> Ontology:
		"""Validate the current ontology, rebuilding lookups if the AST changed."""
		return validateOntology(self.ontology, ontologies)

	def normalise(self) -> Ontology:
		"""Return the canonical AST without replacing the context's ontology."""
		return normaliseOntology(self.ontology)

	def print(self) -> str:
		"""Normalize the current ontology and render canonical text."""
		return printOntology(self.normalise())

	def toJson(self, ids: dict[str, str] | None = None) -> dict[str, Any]:
		"""Export the ontology with its optional identity sidecar."""
		return ontologyToJson(self.ontology, ids)


# -----------------------------------------------------------------------------
#
# HIGH-LEVEL API
#
# -----------------------------------------------------------------------------


def viewRelations(model: Model, line: ViewLine) -> list[Decl] | None:
	"""Find binary relations selected by `line`, or None for a non-binary selection."""
	if "." in line.path:
		decl = model.get(line.path)
		return [decl] if decl and decl.arrow else []
	if not line.member or not line.member[0].islower():
		return None
	return [decl for decl, _ in model.verbs(line.path, line.member)]


def placesOf(item: Decl | Attr) -> set[str]:
	"""Return annotation placement categories for declaration or attribute `item`."""
	if isinstance(item, Attr):
		places = {"attribute"}
		if item.derived:
			places.add("derived")
		if item.type and item.type.values is not None:
			places.add("vocabulary")
		return places
	places = {item.kind}
	if item.kind == "type" and item.definition and item.definition.values is not None:
		places.add("vocabulary")
	if item.arrow:
		places.add("binary")
	return places


def expandHistory(ontology: Ontology, diag: Diagnostics) -> None:
	"""Add the change concept and relation of each `{history}` attribute to `ontology` (spec-01 "History")."""
	ontology.decls = [decl for decl in ontology.decls if not decl.generated]
	occupied = {decl.path for decl in ontology.decls}
	defaultCard = dict(ontology.header).get("card", "?")
	generated: list[Decl] = []
	for owner in ontology.decls:
		for attr in (owner.fields or []) if owner.kind == "type" else owner.attrs:
			if annotation(attr.ann, "history") is not True:
				continue
			where = f"{owner.path}.{attr.name}"
			if owner.kind not in ("entity", "facet") and not isAssociation(owner):
				diag.error("history", f"'{where}' cannot keep a history: its owner must be an entity, facet or association", attr.loc)
				continue
			if attr.derived or (attr.card or defaultCard) in MULTI:
				diag.error("history", f"'{where}' cannot keep a history: it is derived or multi-valued", attr.loc)
				continue
			if attr.name in ("OccurredDate", "Reason"):
				diag.error("collision", f"'{where}' collides with a generated history attribute of the same name", attr.loc)
				continue
			path = f"{owner.path}/{attr.name}Change"
			# Keep the original path for single-subject facets. Shared histories need every eligible subject.
			shared = owner.additionalSubjects or annotation(owner.ann, "extensible")
			subject = owner.subject if owner.kind == "facet" and not shared else owner.path
			relation = arrowPath(subject, "hasChange", path)
			if clash := next((name for name in (path, relation) if name in occupied), None):
				diag.error("collision", f"'{clash}' generated by '{where} {{history}}' collides with an existing name", attr.loc)
				continue
			occupied.update((path, relation))
			layer = annotation(owner.ann, "layer")
			if layer is None and owner.kind == "facet" and not shared:
				layer = next((annotation(item.ann, "layer") for item in ontology.decls if item.path == owner.subject), None)
			name = lastSegment(owner.path)
			valueAnn = [(key, value) for key, value in attr.ann if key in QUALIFIERS or key in ("ordered", "hierarchical")]
			generated.append(Decl(
				kind="entity", path=path, ann=[("layer", layer)] if isinstance(layer, str) else [],
				doc=f"{name} reaching a value of {attr.name}", loc=attr.loc, generated=True,
				attrs=[
					Attr(name=attr.name, card="1", type=attr.type, ann=valueAnn, loc=attr.loc),
					Attr(name="OccurredDate", card="?", type=TypeExpr(builtin="Date"), doc="When the value was reached", loc=attr.loc),
					Attr(name="Reason", card="?", type=TypeExpr(builtin="Text"), doc="Why, as stated", loc=attr.loc),
				],
			))
			subjectRole, objectRole = lastSegment(subject), lastSegment(path)
			if subjectRole == objectRole:
				subjectRole, objectRole = "Subject", "Object"
			generated.append(Decl(
				kind="relation", path=relation, loc=attr.loc, generated=True,
				participants=[Participant(subjectRole, None, subject), Participant(objectRole, None, path)],
				arrow=Arrow("hasChange", "isChangeOf", "1:*"), doc=f"Values {name}.{attr.name} reached, with when and why",
			))
	ontology.decls += generated


def validateOntology(ontology: Ontology, ontologies: KeyOntologies = ()) -> Ontology:
	"""Validate references and structure of `ontology`, updating diagnostics or raising `FormatError`."""
	diag = Diagnostics(list(ontology.diagnostics))
	expandHistory(ontology, diag)
	context = ontologies(ontology) if callable(ontologies) else ontologies
	checkOntology(Model(ontology), diag, [Model(o) for o in context])
	ontology.diagnostics = list(dict.fromkeys(diag.check()))
	return ontology


def loadOntology(sources: list[Source], ontologies: KeyOntologies = ()) -> Ontology:
	"""Parse and validate `sources` as one ontology; resolve external view keys against `ontologies`."""
	return validateOntology(parseOntology(sources), ontologies)


def formatOntology(sources: list[Source], ontologies: KeyOntologies = ()) -> str:
	"""Parse, validate and render `sources` in normal form."""
	return printOntology(normaliseOntology(loadOntology(sources, ontologies)))


def ontologyToJson(ontology: Ontology, ids: dict[str, str] | None = None) -> dict[str, Any]:
	"""Export normalized `ontology`, overriding its identity sidecar with `ids` when supplied."""
	return encodeOntology(normaliseOntology(ontology), ids if ids is not None else ontology.ids)


def ontologyFromJson(data: Any, name: str = "ontology.json", ontologies: KeyOntologies = ()) -> Ontology:
	"""Load `data` through validated normal-form text, rejecting lossy JSON with location `name`."""
	loc = Loc(name, 0)

	def fail(message: str) -> FormatError:
		diag = Diagnostics()
		diag.error("json", message, loc)
		return FormatError(diag.items)

	try:
		read = decodeOntology(data)
		context = ontologies(read) if callable(ontologies) else ontologies
		validateOntology(read, context)
		normal = normaliseOntology(read)
		text = printOntology(normal)
		expected = encodeOntology(normal, None)
	except ValueError as error:
		raise fail(f"Invalid ontology JSON: {error}") from error
	ontology = loadOntology([Source(name, text)], context)
	if encodeOntology(normaliseOntology(ontology), None) != expected:
		raise fail("Ontology JSON does not round-trip through its text form")
	ontology.ids = read.ids
	return ontology


# EOF
