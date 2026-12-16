"""Module: integrations.hexa.paging — what a session keeps between reads, and the pages of the populations a system
supplies (spec-09 "State", "Population pages")."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
import json
from typing import Any, Callable

from ...observations.model import Claim, referenceHandles
from ...ontology.rooted import RootedView
from .catalogue import ListRead
from .requests import requestFor

# -----------------------------------------------------------------------------
#
# OPERATIONS
#
# -----------------------------------------------------------------------------


type Json = dict[str, Any]
type ReadKey = tuple[str, str, str]


class SessionCache:
	"""The outputs of a session's reads, by request: a system read's step, value and page; a store read's selection.

	A refresh starts a new cache from the outputs its notice left valid. A request repeated takes its answer from them,
	and what failed is asked for again; a store's 404 is an answer.
	"""

	def __init__(self, system: dict[ReadKey, Json] | None = None, store: dict[str, Json] | None = None):
		self.system: dict[ReadKey, Json] = {}
		self.store: dict[str, Json] = {}
		self.earlierSystem = {key: output for key, output in (system or {}).items() if output["status"] == "ok"}
		self.earlierStore = {key: answer for key, answer in (store or {}).items() if "error" not in answer or answer.get("status") == 404}

	@staticmethod
	def storeKey(read: Json) -> str:
		return json.dumps(read, sort_keys=True)

	def recall(self, key: ReadKey) -> Json | None:
		"""The output an earlier run left for a system read."""
		return self.earlierSystem.get(key)

	def keep(self, key: ReadKey, output: Json) -> None:
		self.system[key] = output

	def answers(self, reads: list[Json], storeRead: Callable[[Json], Json]) -> list[Json]:
		"""The store's answers to `reads`, in order, asking in one batch for those not held."""
		keys = [self.storeKey(read) for read in reads]
		self.store.update({key: self.earlierStore[key] for key in keys if key in self.earlierStore})
		missing = [(key, read) for key, read in zip(keys, reads) if key not in self.store]
		if missing:
			results = storeRead({"reads": [read for _, read in missing]})["results"]
			self.store.update(zip((key for key, _ in missing), results, strict=True))
		return [self.store[key] for key in keys]

	def forget(self, read: Json) -> None:
		self.store.pop(self.storeKey(read))

	def settle(self) -> None:
		"""End a refresh: what it did not use again is dropped."""
		self.earlierSystem, self.earlierStore = {}, {}


class PopulationPages:
	"""The pages one run of a view holds of the populations its system supplies: the first, or as many as `depths` says
	by population and step. A read with page parameters is requested page by page; another is read whole and cut."""

	def __init__(self, operator, rooted: RootedView, planned: Json, depths: dict[tuple[str, str], int] | None = None):
		self.operator, self.rooted, self.depths = operator, rooted, depths or {}
		self.cursors: dict[str, dict[str, Json]] = {}
		# NOTE: A read's page sizes, by the paged populations it supplies, through the hops that supply them.
		self.sizes: dict[str, dict[str, int]] = defaultdict(dict)
		self.requests: dict[str, list[Json]] = {}
		for path in planned["paths"].values():
			for hop, route in zip(rooted.paths[path.get("objectPopulation") or path["population"]], path["hops"]):
				name, alias = route["supplier"], hop.population
				if name and alias in rooted.pages and hop.test is None:
					self.sizes[name][alias] = rooted.pages[alias]
		for step in planned["steps"]:
			if self.isRequested(step["step"]):
				self.requests[step["step"]] = self.pageRequests(step["step"])

	def isRequested(self, name: str) -> bool:
		"""Whether the system pages a record read itself, through the read's page parameters."""
		read = self.operator.reads[name]
		return not isinstance(read, ListRead) and bool(read.parameters)

	def depth(self, alias: str, name: str) -> int:
		return self.depths.get((alias, name), 1)

	def pageRequests(self, name: str) -> list[Json]:
		"""The page parameters of each page held of a read that declares them."""
		sizes, parameters = self.sizes[name], self.operator.reads[name].parameters
		if len(sizes) != 1:
			raise ValueError(f"{name}: a paged request must supply one paged population")
		alias, size = next(iter(sizes.items()))
		limit = next(item.max for item in parameters.values() if item.part == "size")
		size = sizes[alias] = min(size, limit or size)
		return [{key: item.first + index if item.part == "number" else size for key, item in parameters.items()}
			for index in range(self.depth(alias, name))]

	def describe(self, planned: Json) -> None:
		"""Give the plan's first paged reads their first page's request."""
		for step in planned["steps"]:
			if (pages := self.requests.get(step["step"])) and not step["requires"]:
				step.update(requestFor(self.operator.reads[step["step"]], planned["seed"][self.rooted.input.name], pages[0]))

	def output(self, name: str, output: Json, index: int) -> Json:
		"""The part of a read's output its pages hold, before its keys are followed; notes a cursor where more remains."""
		if output["status"] != "ok":
			return output
		for alias, size in self.sizes.get(name, {}).items():
			rows, depth = self.rows(alias, output["logs"]), self.depth(alias, name)
			end = depth * size
			if self.isRequested(name):
				if len(rows) > size:
					raise ValueError(f"{name}: response exceeds requested page size")
				more = index % depth == depth - 1 and len(rows) == size
			else:
				more = len(rows) > end
				if more:
					output = self.cut(name, output, set(rows[end:]))
			if more:
				self.cursors.setdefault(alias, {})[name] = {"step": name, "after": end}
		return output

	def rows(self, alias: str, logs: list) -> list[str]:
		"""The source instances of a population in a read's logs, in the read's order."""
		operator, type = self.operator, self.rooted.populations[alias].type
		sources = {item.scope.source for item in operator.scopes if operator.targetModel.isA(item.scope.target, type)}
		return list(dict.fromkeys(claim["s"] for log in logs for claim in log.claims
			if claim.get("s") and log.instances[claim["s"]]["type"] in sources))

	def cut(self, name: str, output: Json, hidden: set[str]) -> Json:
		"""A whole response without its `hidden` rows, and with only the keys the others discover."""
		operator, provides = self.operator, self.operator.reads[name].provides
		logs = [replace(log, instances={handle: item for handle, item in log.instances.items() if handle not in hidden},
			claims=withoutHandles(log.claims, hidden), retractions=withoutHandles(log.retractions, hidden)) for log in output["logs"]]
		output = {**output, "logs": logs}
		if provides:
			discover = getattr(operator.access, "discover", operator.discoverKeys)
			output["discovered"] = list(discover(operator.sourceState(logs), provides))
		return output


def withoutHandles(claims: list[Claim], hidden: set[str]) -> list[Claim]:
	"""The claims that do not mention `hidden` instances; a collection loses those members and becomes partial."""
	kept = []
	for claim in claims:
		if hidden & ({claim.get("s"), claim.get("ctx")} | set(claim.get("roles", {}).values())):
			continue
		value = claim.get("v")
		if hidden.intersection(referenceHandles(value)):
			if "set" not in value:
				continue
			members = [item for item in value["set"] if not (isinstance(item, dict) and item.get("ref") in hidden)]
			claim = {**claim, "v": {"set": members, "partial": True}}
		kept.append(claim)
	return kept


# EOF
