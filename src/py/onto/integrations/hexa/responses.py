"""Module: integrations.hexa.responses — what a view read answers: the document a host gives, the checks its
read declares, and how a failure is named in reports and journals (spec-06 "Rooted retrieval")."""

from __future__ import annotations

from dataclasses import dataclass
import inspect
import re

from hexa.core import REGISTRY, member
from hexa.shapes import Failure, codes
from .catalogue import ListRead

# -----------------------------------------------------------------------------
#
# DEFINITIONS
#
# -----------------------------------------------------------------------------


@dataclass(slots=True)
class ViewDocument:
	"""One fetched document, its provenance, and collections/keys the source establishes as empty."""

	document: dict
	source: str
	emptyTypes: tuple[str, ...] = ()
	emptyInputs: tuple[str, ...] = ()


class ViewReadError(ValueError):
	"""A source-specific read outcome to record in the report: the read fails with the code `ViewRead.<reason>`."""

	reason = "UnreadableResponse"


RE_REASON = re.compile(r"[A-Za-z][A-Za-z0-9]*")
codes("ViewRead", "UnreadableResponse")


# -----------------------------------------------------------------------------
#
# UTILITIES
#
# -----------------------------------------------------------------------------


def readCode(reason: object):
	"""The code of a read unavailable for `reason`: `ViewRead.<reason>`, or `ViewRead.UnreadableResponse`; declared on first use."""
	name = "ViewRead." + (reason if isinstance(reason, str) and RE_REASON.fullmatch(reason) else "UnreadableResponse")
	return REGISTRY[name] if name in REGISTRY else member(name)


def readReason(error: BaseException) -> str:
	"""How a report names a failed read: a `ViewReadError` or `ViewRead` code by its reason, another hexa code
	(a failed request, say) by its qualified name, anything else as `UnreadableResponse`."""
	if isinstance(error, ViewReadError):
		return error.reason if isinstance(error.reason, str) and RE_REASON.fullmatch(error.reason) else "UnreadableResponse"
	if not isinstance(error, Failure) or error.kind not in (Failure.Effect, Failure.Contract):
		return "UnreadableResponse"
	return str(error.code).removeprefix("ViewRead.")


def readDetail(error: BaseException) -> dict:
	"""The message of a failed read, as a report gives it to help resolve the failure: a hexa failure's host cause
	(spelled as its journal records it), or the error itself; none when there is no message."""
	cause = error.__cause__ if isinstance(error, Failure) else error
	return {} if cause is None else {"detail": str(cause) or type(cause).__name__}


def readClassify(error: BaseException) -> dict:
	"""`FailureClassify` for reads: a `ViewReadError` fails with its reason's code, any other error as unreadable."""
	return {"code": readCode(error.reason if isinstance(error, ViewReadError) else None), "transient": getattr(error, "transient", False) is True}


# -----------------------------------------------------------------------------
#
# HIGH-LEVEL API
#
# -----------------------------------------------------------------------------


def documentDict(document: ViewDocument) -> dict:
	return {"document": document.document, "source": document.source, "emptyTypes": list(document.emptyTypes), "emptyInputs": list(document.emptyInputs)}


def documentFetch(fetch):
	"""The `DocumentFetch` operation over a host `fetch`; what it raises is classified by `readClassify`."""
	async def DocumentFetch(step, value, context):
		response = fetch(step, value)
		if inspect.isawaitable(response):
			response = await response
		return documentDict(response)
	return DocumentFetch


def responseValue(data: object, path: str) -> object:
	"""The value at a dotted path of a response, or None."""
	for step in path.split("."):
		data = data.get(step) if isinstance(data, dict) else None
	return data


def checkDeclaration(read):
	"""Validate the response checks before exporting a catalogue."""
	checks = read.checks
	def path(value):
		return isinstance(value, str) and all(value.split("."))
	if read.request is None or not isinstance(checks, dict) or set(checks) - {"id", "deleted", "collections"}:
		raise ValueError("expected response checks on a request")
	if "id" in checks and isinstance(read, ListRead):
		raise ValueError("a list query has no requested record id")
	collections = checks.get("collections", {})
	if not isinstance(collections, dict) or not all(map(path, collections)):
		raise ValueError("collections must map response paths to checks")
	for rule in collections.values():
		if not isinstance(rule, dict) or set(rule) - {"deleted", "emptyInputs", "emptyTypes"}:
			raise ValueError("invalid collection checks")
		for key in ("emptyInputs", "emptyTypes"):
			if key in rule and (not isinstance(rule[key], list) or not all(map(path, rule[key]))):
				raise ValueError(f"{key} must list names")
	if "id" in checks and not path(checks["id"]) or any("deleted" in rule and not path(rule["deleted"]) for rule in (checks, *collections.values())):
		raise ValueError("id and deleted must name response paths")


def checkedResponse(data, value, checks):
	"""Apply declared checks to a private response copy before the host sees it."""
	def deleted(record, rule):
		flag = responseValue(record, rule["deleted"]) if "deleted" in rule else None
		if not isinstance(record, dict) or flag is not None and not isinstance(flag, bool):
			raise ViewReadError("Expected a record with an optional boolean deletion flag")
		return flag

	if "id" in checks:
		actual = responseValue(data, checks["id"])
		if isinstance(actual, bool) or actual != value:
			error = ViewReadError("Response id does not match the requested key")
			error.reason = "IdentityMismatch"
			raise error
	if deleted(data, checks):
		error = ViewReadError("The requested record was deleted")
		error.reason = "Deleted"
		raise error
	empty = {"emptyTypes": [], "emptyInputs": []}
	for path, rule in checks.get("collections", {}).items():
		rows = responseValue(data, path)
		if not isinstance(rows, list):
			raise ViewReadError(f"Expected a collection at {path}")
		rows[:] = [row for row in rows if not deleted(row, rule)]
		if not rows:
			for key in empty:
				empty[key].extend(rule.get(key, []))
	return empty


# EOF
