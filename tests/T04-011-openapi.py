"""OpenAPI extraction: response inventories and reviewable source drafts (spec-04 OpenAPI extraction)."""

from __future__ import annotations

from copy import deepcopy

import pytest

from onto import Source, draftFromOpenApi, inventoryFromOpenApi, loadBinding, ontologyDiff, parseBinding, parseInventory, parseOntology, printBinding, printDraftNotes, printInventory, printOntology


def api():
	ref = {"$ref": "#/components/schemas/Person"}
	person = {"type": "object", "$id": "urn:contact", "properties": {
		"id": {"type": "integer"}, "created": {"type": "string", "format": "date-time"},
		"tags": {"type": "array", "items": {"type": "string"}}, "secret": {"type": "string", "writeOnly": True},
		"details": {"allOf": [{"properties": {"active": {"type": "boolean"}}}]}}}
	return {"openapi": "3.0.3", "components": {"schemas": {"Person": person},
		"responses": {"List": {"content": {"application/json": {"schema": {"type": "array", "items": ref}}}}}},
		"paths": {"/people": {"get": {"responses": {"200": {"$ref": "#/components/responses/List"}}}}}}


def test_a_draft_has_an_inventory_ontology_binding_and_stable_ids():
	doc = api()
	original = deepcopy(doc)
	result = draftFromOpenApi(doc, "GET /people", "Contacts")
	assert doc == original
	assert result.inventory.types() == {"$[*]": "object", "$[*].id": "number", "$[*].created": "text",
		"$[*].tags[*]": "text", "$[*].details": "object", "$[*].details.active": "boolean"}
	assert parseInventory(Source("test.inv", printInventory(result.inventory))).types() == result.inventory.types()
	text = printOntology(result.ontology)
	assert "Id Integer" in text and "Created DateTime" in text and "* Tags Text" in text
	assert result.ontology.ids["Contacts/Person"] == "urn:contact"
	assert result.ontology.ids["Contacts/Person.Active"].endswith("details/active")
	loadBinding(result.ontology, Source("test.bind", printBinding(result.binding)))


def test_host_overrides_name_and_identify_a_root_record():
	result = draftFromOpenApi(api(), "Person", "Crm", names={"Person": "Client"}, identifiers={"Person": "stable"})
	assert result.ontology.ids["Crm/Client"] == "stable"
	assert "Client <- $ {id=id}" in printBinding(result.binding)
	loadBinding(result.ontology, Source("test.bind", printBinding(result.binding)))


def test_repeated_references_share_a_declaration_and_alternatives_unite():
	doc = api()
	doc["components"]["schemas"]["Group"] = {"properties": {"id": {"type": "string"},
		**{name: {"type": "array", "items": {"$ref": "#/components/schemas/Person"}} for name in ("clients", "staff")},
		"choice": {"oneOf": [{"type": "string"}, {"type": "integer"}]}}}
	result = draftFromOpenApi(doc, "Group", "Crm")
	assert result.ontology.ids["Crm/Group"] == "Group"
	assert result.inventory.types()["choice"] == "text"
	assert len(result.binding.scopes) == 3
	assert result.inventory.types()["clients[*].id"] == result.inventory.types()["staff[*].id"] == "number"
	loadBinding(result.ontology, Source("test.bind", printBinding(result.binding)))


@pytest.mark.parametrize("ref", ["file:///etc/hosts", "https://example.invalid/schema", "#/components/schemas/Missing"])
def test_only_local_references_resolve(ref):
	doc = api()
	doc["components"]["schemas"]["Person"]["properties"]["parent"] = {"$ref": ref}
	with pytest.raises(ValueError, match="reference"):
		inventoryFromOpenApi(doc, "Person")


def test_an_inline_row_of_a_shared_component_keeps_one_identity():
	doc = api()
	schemas = doc["components"]["schemas"]
	schemas["Person"]["properties"]["notes"] = {"type": "array", "items": {"properties": {"id": {"type": "integer"}}}}
	schemas["Desk"] = {"properties": {k: {"$ref": "#/components/schemas/Person"} for k in ("a", "b")}}
	draft = draftFromOpenApi(doc, "Desk", "Crm")
	assert [scope.type for scope in draft.binding.scopes] == ["Crm/Desk", "Crm/Note", "Crm/Note"]
	assert draft.ontology.ids["Crm/Note"] == "urn:contact/notes/items"


def test_adapt_returns_the_wire_schema_of_the_selected_status():
	doc = api()
	doc["paths"]["/people"]["get"]["responses"]["201"] = {"content": {"application/vnd.test+json": {"schema": {
		"properties": {"left": {"properties": {"id": {"type": "integer"}}}, "right": {"properties": {"active": {"type": "boolean"}}}}}}}}

	def pair(schema):
		if set(schema.get("properties", {})) == {"left", "right"}:
			return {"type": "array", "items": {"oneOf": list(schema["properties"].values())}}
		return schema

	assert inventoryFromOpenApi(doc, "GET /people", 201, adapt=pair).types() == {
		"$[*]": "object", "$[*].id": "number", "$[*].active": "boolean"}


def test_a_rename_retains_identity():
	doc = api()
	before = draftFromOpenApi(doc, "Person", "CRM")
	after = draftFromOpenApi(doc, "Person", "CRM", names={"Person": "Client"})
	assert ontologyDiff(before.ontology, after.ontology) == [{"op": "move", "path": "CRM/Person", "to": "CRM/Client"}]


def test_a_composition_keeps_the_identity_of_its_named_component():
	doc = api()
	doc["components"]["schemas"]["Employee"] = {"allOf": [
		{"$ref": "#/components/schemas/Person"}, {"properties": {"badge": {"type": "string"}}}]}
	draft = draftFromOpenApi(doc, "Employee", "HR")
	assert draft.ontology.ids["HR/Employee"] == "Employee"
	assert draft.ontology.ids["HR/Employee.Badge"] == "Employee/badge"


def test_an_ambiguous_media_type_is_an_error():
	doc = api()
	content = doc["components"]["responses"]["List"]["content"]
	content["application/a+json"] = content.pop("application/json")
	content["application/b+json"] = {"schema": {"type": "integer"}}
	with pytest.raises(ValueError, match="ambiguous"):
		inventoryFromOpenApi(doc, "GET /people")
	content["application/json"] = content["application/a+json"]
	assert "$[*].id" in inventoryFromOpenApi(doc, "GET /people").types()


def test_a_recursive_reference_is_inventoried_as_an_object_and_unsupported_in_a_draft():
	doc = api()
	doc["components"]["schemas"]["Person"]["properties"]["parent"] = {"$ref": "#/components/schemas/Person"}
	assert inventoryFromOpenApi(doc, "Person").types()["parent"] == "object"
	with pytest.raises(ValueError, match=r"unsupported field parent \(recursive reference\)"):
		draftFromOpenApi(doc, "Person", "Crm")
	# The host adapts what the draft cannot declare.
	draft = draftFromOpenApi(doc, "Person", "Crm", adapt=lambda schema: {**schema, "properties": {k: v for k, v in schema.get("properties", {}).items() if k != "parent"}})
	assert "parent" not in draft.inventory.types() and not draft.notes


def test_maps_and_untyped_fields_are_unsupported_in_a_draft():
	doc = api()
	doc["components"]["schemas"]["Bag"] = {"properties": {"id": {"type": "integer"}, "labels": {"type": "object", "additionalProperties": {"type": "string"}},
		"extra": {}, "rows": {"type": "array", "items": {}}}}
	assert inventoryFromOpenApi(doc, "Bag").types() == {"id": "number", "labels": "object", "extra": "object", "rows[*]": "object"}
	with pytest.raises(ValueError) as error:
		draftFromOpenApi(doc, "Bag", "Crm")
	assert str(error.value) == "unsupported field extra (no properties), field labels (variable-key map), field rows[*] (no properties)"


def test_records_left_out_are_noted_as_comments():
	doc = api()
	doc["components"]["schemas"].update({
		"Name": {"type": "string"},
		"Tree": {"properties": {"id": {"type": "integer"}, "leaves": {"type": "array", "items": {"properties": {"tags": {"type": "array", "items": {"type": "string"}}}}}}}})
	draft = draftFromOpenApi(doc, "Name", "Crm")
	assert draft.notes == ["Name: no record, the schema is not an object or a list of objects"]
	assert not draft.binding.scopes and not draft.ontology.decls
	draft = draftFromOpenApi(doc, "Tree", "Crm")
	assert draft.notes == ["leaves[*]: record omitted, it has no scalar key candidate"]
	assert [scope.type for scope in draft.binding.scopes] == ["Crm/Tree"]
	# Notes head either text as comments, which the formats discard.
	text = printDraftNotes(draft)
	assert text == "// leaves[*]: record omitted, it has no scalar key candidate\n"
	assert printOntology(parseOntology([Source("test.onto", text + printOntology(draft.ontology))])) == printOntology(draft.ontology)
	assert printBinding(parseBinding(Source("test.bind", text + printBinding(draft.binding)))) == printBinding(draft.binding)


@pytest.mark.parametrize("change", [
	lambda doc: doc.update(paths=[]),
	lambda doc: doc["paths"].update({"/people": []}),
	lambda doc: doc.update(components={"schemas": []}),
	lambda doc: doc["components"]["responses"]["List"].update(content=[]),
	lambda doc: doc["components"]["schemas"]["Person"].update(properties=[1]),
	lambda doc: doc["components"]["schemas"]["Person"].update(type=3),
	lambda doc: doc["components"]["schemas"]["Person"]["properties"].update(id=3),
])
def test_a_malformed_description_is_a_value_error(change):
	doc = api()
	change(doc)
	with pytest.raises(ValueError):
		inventoryFromOpenApi(doc, "GET /people")


def test_expansion_is_bounded():
	doc = api()
	schema = {"type": "string"}
	for _ in range(120):
		schema = {"properties": {"next": schema}}
	doc["components"]["schemas"]["Deep"] = schema
	with pytest.raises(ValueError, match="expansion limit"):
		inventoryFromOpenApi(doc, "Deep")

# EOF
