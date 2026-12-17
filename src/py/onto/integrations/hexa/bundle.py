"""Module: integrations.hexa.bundle — compiled programs, model facts and views as JSON, for runtimes that do not compile.

A bundle carries what executing a program needs and nothing a compiler needs: hexa encodings of
selectors, shapes, templates and slots, plus the few ontology facts claim emission and retrieval
consult. The JavaScript runtime (`src/js/onto/`) loads it; Python remains the compiler and the
reference for conformance.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict
from typing import Any as AnyValue

from hexa.shape import SLOTS, Slot, children as shapeChildren, compileShape, references as shapeSlots
from hexa.shapes import Any, Int, List, Struct, Tuple, encode, loose, nullable, slot
from hexa.template import compileTemplate

from ...binding.model import bindingBy
from ...functions.operations import resolveSignature
from ...ontology.facts import NUMERIC, modelJson
from ...ontology.model import Model, ResolvedType, TypeExpr, ViewInput, isSetValued
from ...ontology.rooted import Field, Hop, RootedView
from ...text import annotation
from .catalogue import ListDirection, ListFilter, ListKeys, ListRead, ListSearch, ListSort, originalPaths, readSelection, sourceKey
from .compiler import BindingCompiler, MappingCompiler, isMulti
from .requests import requestTemplate

# -----------------------------------------------------------------------------
#
# DEFINITIONS
#
# -----------------------------------------------------------------------------


BUNDLE_FORMAT = "onto.view-bundle/2"
# NOTE: Sessions and views with writes share version 3 (spec-10 "Compiling a host catalogue").
SESSION_BUNDLE_FORMAT = "onto.view-bundle/3"
OPERATION_BUNDLE_FORMAT = "onto.operation-bundle/1"
RE_SELECTOR_SLOT = re.compile(r":\$([A-Za-z][A-Za-z0-9.]*)")
# Standard slots every hexa runtime declares itself.
STANDARD_SLOTS = ("Location", "Origin")


def scopedListOperation(name, read, *, rows, key, identity, shape, inputShape, request, effect, fields,
		checks, changes=None, **rules):
	"""Bind an edit to one checked list entry and compile its read-back assignments."""
	delete = effect == "remove" and rules.get("absent")
	if effect not in ("create", "update", "remove") or request.get("method") not in (("POST", "GET") if delete else ("POST",)):
		raise ValueError(f"Invalid list operation: {name}")
	if key in (changes or {}).values() or (effect != "create" and not changes and not delete):
		raise ValueError(f"Invalid list assignments: {name}")
	slots = set()
	for check in checks.values():
		slots.update(shapeSlots(compileShape(check)))
	return {"effect": effect, "name": name, "read": read, "rows": rows, "key": key, "identity": identity,
		"shape": encode(shape), "input": encode(inputShape), "request": request, "fields": fields,
		"slots": slotsJson(slots), "checks": {key: encode(check) for key, check in checks.items()},
		"writer": documentUpdate(name, {key: path.split(".") for key, path in changes.items()}) if changes else None, **rules}


def creationOperation(name, inputShape, request, *, fields, reply, identities, confirm, **rules):
	"""Compile a closed create input, writable leaves and independent read-back paths."""
	if request.get("method") != "POST" or not request.get("path") or not identities:
		raise ValueError(f"Invalid creation operation: {name}")
	paths = {key: field["target"].split(".") for key, field in fields.items()}
	if any(not field.get("verify") for field in fields.values()):
		raise ValueError(f"Missing creation read-back: {name}")
	return {"effect": "create", "name": name, "input": encode(inputShape), "request": request,
		"writer": documentUpdate(name, paths, collapse=[key for key, field in fields.items() if field.get("collapse")]),
		"fields": {key: {k: v for k, v in field.items() if k not in ("target", "collapse")} for key, field in fields.items()},
		"reply": encode(reply), "identities": identities, "confirm": confirm, **rules}


def condition(shape):
	"""Compile a predicate including cross-record slot identities."""
	return {"slots": slotsJson(shapeSlots(compileShape(shape))), "check": encode(shape)}


def checkedProjection(source, target):
	"""Bind a request fragment and check its complete output against the same source captures."""
	read = condition(source)
	return {"slots": read["slots"], "read": read["check"], "fields": encode(target),
		"verify": condition({"source": source, "output": target})}


def documentPayload(name, preserve=(), *, collection=None, selected=None, input=None):
	"""Keep an open document intact except for the explicitly projected wire collections."""
	document = slot(name + ".Document", Struct)
	source = {"expected": document}
	patch = {field: Tuple() for field in preserve}
	if input is not None:
		source.update(input=loose(input), selected=selected)
	if collection:
		if collection in patch:
			raise ValueError("Selected collection cannot be preservation-only")
		patch[collection] = Tuple(selected) if selected is not None else Tuple()
	return checkedProjection(source, {"base": document, "patch": patch})


def transitionStage(reads, check, *, select=None, **rules):
	"""Check a wave of dependent reads and optionally bind one key for the next wave."""
	slots = shapeSlots(compileShape(check))
	if select:
		slots = slots | shapeSlots(compileShape(select["match"]))
		select = {**select, "match": encode(select["match"]), "shape": encode(select["shape"])}
	return {"reads": reads, "slots": slotsJson(slots), "check": encode(check), "select": select, **rules}


def transitionOperation(name, request, *, preserve, changes, generated=None, check=None, **rules):
	"""Compile a single-send transition and its expected snapshot, including read-back identities.

	Changes are constants or slots captured from the operation arguments. The
	preserved roots are compared in full after applying just those assignments.
	"""
	if request.get("method") not in (("POST", "GET") if rules.get("commandGet") else ("POST",)) or not request.get("path"):
		raise ValueError(f"Invalid transition request: {name}")
	paths = {field: field.split(".") for field in changes}
	if any(path[0] not in preserve for path in paths.values()):
		raise ValueError(f"Unverified transition assignment: {name}")
	inputs, changes = {}, dict(changes)
	for field, value in changes.items():
		if isinstance(value, tuple):
			key, kind = value
			if key not in inputs:
				inputs[key] = slot(f"{name}.Argument{len(inputs)}", kind)
			changes[field] = inputs[key]
	shape = loose(inputs)
	checks = compileShape(check or {})
	return {"effect": "transition", "name": name, "request": request, "preserve": preserve,
		"slots": slotsJson(shapeSlots(compileShape(shape)) | shapeSlots(checks)),
		"input": encode(shape), "template": encode(changes), "update": documentUpdate(name, paths),
		"generated": {key: {"path": path.split("."), "shape": encode(kind)}
			for key, (path, kind) in (generated or {}).items()},
		"check": encode(check) if check else None, **rules}


def rowAssignment(name, field, kind):
	"""Project one derived field while retaining the complete row."""
	row, value = slot(name + ".Row", Struct), slot(name + ".Value", kind)
	return checkedProjection({"row": row, "value": value}, {"base": row, "patch": {field: value}})


def editOverlay(name):
	"""Preserve the complete sparse edit over the writer's declared defaults."""
	base, patch = slot(name + ".Defaults", Struct), slot(name + ".Fields", Struct)
	return checkedProjection({"defaults": base, "fields": patch}, {"base": base, "patch": patch})


def replacementDocument(groups, *, prefix, identity, key, owner, external, difference, shared=(), **rules):
	"""Compile a whole-document replacement with keyed lists and a read-back-only aggregate."""
	lists = [name for name, group in groups.items() if not group.get("root") and not group.get("item")]
	principal = slot(prefix + ".Owner", identity)
	document = slot(prefix + ".Document", loose(dict.fromkeys(lists, List)))
	state = {"rest": slot(prefix + ".Rest", Struct)}
	for name, group in groups.items():
		paths = group["paths"]
		for field, target in group.get("references", {}).items():
			if field not in paths or target not in [*lists, *external]:
				raise ValueError(f"Invalid reference: {name}.{field} -> {target}")
		for child, field in group.get("cascade", {}).items():
			if groups[child]["references"].get(field) != name:
				raise ValueError(f"Invalid cascade: {name} -> {child}.{field}")
		if name in lists and (key in paths or owner in paths):
			raise ValueError(f"Writable replacement identity: {name}")
		source = {"input": loose({"collection": name})}
		patch = {}
		if group.get("root"):
			source["edited"] = document
		else:
			source["before"] = document
			patch = {field: slot(prefix + ".Write." + field, List) for field in (name, *group.get("cascade", {}))}
			source["edited"] = loose(patch)
		group["write"] = checkedProjection(source, {"base": document, "patch": patch})
		if group.get("item"):
			group["normalized"] = rowAssignment(prefix + "." + name + ".Normalized", group["item"], Struct)
		if name in lists:
			group["overlay"] = editOverlay(prefix + "." + name)
			group["generated"] = rowAssignment(prefix + "." + name + ".Generated", key, identity)
			if group.get("index"):
				group["position"] = rowAssignment(prefix + "." + name + ".Position", group["index"], Int)
			seed = group.pop("create", {})
			if key in seed or owner in seed:
				raise ValueError(f"Invalid replacement seed: {name}")
			group["insert"] = checkedProjection({"owner": principal, "input": loose({"collection": name, "id": None})},
				{"row": {key: None, owner: principal, **seed}, "defaults": dict.fromkeys(paths)})
			state[name] = slot(prefix + "." + name, List)
	parent, child = difference["parent"], difference["child"]
	if (parent not in lists or child not in lists or groups[child]["references"].get(difference["link"]) != parent
		or difference["base"] not in groups[parent]["amounts"] or difference["sum"] not in groups[child]["amounts"]
		or difference["result"] in groups[parent]["paths"]):
		raise ValueError("Invalid derived difference")
	if shared:
		values = {field: slot(prefix + ".Shared." + field, Any) for field in shared}
		state["peer"] = slot(prefix + ".Peer", Struct)
		rules["shared"] = checkedProjection(loose(values), values)
		rules["peer"] = checkedProjection({"before": state["peer"], "fields": values}, {"base": state["peer"], "patch": values})
	return {"key": key, "owner": owner, "lists": lists,
		"state": checkedProjection(state, state),
		"saved": condition({"expected": state, "saved": state}), "difference": {**difference,
		"when": encode(difference["when"]), "number": encode(difference["number"])}, **rules}


def linkedProjection(name, source, target, *, joins, client, **rules):
	"""Bind a read-only join to a predicted record. Only the dependent side needs a writer."""
	if set(target) != set(source) | set(rules.get("derive", {})):
		raise ValueError(f"Unbound dependent field in {name}")
	for key in ("always", "trigger", "onChange", "writable", "convert", "protect"):
		if not set(rules.get(key, ())).issubset(target):
			raise ValueError(f"Unknown dependent field in {name}.{key}")
	binding = documentUpdate(name + ".Source", source)
	return {**rules, "client": encode(client), "joins": joins,
		"source": {key: binding[key] for key in ("slots", "read", "fields")},
		"target": documentUpdate(name + ".Client", target)}


def relatedRows(request, shape, *, key, rows=None, item=None, count=None, identity=None, scope=(),
		child=None, addition=None):
	"""Compile the keyed records a write must preserve, with at most one predicted addition."""
	if child and addition:
		raise ValueError("An addition requires a single keyed list")
	plan = {"request": request, "shape": encode(shape), "key": key, "rows": rows, "item": item,
		"count": count, "identity": identity or {}, "scope": list(scope)}
	if child:
		plan["child"] = {**child, "when": encode(child["when"]), "except": encode(child["except"])}
	if addition:
		plan["addition"] = {**addition, "shape": encode(addition["shape"])}
	return plan


def collectionEdit(operation, collection, *, key, link, owner=None, guards=(), membership=None,
		preserve=(), order="stored", payloadName="Collection.Payload", **rules):
	"""Bind a document writer to one owned collection and its confirmation policy."""
	if operation["effect"] != "update" or order not in ("stored", "key", "append"):
		raise ValueError(f"Invalid collection writer: {collection}")
	for path in operation["paths"].values():
		if path[0] in (key, link, owner):
			raise ValueError(f"Writable collection identity: {collection}.{path[0]}")
	if collection in preserve:
		raise ValueError(f"Edited collection excluded from payload: {collection}")
	if membership and membership["actions"]["operations"]["move"]["child"] != collection:
		raise ValueError(f"Unbound membership: {collection}")
	return {"effect": "collection", "list": collection, "key": key, "link": link, "owner": owner,
		"overlay": editOverlay(payloadName),
		"payload": documentPayload(payloadName, preserve),
		"order": order, "preserve": list(preserve), "membership": membership,
		"guards": [{"when": encode(loose(when)), "require": encode(loose(require) if isinstance(require, dict) else require), "message": message}
			for when, require, message in guards], **rules}


def collectionOperations(collection, record, key, *, owner, index, children, actions):
	"""Bind ordered parent records and their keyed child lists to collection effects."""
	operations = {}
	for name, action in actions.items():
		effect = action["effect"]
		if effect not in ("create", "delete", "move"):
			raise ValueError(f"Unknown collection effect: {effect}")
		if effect == "move" and action["child"] not in children:
			raise ValueError(f"Unbound child collection: {action['child']}")
		if effect == "create":
			action = {**action, "response": encode(action["response"])}
		operations[name] = action
	return {"collection": collection, "record": record, "key": key, "owner": owner,
		"index": index, "children": children, "operations": operations}


def documentUpdate(name, paths, *, replace=(), collapse=(), invalidate=None, reconcile=None):
	"""Compile a sparse update of an open document. Only bound leaves are writable.

	The host supplies the selected, version-checked original and validates edit
	types. Original values may have different wire types from the edit.
	"""
	tree, fields = {}, {}
	for index, (key, path) in enumerate(paths.items()):
		if not path or key.endswith("?") or any(not step or step.endswith("?") for step in path):
			raise ValueError(f"Invalid update path: {path}")
		node = tree
		for step in path[:-1]:
			node = node.setdefault(step, {})
			if not isinstance(node, dict):
				raise ValueError(f"Overlapping update path: {path}")
		if path[-1] in node:
			raise ValueError(f"Duplicate or overlapping update path: {path}")
		node[path[-1]] = fields[key + "?"] = slot(f"{name}.Field{index}", Any)

	def reading(node):
		return loose({key + "?": nullable(reading(child)) if isinstance(child, dict) else child
			for key, child in node.items()})

	return {"effect": "update", "slots": slotsJson(shapeSlots(compileShape(fields))),
		"read": encode(reading(tree)), "fields": encode(fields), "body": encode(tree),
		"paths": paths, "replace": list(replace), "collapse": list(collapse),
		"invalidate": invalidate or {}, "reconcile": reconcile or {}}


# -----------------------------------------------------------------------------
#
# UTILITIES
#
# -----------------------------------------------------------------------------


def slotsJson(slots: set[Slot]) -> dict[str, dict]:
	"""The encoded shape of each slot; `global` slots are declared process-wide, as Python declares them."""
	result = {}
	for item in sorted(slots, key=lambda slot: slot.name):
		if item.name in STANDARD_SLOTS:
			continue
		if item.name in result:
			raise ValueError(f"two slots named {item.name}")
		result[item.name] = {"shape": encode(item.shape), **({"global": True} if SLOTS.get(item.name) is item else {})}
	return result


def scopeSlots(scope: AnyValue) -> set[Slot]:
	"""The slots a compiled scope captures, expands, receives from enclosing scopes or names in its selector."""
	found = shapeSlots(compileShape(scope.shape)) | shapeSlots(compileTemplate(scope.template)) | set(scope.outer)
	for level in getattr(scope, "levels", None) or ():
		found.update(SLOTS[name] for name in RE_SELECTOR_SLOT.findall(level))
	return found


# -----------------------------------------------------------------------------
#
# HIGH-LEVEL API
#
# -----------------------------------------------------------------------------


def typeJson(resolved: ResolvedType, collection: bool = False) -> dict:
	"""A resolved signature type, as `types.js` checks values against it."""
	result = {"kind": resolved.kind, **{key: value for key in ("builtin", "path") if (value := getattr(resolved, key))}}
	if resolved.kind == "vocab":
		result |= {"values": list(resolved.values or []), "open": resolved.open, "hierarchical": resolved.hierarchical, "ordered": resolved.ordered}
	if resolved.qualifiers.get("precision"):
		result["precision"] = resolved.qualifiers["precision"]
	if resolved.qualifiers.get("unit"):
		result["unit"] = resolved.qualifiers["unit"]
	if resolved.element is not None:
		result["element"] = typeJson(resolved.element)
	if resolved.builtin in NUMERIC:
		result["numeric"] = True
	if resolved.kind == "range" and resolved.element is not None and resolved.element.builtin in NUMERIC:
		result["numericRange"] = True
	return result | ({"collection": True} if collection else {})


def viaCodecs(shape: AnyValue, found: list) -> list:
	"""The codecs a compiled shape converts captures with."""
	if shape.kind == "via":
		found.append(shape.args[1])
	for child in shapeChildren(shape):
		viaCodecs(child, found)
	return found


def bindingProgramJson(operator: AnyValue, program: AnyValue) -> dict:
	"""A compiled `BindingProgram` for reading: its scopes in run order, the slots they reference and the functions they call."""
	binding, scopes, slots = program.binding, [], set()
	evaluator = BindingCompiler(operator.ontology, binding, program.formats, operator.libraries, operator.implementations, operator.ontologies).calls.evaluator
	names = {name.replace("/", "."): name for name in evaluator.functions}
	codecs, used = {}, set(program.vocabulary)
	for scope in program.scopes:
		shape, template = encode(scope.shape), encode(scope.template)
		slots |= scopeSlots(scope)
		scopes.append({"name": scope.name, "type": scope.type, "levels": list(scope.levels), "picks": list(scope.picks or []),
			"outer": [item.name for item in scope.outer], "shape": shape, "template": template, **({"optional": True} if scope.optional else {})})
		# A declared function with an inverse converts captures as a program-local codec (`Calls.codec`).
		for codec in viaCodecs(compileShape(scope.shape), []):
			if (name := names.get(codec.name)) is None:
				continue
			namespace = name.rpartition("/")[0]
			inverse = str(annotation(evaluator.functions[name].ann, "inverse"))
			inverse = f"{namespace}/{inverse}" if namespace else inverse
			entry = {"function": name, "inverse": inverse, "canonical": encode(codec.canonical)}
			if codecs.setdefault(codec.name, entry) != entry:
				raise ValueError(f"{codec.name}: one function decodes two canonical shapes in one program")
			used.add(inverse.replace("/", "."))
	functions, maps = functionsJson(evaluator, used)
	return {"name": binding.header.get("name"), "ontology": binding.ontology, "scope": str(binding.header.get("scope", binding.ontology)),
		"by": bindingBy(binding), "mode": program.mode, "csv": binding.header.get("format") == "csv",
		"slots": slotsJson(slots), "functions": functions, "maps": maps, "codecs": codecs, "scopes": scopes}


def lookupJson(lookup: AnyValue) -> dict:
	"""A lookup step's type, compared attributes and optional ranking attribute."""
	return {"type": lookup.type, "lines": [[line.attr, line.source] for line in lookup.lines],
		**({"min": lookup.min} if lookup.min is not None else {})}


def reachJson(reach: dict) -> dict:
	"""A scope's reach: `{key: {segment, children}}`, with the segment facts unfolding uses."""
	return {key: {"segment": {"key": node["segment"].key, "kind": node["segment"].kind, "owner": node["segment"].owner, "multi": node["segment"].multi,
		**({"next": node["segment"].next} if node["segment"].next else {}), **({"context": node["segment"].context} if node["segment"].context else {}),
		**({"lookup": lookupJson(node["segment"].lookup)} if node["segment"].lookup else {})},
		"children": reachJson(node["children"])} for key, node in reach.items()}


def lineJson(info: AnyValue, target: str, model: Model) -> dict:
	"""A compiled mapping line, with the vocabularies its qualifiers must take values from."""
	result = {"section": info.section, "key": info.key, "inputs": info.inputs, "source": info.source, "contextual": info.contextual,
		"qualifiers": list(info.qualifiers), **{key: value for key in ("also", "contextType", "slot", "when", "unless") if (value := getattr(info, key))}}
	if info.qualifiers:
		attr = model.lookup(target, info.key)
		resolved = model.resolveType(attr.type, attr.ann)
		checks = {}
		for key in info.qualifiers:
			vocabulary = resolved.qualifierVocabularies.get(key)
			kind = model.resolveType(TypeExpr(path=vocabulary)) if vocabulary else None
			checks[key] = {"open": kind.open, "values": list(kind.values or [])} if kind is not None else None
		result["qualifierChecks"] = checks
	return result


def functionsJson(evaluator: AnyValue, used: set[str]) -> tuple[dict, dict]:
	"""The declared functions and value maps a program's transforms call, with their resolved signatures."""
	functions, maps = {}, {}
	for name, function in evaluator.functions.items():
		if name.replace("/", ".") in used:
			functions[name] = {"args": [typeJson(resolveSignature(evaluator.model, item), item.collection) for item in function.args],
				"result": typeJson(resolveSignature(evaluator.model, function.result), function.result.collection),
				**({"nulls": True} if annotation(function.ann, "nulls") else {})}
	for name, decl in evaluator.maps.items():
		if name.replace("/", ".") in used:
			# An excluded value's line is `[value, null]`; a set-valued map gives sets (spec-01 Maps).
			maps[name] = {"from": typeJson(evaluator.model.resolveType(TypeExpr(path=decl.mapFrom))),
				"to": typeJson(evaluator.mapTargetModel(name).resolveType(TypeExpr(path=decl.mapTo))),
				"lines": [[line.fromValue, line.toValue] for line in decl.mapLines], **({"setValued": True} if isSetValued(decl) else {})}
	return functions, maps


def mappingProgramJson(mapper: AnyValue, program: AnyValue, libraries: list | None = None) -> dict:
	"""A compiled `MappingProgram` for reading: its scope plans, the slots they reference and the functions they call.

	`libraries`: those `program` was compiled with, when not the mapper's own."""
	mapping, slots, plans = program.mapping, set(), []
	target = program.targetModel
	for plan in program.plans:
		scope = plan.program
		slots |= scopeSlots(scope) | shapeSlots(compileTemplate(plan.handleTemplate))
		plans.append({"name": plan.name, "source": plan.source, "target": plan.target, "reach": reachJson(plan.reach),
			"lines": [lineJson(info, plan.target, target) for info in plan.lines], "when": plan.when,
			"shape": encode(scope.shape), "template": encode(scope.template), "handleTemplate": encode(plan.handleTemplate),
			"segmentKeys": [[list(steps), keys] for steps, keys in plan.segmentKeys.items()],
			"contextOverride": plan.contextOverride, "contextualScope": plan.contextualScope, "contextInputs": plan.contextInputs,
			"readsSelf": plan.readsSelf, "presence": plan.presence, "presenceInputs": plan.presenceInputs, "update": plan.update,
			"targetInputs": plan.targetInputs, "sourceRefs": {key: [typePath, keys] for key, (typePath, keys) in plan.sourceRefs.items()},
			**({"registry": plan.registry} if plan.registry else {}),
			**({"keyParts": plan.keyParts} if plan.keyParts else {}), **({"keyRank": plan.keyRank} if plan.keyRank else {}),
			**({"scopeName": plan.scopeName} if plan.scopeName else {})})
	compiler = MappingCompiler(mapper.fromOntology, mapper.toOntology, mapping, mapper.referential, mapper.libraries if libraries is None else libraries,
		mapper.implementations, mapper.ontologies)
	functions, maps = functionsJson(compiler.calls.evaluator, set(program.vocabulary))
	return {"fromNamespace": mapping.fromNamespace, "toNamespace": mapping.toNamespace, "scope": str(mapping.header.get("scope", mapping.toNamespace)),
		"by": f"map:{mapping.fromNamespace}->{mapping.toNamespace}", "mode": program.mode, "slots": slotsJson(slots),
		"functions": functions, "maps": maps, "plans": plans}


def inputJson(item: ViewInput) -> dict:
	return {"name": item.name, "path": item.path, "attr": item.attr, "key": item.key, **({"many": True} if item.many else {})}


def listParameterJson(item) -> dict:
	"""A list read's parameter (spec-09 "List reads"), by its kind."""
	if isinstance(item, ListFilter):
		return {"kind": "filter", "attr": item.attr, "operator": item.operator,
			**{key: value for key in ("of", "spelling", "absent") if (value := getattr(item, key)) is not None}}
	if isinstance(item, ListKeys):
		return {"kind": "keys", "mode": item.mode, "limit": item.limit}
	if isinstance(item, ListSort):
		return {"kind": "sort", "spellings": dict(item.spellings), **({"default": item.default} if item.default is not None else {}),
			**({"multiple": True} if item.multiple else {}),
			**({"defaultDirection": item.defaultDirection} if item.defaultDirection != "asc" else {}),
			**({"sourceFields": list(item.sourceFields)} if item.sourceFields else {})}
	if isinstance(item, ListDirection):
		return {"kind": "direction", "asc": item.asc, "desc": item.desc}
	if isinstance(item, ListSearch):
		return {"kind": "search"}
	return {"kind": "page", "part": item.part, **({"first": item.first} if item.part == "number" else {}),
		**({"max": item.max} if item.max is not None else {})}


def fieldJson(item: Field) -> dict:
	return {"owner": item.owner, "member": item.member, "path": item.path,
		**{key: value for key in ("other", "relation") if (value := getattr(item, key))}, **({"roles": list(item.roles)} if item.roles else {}),
		**({"context": list(item.association)} if item.association else {}), **({"ctx": item.contextType} if item.contextType else {})}


def hopJson(hop: Hop) -> dict:
	return {"parent": hop.parent, "population": hop.population, "field": fieldJson(hop.field), **({"reverse": True} if hop.reverse else {}),
		**({"test": hop.test} if hop.test is not None else {}), **({"proves": hop.proves} if hop.proves else {}),
		**({"ctx": hop.contextPopulation} if hop.contextPopulation else {})}


def viewJson(operator: AnyValue, name: str, view: RootedView) -> dict:
	"""A rooted view resolved against both models, with the reads that supply each obligation."""
	decl = operator.targetModel.get(f"{operator.target.namespace}/{name}")
	return {"input": inputJson(view.input), "root": view.root, **({"doc": decl.doc} if decl and decl.doc else {}),
		"sourceModule": operator.sourceModel.moduleOf(view.input.path), "targetModules": list(view.targetModules),
		"rootTarget": operator.rootTargets[name],
		"populations": {alias: {"type": population.type} for alias, population in view.populations.items()},
		"paths": {alias: [hopJson(hop) for hop in path] for alias, path in view.paths.items()},
		"guardedLinks": [[parent, relation, list(roles), alias] for (parent, relation, roles), alias in view.guardedLinks.items()],
		"selections": {key: [item.population, fieldJson(item.field)] for key, item in view.selections.items()},
		"contexts": {key: item.contextPopulation for key, item in view.selections.items() if item.contextPopulation},
		"typeSelections": view.typeSelections, "defaults": view.defaults, **({"pages": dict(view.pages)} if view.pages else {}), "steps": operator.steps[name],
		**{key: value for key, value in (("page", view.page), ("max", view.max)) if value is not None},
		**({"list": operator.listQueries[name]} if name in getattr(operator, "listQueries", {}) else {}),
		"matches": operator.correspondence.correspondences(view, operator.steps[name])}


def writeProgramJson(binder, program) -> dict:
	"""Hexa projections for the request body, including the slots and codecs used only by the inverse."""
	data = bindingProgramJson(binder, program.reading)
	slots, scopes = set(), []
	for scope in program.scopes:
		slots |= shapeSlots(compileShape(scope.shape)) | shapeSlots(compileTemplate(scope.template))
		scopes.append({"name": scope.name, "type": scope.type, "steps": scope.steps, "parent": scope.parent,
			"shape": encode(scope.shape), "template": encode(scope.template), "leaves": [asdict(leaf) for leaf in scope.leaves]})
	return data | {"slots": data["slots"] | slotsJson(slots), "scopes": scopes, "columns": program.binding.columns, "at": program.binding.at}


def catalogueJson(catalogue) -> dict:
	"""Share compiled read and confirmation bindings across operations and views."""
	programs, ids, reads = {}, {}, {}

	def register(compiled):
		program = bindingProgramJson(catalogue.binder, compiled)
		if catalogue.programs:
			program["originals"] = originalPaths(compiled.binding)
		text = json.dumps(program, sort_keys=True)
		if text not in ids:
			ids[text] = f"b{len(ids) + 1}"
			programs[ids[text]] = program
		return ids[text]

	for step, read in catalogue.reads.items():
		keys = [register(catalogue.binder.compile(binding)) for binding in read.bindings]
		reads[step] = {"input": inputJson(read.input), **({"provides": inputJson(read.provides)} if read.provides else {}), "bindings": keys,
			"bindingNames": [binding.header.get("name", binding.ontology) for binding in read.bindings],
			**({"checks": read.checks} if read.checks else {}),
			**({"parameters": {k: listParameterJson(p) for k, p in read.parameters.items()}} if not isinstance(read, ListRead) and read.parameters else {}),
			**({"request": requestTemplate(read)} if read.request is not None else {}), **({"source": read.source} if read.source is not None else {}),
			**({"list": {"rows": read.rows, **({"total": read.total} if read.total else {}), **({"absent": read.absent} if read.absent != "omit" else {}),
				"parameters": {key: listParameterJson(item) for key, item in read.parameters.items()}}} if isinstance(read, ListRead) else {})}
	result = {"source": modelJson(catalogue.model), "bindings": programs, "reads": reads}
	if catalogue.programs:
		result["operations"] = []
	for name, program in catalogue.programs.items():
		op = program.declaration
		key = sourceKey(catalogue.model, op.subject)
		types = {}
		for slot in sorted(program.slots | {key}):
			attr = catalogue.model.lookupAttributePath(op.subject, slot)
			if attr is None:
				raise ValueError(f"{name}: unsupported source slot {slot}")
			types[slot] = typeJson(catalogue.model.resolveType(attr.type, attr.ann), isMulti(catalogue.model, attr))
		read = catalogue.reads.get(op.read)
		nested = bool(read and any(scope.type == op.subject and {"each": True} in scope.path.get("path", [])
			for binding in read.bindings for scope in binding.scopes))
		selects = readSelection(catalogue.model, read.selects or {}) if read else {}
		result["operations"].append({"name": name, "effect": op.effect, "subject": op.subject, "key": op.key, "recordKey": key,
			"nested": nested, "selects": {member: sorted(values) for (kind, member), values in selects.items() if kind == op.subject},
			"read": op.read, "arguments": op.arguments, "request": op.request, "conflict": op.conflict, "types": types,
			"slots": sorted(program.slots), "unread": sorted(program.unread),
			**({"wire": program.wire} if program.wire else {}),
			"body": [writeProgramJson(catalogue.binder, body) for body in program.body],
			"response": [register(binding) for binding in program.response]})
	return result


def operationBundle(catalogue) -> dict:
	"""Direct source changes without a session or target mapping."""
	return {"format": OPERATION_BUNDLE_FORMAT, **catalogueJson(catalogue)}


def viewBundle(operator: AnyValue) -> dict:
	"""Views and optional direct source operations."""
	return {"format": SESSION_BUNDLE_FORMAT if operator.writes.programs else BUNDLE_FORMAT, **catalogueJson(operator.writes),
		"target": modelJson(operator.targetModel), "mapping": mappingProgramJson(operator.mapper, operator.mapProgram),
		"keyTypes": {key: typeJson(item) for key, item in operator.keyTypes.items()},
		"inputTargets": {key: sorted(items) for key, items in operator.inputTargets.items()},
		"views": {name: viewJson(operator, name, view) for name, view in operator.views.items()}}


__all__ = ["BUNDLE_FORMAT", "OPERATION_BUNDLE_FORMAT", "SESSION_BUNDLE_FORMAT", "bindingProgramJson", "mappingProgramJson", "modelJson", "operationBundle", "viewBundle"]

# EOF
