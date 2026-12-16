"""Module: inventory.openapi — spec-04 inventories and source drafts from OpenAPI 3 descriptions; no network or workspace access."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import unquote

from ..binding.model import Binding
from ..expressions import printDocumentPath
from ..ontology.model import Ontology
from ..ontology.operations import loadOntology
from ..text import Source, isName
from .model import FIELD_TYPES, Inventory, InventoryField
from .operations import EACH, ROOT, Steps, defaultBinding, fieldSteps, jsonType, pascalCase

# -----------------------------------------------------------------------------
#
# DEFINITIONS
#
# -----------------------------------------------------------------------------


type Schema = dict[str, Any]
type Adapt = Callable[[Schema], Schema]

COMPONENT_SCHEMAS = "#/components/schemas/"
COMPOSITIONS = ("allOf", "oneOf", "anyOf")
# NOTE: Bounds on the schemas walked and on path and reference depth, against runaway expansion.
EXPANSION_LIMIT = 100000
DEPTH_LIMIT = 100
TEXT_BUILTINS = {"date": "Date", "date-time": "DateTime"}
# NOTE: The builtin kept when alternatives of one JSON type disagree.
WIDE_BUILTINS = {"number": "Number", "text": "Text"}


@dataclass(slots=True)
class OpenApiDraft:
	"""Review artifacts of one response; the identity sidecar is `ontology.ids`, `notes` say what was left out."""

	inventory: Inventory
	ontology: Ontology
	binding: Binding
	notes: list[str] = field(default_factory=list)


# -----------------------------------------------------------------------------
#
# UTILITIES
#
# -----------------------------------------------------------------------------


def pointerEscape(text: str) -> str:
	"""Escape `text` as one JSON Pointer segment."""
	return text.replace("~", "~0").replace("/", "~1")


def pointerUnescape(text: str) -> str:
	"""The text of JSON Pointer segment `text`."""
	return text.replace("~1", "/").replace("~0", "~")


def section(value: Any, *keys: str) -> dict[str, Any]:
	"""The object at `keys` below `value`, empty when absent; anything but an object is an error."""
	for key in keys:
		if not isinstance(value, dict):
			raise ValueError(f"expected an object above '{key}'")
		value = value.get(key, {})
	if not isinstance(value, dict):
		raise ValueError(f"expected an object at '{keys[-1]}'" if keys else "expected an object")
	return value


# -----------------------------------------------------------------------------
#
# WALKER
#
# -----------------------------------------------------------------------------


class OpenApiWalker:
	"""Walks one response schema; the inventory and the draft share this traversal."""

	def __init__(self, document: Any, adapt: Adapt | None = None):
		if not isinstance(document, dict) or not str(document.get("openapi", "")).startswith("3."):
			raise ValueError("expected an OpenAPI 3 document")
		self.document: dict[str, Any] = document
		self.adapt = adapt
		# Field path → JSON type and builtin; containers have no builtin.
		self.fields: dict[str, tuple[str, str | None]] = {}
		# Record path → component key, when named, and schema identifier.
		self.origins: dict[str, tuple[str | None, str]] = {}
		# Object path → why it has no fields.
		self.opaque: dict[str, str] = {}
		self.root = False
		self.remaining = EXPANSION_LIMIT

	def read(self, selector: str, status: str | int = "200") -> OpenApiWalker:
		"""Walk the schema `selector` names."""
		self.walk(self.select(selector, status), [], frozenset(), None, selector)
		return self

	def inventory(self) -> Inventory:
		"""The fields walked, sorted by path."""
		return Inventory([InventoryField(path, kind) for path, (kind, _) in sorted(self.fields.items())])

	def select(self, selector: str, status: str | int = "200") -> Schema:
		"""The schema of component `selector`, or of the `status` response of operation `METHOD /path`."""
		if selector in section(self.document, "components", "schemas"):
			return {"$ref": COMPONENT_SCHEMAS + pointerEscape(selector)}
		method, _, path = selector.partition(" ")
		response = section(self.document, "paths", path, method.lower(), "responses").get(str(status))
		if not isinstance(response, dict):
			raise ValueError(f"no schema or response for {selector} ({status})")
		seen: set[str] = set()
		while "$ref" in response:
			ref = response["$ref"]
			if ref in seen:
				raise ValueError(f"cyclic response reference {ref}")
			seen.add(ref)
			response, _ = self.resolve(ref)
		content = section(response, "content")
		choices = [key for key in content if key.endswith("+json")] or list(content)
		media = "application/json" if "application/json" in content else choices[0] if len(choices) == 1 else None
		schema = section(content, media).get("schema") if media else None
		if not isinstance(schema, dict):
			raise ValueError(f"missing or ambiguous response schema for {selector}")
		return schema

	def resolve(self, ref: Any) -> tuple[dict[str, Any], str | None]:
		"""The target of local reference `ref`, and its key when it is a component schema."""
		if not isinstance(ref, str) or not ref.startswith("#/"):
			raise ValueError(f"expected a local OpenAPI reference, got {ref!r}")
		value: Any = self.document
		parts = [pointerUnescape(part) for part in unquote(ref[2:]).split("/")]
		try:
			for part in parts:
				value = value[int(part)] if isinstance(value, list) and part.isdecimal() else value[part]
		except (KeyError, IndexError, TypeError):
			raise ValueError(f"unresolved reference {ref}") from None
		if not isinstance(value, dict):
			raise ValueError(f"invalid reference {ref}")
		return value, parts[2] if len(parts) == 3 and parts[:2] == ["components", "schemas"] else None

	def addField(self, steps: Steps, kind: str, builtin: str | None) -> None:
		"""Record `kind` at `steps`, with the priority of sample inventories for mixed types."""
		if not steps:
			return
		path = printDocumentPath(steps)
		old = self.fields.get(path)
		if not old or FIELD_TYPES.index(kind) < FIELD_TYPES.index(old[0]):
			self.fields[path] = kind, builtin
		elif kind == old[0] and builtin != old[1]:
			self.fields[path] = kind, WIDE_BUILTINS.get(kind, builtin)

	def walk(self, schema: Any, steps: Steps, seen: frozenset[str], component: str | None, identity: Any) -> None:
		"""Record the fields of `schema` at `steps`; `seen` holds the references open on this branch."""
		self.remaining -= 1
		if self.remaining < 0 or len(steps) > DEPTH_LIMIT or len(seen) > DEPTH_LIMIT:
			raise ValueError("OpenAPI schema expansion limit exceeded")
		if not isinstance(schema, dict):
			raise ValueError("expected a schema object")
		if self.adapt:
			schema = self.adapt(schema)
		if schema.get("writeOnly"):
			return
		if "$ref" in schema:
			ref = schema["$ref"]
			target, name = self.resolve(ref)
			if ref in seen:
				self.addField(steps, "object", None)
				self.opaque.setdefault(printDocumentPath(steps or [ROOT]), "recursive reference")
				return
			self.walk(target, steps, seen | {ref}, name or component, name or identity)
			if "properties" not in schema:
				return
		identity = schema.get("$id") or identity
		if not isinstance(identity, str) or not identity.strip():
			raise ValueError("expected a nonempty schema identifier")
		if component or "$id" in schema:
			# NOTE: A composed declaration owns the record even when its first branch references a base type.
			self.origins.setdefault(printDocumentPath(steps or [ROOT]), (component, identity))
		composed = False
		for keyword in COMPOSITIONS:
			branches = schema.get(keyword, [])
			if not isinstance(branches, list):
				raise ValueError(f"{keyword} must list schemas")
			for alternative in branches:
				composed = True
				self.walk(alternative, steps, seen, component, identity)
		kinds = schema.get("type", [])
		if isinstance(kinds, str):
			kinds = [kinds]
		if not isinstance(kinds, list):
			raise ValueError("type must be a name or a list of names")
		if not kinds and "enum" in schema:
			if not isinstance(schema["enum"], list):
				raise ValueError("enum must list values")
			kinds = sorted({jsonType(value) for value in schema["enum"]} - {None})
		if "array" in kinds or "items" in schema:
			self.walk(schema.get("items", {}), (steps or [ROOT]) + [EACH], seen, None, identity + "/items")
		props = schema.get("properties") or {}
		if not isinstance(props, dict):
			raise ValueError("properties must map names to schemas")
		if "object" in kinds or props or "additionalProperties" in schema or not kinds and not composed:
			self.addField(steps, "object", None)
			if not steps:
				self.root = True
			self.origins.setdefault(printDocumentPath(steps or [ROOT]), (component, identity))
			if not props:
				self.opaque.setdefault(printDocumentPath(steps or [ROOT]), "variable-key map" if "additionalProperties" in schema else "no properties")
			for key, child in sorted(props.items()):
				if key:
					self.walk(child, steps + [key], seen, None, identity + "/" + pointerEscape(key))
		for kind in kinds:
			if kind in ("string", "text"):
				self.addField(steps, "text", TEXT_BUILTINS.get(schema.get("format"), "Text"))
			elif kind in ("integer", "number"):
				self.addField(steps, "number", "Integer" if kind == "integer" else "Number")
			elif kind == "boolean":
				self.addField(steps, "boolean", "Boolean")


# -----------------------------------------------------------------------------
#
# HIGH-LEVEL API
#
# -----------------------------------------------------------------------------


def inventoryFromOpenApi(document: Any, selector: str, status: str | int = "200", *, adapt: Adapt | None = None) -> Inventory:
	"""Inventory a component or a method and path template, without generating declarations."""
	return OpenApiWalker(document, adapt).read(selector, status).inventory()


def draftFromOpenApi(document: Any, selector: str, namespace: str, status: str | int = "200", *,
	names: dict[str, str] | None = None, identifiers: dict[str, str] | None = None, adapt: Adapt | None = None) -> OpenApiDraft:
	"""Draft the source ontology, with its identity sidecar, and the default binding of a response.

	`names` and `identifiers` override those of components, by their original key. An
	object field without fields of its own has no declaration, and is an error: `adapt`
	its schema. Records without a scalar key candidate are omitted, and noted.
	"""
	if not isName(namespace):
		raise ValueError("invalid ontology namespace")
	walker = OpenApiWalker(document, adapt).read(selector, status)
	inventory = walker.inventory()
	paths = {path: fieldSteps(path) for path in walker.fields}
	objects = [path for path, (kind, _) in sorted(walker.fields.items()) if kind == "object"]
	unsupported = [path for path in objects if not any(len(other) > len(paths[path]) and other[:len(paths[path])] == paths[path] for other in paths.values())]
	if unsupported:
		raise ValueError("unsupported " + ", ".join(f"field {path} ({walker.opaque.get(path, 'no properties')})" for path in unsupported))
	binding = defaultBinding(inventory, namespace, root=walker.root)
	scoped = {printDocumentPath(scope.path["path"]) for scope in binding.scopes}
	records = ([printDocumentPath([ROOT])] if walker.root else []) + [path for path in objects if paths[path][-1] == EACH]
	notes = [f"{path}: record omitted, it has no scalar key candidate" for path in records if path not in scoped]
	if not records:
		notes.append(f"{selector}: no record, the schema is not an object or a list of objects")
	ids: dict[str, str] = {}
	declarations: dict[str, dict[str, str]] = {}
	owners: dict[str, tuple[str | None, str]] = {}
	for scope in binding.scopes:
		steps = scope.path["path"]
		component, identity = walker.origins[printDocumentPath(steps)]
		if component:
			identity = (identifiers or {}).get(component, identity)
		name = (names or {}).get(component, pascalCase(component) if component else scope.type.split("/")[-1])
		if not isName(name) or not isinstance(identity, str) or not identity.strip() or any(c in identity for c in "\t\n\r"):
			raise ValueError("invalid name or identifier")
		if identity in owners:
			original, name = owners[identity]
			if original != component:
				raise ValueError(f"duplicate schema identifier {identity}")
		owners[identity] = component, name
		scope.type = f"{namespace}/{name}"
		if ids.setdefault(scope.type, identity) != identity:
			raise ValueError(f"duplicate source name {name}, supply a name override")
		attributes = declarations.setdefault(name, {})
		for line in scope.lines:
			rest = line.expr["path"]
			builtin = walker.fields[printDocumentPath(([] if steps == [ROOT] else steps) + rest)][1]
			card = "* " if EACH in rest else ""
			attributes[line.target] = f"  {card}{line.target} {builtin}"
			ids[scope.type + "." + line.target] = identity + "/" + "/".join(pointerEscape(k) if isinstance(k, str) else "items" for k in rest)
	if len(set(ids.values())) != len(ids):
		raise ValueError("duplicate source identifier")
	lines = [f"@ontology {namespace}"]
	for name, attributes in declarations.items():
		lines.extend(["", name, *attributes.values()])
	# NOTE: Loading the draft's text validates it as any hand-written ontology.
	ontology = loadOntology([Source(f"{namespace}.onto", "\n".join(lines) + "\n")])
	ontology.ids = ids
	return OpenApiDraft(inventory, ontology, binding, notes)


def printDraftNotes(draft: OpenApiDraft) -> str:
	"""The draft's notes as `//` comment lines, to head its ontology or binding text."""
	return "".join(f"// {note}\n" for note in draft.notes)


__all__ = ["OpenApiDraft", "OpenApiWalker", "inventoryFromOpenApi", "draftFromOpenApi", "printDraftNotes"]

# EOF
