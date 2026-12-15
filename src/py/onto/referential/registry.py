"""Module: referential.registry — read and print spec-05 registry snapshots, and resolve identities against one.
Allocation needs the retained log."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from ..handles import derivedHandle, handleKey, sourceParts
from ..observations.formatter import printText
from ..observations.model import Observations, ObservationsDocument
from ..observations.operations import reconcileObservations
from ..observations.parser import ObservationResolver
from ..ontology.model import Model, Ontology
from ..text import Diagnostics, Loc, Source
from .model import Referential
from .operations import modelFor, policyFor

# -----------------------------------------------------------------------------
#
# DEFINITIONS
#
# -----------------------------------------------------------------------------


# The key of a minted handle: a positive decimal number.
RE_MINTED = re.compile(r"[1-9][0-9]*")


@dataclass(frozen=True, slots=True)
class Registry:
	"""A snapshot indexed by policy type, registration kind and encoded value."""

	entries: Mapping[tuple[str, str, str], str]

	def lookup(self, path: str, kind: str, value: str) -> str | None:
		"""The canonical handle registered for `value` under `kind` (`alias` or `key:<Attr>`) of type `path`."""
		return self.entries.get((path, kind, value))


# -----------------------------------------------------------------------------
#
# UTILITIES
#
# -----------------------------------------------------------------------------


def encodedKeyValue(value: object) -> str:
	"""An alternate key's value as a registry row spells it."""
	if isinstance(value, bool):
		return "true" if value else "false"
	if not isinstance(value, str) or not value:
		raise ValueError("Expected a known scalar alternate key")
	return json.dumps(value, ensure_ascii=False) if "\t" in value else printText(value)


# -----------------------------------------------------------------------------
#
# OPERATIONS
#
# -----------------------------------------------------------------------------


class IdentityResolver:
	"""Run-local IdentityResolve host. Persist snapshot and highWater only with an accepted log."""

	def __init__(self, ref: Referential, registry: Registry, highWater: Mapping[str, int]):
		self.namespace = ref.namespace
		self.policies = {p.type: p for p in ref.policies if p.minted or p.keys}
		self.entries = dict(registry.entries)
		self.highWater = dict(highWater)
		if any(type(n) is not int or n < 0 for n in highWater.values()):
			raise ValueError("High-water marks must be nonnegative integers")
		for (path, _, _), canonical in self.entries.items():
			if self.policies[path].minted and int(handleKey(canonical, path)) > self.highWater.get(path, -1):
				raise ValueError(f"Missing or stale allocation history for {path}")

	@classmethod
	def fromLog(cls, ontology: Ontology, ref: Referential, log: Observations) -> IdentityResolver:
		"""Recover a draft from the complete retained history, including withdrawn allocations."""
		model = Model(ontology)
		state = reconcileObservations(ontology, log)
		water = {p.type: 0 for p in ref.policies if p.minted and model.get(p.type)}
		for handle, instance in log.instances.items():
			policy = policyFor(model, ref, instance["type"])
			if policy and policy.minted:
				number = handleKey(handle, policy.type)
				if number and RE_MINTED.fullmatch(number):
					water[policy.type] = max(water[policy.type], int(number))

		# Reconciliation keeps the original link endpoints in log order.
		parents: dict[str, str] = {}

		def root(handle: str) -> str:
			while handle in parents:
				handle = parents[handle]
			return handle

		rows = []
		for claim in state.claims:
			if "same" in claim:
				left, right = map(root, claim["same"])
				if left != right:
					parents[right] = left
			elif "p" in claim and claim.get("v") is not None and claim["v"] != {"unknown": True}:
				handle = claim["s"]
				policy = policyFor(model, ref, state.instances[handle]["type"])
				if not policy or policy.composite or claim["p"] not in (policy.keys if policy.minted else policy.keys[1:]):
					continue
				if sourceParts(handleKey(handle, policy.type) or ""):
					continue
				value = encodedKeyValue(claim["v"])
				rows.append((policy.type, handle, "key:" + claim["p"], value))
		for alias in parents:
			handle = root(alias)
			policy = policyFor(model, ref, state.instances[handle]["type"])
			if policy:
				rows.append((policy.type, handle, "alias", alias))
		source = Source(ref.namespace + ".reg", "".join("\t".join(row) + "\n" for row in rows))
		return cls(ref, loadRegistry([ontology], ref, source), water)

	def snapshot(self) -> Registry:
		"""The registrations so far, as an immutable registry."""
		return Registry(MappingProxyType(dict(self.entries)))

	def __call__(self, request: dict, context: object = None) -> dict:
		"""Answer an `IdentityResolve` request with `{handle, alias}`, registering what it learns, or `{conflict}`."""
		path, source = request["type"], request["source"]
		policy = self.policies[path]
		primary = request.get("primary")
		if request["namespace"] != self.namespace or request["minted"] != policy.minted or not handleKey(source, path):
			raise ValueError("Identity request does not match the referential")
		if primary is not None and (policy.minted or not handleKey(primary, path)):
			raise ValueError("Invalid derived identity")
		keys = request["keys"]
		alternates = policy.keys if policy.minted else policy.keys[1:]
		if policy.composite or not set(keys).issubset(alternates):
			raise ValueError("Unknown alternate key")
		pairs = []
		for name in alternates:
			if name not in keys:
				continue
			value = encodedKeyValue(keys[name])
			pairs.append((path, "key:" + name, value))
		alias = (path, "alias", source)
		matches = {self.entries[key] for key in [*pairs, alias] if key in self.entries}
		if primary:
			matches.add(self.entries.get((path, "alias", primary), primary))
		if len(matches) > 1:
			return {"conflict": True}
		handle = next(iter(matches), None)
		if request["lookupOnly"]:
			return {"handle": handle or source, "alias": False}
		if not handle:
			if not policy.minted:
				return {"handle": source, "alias": False}
			if path not in self.highWater:
				raise ValueError(f"Missing allocation history for {path}")
			self.highWater[path] += 1
			handle = derivedHandle(path, str(self.highWater[path]))
		register = handle != source and alias not in self.entries
		if register:
			self.entries[alias] = handle
		for key in pairs:
			self.entries[key] = handle
		return {"handle": handle, "alias": register}


# -----------------------------------------------------------------------------
#
# HIGH-LEVEL API
#
# -----------------------------------------------------------------------------


def loadRegistry(ontologies: list[Ontology], ref: Referential, source: Source) -> Registry:
	"""Validate all registrations before making the index available."""
	model = modelFor(ontologies)
	resolver = ObservationResolver(model.ontology, ObservationsDocument())
	diag = Diagnostics()
	index = {}
	canonicals = set()
	aliases = {}
	rows = source.text.removesuffix("\n").split("\n") if source.text else []
	for number, row in enumerate(rows, 1):
		loc = Loc(source.name, number)
		parts = row.split("\t")
		if len(parts) != 4 or not all(parts) or "\r" in row:
			diag.error("registry", "Expected four nonempty tab-separated fields", loc)
			continue
		path, canonical, kind, value = parts
		policy = policyFor(model, ref, path) if model.get(path) else None
		if not policy:
			diag.error("registry", f"No identity policy for {path}", loc)
			continue
		key = handleKey(canonical, path)
		if not key or derivedHandle(path, key) != canonical or policy.minted and not RE_MINTED.fullmatch(key):
			diag.error("registry", f"Invalid canonical handle for {path}", loc)
			continue
		if kind == "alias":
			alias = handleKey(value, path)
			if not alias or derivedHandle(path, alias) != value or value == canonical:
				diag.error("registry", f"Invalid alias for {path}", loc)
				continue
			aliases[path, value] = loc
		elif not policy.composite and kind.startswith("key:") and kind[4:] in (policy.keys if policy.minted else policy.keys[1:]):
			attr = model.lookup(path, kind[4:])
			try:
				if value in ("null", "?"):
					raise ValueError("An alternate key needs a known value")
				parsed = resolver.scalar(value, model.resolveType(attr.type, attr.ann), loc)
				if isinstance(parsed, str):
					value = json.dumps(parsed, ensure_ascii=False) if "\t" in parsed else printText(parsed)
				elif isinstance(parsed, dict) and "ref" in parsed:
					value = parsed["ref"]
			except ValueError as error:
				diag.error("registry", str(error), loc)
				continue
		else:
			diag.error("registry", f"Invalid registration kind {kind} for {path}", loc)
			continue
		canonicals.add((path, canonical))
		if index.setdefault((path, kind, value), canonical) != canonical:
			diag.error("registry", f"Conflicting {kind} registrations for {path}", loc)
	for identity, loc in aliases.items():
		if identity in canonicals:
			diag.error("registry", "An alias cannot also be a canonical handle", loc)
	resolver.diag.check()
	diag.check()
	return Registry(MappingProxyType(index))


def printRegistry(registry: Registry) -> str:
	"""Return the four-column normal form in deterministic order."""
	rows = ((path, canonical, kind, value) for (path, kind, value), canonical in registry.entries.items())
	return "".join("\t".join(row) + "\n" for row in sorted(rows))


__all__ = ["IdentityResolver", "Registry", "encodedKeyValue", "loadRegistry", "printRegistry"]

# EOF
