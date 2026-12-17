"""Module: observations.operations — typed loading, identity reconciliation and interchange."""

from __future__ import annotations

from copy import (
	deepcopy,
)
from dataclasses import (
	replace,
)
from typing import (
	Any,
)
from ..ontology import (
	Model,
	Ontology,
	isSymmetric,
)
from ..ontology.model import FacetCondition
from ..text import (
	Diagnostic,
	Diagnostics,
	FormatError,
	Loc,
	Source,
	annotation,
	lastSegment,
)
from .formatter import (
	renderObservationsLog,
	observationsToJson,
	printObservationsCompact,
	printObservationsLog,
	printObservationsState,
)
from .model import (
	Claim,
	Gap,
	Observations,
	ObservationsDocument,
	markImplicit,
	claimOrder,
	claimSlot,
	compareDates,
	referenceHandles,
	useType,
	typedValueIdentity,
	valueKey,
	parseInterval,
	withNamedRelationRoles,
)
from .parser import (
	ObservationResolver,
	readObservationsJson,
	parseObservations,
	validateStatements,
)

# -----------------------------------------------------------------------------
#
# UTILITIES
#
# -----------------------------------------------------------------------------


def overlaps(left: Claim, right: Claim) -> bool:
	a, b = parseInterval(left["valid"]) if "valid" in left else (None, None)
	c, d = parseInterval(right["valid"]) if "valid" in right else (None, None)
	return (a is None or d is None or a <= d) and (c is None or b is None or c <= b)


def retracts(retraction: Claim, claim: Claim, sources: dict[str, str]) -> bool:
	withdrawn = retraction.get("of", retraction.get("src"))
	claimed = claim.get("src")
	if sources.get(withdrawn, withdrawn) != sources.get(claimed, claimed) or claimOrder(claim) > claimOrder(retraction):
		return False
	if "by" in retraction and retraction["by"] != claim.get("by"):
		return False
	if "ctx" in retraction and retraction["ctx"] != claim.get("ctx"):
		return False
	for kind in ("same", "distinct"):
		if kind in retraction:
			return kind in claim and set(retraction[kind]) == set(claim[kind])
		if kind in claim:
			return "p" not in retraction and "facet" not in retraction and retraction.get("s") in claim[kind]
	if "rel" in retraction:
		return claimSlot(retraction) == claimSlot(claim) or bool(retraction.get("s") and retraction["s"] == claim.get("s"))
	if "s" not in claim or retraction["s"] != claim["s"]:
		return "p" not in retraction and "facet" not in retraction and (
			claim.get("ctx") == retraction["s"] or "rel" in claim and "s" not in claim and retraction["s"] in claim["roles"].values()
		)
	if "facet" in retraction:
		return claim.get("facet") == retraction["facet"] or claim.get("p", "").startswith(f"{retraction['facet']}.")
	if "p" in retraction:
		# `- h.Phones` withdraws every element (`Phones[Mobile].Number`), `- h.Phones[Mobile]` one of them.
		return claim.get("p") == retraction["p"] or claim.get("p", "").startswith((retraction["p"] + ".", retraction["p"] + "["))
	return True


def canonicalise(model: Model, claims: list[Claim], instances: dict[str, dict[str, str | bool]], diag: Diagnostics, mode: str) -> tuple[list[Claim], dict[str, dict[str, str | bool]]]:
	"""Apply surviving identity links before slot reconciliation; keep links in their original handles."""
	parents = {handle: handle for handle in instances}
	types = {handle: instance["type"] for handle, instance in instances.items()}
	groups = {handle: {handle} for handle in instances}
	# ponytail: group snapshots detect opposing joins; compact the merge history if identity logs get large.
	joins: list[tuple[set[str], set[str]]] = []
	held: set[int] = set()

	def root(handle: str) -> str:
		while parents[handle] != handle:
			parents[handle] = parents[parents[handle]]
			handle = parents[handle]
		return handle

	def conflict(claim: Claim, message: str) -> None:
		held.add(id(claim))
		if mode == "strict":
			diag.error("identity", message)
		else:
			diag.warn("identity", message)

	distinct = [claim["distinct"] for claim in claims if "distinct" in claim]
	for claim in sorted((claim for claim in claims if "same" in claim), key=claimOrder):
		left, right = claim["same"]
		a, b = root(left), root(right)
		if a == b:
			if any(left in aliases and right in canonical for canonical, aliases in joins):
				conflict(claim, f"Identity link '{left} = {right}' opposes the earlier canonical choice '{a}'")
			continue
		if any({root(x), root(y)} == {a, b} for x, y in distinct):
			conflict(claim, f"Identity link '{left} = {right}' contradicts a distinct link")
			continue
		if not (types[a] == types[b] or model.isA(types[a], types[b]) or model.isA(types[b], types[a])):
			conflict(claim, f"Identity groups '{a}' and '{b}' have incompatible refined types")
			continue
		joins.append((set(groups[a]), set(groups[b])))
		parents[b] = a
		groups[a].update(groups.pop(b))
		if model.isA(types[b], types[a]):
			types[a] = types[b]
	diag.check()

	def value(item: Any) -> Any:
		if isinstance(item, dict) and "ref" in item:
			return {"ref": root(item["ref"])}
		if isinstance(item, dict) and "set" in item:
			# Aliases can collapse several previously distinct set members.
			members = {valueKey(value(member)): value(member) for member in item["set"]}
			return item | {"set": [members[key] for key in sorted(members)]}
		return item

	result = []
	for claim in claims:
		if id(claim) in held:
			# Kept in the audit log, not in the applied state: sorting must not retry a held link.
			continue
		if "same" in claim or "distinct" in claim:
			result.append(claim)
			continue
		normal = dict(claim)
		for key in ("s", "ctx"):
			if key in normal:
				normal[key] = root(normal[key])
		if "v" in normal:
			normal["v"] = value(normal["v"])
		if "roles" in normal:
			normal["roles"] = {role: root(handle) if handle != "?" else "?" for role, handle in normal["roles"].items()}
			if isSymmetric(model.get(normal["rel"])) and "?" not in normal["roles"].values():
				roles = list(normal["roles"])
				left, right = sorted(normal["roles"].values())
				normal["roles"] = {roles[0]: left, roles[1]: right}
		result.append(normal)
	registry = {handle: {"type": types[root(handle)] if root(handle) == handle else instance["type"]} for handle, instance in instances.items()}
	return result, registry


def gapContent(gaps: list[Gap]) -> list[str]:
	return sorted(valueKey({"text": gap.text, "meta": gap.meta, "ctx": gap.ctx,
		"diagnostics": sorted({(item.code, item.message) for item in gap.diagnostics})}) for gap in gaps)


def claimContent(claims: list[Claim]) -> list[str]:
	# NOTE: Ordinals are source-document locations; printing may regroup headers and renumber them.
	def content(claim: Claim) -> Claim:
		result = {key: value for key, value in claim.items() if key not in ("n", "conflict")}
		if "conf" in result:
			result["conf"] = float(result["conf"])
		if isinstance(result.get("v"), dict) and "set" in result["v"]:
			result["v"] = result["v"] | {"set": sorted(result["v"]["set"], key=valueKey)}
		return result
	return sorted(valueKey(content(claim)) for claim in claims)


def mergeObservationLogs(ontology: Ontology, logs: list[Observations], *, locations: list[Loc] | None = None) -> dict[str, Any]:
	"""Combine mapping input statements as observation JSON. Inert gaps remain in each input's report."""
	model = Model(ontology)
	bareSources = {
		token for log in logs for group in (log.claims, log.retractions) for claim in group
		for key in ("src", "of") if (token := claim.get(key)) is not None and token not in log.sources
	}
	out = None
	offset, sourceNumber = 0, 0
	for i, log in enumerate(logs):
		loc = locations[i] if locations is not None else None
		data = observationsToJson(log)
		scope = log.obs.get("scope")
		if log.obs["ontology"] != ontology.namespace:
			raise FormatError([Diagnostic("error", "run.ontology", f"expected observations of {ontology.namespace}", loc)])
		if out is None:
			out = {**data, "sources": {}, "instances": {}, "claims": [], "retractions": []}
			out.pop("gaps", None)
			out["obs"] = {key: value for key, value in log.obs.items() if key in ("ontology", "rev", "scope")}
		elif scope != (shared := out["obs"].get("scope")):
			raise FormatError([Diagnostic("error", "run.scope", f"@scope {scope!r} does not match the first input's @scope {shared!r}", loc)])
		aliases = {}
		for alias, token in data["sources"].items():
			sourceNumber += 1
			while f"d{sourceNumber}" in bareSources:
				sourceNumber += 1
			aliases[alias] = f"d{sourceNumber}"
			out["sources"][aliases[alias]] = token
		for handle, item in data["instances"].items():
			existing = out["instances"].get(handle)
			if existing and scope is None:
				raise FormatError([Diagnostic("error", "run.scope", f"handle '{handle}' appears in multiple inputs without a shared @scope", loc)])
			if not existing or model.isA(item["type"], existing["type"]):
				out["instances"][handle] = item
			elif item["type"] != existing["type"] and not model.isA(existing["type"], item["type"]):
				raise FormatError([Diagnostic("error", "run.type", f"handle '{handle}' has incompatible types '{existing['type']}' and '{item['type']}'", loc)])
		last = 0
		for key in ("claims", "retractions"):
			for claim in data[key]:
				renamed = {name: aliases.get(value, value) if name in ("src", "of") else value for name, value in claim.items()}
				out[key].append({**renamed, "n": offset + claim["n"]})
				last = max(last, claim["n"])
		offset += last
	return out or observationsToJson(Observations({"ontology": ontology.namespace, "scope": None}, {}, {}, [], []))


# -----------------------------------------------------------------------------
#
# OPERATIONS
#
# -----------------------------------------------------------------------------


class Operator:
	"""Observation operations sharing an ontology and strict/lenient mode."""

	def __init__(self, ontology: Ontology, mode: str = "strict"):
		if mode not in ("strict", "lenient"):
			raise ValueError("mode must be strict or lenient")
		self.ontology = ontology
		self.mode = mode

	def resolve(self, doc: ObservationsDocument) -> Observations:
		"""Resolve a parsed document against this operator's ontology."""
		return resolveObservations(self.ontology, doc, self.mode)

	def load(self, source: Source) -> Observations:
		"""Parse and type a source in this operator's mode."""
		return loadObservations(self.ontology, source, self.mode)

	def reconcile(self, observations: Observations) -> Observations:
		"""Apply withdrawals and identity links without mutating the input."""
		return reconcileObservations(self.ontology, observations, self.mode)

	def format(self, source: Source, form: str = "state") -> str:
		"""Load and format a source as state or audit log text."""
		return formatObservations(self.ontology, source, form, self.mode)

	def printLog(self, observations: Observations) -> str:
		"""Print a gap-free audit log."""
		return printObservationsLog(self.ontology, observations)

	def printCompact(self, observations: Observations) -> str:
		"""Print a gap-free audit log with compact subject blocks."""
		return printObservationsCompact(self.ontology, observations)

	def printState(self, observations: Observations) -> str:
		"""Print an already reconciled, gap-free state."""
		return printObservationsState(self.ontology, observations)

	def toJson(self, observations: Observations) -> dict[str, Any]:
		"""Export typed observations without changing them."""
		return observationsToJson(observations)

	def fromJson(self, data: Any, name: str = "observations.json") -> Observations:
		"""Validate JSON in this operator's mode."""
		return observationsFromJson(self.ontology, data, name, self.mode)


# -----------------------------------------------------------------------------
#
# HIGH-LEVEL API
#
# -----------------------------------------------------------------------------


def sourceToken(observations: Observations, claim: Claim) -> str | None:
	"""Resolve a claim's provenance alias, keeping bare tokens and absent sources."""
	name = claim.get("src")
	return observations.sources.get(name, name)


def reconcileObservations(ontology: Ontology, observations: Observations, mode: str = "strict") -> Observations:
	"""Apply withdrawals, identity links and supersession; `mode` controls conflicting joins."""
	if mode not in ("strict", "lenient"):
		raise ValueError("mode must be strict or lenient")
	if mode == "strict" and observations.gaps:
		raise FormatError([replace(item, level="error") for gap in observations.gaps for item in gap.diagnostics])
	model = Model(ontology)
	diag = Diagnostics(list(observations.diagnostics))
	instances = observations.instances
	active: dict[tuple[tuple[str, str, str], str | None], list[Claim]] = {}

	def multi(claim: Claim, registry: dict[str, dict[str, str | bool]]) -> bool:
		if "p" not in claim:
			return False
		attr = model.lookup(registry[claim["s"]]["type"], claim["p"])
		return (attr.card or model.defaultCard) in ("+", "*")

	def meaning(claim: Claim, registry: dict[str, dict[str, str | bool]]) -> tuple:
		resolved = None
		if "p" in claim:
			attr = model.lookup(registry[claim["s"]]["type"], claim["p"])
			resolved = useType(model, attr, claim)
		value = typedValueIdentity(claim["v"], resolved) if "v" in claim else ("missing",)
		return value, valueKey(claim.get("roles")), valueKey(resolved.qualifiers if resolved is not None else {})

	for item, retract in sorted([(claim, False) for claim in observations.claims] + [(claim, True) for claim in observations.retractions], key=lambda pair: claimOrder(pair[0])):
		item = {key: value for key, value in item.items() if key != "conflict"}
		if not retract:
			# Keep history until withdrawals are applied: a by-scoped retraction must not erase
			# another producer merely because its claim had been superseded in the same source.
			history = active.setdefault((claimSlot(item), sourceToken(observations, item)), [])
			history.append(withNamedRelationRoles(item, history))
			continue
		removed = False
		for key, claims in list(active.items()):
			kept = []
			for claim in claims:
				if not retracts(item, claim, observations.sources):
					kept.append(claim)
					continue
				if "v" not in item:
					removed = True
					continue
				if claimSlot(item) != claimSlot(claim):
					kept.append(claim)
					continue
				if meaning(item, instances) == meaning(claim, instances):
					removed = True
					continue
				if isinstance(claim.get("v"), dict) and "set" in claim["v"]:
					members = [member for member in claim["v"]["set"] if meaning(claim | {"v": member}, instances) != meaning(item, instances)]
					if len(members) != len(claim["v"]["set"]):
						removed = True
						if not members:
							# Withdrawal is not confirmed absence: do not manufacture an empty-set claim.
							continue
						claim = claim | {"v": claim["v"] | {"set": members}}
				kept.append(claim)
			active[key] = kept
		if not removed:
			diag.warn("retraction", f"Retraction of '{claimSlot(item)}' matched no claim")
	def surviving(items: list[Claim], diagnostics: Diagnostics) -> Observations:
		rewritten, registry = canonicalise(model, items, instances, diagnostics, mode)
		slots: dict[tuple[tuple[str, str, str], str | None], list[Claim]] = {}
		for claim in sorted(rewritten, key=claimOrder):
			key = (claimSlot(claim), sourceToken(observations, claim))
			claim = withNamedRelationRoles(claim, slots.get(key, []))
			if "same" in claim or "distinct" in claim:
				# Links accumulate: dropping an earlier repeated join can change canonical handles on replay.
				slots.setdefault(key, []).append(claim)
				continue
			complete = isinstance(claim.get("v"), dict) and "set" in claim["v"] and not claim["v"].get("partial")
			if not multi(claim, registry) or complete:
				slots[key] = [claim]
			elif not any(meaning(old, registry) == meaning(claim, registry) for old in slots.get(key, [])):
				slots.setdefault(key, []).append(claim)
		return replace(observations, claims=[claim for group in slots.values() for claim in group], instances=registry)

	def stateErrors(state: Observations) -> list[Diagnostic]:
		errors = checkExclusive(ontology, state) + checkFacetConditions(ontology, state)
		paths = {claimSlot(c) for c in state.claims if "p" in c}
		for subject, path, ctx in sorted(paths):
			if (subject, path + ".Low", ctx) in paths or (subject, path + ".High", ctx) in paths:
				attr = model.lookup(state.instances[subject]["type"], path)
				if attr and model.resolveType(attr.type, attr.ann).kind == "range":
					errors.append(Diagnostic("error", "range.mixed", f"'{subject}.{path}' has both a whole range and separate bounds"))
		return errors

	live = [claim for group in active.values() for claim in group]
	identityDiagnostics = Diagnostics()
	state = surviving(live, identityDiagnostics)
	errors = stateErrors(state)
	if errors and mode == "lenient" and any("same" in claim for claim in live):
		# ponytail: replay joins only on failure; index affected groups if conflict-heavy logs get large.
		accepted = [claim for claim in live if "same" not in claim]
		for link in sorted((claim for claim in live if "same" in claim), key=claimOrder):
			trial = stateErrors(surviving([*accepted, link], Diagnostics()))
			if trial:
				left, right = link["same"]
				for error in trial:
					diag.warn("identity", f"Identity link '{left} = {right}' was not applied: {error.message}")
			else:
				accepted.append(link)
		identityDiagnostics = Diagnostics()
		state = surviving(accepted, identityDiagnostics)
		errors = stateErrors(state)
	diag.items.extend(identityDiagnostics.items + errors)
	diag.check()
	claims, instances = state.claims, state.instances
	conflicted: set[int] = set()
	# Spec 02: only compare witnesses of the same slot. Keep bare existence
	# separate from relation endpoints, even when they share a handle.
	witnesses: dict[tuple[tuple[str, str, str], bool], list[int]] = {}
	for index, claim in enumerate(claims):
		if not multi(claim, instances):
			witnesses.setdefault((claimSlot(claim), "rel" in claim), []).append(index)
	for indices in witnesses.values():
		if len(indices) < 2:
			continue
		first = meaning(claims[indices[0]], instances)
		if all(meaning(claims[i], instances) == first for i in indices[1:]):
			continue
		for pos, index in enumerate(indices):
			left = claims[index]
			for other in indices[pos + 1:]:
				right = claims[other]
				if sourceToken(observations, left) == sourceToken(observations, right) or meaning(left, instances) == meaning(right, instances) or not overlaps(left, right):
					continue
				# NOTE: Dates of different precision where one refines the other both stand; disjoint dates conflict (spec-02).
				values = (left.get("v"), right.get("v"))
				if "p" in left and all(isinstance(value, str) and ".." not in value for value in values):
					attr = model.lookup(instances[left["s"]]["type"], left["p"])
					if attr and useType(model, attr, left).builtin == "Date" and compareDates(*values) is None:
						continue
				conflicted.update((index, other))
	claims = [claim | ({"conflict": True} if index in conflicted else {}) for index, claim in enumerate(claims)]
	return Observations(deepcopy(observations.obs), dict(observations.sources), markImplicit(instances, claims),
		sorted(deepcopy(claims), key=lambda claim: claim["n"]), [], diag.items, deepcopy(observations.gaps))


def checkExclusive(ontology: Ontology, observations: Observations, doc: ObservationsDocument | None = None, witnesses: dict[int, dict[int, Claim]] | None = None) -> list[Diagnostic]:
	"""Errors for two attributes of one `{one=G}` group stated with values by one source over overlapping periods."""
	model = Model(ontology)
	diag = Diagnostics()
	locations = {statement.n: statement.loc for statement in doc.statements} if doc else {}
	stated: dict[tuple, list[Claim]] = {}
	for claim in sorted(observations.claims, key=claimOrder):
		value, path, owner = claim.get("v"), claim.get("p"), observations.instances.get(claim.get("s", ""), {}).get("type")
		if value is None or (isinstance(value, dict) and value.get("unknown")) or not isinstance(path, str) or not isinstance(owner, str):
			continue
		if isinstance(value, dict) and "set" in value and not value["set"]:
			continue
		attr = model.lookup(owner, path)
		group = annotation(attr.ann, "one") if attr else None
		if isinstance(group, str):
			prefix = path.rpartition(".")[0]
			accepted = stated.setdefault((claim["s"], claim.get("ctx"), prefix, group, sourceToken(observations, claim)), [])
			clash = next((other for other in accepted if other["p"] != path and overlaps(claim, other)), None)
			if clash:
				subject = claim["s"]
				where = f"{subject}.{prefix}" if prefix else subject
				diag.error("one", f"'{where}' states both '{clash['p']}' and '{path}' of exclusive group '{group}'", locations.get(claim["n"]))
				if witnesses is not None:
					witnesses.setdefault(claim["n"], {})[clash["n"]] = clash
			else:
				accepted.append(claim)
	return diag.items


def conditionText(value: object) -> str | None:
	"""A stated value as a facet condition spells it; None for `null` and `?`."""
	if value is None or isinstance(value, dict):
		return None
	return ("true" if value else "false") if isinstance(value, bool) else str(value)


# NOTE: The keys of a claim that are not its metadata: its subject, its form and the form's operands.
CLAIM_FORMS = frozenset(("n", "s", "exists", "facet", "p", "v", "rel", "roles", "same", "distinct", "ctx", "conflict"))


def facetReferences(model: Model, observations: Observations, claim: Claim) -> list[tuple[str, str]]:
	"""The `(handle, facet)` pairs of the instances `claim` references through a reference, a role or a relation end
	whose declared type is a facet."""
	if "rel" in claim:
		decl = model.get(claim["rel"])
		roles = claim.get("roles", {})
		return [(roles[participant.role], participant.type) for participant in (decl.participants if decl else [])
			if participant.type in model.subjectsByFacet and roles.get(participant.role, "?") != "?"]
	owner = observations.instances.get(claim.get("s", ""), {}).get("type")
	attr = model.lookup(owner, claim["p"]) if isinstance(owner, str) and isinstance(claim.get("p"), str) else None
	path = model.resolveType(attr.type, attr.ann).path if attr and attr.type else None
	return [(handle, path) for handle in referenceHandles(claim.get("v"))] if path in model.subjectsByFacet else []


def checkFacetConditions(ontology: Ontology, observations: Observations, doc: ObservationsDocument | None = None, witnesses: dict[int, dict[int, Claim]] | None = None) -> list[Diagnostic]:
	"""Errors for a facet claimed by a source, or implied by its reference typed by the facet, when the source states for
	the same subject another value of a `{when=Attr:Value}` attribute, or a participant of a `{when=Role:Type}` role whose
	type is known not to be `Type` (spec-01)."""
	model = Model(ontology)
	diag = Diagnostics()
	locations = {statement.n: statement.loc for statement in doc.statements} if doc else {}
	stated: dict[tuple, list[Claim]] = {}
	facetClaims: list[tuple[Claim, str, FacetCondition]] = []
	for claim in observations.claims:
		owner = observations.instances.get(claim.get("s", ""), {}).get("type")
		if not isinstance(owner, str):
			continue
		path = claim.get("p")
		name = claim.get("facet") or (path.split(".", 1)[0] if isinstance(path, str) and "." in path else None)
		facet = model.facets(owner).get(name) if name else None
		if facet is None:
			if isinstance(path, str):
				stated.setdefault((claim["s"], sourceToken(observations, claim), path), []).append(claim)
			continue
		facetClaims += [(claim, name, condition) for condition in model.facetConditions(facet, owner)]
	for claim in observations.claims:
		for handle, path in facetReferences(model, observations, claim):
			actual = observations.instances.get(handle, {}).get("type")
			facet = model.facets(actual).get(lastSegment(path)) if isinstance(actual, str) else None
			if facet is not None and facet.path == path:
				# A reference typed by a facet implies the facet on its target, by the same source (spec-01 "Shared subjects").
				name = lastSegment(path)
				implied = {"n": claim["n"], "s": handle, "facet": name} | {key: value for key, value in claim.items() if key not in CLAIM_FORMS}
				facetClaims += [(implied, name, condition) for condition in model.facetConditions(facet, actual)]

	def contradiction(condition: FacetCondition, other: Claim) -> str | None:
		"""What `other` states against `condition`, as the error spells it; None when it agrees or is not known."""
		if not condition.role:
			text = conditionText(other.get("v"))
			return text if text is not None and text != condition.value else None
		for handle in referenceHandles(other.get("v")):
			actual = observations.instances.get(handle, {}).get("type")
			# NOTE: A base of the required type may still specialise into it: only an unrelated type contradicts.
			if actual and not model.isA(actual, condition.value) and not model.isA(condition.value, actual):
				return f"{handle} of type {actual}"
		return None

	for claim, name, condition in facetClaims:
		clash = next(((other, found) for other in stated.get((claim["s"], sourceToken(observations, claim), condition.name), [])
			if overlaps(claim, other) and (found := contradiction(condition, other)) is not None), None)
		if clash:
			other, found = clash
			expected = f"of type {condition.value}" if condition.role else condition.value
			diag.error("when", f"'{claim['s']}' has facet '{name}', which applies when {condition.name} is {expected}, but states {condition.name} {found}",
				locations.get(claim["n"]))
			if witnesses is not None:
				witnesses.setdefault(claim["n"], {})[other["n"]] = other
	return diag.items


def resolveObservations(ontology: Ontology, doc: ObservationsDocument, mode: str = "strict") -> Observations:
	"""Type parsed `doc`; lenient mode holds semantically invalid statements as gaps."""
	if mode not in ("strict", "lenient"):
		raise ValueError("mode must be strict or lenient")
	resolver = ObservationResolver(ontology, doc)
	observations = resolver.resolve(mode)
	# NOTE: Imported here: `meta` builds on the observations formatter.
	from ..meta import metaReferenceErrors

	diagnostics, unresolved = metaReferenceErrors(ontology, observations, doc)
	if mode == "strict":
		return validateStatements(resolver, observations,
			diagnostics + checkExclusive(ontology, observations, doc) + checkFacetConditions(ontology, observations, doc), mode)
	observations = validateStatements(resolver, observations, diagnostics, mode)
	if unresolved:
		observations.instances = {handle: item for handle, item in observations.instances.items() if handle not in unresolved}
	witnesses: dict[int, dict[int, Claim]] = {}
	observations = validateStatements(resolver, observations, checkExclusive(ontology, observations, doc, witnesses), mode)
	observations = validateStatements(resolver, observations, checkFacetConditions(ontology, observations, doc, witnesses), mode)
	observations.gaps = [replace(gap, witnesses=tuple(deepcopy(claim) for claim in witnesses[gap.n].values()))
		if gap.n in witnesses else gap for gap in observations.gaps]
	return observations


def loadObservations(ontology: Ontology, source: Source, mode: str = "strict") -> Observations:
	"""Parse and validate `source` against `ontology`, retaining all claims and retractions."""
	return resolveObservations(ontology, parseObservations(source), mode)


def formatObservations(ontology: Ontology, source: Source, form: str = "state", mode: str = "strict") -> str:
	"""Load `source` and print its `state`, `log` or `compact` form."""
	log = loadObservations(ontology, source, mode)
	if form == "log":
		return printObservationsLog(ontology, log)
	if form == "compact":
		return printObservationsCompact(ontology, log)
	if form == "state":
		return printObservationsState(ontology, reconcileObservations(ontology, log, mode))
	raise ValueError("form must be state, log or compact")


def gapWitnessesMatch(ontology: Ontology, observations: Observations, gap: Gap, name: str) -> bool:
	# Isolate historical evidence: it can validate this gap, but must never affect live claims or other gaps.
	replay = replace(observations, claims=list(gap.witnesses), retractions=[], gaps=[gap])
	loaded = loadObservations(ontology, Source(name, renderObservationsLog(ontology, replay)), "lenient")
	return (observations.instances == loaded.instances and not loaded.retractions
		and claimContent(replay.claims) == claimContent(loaded.claims) and gapContent(replay.gaps) == gapContent(loaded.gaps)
		and claimContent(replay.claims) == claimContent(list(loaded.gaps[0].witnesses)))


def observationsFromJson(ontology: Ontology, data: Any, name: str = "observations.json", mode: str = "strict") -> Observations:
	"""Validate JSON through text; explicit gaps require lenient mode and remain unapplied."""
	try:
		read = readObservationsJson(ontology, data)
		if read.gaps and mode != "lenient":
			raise ValueError("Gap-bearing JSON requires lenient mode")
		witnessed = [gap for gap in read.gaps if gap.witnesses]
		replay = replace(read, gaps=[gap for gap in read.gaps if not gap.witnesses])
		ordinals: list[int] = []
		text = renderObservationsLog(ontology, replay, ordinals)
		loaded = loadObservations(ontology, Source(name, text), mode)
		if read.obs != loaded.obs or read.sources != loaded.sources or read.instances != loaded.instances or any(
			claimContent(getattr(read, key)) != claimContent(getattr(loaded, key)) for key in ("claims", "retractions")
		) or gapContent(replay.gaps) != gapContent(loaded.gaps) or any(
			not gapWitnessesMatch(ontology, read, gap, name) for gap in witnessed
		):
			raise ValueError("Observations JSON does not survive its text round trip (including the instance registry)")
		# Keep the rederived live witnesses for a future reconciliation, using original statement numbers.
		liveWitnesses = {ordinals[gap.n - 1]: tuple(claim | {"n": ordinals[claim["n"] - 1]} for claim in gap.witnesses)
			for gap in loaded.gaps if gap.witnesses}
		read.gaps = [replace(gap, witnesses=liveWitnesses[gap.n]) if gap.n in liveWitnesses else gap for gap in read.gaps]
	except (ValueError, KeyError) as error:
		diag = Diagnostics()
		diag.error("json", str(error), Loc(name, 0))
		raise FormatError(diag.items) from error
	read.diagnostics = [item for gap in read.gaps for item in gap.diagnostics] if read.gaps else loaded.diagnostics
	return read


# EOF
