"""Module: integrations.hexa.correspondence — which mapping lines, and so which reads, supply the fields of a rooted
view (spec-06 "Rooted retrieval")."""

from __future__ import annotations

from collections import defaultdict

from ...conditions import conditionOutcome, conditionPaths
from ...expressions import Expression
from ...mapping.model import Mapping, MappingLine, MappingScope
from ...mapping.operations import acceptedTypes, correspondenceScopes, correspondenceTarget, namedCorrespondenceScope
from ...ontology.model import Decl, Model, isSymmetric, unkeyed
from ...ontology.rooted import Field, RootedView, fieldFor, memberMatches
from .compiler import SELF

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


# -----------------------------------------------------------------------------
#
# OPERATIONS
#
# -----------------------------------------------------------------------------


class FieldCorrespondence:
	"""The mapping lines by the fields they write, each with what it needs and gives, computed once per mapping; and each
	view's suppliers among the catalogue's `reads`.

	`footprints` are the source members each read supplies, `inputTargets` the target types of each key, and `rowValues`
	the values a read's request leaves the attributes it selects rows by.
	"""

	def __init__(self, sourceModel: Model, targetModel: Model, mapping: Mapping, scopes: list, reads: dict, footprints: dict, inputTargets: dict, rowValues: dict):
		self.sourceModel, self.targetModel, self.mapping, self.scopes = sourceModel, targetModel, mapping, scopes
		self.reads, self.footprints, self.inputTargets, self.rowValues = reads, footprints, inputTargets, rowValues
		self.linesByMember: dict | None = None
		self.linesByRelation: dict | None = None
		self.fieldLinesCache, self.lineFactsCache, self.lineReferenceCache, self.lineOriginsCache = {}, {}, {}, {}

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
			guards = [scope.into, scope.ctx, scope.valid]
			# An update scope supplies claims on the referenced instance, not on the update row itself.
			subjectType = reader.exprType(scope.into).path if scope.into else scope.source
			conditions = tuple((reader, condition) for condition in (scope.when, line.when) if condition)
			paths = [path for expr in [*guards, line.expr, *line.qualifiers.values()] for path in reader.paths(expr)]
			# A presence guard can refine a reference from other reads without requiring them to supply the link.
			paths += reader.paths(scope.present, requiredOnly=True)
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

	# -- Suppliers ----------------------------------------------------------------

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


# EOF
