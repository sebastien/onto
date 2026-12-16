"""Module: integrations.hexa.host — compile a host's data-only operation catalogue (spec-10)."""

from __future__ import annotations

from dataclasses import MISSING, fields
import json
from pathlib import Path
from typing import Any

from ...binding import loadBinding
from ...ontology import ViewInput, loadOntology
from ...text import Source
from .catalogue import ListPage, Operation, OperationCatalogue, ViewRead, readSelection
from .operations import HexaBindingOperator
from .requests import checkRequest
from .responses import checkDeclaration

# -----------------------------------------------------------------------------
#
# OPERATIONS
#
# -----------------------------------------------------------------------------


def uniqueObject(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
	"""A JSON object, refusing a repeated key."""
	result = {}
	for key, value in pairs:
		if key in result:
			raise ValueError(f"duplicate key '{key}'")
		result[key] = value
	return result


def declaration(kind: type, where: str, item: Any) -> dict[str, Any]:
	"""The members of a `kind` declaration, naming `where` one is missing or unknown."""
	if not isinstance(item, dict):
		raise ValueError(f"{where}: expected an object")
	known = {field.name: field.default is MISSING and field.default_factory is MISSING for field in fields(kind)}
	if missing := [name for name, required in known.items() if required and name not in item]:
		raise ValueError(f"{where}: missing {', '.join(missing)}")
	if unknown := [name for name in item if name not in known]:
		raise ValueError(f"{where}: unknown {', '.join(unknown)}")
	return item


# -----------------------------------------------------------------------------
#
# HIGH-LEVEL API
#
# -----------------------------------------------------------------------------


def checkHost(path: Path) -> None:
	"""Resolve paths relative to the catalogue and compile declared reads and writes."""
	def source(name):
		file = path.parent / name
		return Source(str(file), file.read_text(encoding="utf-8"))

	def bindings(where, names):
		if not isinstance(names, list) or not all(isinstance(name, str) for name in names):
			raise ValueError(f"{where}: expected an array of binding paths")
		return [loadBinding(ontology, source(name)) for name in names]

	host = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=uniqueObject)
	if not isinstance(host, dict) or set(host) != {"ontology", "reads", "operations"}:
		raise ValueError("expected ontology, reads and operations")
	if not all(isinstance(host[key], dict) for key in ("reads", "operations")):
		raise ValueError("reads and operations must be named objects")
	files = host["ontology"] if isinstance(host["ontology"], list) else [host["ontology"]]
	if not files or not all(isinstance(name, str) and name for name in files):
		raise ValueError("ontology: expected a path or an array of paths")
	ontology = loadOntology([source(name) for name in files])
	binder = HexaBindingOperator(ontology)
	reads, operations = {}, {}
	for name, item in host["reads"].items():
		where = f"read '{name}'"
		declaration(ViewRead, where, item)
		for key in ("input", "provides"):
			if key in item:
				item[key] = ViewInput(**declaration(ViewInput, f"{where} {key}", item[key]))
		item["bindings"] = bindings(f"{where} bindings", item["bindings"])
		if "parameters" in item:
			if not isinstance(item["parameters"], dict):
				raise ValueError(f"{where}: expected named page parameters")
			item["parameters"] = {k: ListPage(**declaration(ListPage, f"{where} parameter '{k}'", p)) for k, p in item["parameters"].items()}
		read = reads[name] = ViewRead(**item)
		if read.selects is not None and not isinstance(read.selects, dict):
			raise ValueError(f"{where}: expected a mapping of selected types")
		checkRequest(name, read)
		if read.checks is not None:
			checkDeclaration(read)
		for binding in read.bindings:
			binder.compile(binding)
	for name, item in host["operations"].items():
		where = f"operation '{name}'"
		item = declaration(Operation, where, {"body": [], **item} if isinstance(item, dict) else item)
		for key in ("body", "response"):
			item[key] = bindings(f"{where} {key}", item.get(key, []))
		operations[name] = Operation(**item)
	catalogue = OperationCatalogue(binder, reads, operations)
	for read in reads.values():
		read.input.resolve(catalogue.model)
		if read.provides:
			read.provides.resolve(catalogue.model)
		readSelection(catalogue.model, read.selects or {})


# EOF
