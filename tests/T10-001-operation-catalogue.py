"""Spec-10 declarations and source slot coverage, without invoking a transport."""

import re
from dataclasses import replace
from pathlib import Path

import pytest

pytest.importorskip("hexa.shapes")

from onto import Source, loadBinding, loadOntology
from onto.integrations.hexa import HexaBindingOperator, Operation, OperationCatalogue, ViewRead
from onto.ontology import ViewInput


@pytest.fixture
def contact():
	spec = (Path(__file__).parents[1] / "docs/specs/spec-10-operations.md").read_text()
	source, read, body = re.findall(r"```text\n(.*?)```", spec, re.S)[:3]
	ontology = loadOntology([Source("crm.onto", source)])
	binder = HexaBindingOperator(ontology)

	def binding(text):
		return loadBinding(ontology, Source("contact.bind", text))

	def update(*slots):
		lines = [line for line in body.splitlines() if not line.startswith("  ") or not slots or line.split()[0] in slots]
		return Operation("update", "Crm/Contact", [binding("\n".join(lines) + "\n")],
			request={"method": "PUT", "path": "/contacts/{Id}", "body": "{body}"}, read="contact", conflict=409)

	def catalogue(omit="", **operations):
		text = "\n".join(line for line in read.splitlines() if not omit or not line.strip().startswith(omit)) + "\n"
		reads = {"contact": ViewRead(ViewInput("id", "Crm/Contact", "Id"), [binding(text)])}
		return OperationCatalogue(binder, reads, operations)

	return catalogue, update, binding(read)


def testSpecContactUpdate(contact):
	catalogue, update, _ = contact
	assert catalogue(contactUpdate=update()).choose("Crm/Contact", "update", ["BirthDate"]) == ["contactUpdate"]
	with pytest.raises(ValueError, match="operation.unread"):
		catalogue("Version", contactUpdate=update()).choose("Crm/Contact", "update", ["BirthDate"])
	assert catalogue("BirthDate", contactUpdate=update()).choose("Crm/Contact", "update", ["BirthDate"]) == ["contactUpdate"]


def testFewestThenCatalogueOrder(contact):
	catalogue, update, _ = contact
	c = catalogue(first=update("BirthDate"), last=update("FamilyName"), both=update("BirthDate", "FamilyName"), again=update())
	assert c.choose("Crm/Contact", "update", ["BirthDate", "FamilyName"]) == ["both"]
	assert c.choose("Crm/Contact", "update", ["BirthDate"]) == ["first"]
	assert c.choose("Crm/Contact", "update", ["BirthDate"], "again") == ["again"]
	with pytest.raises(ValueError, match="readonly"):
		c.choose("Crm/Contact", "update", ["BirthDate"], "last")
	with pytest.raises(ValueError, match="duplicate"):
		c.choose("Crm/Contact", "update", ["BirthDate", "BirthDate"])
	with pytest.raises(ValueError, match="unknown"):
		c.choose("Crm/Contact", "update", ["Missing"])


@pytest.mark.parametrize("change,code", [
	({"read": "missing"}, "operation.read"),
	({"subject": "Crm/Unknown"}, "operation.subject"),
	({"effect": "dispatch"}, "operation.effect"),
	({"request": {"method": "PUT", "path": "/{Wrong}", "body": "{body}"}}, "operation.request"),
	({"request": {"method": "PUT", "path": "/contacts", "body": "{body}"}}, "operation.key"),
	({"request": {"method": "PUT", "path": "/{Id}"}}, "operation.body"),
	({"conflict": 200}, "operation.conflict"),
])
def testInvalidDeclaration(contact, change, code):
	catalogue, update, _ = contact
	with pytest.raises(ValueError, match=code):
		catalogue(edit=replace(update("FamilyName"), **change))


def testCreateAndDelete(contact):
	catalogue, update, response = contact
	create = Operation("create", "Crm/Contact", update().body, request={"method": "POST", "path": "/contacts", "body": "{body}"}, response=[response])
	delete = Operation("delete", "Crm/Contact", [], request={"method": "DELETE", "path": "/contacts/{Id}"}, read="contact")
	c = catalogue(add=create, remove=delete)
	assert c.choose("Crm/Contact", "create", ["FamilyName"], "add") == ["add"]
	assert c.choose("Crm/Contact", "delete", []) == ["remove"]
	with pytest.raises(ValueError, match="operation.response"):
		catalogue(add=replace(create, response=[]))


def testFullRecordAndTemplateChecks(contact):
	catalogue, update, _ = contact
	body = update("BirthDate")
	with pytest.raises(ValueError, match="operation.name"):
		catalogue(contact=body)
	with pytest.raises(ValueError, match="operation.request"):
		catalogue(edit=replace(body, request=body.request | {"api": "{unknown}"}))
	with pytest.raises(ValueError, match="operation.arguments"):
		catalogue(edit=replace(body, arguments={"Id": 0}))
	with pytest.raises(ValueError, match="operation.arguments"):
		catalogue(edit=replace(body, arguments={"notify": False}))
	op = replace(body, request=body.request | {"query": {"notify": "{notify}"}, "headers": {"If-Match": "{Version}"}}, arguments={"notify": False})
	assert catalogue(edit=op).choose("Crm/Contact", "update", ["BirthDate"]) == ["edit"]
	with pytest.raises(ValueError, match="operation.unread"):
		catalogue("Version", edit=op).choose("Crm/Contact", "update", ["BirthDate"])


def testUnavailableSlotsAndIncompleteAlternatives(contact):
	catalogue, update, _ = contact
	c = catalogue("Version", full=update(), names=update("FamilyName"), dates=update("BirthDate"))
	assert c.choose("Crm/Contact", "update", ["FamilyName", "BirthDate"]) == ["names", "dates"]
	with pytest.raises(ValueError, match="readonly"):
		c.choose("Crm/Contact", "update", ["BirthDate", "Id"])


def testMissingRequiredAttributeInCreate():
	source = loadOntology([Source("crm.onto", "@ontology Crm card=1\nContact\n  Id Text {key}\n  Name Text\n  Address Text\n")])
	body = loadBinding(source, Source("contact.bind", "@binding Crm format=json\nContact <- $ {id=id}\n  Id <- id\n  Name <- name\n"))
	create = Operation("create", "Crm/Contact", [body], request={"method": "POST", "path": "/contacts", "body": "{body}"}, response=[body])
	with pytest.raises(ValueError, match="operation.required.*Address"):
		OperationCatalogue(HexaBindingOperator(source), {}, {"add": create})


def testStructuredContactField():
	source = loadOntology([Source("crm.onto", "@ontology Crm\nDetails =\n  MobilePhone Text\nContact\n  Id Text {key}\n  ContactDetails Details\n")])
	body = loadBinding(source, Source("contact.bind", "@binding Crm format=json\nContact <- $ {id=id}\n  Id <- id\n  ContactDetails.MobilePhone <- contactDetails.mobilePhone\n"))
	edit = Operation("update", "Crm/Contact", [body], {"method": "POST", "path": "/client/update", "body": "{body}"}, read="client")
	read = ViewRead(ViewInput("id", "Crm/Contact", "Id"), [body])
	c = OperationCatalogue(HexaBindingOperator(source), {"client": read}, {"edit": edit})
	assert c.choose("Crm/Contact", "update", ["ContactDetails.MobilePhone"]) == ["edit"]
