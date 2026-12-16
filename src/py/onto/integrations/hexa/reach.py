"""Module: integrations.hexa.reach — what views seeded by a key could retrieve, before any is written (spec-06 "View reach")."""

from __future__ import annotations

from ...mapping.operations import correspondenceScopes, correspondenceTarget
from ...ontology.model import Decl, ViewInput, ViewLine, ViewPopulation
from ...ontology.rooted import RootedView, fieldFor, viewFields, viewLinks
from .catalogue import ListRead, followedLinks, planReadSteps

# -----------------------------------------------------------------------------
#
# OPERATIONS
#
# -----------------------------------------------------------------------------


class ViewReach:
	"""Plan path views in memory over a view operator's mapping and catalogue."""

	def __init__(self, operator):
		self.target, self.mapping, self.reads, self.links = operator.target, operator.mapping, operator.reads, operator.links
		self.sourceModel, self.targetModel, self.correspondence = operator.sourceModel, operator.targetModel, operator.correspondence

	def roots(self, input: ViewInput) -> list[str]:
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

	def plan(self, input: ViewInput, populations: list[ViewPopulation], projections: list[ViewLine]) -> tuple | None:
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
		matches = self.correspondence.correspondences(view, steps, rows=rows)
		return view, {key: entries[0]["supplier"] if entries else None for key, entries in matches.items()}, rows

	def reach(self, input: ViewInput, depth: int = 4) -> dict:
		"""What views seeded by `input` can retrieve, before any is written (`onto.view-reach/1`, spec-06 View reach): the
		links and fields that path views, one chain of links from a root, are supplied by their plans."""
		input.resolve(self.sourceModel)
		if input.many and not any(isinstance(read, ListRead) and read.key == input.key for read in self.reads.values()):
			raise ValueError(f"no list read of {input.path}")
		model, short = self.targetModel, lambda path: path.removeprefix(self.target.namespace + "/")
		order = {name: index for index, name in enumerate(self.reads)}
		roots = self.roots(input)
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
			planned = self.plan(input, [*chain, *children], lines)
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
			planned = self.plan(input, chain, lines)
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


# EOF
