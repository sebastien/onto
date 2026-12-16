"""Module: session tests — spec-09 page views over a CRM and a store: holders, store reads as suppliers, and changes routed
to each slot's holder."""

from __future__ import annotations

import asyncio
import json

import pytest

pytest.importorskip("hexa.shapes")

from onto.store.runtime import ObservationStore  # noqa: E402

from tests.sessions import CLIENT, FINANCE, PARTITION, SEED, newStore, operator, session  # noqa: E402
from onto.integrations.hexa.sessions import sessionBundle  # noqa: E402
from onto.store.origins import ORIGIN_STORE, originOf  # noqa: E402
from tests.store import SCOPE, USER, batch  # noqa: E402

# -----------------------------------------------------------------------------
#
# FIXTURES
#
# -----------------------------------------------------------------------------


# NOTE: Default fields are spelt by their type path where it is unambiguous, as rooted views name them.
STORE_FIELDS = ("Person.Investor.RiskTolerance", "IdentityCheck.Confirmed", "IdentityCheck.Method")
CRM_FIELDS = ("Person.Name.Surname", "Person.DateOfBirth")


def seeded(checks: int = 1) -> ObservationStore:
	"""The client's risk tolerance (seq 1) and identity checks (each: existence, Person, Method, Confirmed) in the store."""
	store = newStore()
	store.append(USER, PARTITION, {"requestId": "risk", "observations": batch(f"{CLIENT}.Investor.RiskTolerance Medium", {CLIENT: "Person"})})
	for index in range(checks):
		handle = f"IdentityCheck_C{41 + index}"
		store.append(USER, PARTITION, {"requestId": handle,
			"observations": batch(f"{handle}:IdentityCheck\n  Person {CLIENT}\n  Method InPerson\n  Confirmed true", {CLIENT: "Person"})})
	return store


def run(coroutine) -> dict:
	return json.loads(json.dumps(asyncio.run(coroutine)))


def opened(store: ObservationStore):
	item = session(store)
	asyncio.run(item.open("ClientPage", SEED))
	return item


def changed(store: ObservationStore, changes: dict) -> dict:
	"""Open the client page on `store` and apply a change set."""
	return asyncio.run(opened(store).change(changes))


# -----------------------------------------------------------------------------
#
# PLANS AND REPORTS
#
# -----------------------------------------------------------------------------


def testThePlanSuppliesStoreHeldFieldsFromTheStore() -> None:
	plan = run(operator(newStore()).plan("ClientPage", SEED))
	assert plan["holders"] == {**dict.fromkeys(CRM_FIELDS, "Crm"), **dict.fromkeys(STORE_FIELDS, "AdviserApp")}
	assert plan["writable"] == {**dict.fromkeys(CRM_FIELDS, False), **dict.fromkeys(STORE_FIELDS, True)}
	read, = [step for step in plan["steps"] if step.get("kind") == "store"]
	assert (read["step"], read["partitionKind"], read["anchor"], read["wave"]) == ("store:Client", "Client", "client", 0)
	assert {"population": "checks", "slots": ["Confirmed", "Method", "Person"], "page": {"size": 10}} in read["select"]
	assert (plan["fields"]["IdentityCheck.Confirmed"], plan["fields"]["Person.Name.Surname"], plan["gaps"]) == ("store:Client", "contact", [])


def testTheRootsStoreReadRunsBeforeTheSystemsWhenTheSeedGivesItsHandle() -> None:
	item, calls = operator(seeded()), []
	read, fetch = item.access.storeRead, item.access.fetch
	item.access.storeRead = lambda body: calls.append(("store", [entry["partition"] for entry in body["reads"]])) or read(body)
	item.access.fetch = lambda step, value: calls.append(("fetch", step)) or fetch(step, value)
	run(item.report("ClientPage", SEED))
	assert calls == [("store", [PARTITION]), ("fetch", "contact")]


def testAReportGivesEachFactItsHolder() -> None:
	report = run(operator(seeded()).report("ClientPage", SEED))
	facts = {(fact["field"], fact["subject"]): fact for fact in report["facts"]}
	surname = facts["Person.Name.Surname", CLIENT]
	assert (surname["value"], surname["holder"], surname["writable"], "partition" in surname) == ("Ngata", "Crm", False, False)
	risk = facts["Person.Investor.RiskTolerance", CLIENT]
	assert (risk["value"], risk["holder"], risk["partition"], risk["version"]) == ("Medium", "AdviserApp", PARTITION, 1)
	confirmed = facts["IdentityCheck.Confirmed", "IdentityCheck_C41"]
	assert (confirmed["value"], confirmed["holder"], confirmed["version"]) == (True, "AdviserApp", 5)
	assert (report["gaps"], report["offAuthority"]) == ([], [])


def testAClientTheStoreHoldsNothingAboutHasOnlyTheirCrmFacts() -> None:
	report = run(operator(newStore()).report("ClientPage", SEED))
	assert {fact["field"] for fact in report["facts"]} == set(CRM_FIELDS)
	assert {item["field"]: item["statuses"] for item in report["coverage"] if item["field"] == "Person.Investor.RiskTolerance"} == {
		"Person.Investor.RiskTolerance": ["empty"]}


def testAKeyedFieldHasASupplierInEachHolder() -> None:
	plan = run(operator(newStore()).plan("ClientPhones", SEED))
	field = "Person.Phones.Number"
	assert (plan["holders"][field], plan["keyedHolders"], plan["writable"][field]) == ("AdviserApp", {field: {"Phones[Mobile].Number": "Crm"}}, True)
	assert plan["fields"][field] == ["contact", "store:Client"]


def testAKeyedFieldsFactsComeFromEachHolder() -> None:
	store = seeded()
	store.append(USER, PARTITION, {"requestId": "home", "observations": batch(f"{CLIENT}.Phones[Home].Number 095550102", {CLIENT: "Person"}, ontology=FINANCE)})
	report = run(operator(store).report("ClientPhones", SEED))
	facts = {fact["value"]: fact for fact in report["facts"]}
	mobile, home = facts["0215550101"], facts["095550102"]
	assert (mobile["holder"], mobile["writable"], "version" in mobile) == ("Crm", False, False)
	assert (home["holder"], home["writable"], home["partition"], home["version"]) == ("AdviserApp", True, PARTITION, 6)
	assert report["offAuthority"] == []


def testAKeyedFieldTheStoreHoldsNothingOfStillHasTheSystemsElements() -> None:
	report = run(operator(newStore()).report("ClientPhones", SEED))
	assert [(fact["value"], fact["holder"]) for fact in report["facts"]] == [("0215550101", "Crm")]
	assert [item["statuses"] for item in report["coverage"]] == [["supplied"]]


@pytest.mark.parametrize("remote", [False, True])
def testSystemAndStorePageTheSamePopulationIndependently(remote):
	from types import SimpleNamespace
	from onto import Source, loadBinding, loadMapping, loadOntology
	from onto.handles import sourceQualifiedHandle
	from onto.integrations.hexa import HexaMappingOperator, ListPage, ViewRead, ViewDocument
	from onto.integrations.hexa.sessions import Session, SessionViewOperator
	from onto.ontology import ViewInput
	from onto.store import StoreOperator
	from tests.helpers import specExample
	from tests.sessions import CONTACT, EXCHANGE_MAPPING, REFERENTIAL
	from tests.store import authorize

	crm = loadOntology([Source("crm.onto", specExample("spec-09-sessions") + """
Check
  Id Text {key}
  Client Contact
  Passed Boolean
""")])
	mapping = loadMapping(crm, FINANCE, Source("crm.map", specExample("spec-09-sessions", 1) + """
Check -> IdentityCheck
  Person <- Client
  Confirmed <- Passed
"""))
	binding = loadBinding(crm, Source("crm.bind", """@binding Crm format=json
Contact <- $ {id=id}
  Id <- id
Check <- checks[*] {id=id}
  Id <- id
  Client <- ref(Contact, client)
  Passed <- passed
"""))
	ops = StoreOperator([FINANCE], [mapping, EXCHANGE_MAPPING], [REFERENTIAL])
	bundle = ops.bundle(ops.load([Source("app.store", specExample("spec-09-sessions", 2))]))
	store = ObservationStore(bundle, FINANCE, authorize)
	local = sourceQualifiedHandle("Finance/IdentityCheck", SCOPE, "IdentityCheck", "local")
	store.append(USER, PARTITION, {"requestId": "local", "observations": batch(
		f"{local}:IdentityCheck\n  Person {CLIENT}\n  Confirmed false", {CLIENT: "Person"})})
	rows = [{"id": str(i), "client": CONTACT["id"], "passed": True} for i in range(12)]
	calls = []
	access = SimpleNamespace(rootHandle=lambda key, value, kind: CLIENT,
		noticeRecords=lambda event: [{"type": "Crm/Check", "key": event["checkId"]}],
		fetch=lambda step, value: calls.append(step) or ViewDocument({**CONTACT, "checks": rows}, "crm:checks"),
		storeRead=lambda body: store.stateMany(USER, body))
	def send(request, context):
		page = request["query"]["page"]
		assert request["query"]["size"] == 10
		calls.append(page)
		return {"status": 200, "data": {**CONTACT, "checks": rows[page * 10:][:10]}}
	options = {"request": {"path": "/contacts/{contactId}", "query": {"page": "{n}", "size": "{limit}"}},
		"parameters": {"n": ListPage("number"), "limit": ListPage("size")}} if remote else {}
	item = Session(SessionViewOperator(HexaMappingOperator(crm, FINANCE), mapping,
		{"contact": ViewRead(ViewInput("contactId", "Crm/Contact", "Id"), [binding], **options)}, access, bundle, SCOPE,
		operations={"RequestSend": send}))
	field = "IdentityCheck.Confirmed"
	if remote:
		plan = run(item.operator.plan("ClientPage", SEED, [field]))
		assert plan["steps"][0]["query"] == {"page": 0, "size": 10}
	first = run(item.open("ClientPage", SEED, [field]))
	assert first["fields"][field] == ["contact", "store:Client"]
	assert len(first["facts"]) == 11
	assert [f["subject"] for f in first["facts"] if f["writable"]] == [local]
	last = run(item.more("checks", first["pages"]["checks"]["contact"]))
	assert len(last["facts"]) == 13 and not last["pages"] and calls == ([0, 1] if remote else ["contact"])
	run(item.notice({"checkId": "11"}))
	assert calls == ([0, 1, 1] if remote else ["contact", "contact"]) and len(item.report["facts"]) == 13


def testStoreReadsPageTheirPopulations() -> None:
	report = run(operator(seeded(12)).report("ClientPage", SEED, ["IdentityCheck.Confirmed"]))
	assert len([fact for fact in report["facts"] if fact["field"] == "IdentityCheck.Confirmed"]) == 10
	assert list(report["pages"]) == ["checks"]


def testMoreReadsOnlyTheNextStorePageAndKeepsEarlierFacts():
	store = seeded(22)
	item = opened(store)
	first = item.report
	def checks(report):
		return {f["subject"] for f in report["facts"] if f["field"] == "IdentityCheck.Confirmed"}
	def cursor(report):
		return report["pages"]["checks"]["store:Client"]
	assert len(checks(first)) == 10
	# A concurrent append should not enter the held snapshot.
	store.append(USER, PARTITION, {"requestId": "late", "observations": batch(
		f"IdentityCheck_Late:IdentityCheck\n  Person {CLIENT}\n  Confirmed false", {CLIENT: "Person"})})
	second = run(item.more("checks", cursor(first)))
	assert checks(first) < checks(second) and len(checks(second)) == 20
	last = run(item.more("checks", cursor(second)))
	assert checks(second) < checks(last) and len(checks(last)) == 22
	assert "IdentityCheck_Late" not in checks(last) and not last["pages"]
	assert len(checks(first)) == 10
	assert [f for f in last["facts"] if f["holder"] == "Crm"] == [f for f in first["facts"] if f["holder"] == "Crm"]
	assert len([c for c in last["calls"] if c.get("partition") == PARTITION]) == 3


def testNoticesRefreshOnlyAffectedReadsAndAllHeldPages():
	store = seeded(12)
	item = session(store)
	access = item.operator.access
	calls, fetch, read = [], access.fetch, access.storeRead
	access.fetch = lambda step, value: calls.append(step) or fetch(step, value)
	access.storeRead = lambda body: calls.append("store") or read(body)
	first = run(item.open("ClientPage", SEED))
	run(item.more("checks", first["pages"]["checks"]["store:Client"]))
	calls.clear()
	run(item.notice({"records": [{"type": "Crm/Contact", "key": "other"}]}))
	assert calls == []
	run(item.notice({"records": [{"type": "Crm/Contact", "key": "c-21"}]}))
	assert calls == ["contact"]
	store.append(USER, PARTITION, {"requestId": "late", "observations": batch(
		f"IdentityCheck_Late:IdentityCheck\n  Person {CLIENT}\n  Confirmed false", {CLIENT: "Person"})})
	report = run(item.notice({"partitions": [PARTITION]}))
	assert calls == ["contact", "store", "store"]
	assert len([f for f in report["facts"] if f["field"] == "IdentityCheck.Confirmed"]) == 13


def testMoreCannotCrossAPurge():
	store = seeded(11)
	item = opened(store)
	cursor = item.report["pages"]["checks"]["store:Client"]
	store.purge(USER, PARTITION, {"generation": 1, "reason": "retention"})
	store.append(USER, PARTITION, {"generation": 2, "requestId": "new",
		"observations": batch(f"{CLIENT}.Investor.RiskTolerance High", {CLIENT: "Person"})})
	assert run(item.more("checks", cursor))["gaps"][-1]["reason"] == "Store.purged"


# -----------------------------------------------------------------------------
#
# CHANGES
#
# -----------------------------------------------------------------------------


def testAStoreHeldChangeAppendsAtItsVersion() -> None:
	store = seeded()
	item = opened(store)
	result = asyncio.run(item.change({"claims": [{"s": CLIENT, "p": "Investor.RiskTolerance", "v": "High", "version": 1}]}))
	assert [(fact["value"], fact["version"]) for fact in item.report["facts"] if fact["field"] == "Person.Investor.RiskTolerance"] == [("High", 6)]
	assert result["statements"] == [{"s": CLIENT, "p": "Investor.RiskTolerance", "result": "applied", "partition": PARTITION}]
	claims = store.state(USER, PARTITION, {"select": [{"s": CLIENT}]})["observations"]["claims"]
	assert [claim["v"] for claim in claims if claim.get("p") == "Investor.RiskTolerance"] == ["High"]


def testSessionChangesAreBoundToTheGenerationRead():
	store = seeded()
	stale = opened(store)
	store.purge(USER, PARTITION, {"generation": 1, "reason": "retention"})
	store.append(USER, PARTITION, {"generation": 2, "requestId": "risk",
		"observations": batch(f"{CLIENT}.Investor.RiskTolerance Medium", {CLIENT: "Person"})})
	edit = {"claims": [{"s": CLIENT, "p": "Investor.RiskTolerance", "v": "High", "version": 1}]}
	assert asyncio.run(stale.change(edit))["statements"][0]["reason"] == "purged"
	assert changed(store, edit)["statements"][0]["result"] == "applied"


def testAStaleVersionConflicts() -> None:
	result = changed(seeded(), {"claims": [{"s": CLIENT, "p": "Investor.RiskTolerance", "v": "High", "version": 0}]})
	statement, = result["statements"]
	assert (statement["result"], statement["moved"]) == ("conflict", [{"s": CLIENT, "p": "Investor.RiskTolerance", "version": 1, "v": "Medium"}])


def testASystemHeldSlotIsReadOnly() -> None:
	result = changed(seeded(), {"claims": [{"s": CLIENT, "p": "Name.Surname", "v": "Ngāta", "was": "Ngata"}]})
	assert [statement["result"] for statement in result["statements"]] == ["readonly"]


def testANewMemberIsHomedByItsLinks() -> None:
	store = seeded()
	new = "IdentityCheck_N1"
	result = changed(store, {"instances": {new: {"type": "Finance/IdentityCheck"}}, "claims": [
		{"s": new, "exists": True, "version": 0}, {"s": new, "p": "Person", "v": {"ref": CLIENT}, "version": 0},
		{"s": new, "p": "Confirmed", "v": True, "version": 0}]})
	assert [(statement["result"], statement["partition"]) for statement in result["statements"]] == [("applied", PARTITION)] * 3
	assert store.partition("adviser-app", PARTITION).members[new] == "checks"


def testANewHandleHasTheStoresOrigin() -> None:
	item = session(newStore())
	handle = item.newHandle("Finance/Person")
	assert handle.startswith("Person_adviser_2Dapp_2FPerson_2F") and handle != item.newHandle("Finance/Person")
	assert originOf(item.operator.bundle, handle, "Finance/Person", SCOPE) == ORIGIN_STORE


def testATypeNoKindReachesIsUnhomed() -> None:
	result = changed(seeded(), {"instances": {"Account_A1": {"type": "Finance/Account"}},
		"claims": [{"s": "Account_A1", "p": "Number", "v": "12-3456", "version": 0}]})
	assert [statement["result"] for statement in result["statements"]] == ["unhomed"]



def testARetriedAppendWhoseAnswerWasLostAppliesOnce() -> None:
	store = seeded()
	item, requests = opened(store), []

	def lost(partition: str, body: dict) -> dict:
		requests.append(body["requestId"])
		answer = store.append(USER, partition, body)
		if len(requests) == 1:
			raise OSError("answer lost")
		return answer

	item.operator.access.storeAppend = lost
	statement, = asyncio.run(item.change({"claims": [{"s": CLIENT, "p": "Investor.RiskTolerance", "v": "High", "version": 1}]}))["statements"]
	assert (statement["result"], len(requests), len(set(requests))) == ("applied", 2, 1)
	log = store.log(USER, PARTITION)["entries"]
	assert len([entry for entry in log if entry.get("p") == "Investor.RiskTolerance"]) == 2


@pytest.mark.parametrize("failures, outcome", [(1, "applied"), (2, "uncertain")])
def testAnUnansweredAppendIsRetriedOnceWithItsRequestId(failures: int, outcome: str) -> None:
	store = seeded()
	item, requests = opened(store), []

	def flaky(partition: str, body: dict) -> dict:
		requests.append(body["requestId"])
		if len(requests) <= failures:
			raise OSError("no answer")
		return store.append(USER, partition, body)

	item.operator.access.storeAppend = flaky
	statement, = asyncio.run(item.change({"claims": [{"s": CLIENT, "p": "Investor.RiskTolerance", "v": "High", "version": 1}]}))["statements"]
	assert (statement["result"], len(requests), len(set(requests))) == (outcome, 2, 1)
	assert statement.get("requestId", requests[0]) == requests[0]


# -----------------------------------------------------------------------------
#
# BUNDLES
#
# -----------------------------------------------------------------------------


def testDirectSourceUpdateRefreshesContactButKeepsStorePages():
	from onto.integrations.hexa import Operation, ViewRead
	from onto.integrations.hexa.sessions import Session
	from tests.sessions import BINDING, CONTACT

	host = operator(seeded(12))
	current, calls = dict(CONTACT), []
	def send(request, context):
		calls.append(request["method"])
		if request["method"] == "PUT":
			current.update(request["body"])
		return {"status": 200, "data": dict(current)}
	read = ViewRead(host.reads["contact"].input, [BINDING], request={"path": "/contacts/{contactId}"})
	edit = Operation("update", "Crm/Contact", [BINDING], {"method": "PUT", "path": "/contacts/{Id}", "body": "{body}"}, read="contact")
	item = Session(type(host)(host.mapper, host.mapping, {"contact": read}, host.access, host.bundle, host.scope,
		operations={"RequestSend": send}, writes={"edit": edit}))
	first = run(item.open("ClientPage", SEED))
	run(item.more("checks", first["pages"]["checks"]["store:Client"]))
	change = {"effect": "update", "type": "Crm/Contact", "subject": {"handle": "Contact_c_2D21"},
		"changes": [{"p": "FamilyName", "was": CONTACT["familyName"], "v": "Jones"}]}
	assert run(item.changeSource(change, dryRun=True))["operations"][0]["status"] == "planned"
	assert calls == ["GET", "GET"]
	assert run(item.changeSource(change))["operations"][0]["status"] == "applied"
	assert calls == ["GET", "GET", "GET", "PUT", "GET", "GET"]
	assert [f["value"] for f in item.report["facts"] if f["field"] == CRM_FIELDS[0]] == ["Jones"]
	assert len([f for f in item.report["facts"] if f["field"] == STORE_FIELDS[1]]) == 12


def testASessionBundleCarriesTheStoreAndPageHints() -> None:
	bundle = sessionBundle(operator(newStore()))
	assert (bundle["format"], bundle["store"]["store"]) == ("onto.view-bundle/3", "AdviserApp")
	assert bundle["views"]["ClientPage"]["pages"] == {"checks": 10} and "pages" not in bundle["views"]["ClientPhones"]
	assert bundle["target"]["types"]["Finance/Person"]["attrs"]["Age"]["derived"] is True
	assert "derived" not in bundle["target"]["types"]["Finance/Person"]["attrs"]["DateOfBirth"]


def testSessionBundleRetainsDirectWritesAlongsideTheStore():
	from onto.integrations.hexa import Operation

	host = operator(newStore())
	remove = Operation("delete", "Crm/Contact", [], {"method": "DELETE", "path": "/contacts/{Id}"}, read="contact")
	writable = type(host)(host.mapper, host.mapping, host.reads, host.access, host.bundle, host.scope, writes={"remove": remove})
	bundle = sessionBundle(writable)
	assert bundle["store"] == host.bundle
	assert bundle["operations"][0]["name"] == "remove"


# EOF
