"""Module: integrations.hexa.requests — fill a view read's request template into a hexa `RequestSend` request.

A read's `request` is `{method?, path, api?, query?, headers?, body?}`. In `path`, `{name}` (the input's name)
is the input value as one encoded path segment; elsewhere a string `"{name}"` is the value itself, and `{name}`
within a longer string its text. A read's `source` spells the response's provenance token the same way.
"""

from __future__ import annotations

import json
import re
from string.templatelib import Interpolation, Template
from typing import TYPE_CHECKING

from hexa.runtime import p

if TYPE_CHECKING:
	from .catalogue import ListRead, ViewRead

# -----------------------------------------------------------------------------
#
# DEFINITIONS
#
# -----------------------------------------------------------------------------


REQUEST_VALUE_KEYS = ("query", "headers", "body")
REQUEST_KEYS = ("method", "path", "api", *REQUEST_VALUE_KEYS)
METHODS = ("GET", "HEAD", "POST", "PUT", "PATCH", "DELETE")
RE_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
ABSENT = object()


# -----------------------------------------------------------------------------
#
# UTILITIES
#
# -----------------------------------------------------------------------------


def parameterText(value: object) -> str:
	"""A key value as text, spelled as JavaScript's `String` spells it."""
	if isinstance(value, bool):
		return "true" if value else "false"
	if isinstance(value, float) and value.is_integer():
		return str(int(value))
	return str(value)


def templateFill(item: object, name: str, value: object) -> object:
	"""A request template part with the input value: `"{name}"` is the value, `{name}` in a longer string its text."""
	token = "{" + name + "}"
	if isinstance(item, str):
		return value if item == token else item.replace(token, parameterText(value))
	if isinstance(item, dict):
		return {key: templateFill(entry, name, value) for key, entry in item.items()}
	if isinstance(item, list):
		return [templateFill(entry, name, value) for entry in item]
	return item


def templateFillMany(item: object, values: dict, absent: str, parameters: dict) -> object:
	"""A list read's template part with its parameters' values (spec-09 "List reads"): `"{name}"` is the value, `{name}`
	in a longer string its text; a part whose placeholders are all absent is left out (`ABSENT`), or null."""
	if isinstance(item, str):
		names = RE_PLACEHOLDER.findall(item)
		if names and not any(name in values for name in names):
			if len(names) == 1 and item == "{" + names[0] + "}":
				absent = getattr(parameters.get(names[0]), "absent", None) or absent
			return None if absent == "null" else ABSENT
		if len(names) == 1 and item == "{" + names[0] + "}":
			return values[names[0]]
		return RE_PLACEHOLDER.sub(lambda match: parameterText(values[match[1]]) if match[1] in values else match[0], item)
	if isinstance(item, dict):
		filled = {key: templateFillMany(entry, values, absent, parameters) for key, entry in item.items()}
		kept = {key: entry for key, entry in filled.items() if entry is not ABSENT}
		return ABSENT if item and not kept else kept
	if isinstance(item, list):
		kept = [entry for entry in (templateFillMany(entry, values, absent, parameters) for entry in item) if entry is not ABSENT]
		return ABSENT if item and not kept else kept
	return item


def templateStrings(item: object):
	"""String leaves in the positions a request template can fill."""
	if isinstance(item, str):
		yield item
	elif isinstance(item, (list, dict)):
		for entry in item.values() if isinstance(item, dict) else item:
			yield from templateStrings(entry)


def templatePlaceholders(item: object) -> list[str]:
	"""The placeholder names of a request template part, in order."""
	return [name for text in templateStrings(item) for name in RE_PLACEHOLDER.findall(text)]


# -----------------------------------------------------------------------------
#
# HIGH-LEVEL API
#
# -----------------------------------------------------------------------------


def listRequestFor(read: ListRead, values: dict) -> dict:
	"""A list read's `RequestSend` request for its parameters' values, leaving out what no value fills."""
	values = {name: templateFill(spelling, "value", value) if (spelling := getattr(read.parameters.get(name), "spelling", None)) is not None else value
		for name, value in values.items()}
	request = {}
	for key, item in requestTemplate(read).items():
		filled = templateFillMany(item, values, read.absent, read.parameters) if key in REQUEST_VALUE_KEYS else item
		if filled is not ABSENT:
			request[key] = filled
	return request


def checkListRequest(step: str, read: ListRead) -> None:
	"""Require declared placeholders in the positions a list request can fill."""
	template = read.request
	path = template.get("path") if isinstance(template, dict) else None
	if (not isinstance(path, str) or not path.startswith("/") or re.search(r"[{}]", path) or set(template) - set(REQUEST_KEYS)
		or template.get("method", "GET") not in METHODS or not isinstance(template.get("api", ""), str)):
		raise ValueError(f"{step}: a list read's request is {{method?, path, api?, query?, headers?, body?}}, its path starting with / without placeholders")
	names = RE_PLACEHOLDER.findall(json.dumps(template))
	strings = list(templateStrings([template[key] for key in REQUEST_VALUE_KEYS if key in template]))
	if len(names) != sum(len(RE_PLACEHOLDER.findall(part)) for part in strings):
		raise ValueError(f"{step}: list placeholders must be in request values (query, headers or body)")
	placeholders = set(names)
	unknown = sorted(placeholders - read.parameters.keys())
	if unknown:
		raise ValueError(f"{step}: no list parameter {', '.join(unknown)}")
	missing = sorted(read.parameters.keys() - placeholders)
	if missing:
		raise ValueError(f"{step}: no list placeholder for {', '.join(missing)}")
	for name, parameter in read.parameters.items():
		spelling = getattr(parameter, "spelling", None)
		if spelling is None and getattr(parameter, "absent", None) is None:
			continue
		if spelling is not None:
			spelled = RE_PLACEHOLDER.findall(json.dumps(spelling, allow_nan=False))
			if set(spelled) != {"value"} or len(spelled) != sum(part.count("{value}") for part in templateStrings(spelling)):
				raise ValueError(f"{step}: {name}'s filter spelling takes only {{value}} in values, not keys")
		token = "{" + name + "}"
		if names.count(name) != strings.count(token):
			raise ValueError(f"{step}: a filter with spelling or absence override fills a whole value: {token}")


def requestTemplate(read: ViewRead | ListRead) -> dict:
	"""A read's request template in its canonical member order, the method spelled out."""
	return {"method": read.request.get("method", "GET"), **{key: read.request[key] for key in REQUEST_KEYS[1:] if key in read.request}}


def requestFor(read: ViewRead, value: object, page=None) -> dict:
	"""A read's `RequestSend` request for an input value; hexa's `p` encodes the path segment."""
	request, literals = requestTemplate(read), read.request["path"].split("{" + read.input.name + "}")
	parts = [literals[0]]
	for literal in literals[1:]:
		parts += [Interpolation(value, read.input.name), literal]
	values = {read.input.name: value, **(page or {})}
	return {key: p(Template(*parts)) if key == "path" else item if key in ("method", "api") else
		templateFillMany(item, values, "null", {}) if page else templateFill(item, read.input.name, value)
		for key, item in request.items()}


def writeRequest(template: dict, values: dict) -> dict:
	"""An operation's `RequestSend` request (spec-10): path placeholders as encoded segments and every other value
	filled once, without interpreting the inserted data. A placeholder without a value is `operation.unread`."""
	request = {}
	for name, item in template.items():
		if name == "path":
			if any(key not in values for key in RE_PLACEHOLDER.findall(item)):
				raise ValueError("operation.unread: missing path value")
			parts = RE_PLACEHOLDER.split(item)
			request[name] = p(Template(*(Interpolation(values[text], text) if i % 2 else text for i, text in enumerate(parts))))
		elif name in ("method", "api"):
			request[name] = item
		else:
			if any(key not in values for key in templatePlaceholders(item)):
				raise ValueError("operation.unread: missing request value")
			request[name] = templateFillMany(item, values, "null", {})
	return request


def requestSource(read: ViewRead, request: dict, value: object) -> str:
	"""A response's provenance token: the read's `source` template, else the request's API and path."""
	if read.source is not None:
		return read.source.replace("{" + read.input.name + "}", parameterText(value))
	return (request["api"] + ":" if "api" in request else "") + request["path"]


def checkRequest(step: str, read: ViewRead) -> None:
	"""Reject a request template that `requestFor` could not fill into a request."""
	template = read.request
	if template is None:
		if read.source is not None:
			raise ValueError(f"{step}: a source template needs a request template")
		return
	path = template.get("path") if isinstance(template, dict) else None
	if (not isinstance(path, str) or not path.startswith("/") or re.search(r"[{}]", path.replace("{" + read.input.name + "}", ""))
		or set(template) - set(REQUEST_KEYS) or template.get("method", "GET") not in METHODS or not isinstance(template.get("api", ""), str)
		or not isinstance(read.source if read.source is not None else "", str)):
		raise ValueError(f"{step}: a request is {{method?, path, api?, query?, headers?, body?}}, its path starting with / and naming only {{{read.input.name}}}")


__all__ = ["METHODS", "REQUEST_KEYS", "checkListRequest", "checkRequest", "listRequestFor", "requestFor", "requestSource", "requestTemplate", "writeRequest"]

# EOF
