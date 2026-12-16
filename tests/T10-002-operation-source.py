"""Direct source writes against scripted Hexa effects, spec-10."""

import asyncio
import re
from pathlib import Path

import pytest

pytest.importorskip("hexa.shapes")

from onto import Source, loadBinding, loadOntology
from onto.integrations.hexa import HexaBindingOperator, Operation, OperationCatalogue, ViewRead
from onto.ontology import ViewInput

TYPE = "Crm/Contact"
OLD = {"id": "c-21", "birthDate": "1984-03-02", "familyName": "  Smith ", "givenNames": "Jo", "version": 7}
NEW = OLD | {"birthDate": "1984-03-12", "version": 8}
CHANGE = {"type": TYPE, "effect": "update", "subject": {"handle": "Contact_c_2D21"},
	"changes": [{"p": "BirthDate", "v": NEW["birthDate"], "was": OLD["birthDate"]}]}


@pytest.fixture
def catalogue():
	spec = (Path(__file__).parents[1] / "docs/specs/spec-10-operations.md").read_text()
	source, read, body = re.findall(r"```text\n(.*?)```", spec, re.S)[:3]
	ontology = loadOntology([Source("crm.onto", source)])
	reader = loadBinding(ontology, Source("read.bind", read.replace("<- familyName", "<- trim(familyName)")))
	writer = loadBinding(ontology, Source("body.bind", body))
	reads = {"contact": ViewRead(ViewInput("id", TYPE, "Id"), [reader], request={"path": "/contacts/{id}"})}
	return OperationCatalogue(HexaBindingOperator(ontology), reads, {
		"edit": Operation("update", TYPE, [writer], {"method": "PUT", "path": "/contacts/{Id}", "body": "{body}",
			"query": {"notify": "{notify}"}}, read="contact", arguments={"notify": False}, conflict=409),
		"add": Operation("create", TYPE, [writer], {"method": "POST", "path": "/contacts", "body": "{body}"}, response=[reader], key="Id"),
		"remove": Operation("delete", TYPE, [], {"method": "DELETE", "path": "/contacts/{Id}"}, read="contact"),
	})


def replay(catalogue, answers, change=CHANGE, dry=False):
	requests = []

	def send(request, context):
		requests.append(request)
		answer = answers.pop(0)
		if isinstance(answer, Exception):
			raise answer
		return {"status": answer, "data": None} if isinstance(answer, int) else {"status": 200, "data": answer}

	result = asyncio.run(catalogue.changeSource(change, operations={"RequestSend": send}, dryRun=dry))
	assert not answers
	entry, = result["operations"]
	return entry, requests


def testDryRunPreservesRawOriginals(catalogue):
	result, requests = replay(catalogue, [OLD], CHANGE | {"subject": {"key": "c-21"}, "arguments": {"notify": True}}, True)
	assert len(requests) == 1 and result["status"] == "planned"
	assert result["request"] == {"method": "PUT", "path": "/contacts/c-21", "query": {"notify": True},
		"body": {"id": "c-21", "expectedVersion": 7, "familyName": "  Smith ", "givenNames": "Jo", "birthDate": NEW["birthDate"]}}


def testReplacementPreservesWirePresence(catalogue):
	from dataclasses import replace

	def binding(key):
		return loadBinding(catalogue.binder.ontology, Source("wire.bind",
			f"@binding Crm format=json null=absent\nContact <- $ {{id={key}}}\n  Id <- {key}\n"
			"  GivenNames <- details.names\n  FamilyName <- family.name\n  BirthDate <- birthDate\n"))

	read = replace(catalogue.reads["contact"], bindings=[binding("id")])
	op = replace(catalogue.programs["edit"].declaration, body=[binding("contactId")],
		preserveWire=True, nullableParents=("FamilyName",), version=("meta.version", "expectedVersion"))
	host = OperationCatalogue(catalogue.binder, {"contact": read}, {"edit": op})
	doc = {"id": "c-21", "birthDate": OLD["birthDate"], "details": {}, "family": None, "meta": {"version": 8}}
	entry, _ = replay(host, [doc], dry=True)
	assert entry["request"]["body"] == {"contactId": "c-21", "birthDate": NEW["birthDate"], "details": {},
		"family": None, "expectedVersion": 8}
	entry, _ = replay(host, [doc | {"details": {"names": None}, "meta": {}}], dry=True)
	assert entry["request"]["body"]["details"] == {"names": None}
	assert "expectedVersion" not in entry["request"]["body"]
	# An unrelated edit keeps each null where it was read: on the leaf or on its parent.
	entry, _ = replay(host, [doc | {"details": None, "family": {"name": None}}], dry=True)
	assert (entry["request"]["body"]["details"], entry["request"]["body"]["family"]) == (None, {"name": None})
	clear = CHANGE | {"changes": [{"p": "FamilyName", "was": "Smith", "v": None}]}
	entry, _ = replay(host, [doc | {"family": {"name": "Smith"}}], clear, True)
	assert entry["request"]["body"]["family"] is None
	with pytest.raises(ValueError, match="operation.wire"):
		OperationCatalogue(catalogue.binder, {"contact": read}, {"edit": replace(op, version=("meta.version", "details"))})


def testReplacementDecimalSpelling():
	ontology = loadOntology([Source("crm.onto", "@ontology Crm\nContact\n  Id Text {key}\n  Credit Amount\n")])
	binding = loadBinding(ontology, Source("credit.bind",
		"@binding Crm format=json\nContact <- $ {id=id}\n  Id <- id\n  Credit <- credit\n"))
	read = ViewRead(ViewInput("id", TYPE, "Id"), [binding], request={"path": "/contacts/{id}"})
	op = Operation("update", TYPE, [binding], {"method": "PUT", "path": "/contacts/{Id}", "body": "{body}"},
		read="contact", preserveWire=True)
	host = OperationCatalogue(HexaBindingOperator(ontology), {"contact": read}, {"edit": op})
	change = CHANGE | {"changes": [{"p": "Credit", "was": "100", "v": "000101.2500"}]}
	entry, requests = replay(host, [{"id": "c-21", "credit": "100.00"}, 200, {"id": "c-21", "credit": "101.25"}], change)
	assert entry["status"] == "applied"
	assert requests[1]["body"]["credit"] == "000101.2500"


@pytest.mark.parametrize("answers,status", [
	([NEW], "conflict"), ([OLD, 200, NEW], "applied"), ([OLD, 200, OLD], "unconfirmed"),
	([OLD, 403], "rejected"), ([OLD, 500, OLD], "uncertain"), ([OLD, 500, NEW], "applied"),
	([OLD, 409, NEW], "conflict"), ([OLD, 409, OLD, 409], "conflict"),
	([OLD, 200, 500], "uncertain"), ([OLD, 200, NEW | {"id": "wrong"}], "unconfirmed"),
])
def testFreshnessAndConfirmation(catalogue, answers, status):
	result, requests = replay(catalogue, list(answers))
	assert result["status"] == status
	assert result["slots"] == ["BirthDate"]
	assert sum(r["method"] == "PUT" for r in requests) <= (2 if 409 in answers else 1)


def testRetryRebuildsBody(catalogue):
	result, requests = replay(catalogue, [OLD, 409, OLD | {"version": 9}, 204, NEW])
	assert result["status"] == "applied"
	assert [r["body"]["expectedVersion"] for r in requests if r["method"] == "PUT"] == [7, 9]


@pytest.mark.parametrize("bad", [{"subject": {"parent": 12, "key": 34}}, {"subject": {"handle": "Person_c_2D21"}},
	{"arguments": {"unexpected": True}}, {"changes": [{"p": "BirthDate", "v": "yesterday"}]},
	{"changes": CHANGE["changes"] * 2}, {"operation": "remove"}])
def testRejectBeforeTransport(catalogue, bad):
	with pytest.raises(ValueError):
		replay(catalogue, [], CHANGE | bad)


def testCreateRetriesOnlyWithSameClientKey(catalogue):
	change = {"type": TYPE, "effect": "create", "operation": "add", "changes": [{"p": "FamilyName", "v": "Smith"}]}
	result, requests = replay(catalogue, [503, NEW], change)
	assert result["status"] == "applied" and result["key"] == NEW["id"]
	assert requests[0]["body"]["id"] == requests[1]["body"]["id"]


def testUncertainDeleteReadsBack(catalogue):
	result, requests = replay(catalogue, [OLD, 500, 404], {"type": TYPE, "effect": "delete", "subject": {"key": "c-21"}})
	assert result["status"] == "applied"
	assert [r["method"] for r in requests] == ["GET", "DELETE", "GET"]


def testHttpTimeoutNeverResendsUpdateUnderHostRetryPolicy(catalogue):
	import json
	from hexa.http import http

	calls = []

	async def transport(method, url, headers, body, seconds):
		calls.append(method)
		if method == "PUT":
			raise TimeoutError()
		return 200, "OK", {"content-type": "application/json"}, json.dumps(OLD).encode()

	effects = http("https://example.invalid", transport=transport)
	effects["policy"] = {"retry": {"default": True, "attempts": 3}}
	result = asyncio.run(catalogue.changeSource(CHANGE, operations=effects))
	assert result["operations"][0]["status"] == "uncertain"
	assert calls == ["GET", "PUT", "GET"]


def testNestedSourceRequiresHandleAndKeepsOnlyRequestedRow(catalogue):
	reader = loadBinding(catalogue.binder.ontology, Source("members.bind",
		"@binding Crm format=json\nContact <- rows[*] {id=id}\n  Id <- id\n  FamilyName <- familyName\n  GivenNames <- givenNames\n  BirthDate <- birthDate\n  Version <- version\n"))
	read = ViewRead(ViewInput("id", TYPE, "Id"), [reader], request={"path": "/contacts/{id}"})
	c = OperationCatalogue(catalogue.binder, {"contact": read}, {"edit": catalogue.programs["edit"].declaration})
	with pytest.raises(ValueError, match="handle"):
		replay(c, [], CHANGE | {"subject": {"key": "c-21"}})
	entry, _ = replay(c, [{"rows": [OLD, OLD | {"id": "other", "familyName": "Other"}]}], dry=True)
	assert entry["request"]["body"]["id"] == "c-21"


def testViewUsesHostCheckForBothReads(catalogue):
	from types import SimpleNamespace
	from onto.integrations.hexa import HexaViewOperator, ViewDocument

	checked = []

	def check(name, value, response):
		checked.append(value)
		return ViewDocument(response["data"]["wrapped"], "api:test")

	answers = [{"wrapped": OLD}, None, {"wrapped": NEW}]
	host = object.__new__(HexaViewOperator)
	host.access = SimpleNamespace(check=check)
	host.writes, host.reads = catalogue, catalogue.reads
	host.operations = {"RequestSend": lambda req, ctx: {"status": 200, "data": answers.pop(0)}}
	result = asyncio.run(host.changeSource(CHANGE))
	assert result["operations"][0]["status"] == "applied"
	assert checked == ["c-21", "c-21"]


def testAbsentOptionalReferenceDoesNotBlockOtherChanges():
	ontology = loadOntology([Source("crm.onto", "@ontology Crm\nContact\n  Id Text {key}\n  Name Text\n  Parent Contact\n")])
	binding = loadBinding(ontology, Source("contact.bind", "@binding Crm format=json\nContact <- $ {id=id}\n  Id <- id\n  Name <- name\n  Parent <- ref(Contact, parentId)\n"))
	read = ViewRead(ViewInput("id", TYPE, "Id"), [binding], request={"path": "/contacts/{id}"})
	op = Operation("update", TYPE, [binding], {"method": "POST", "path": "/edit", "body": "{body}"}, read="read")
	c = OperationCatalogue(HexaBindingOperator(ontology), {"read": read}, {"edit": op})
	result, _ = replay(c, [{"id": "c-21", "name": "Old"}], CHANGE | {"changes": [{"p": "Name", "was": "Old", "v": "New"}]}, dry=True)
	assert result["request"]["body"] == {"id": "c-21", "name": "New"}


def testCreateWithoutClientKeyIsNeverRepeated(catalogue):
	from dataclasses import replace

	create = replace(catalogue.programs["add"].declaration, key=None)
	c = OperationCatalogue(catalogue.binder, {}, {"add": create})
	change = {"type": TYPE, "effect": "create", "operation": "add", "changes": [{"p": "FamilyName", "v": "Smith"}]}
	entry, requests = replay(c, [500], change)
	assert entry["status"] == "uncertain"
	assert len(requests) == 1 and "id" not in requests[0]["body"]


def testAbsentAndUnseenAreDistinct(catalogue):
	doc = {k: v for k, v in OLD.items() if k != "birthDate"}
	entry, calls = replay(catalogue, [doc], CHANGE | {"changes": [{"p": "BirthDate", "was": None, "v": NEW["birthDate"]}]})
	assert entry["status"] == "conflict" and len(calls) == 1
	entry, _ = replay(catalogue, [doc], CHANGE | {"changes": [{"p": "BirthDate", "v": NEW["birthDate"]}]}, dry=True)
	assert entry["status"] == "planned"


def testUnrepresentableClearIsNotSent(catalogue):
	with pytest.raises(ValueError, match="operation.body"):
		replay(catalogue, [OLD], CHANGE | {"changes": [{"p": "BirthDate", "was": OLD["birthDate"], "v": None}]}, dry=True)


def testPortableOperationBundle(catalogue):
	import json
	from onto.integrations.hexa.bundle import operationBundle

	bundle = json.loads(json.dumps(operationBundle(catalogue)))
	assert bundle["format"] == "onto.operation-bundle/1"
	assert [item["name"] for item in bundle["operations"]] == ["edit", "add", "remove"]
	edit, add, _ = bundle["operations"]
	assert edit["body"][0]["scopes"][0]["template"]["fields"]["expectedVersion?"]["$"] == "Crm.Contact.Version"
	assert add["response"][0] in bundle["bindings"]
	assert "RequestSend" not in json.dumps(bundle)


def testMultipleOperationsCoverDisjointChangesInCatalogueOrder(catalogue):
	def edit(slot, path):
		binding = loadBinding(catalogue.binder.ontology, Source("patch.bind",
			f"@binding Crm format=json\nContact <- $ {{id=id}}\n  Id <- id\n  {slot} <- {path}\n"))
		return Operation("update", TYPE, [binding], {"method": "PATCH", "path": f"/contacts/{{Id}}/{path}", "body": "{body}"}, read="contact")

	c = OperationCatalogue(catalogue.binder, catalogue.reads, {"surname": edit("FamilyName", "familyName"), "birth": edit("BirthDate", "birthDate")})
	change = CHANGE | {"changes": [*CHANGE["changes"], {"p": "FamilyName", "was": "Smith", "v": "Jones"}]}
	calls = []

	def send(request, ctx):
		calls.append(request)
		return {"status": 200, "data": OLD}

	result = asyncio.run(c.changeSource(change, operations={"RequestSend": send}, dryRun=True))
	assert [op["operation"] for op in result["operations"]] == ["surname", "birth"]
	assert [op["request"]["body"] for op in result["operations"]] == [{"id": "c-21", "familyName": "Jones"}, {"id": "c-21", "birthDate": NEW["birthDate"]}]
	assert [call["method"] for call in calls] == ["GET", "GET"]
