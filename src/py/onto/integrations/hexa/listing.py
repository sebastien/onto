"""Module: integrations.hexa.listing — list views' queries: the filters and sorts a list read can take for a view's
fields, and a query compiled to its parameters (spec-09 "Key queries")."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from decimal import Decimal, DecimalException
from fractions import Fraction

from ...conditions import testValues
from ...functions.runtime import arithmetic, numeric
from ...mapping.model import MappingLine
from ...mapping.operations import correspondenceScopes
from ...observations.model import canonicalNumber, timestampValue
from ...ontology.model import ResolvedType, ViewInput, isSetValued, unkeyed
from ...ontology.rooted import RootedView
from ...text import isName
from .catalogue import RANGE_OPERATORS, RANGE_TYPES, ListDirection, ListFilter, ListPage, ListRead, ListSearch, ListSort, sourceKey
from .compiler import isMulti
from .correspondence import calledValueMap, writesViewField
from .vocabulary import DURATION_MONTHS, DURATION_SECONDS

# -----------------------------------------------------------------------------
#
# UTILITIES
#
# -----------------------------------------------------------------------------


def sourcePath(expr: dict | None) -> str | None:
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


# -----------------------------------------------------------------------------
#
# OPERATIONS
#
# -----------------------------------------------------------------------------


class ListQueries:
	"""The query tables of a view operator's list views, and the queries compiled through them."""

	def __init__(self, operator):
		self.operator, self.access, self.reads, self.mapping = operator, operator.access, operator.reads, operator.mapping
		self.sourceModel, self.targetModel, self.valueMaps = operator.sourceModel, operator.targetModel, operator.valueMaps

	# -- Tables -------------------------------------------------------------------

	def table(self, name: str, view: RootedView, step: str) -> dict:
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
			if scope.target == self.operator.rootTargets[name] or self.targetModel.isA(self.operator.rootTargets[name], scope.target)]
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
					matches = self.operator.correspondence.correspondences(view, self.operator.steps[name], sources)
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
			attr, values = sourcePath(test), testValues(test)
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
			return sourcePath(expr), None
		# NOTE: Repeated lines test one path, sharing no value, at most one without `when` (spec-04 Mappings): when that
		# path is the attribute the field's line reads, or the literal lines alone test, its value alone gives the field's.
		read = expr["args"][0] if decl is not None else expr
		path = read.get("path") if isinstance(read, dict) else next((line.when.get("path") for line in literals if line.when), None)
		source = sourcePath({"path": path}) if isinstance(path, list) else None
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

	# -- Queries ------------------------------------------------------------------

	def compile(self, view: str, query: object) -> dict:
		"""A list view's query as its list read's parameters, with the page it asks for (spec-09 "Key queries")."""
		rooted, table = self.operator.views[view], self.operator.listQueries.get(view)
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


# EOF
