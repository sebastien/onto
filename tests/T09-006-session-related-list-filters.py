"""System-held predicates on related fields and references (spec-09 "Key queries", DEC0041)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("hexa.shapes")

from onto import Source, loadBinding, loadMapping, loadOntology  # noqa: E402
from onto.handles import handleKey, sourceParts, sourceQualifiedHandle  # noqa: E402
from onto.integrations.hexa import HexaViewOperator, ListFilter, ListPage, ListRead, ViewRead  # noqa: E402
from onto.integrations.hexa.operations import HexaMappingOperator  # noqa: E402
from onto.ontology import ViewInput  # noqa: E402


CRM = loadOntology([Source("crm.onto", """
@ontology Crm card=?
Application
  1 Id Text {key}
  Name Text
  Status Text
  * Deals Deal
  * WithdrawnDeals Deal
  Previous Application
  Adviser Staff

Deal
  1 Id Text {key}
  Provider Text
  State Phase
  Due Date
  Created DateTime

Staff
  1 Id Integer {key}

Phase = Draft|Settled
""".lstrip())])
APP = loadOntology([Source("app.onto", """
@ontology App card=?
@use Crm as C
Application
  Name Text

Deal
  Provider Text
  State Phase
  Due Date
  Created DateTime

Person

Lifecycle(Application: Application, Adviser: ? Person) {kind=state}
  Status Text

Phase = Draft|Settled

Application -isSubmittedAs/submits-> Deal
Application -hasWithdrawn/isWithdrawnFrom-> Deal
Application -follows/precedes-> Application
Application -isAssignedTo/hasAssignment-> Person

@view Applications(ids: * C/Application.Id) {page=1}
  apps: Application
  deals: Deal = apps -> isSubmittedAs
  lifecycle: Lifecycle = apps <- Application
  apps.Name
  apps.isAssignedTo
  deals.Provider
  deals.State
  deals.Due
  deals.Created
  lifecycle.Status

@view Settled(ids: * C/Application.Id)
  apps: Application
  deals: Deal = apps -> isSubmittedAs where State=Settled
  apps.Name
  deals.Provider

@view WithWithdrawn(ids: * C/Application.Id)
  apps: Application
  deals: Deal = apps -> isSubmittedAs
  withdrawn: Deal = apps -> hasWithdrawn
  deals.Provider

@view WithPrevious(ids: * C/Application.Id)
  apps: Application
  previous: Application = apps -> follows
  lifecycle: Lifecycle = previous <- Application
  lifecycle.Status
""".lstrip())], [CRM])
MAPPING_TEXT = """
@mapping Crm -> App
Application -> Application
  Name <- Name
  isSubmittedAs <- Deals
  hasWithdrawn <- WithdrawnDeals
  follows <- Previous
  isAssignedTo <- Adviser

Application -> Lifecycle
  Application <- $
  Status <- Status

Deal -> Deal
  Provider <- Provider
  State <- State
  Due <- Due
  Created <- Created

Staff -> Person
""".lstrip()
MAPPING = loadMapping(CRM, APP, Source("applications.map", MAPPING_TEXT))
BINDING_TEXT = """
@binding Crm format=json
Application <- rows[*] {id=id}
  Id <- id
  Name <- name
  Status <- status
  Deals <- ref(Deal, deals[*].id)
  WithdrawnDeals <- ref(Deal, withdrawn[*].id)
  Previous <- ref(Application, previous)
  Adviser <- ref(Staff, adviser)

Deal <- rows[*].deals[*] {id=id}
  Id <- id
  Provider <- provider
  State <- state
  Due <- due
  Created <- created
""".lstrip()
ROWS = [
	{"id": "a", "name": "A", "adviser": 11, "status": "Current", "deals": [
		{"id": "a1", "provider": "Bank", "state": "Draft", "due": "2026-12-03"},
		{"id": "a2", "provider": "Other", "state": "Settled", "due": "2026-12-04"}]},
	{"id": "b", "name": "B", "adviser": 12, "status": "Current", "deals": [
		{"id": "b1", "provider": "Bank", "state": "Settled", "due": "2026-12-04"}]},
]
ADVISER = "Application.isAssignedTo"


def adviser(key: int, origin="Crm") -> dict:
	return {"ref": sourceQualifiedHandle("App/Person", origin, "Staff", key)}


def applications(*, detail=False, of="Deal", mapping=MAPPING):
	binding = loadBinding(CRM, Source("list.bind", BINDING_TEXT.replace("  Deals <- ref(Deal, deals[*].id)\n", "") if detail else BINDING_TEXT))
	read = ListRead("Crm/Application", [binding],
		{"method": "POST", "path": "/applications", "body": {"provider": "{provider}", "state": "{state}", "dueFrom": "{dueFrom}",
			"createdFrom": "{createdFrom}",
			"adviser": "{adviser}", "advisers": "{advisers}", "assigned": "{assigned}", "status": "{status}", "page": "{page}", "size": "{size}"}},
		{"provider": ListFilter("Provider", "eq", of=of), "state": ListFilter("State", "eq", of=of), "dueFrom": ListFilter("Due", "gte", of=of),
			"createdFrom": ListFilter("Created", "gte", of=of, days=True),
			"adviser": ListFilter("Adviser", "eq", spelling={"value": "{value}"}), "advisers": ListFilter("Adviser", "in"),
			"assigned": ListFilter("Adviser", "exists"), "status": ListFilter("Status", "eq"),
			"page": ListPage("number"), "size": ListPage("size")}, total="count")
	requests = []

	def send(request, context=None):
		requests.append(request)
		body = request["body"]
		related = {key: body[key] for key in ("provider", "state") if key in body}
		found = [row for row in ROWS if row["adviser"] in body.get("advisers", [row["adviser"]])
			and body.get("adviser", {"value": row["adviser"]})["value"] == row["adviser"]
			and body.get("status", row["status"]) == row["status"]
			and (not related and "dueFrom" not in body or any(
				all(deal[key] == value for key, value in related.items()) and deal.get("due", "") >= body.get("dueFrom", "")
				for deal in row["deals"]))]
		size = body["size"]
		return {"status": 200, "data": {"rows": found[body["page"] * size:][:size], "count": len(found)}}

	def rootValue(input, handle):
		parts = sourceParts(handleKey(handle, "App/Person") or "")
		return int(parts[2]) if input.key == "Crm/Staff.Id" and parts and parts[:2] == ("Crm", "Staff") else None

	access = SimpleNamespace(rootHandle=lambda _input, key, _kind: str(key), rootValue=rootValue)
	reads = {"detail": ViewRead(ViewInput("id", "Crm/Application", "Id"), [loadBinding(CRM, Source("detail.bind", BINDING_TEXT))],
		request={"path": "/applications/{id}"})} if detail else {}
	operator = HexaViewOperator(HexaMappingOperator(CRM, APP), mapping, reads, access,
		operations={"RequestSend": send}, lists={"applications": read})
	return operator, requests


def report(operator, *predicates, view="Applications"):
	return asyncio.run(operator.report(view, {"ids": {"filter": {"and": list(predicates)}}}))


@pytest.mark.parametrize("paged", [True, False])
def testListProvidesOnlyTheCurrentPagesRelatedKeys(paged):
	keys = ViewInput("deal", "Crm/Deal", "Id")
	binding = loadBinding(CRM, Source("list.bind", BINDING_TEXT.split("  Provider <-")[0]))
	listRead = ListRead("Crm/Application", [binding], {"path": "/apps", "query": {"page": "{page}"}} if paged else {"path": "/apps"},
		{"page": ListPage("number")} if paged else {}, provides=keys, via="App/Application.isSubmittedAs")
	detail = loadBinding(CRM, Source("deal.bind", "@binding Crm\nDeal <- $ {id=id}\n  Id <- id\n  Provider <- provider\n"))
	reads = {"details": ViewRead(keys, [detail], request={"path": "/deal/{deal}"})}
	requests = []

	def send(request, context=None):
		path = request["path"]
		requests.append(path)
		data = {"rows": ROWS[1:] if paged else ROWS} if path == "/apps" else ROWS[1]["deals"][0]
		return {"status": 200, "data": data}

	operator = HexaViewOperator(HexaMappingOperator(CRM, APP), MAPPING, reads,
		SimpleNamespace(rootHandle=lambda _input, key, kind: sourceQualifiedHandle(kind, "Crm", _input.path.split("/")[-1], key)),
		operations={"RequestSend": send}, lists={"applications": listRead})
	result = asyncio.run(operator.report("Applications", {"ids": {"page": {"number": 2}}}, ["Deal.Provider"]))
	assert requests == ["/apps", "/deal/b1"]
	assert result["calls"][0]["discovered"] == {"deal": ["b1"]}
	assert [row["key"] for row in result["rows"]] == ["b"]
	assert [fact["value"] for fact in result["facts"] if fact["field"] == "Deal.Provider"] == ["Bank"]


def testPredicatesOnOnePopulationMatchTheSameRelatedRow() -> None:
	operator, requests = applications()
	result = report(operator, {"field": "Deal.Provider", "eq": "Bank"}, {"field": "Deal.State", "eq": "Settled"},
		{"field": "Lifecycle.Status", "eq": "Current"}, {"field": "Deal.Due", "gte": "2026-12-01"})
	assert requests[0]["body"] == {"provider": "Bank", "state": "Settled", "status": "Current", "dueFrom": "2026-12-01", "page": 0, "size": 1}
	assert ([row["key"] for row in result["rows"]], result["total"], result["next"]) == (["b"], 1, None)


def testADayFilterOnARelatedDateTimeCompilesToADate() -> None:
	operator, _ = applications()
	result = asyncio.run(operator.plan("Applications", {"ids": {"filter": {"field": "Deal.Created", "gte": "2026-12-01"}}}))
	assert result["steps"][0]["body"]["createdFrom"] == "2026-12-01"


def testAConditionedRelatedFieldFiltersThroughItsOwnVocabulary() -> None:
	mapping = loadMapping(CRM, APP, Source("applications.map", MAPPING_TEXT.replace("  State <- State\n", "  State <- State {when=State:Settled}\n")))
	operator, requests = applications(mapping=mapping)
	result = report(operator, {"field": "Deal.State", "eq": "Settled"}, {"field": "Deal.Provider", "eq": "Bank"})
	assert requests[-1]["body"]["state"] == "Settled"
	assert [row["key"] for row in result["rows"]] == ["b"]


def testAReferenceFiltersByItsSourceKey() -> None:
	operator, requests = applications()
	result = report(operator, {"field": ADVISER, "eq": adviser(12)})
	assert requests[-1]["body"]["adviser"] == {"value": 12}
	assert [row["key"] for row in result["rows"]] == ["b"]
	report(operator, {"field": ADVISER, "in": [adviser(11, "AnotherCRM"), adviser(12), adviser(12)]})
	assert requests[-1]["body"]["advisers"] == [12]
	report(operator, {"field": ADVISER, "exists": True})
	assert requests[-1]["body"]["assigned"] is True


@pytest.mark.parametrize("predicate", [{"eq": adviser(12, "AnotherCRM")}, {"in": [adviser(11, "AnotherCRM")]}, {"in": []}])
def testAnUnresolvedReferenceDoesNotSendAnUnfilteredRequest(predicate) -> None:
	operator, requests = applications()
	result = report(operator, {"field": ADVISER, **predicate})
	assert (result["rows"], result["total"], result["next"], requests) == ([], 0, None, [])


def testTheListMustSupplyTheWholePathAndItMustBeUnfiltered() -> None:
	for operator, view in [(applications(detail=True)[0], "Applications"), (applications()[0], "Settled")]:
		with pytest.raises(ValueError, match="Session.Unfilterable"):
			report(operator, {"field": "Deal.Provider", "eq": "Bank"}, view=view)


def testAParameterCannotSelectOneOfTwoRelatedPaths() -> None:
	with pytest.raises(ValueError, match="Session.Unfilterable"):
		report(applications()[0], {"field": "Deal.Provider", "eq": "Bank"}, view="WithWithdrawn")


def testAReferenceToAnotherRecordOfTheRowTypeDoesNotUseRootFilters() -> None:
	with pytest.raises(ValueError, match="Session.Unfilterable"):
		report(applications()[0], {"field": "Lifecycle.Status", "eq": "Current"}, view="WithPrevious")


def testAFilterCannotUseAnUnboundRelatedType() -> None:
	with pytest.raises(ValueError, match="related.*Staff.*not bound"):
		applications(of="Staff")


# EOF
