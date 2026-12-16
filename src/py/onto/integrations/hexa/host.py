"""Module: integrations.hexa.host — compile a host's data-only operation catalogue (spec-10)."""

from __future__ import annotations

import json
from pathlib import Path

from ...binding import loadBinding
from ...ontology import ViewInput, loadOntology
from ...text import Source
from .catalogue import ListPage, Operation, OperationCatalogue, ViewRead, readSelection
from .operations import HexaBindingOperator
from .requests import checkRequest
from .views import checkDeclaration


def uniqueObject(pairs):
	result = {}
	for key, value in pairs:
		if key in result:
			raise ValueError(f"duplicate key '{key}'")
		result[key] = value
	return result


def checkHost(path: Path) -> None:
	"""Resolve paths relative to the catalogue and compile declared reads and writes."""
	def source(name):
		file = path.parent / name
		return Source(str(file), file.read_text(encoding="utf-8"))

	def bindings(names):
		if not isinstance(names, list):
			raise ValueError("expected an array of binding paths")
		return [loadBinding(ontology, source(name)) for name in names]

	host = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=uniqueObject)
	if not isinstance(host, dict) or set(host) != {"ontology", "reads", "operations"}:
		raise ValueError("expected ontology, reads and operations")
	if not all(isinstance(host[key], dict) for key in ("reads", "operations")):
		raise ValueError("reads and operations must be named objects")
	files = host["ontology"]
	if not files:
		raise ValueError("expected at least one ontology path")
	ontology = loadOntology([source(name) for name in (files if isinstance(files, list) else [files])])
	binder = HexaBindingOperator(ontology)
	reads, operations = {}, {}
	for name, item in host["reads"].items():
		if not name or not isinstance(item, dict):
			raise ValueError("expected a named read")
		for key in ("input", "provides"):
			if key in item:
				item[key] = ViewInput(**item[key])
		item["bindings"] = bindings(item["bindings"])
		if "parameters" in item:
			if not isinstance(item["parameters"], dict):
				raise ValueError(f"{name}: expected named page parameters")
			item["parameters"] = {k: ListPage(**p) for k, p in item["parameters"].items()}
		read = reads[name] = ViewRead(**item)
		if read.selects is not None and not isinstance(read.selects, dict):
			raise ValueError(f"{name}: expected a mapping of selected types")
		checkRequest(name, read)
		if read.checks is not None:
			checkDeclaration(read)
		for binding in read.bindings:
			binder.compile(binding)
	for name, item in host["operations"].items():
		if not isinstance(item, dict):
			raise ValueError(f"{name}: expected an operation")
		for key in ("body", "response"):
			item[key] = bindings(item.get(key, []))
		operations[name] = Operation(**item)
	catalogue = OperationCatalogue(binder, reads, operations)
	for read in reads.values():
		read.input.resolve(catalogue.model)
		if read.provides:
			read.provides.resolve(catalogue.model)
		readSelection(catalogue.model, read.selects or {})

# EOF
