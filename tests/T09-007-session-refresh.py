"""Module: session refresh tests — the pages, notices and created records of a view whose system record lists its
children (spec-09 "Population pages", "Notices"). The JavaScript sessions replay these cases (conformance)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("hexa.shapes")

from onto import Source, loadBinding, loadMapping, loadOntology  # noqa: E402
from onto.integrations.hexa import HexaMappingOperator, Operation, ViewRead  # noqa: E402
from onto.integrations.hexa.sessions import Session, SessionViewOperator  # noqa: E402
from onto.ontology import ViewInput  # noqa: E402
from onto.store import StoreOperator  # noqa: E402
from onto.store.runtime import ObservationStore  # noqa: E402

from tests.helpers import specExample  # noqa: E402
from tests.sessions import CLIENT, CONTACT, EXCHANGE_MAPPING, FINANCE, PARTITION, REFERENTIAL, SEED, newStore, operator  # noqa: E402
from tests.store import SCOPE, USER, authorize  # noqa: E402

# -----------------------------------------------------------------------------
#
# FIXTURES
#
# -----------------------------------------------------------------------------


CONFIRMED = "IdentityCheck.Confirmed"
CRM = loadOntology([Source("crm.onto", specExample("spec-09-sessions").replace("  Id Text {key}", "  Id Text {key}\n  * Checks Check\n  Latest Check", 1) + """
Check
  Id Text {key}
  Client Contact
  Passed Boolean
""")])
MAPPING = loadMapping(CRM, FINANCE, Source("crm.map", specExample("spec-09-sessions", 1) + """
Check -> IdentityCheck
  Person <- Client
  Confirmed <- Passed
"""))
# NOTE: The contact refers to its checks, in a collection and alone, beside the rows that describe them.
CONTACT_BINDING = loadBinding(CRM, Source("contact.bind", """@binding Crm format=json
Contact <- $ {id=id}
  Id <- id
  Checks <- ref(Check, checks[*].id)
  Latest <- ref(Check, latest)
Check <- checks[*] {id=id}
  Id <- id
  Client <- ref(Contact, client)
  Passed <- passed
"""))
CHECK_BINDING = loadBinding(CRM, Source("check.bind", """@binding Crm format=json
Check <- $ {id=id}
  Id <- id
  Passed <- passed
"""))


def checks(count: int) -> tuple[Session, list[str]]:
	"""A session over a contact with `count` checks, and the methods of the requests it sends."""
	ops = StoreOperator([FINANCE], [MAPPING, EXCHANGE_MAPPING], [REFERENTIAL])
	bundle = ops.bundle(ops.load([Source("app.store", specExample("spec-09-sessions", 2))]))
	store = ObservationStore(bundle, FINANCE, authorize)
	rows = [{"id": str(index), "client": CONTACT["id"], "passed": True} for index in range(count)]
	calls: list[str] = []

	def send(request, context):
		calls.append(request["method"])
		if request["method"] == "POST":
			rows.append({"id": "new", "client": CONTACT["id"], "passed": False})
			return {"status": 201, "data": dict(rows[-1])}
		return {"status": 200, "data": {**CONTACT, "checks": [dict(row) for row in rows], "latest": rows[-1]["id"]}}

	access = SimpleNamespace(rootHandle=lambda key, value, kind: CLIENT, storeRead=lambda body: store.stateMany(USER, body))
	reads = {"contact": ViewRead(ViewInput("contactId", "Crm/Contact", "Id"), [CONTACT_BINDING], request={"path": "/contacts/{contactId}"})}
	writes = {"add": Operation("create", "Crm/Check", [CHECK_BINDING], {"method": "POST", "path": "/checks", "body": "{body}"}, response=[CHECK_BINDING])}
	return Session(SessionViewOperator(HexaMappingOperator(CRM, FINANCE), MAPPING, reads, access, bundle, SCOPE,
		operations={"RequestSend": send}, writes=writes)), calls


# -----------------------------------------------------------------------------
#
# TESTS
#
# -----------------------------------------------------------------------------


def testALocalPageLeavesOutReferencesToTheRowsItHides() -> None:
	item, calls = checks(12)
	first = asyncio.run(item.open("ClientPage", SEED, [CONFIRMED]))
	assert (len(first["facts"]), first["gaps"]) == (10, [])
	last = asyncio.run(item.more("checks", first["pages"]["checks"]["contact"]))
	assert (len(last["facts"]), last["gaps"], last["pages"], calls) == (12, [], {}, ["GET"])


def testACreatedRecordRefreshesTheReadsThatCanHoldIt() -> None:
	item, calls = checks(2)
	asyncio.run(item.open("ClientPage", SEED, [CONFIRMED]))
	change = {"effect": "create", "operation": "add", "type": "Crm/Check", "changes": [{"p": "Passed", "v": False}]}
	assert asyncio.run(item.changeSource(change))["operations"][0]["status"] == "applied"
	assert calls == ["GET", "POST", "GET"]
	assert [fact["value"] for fact in item.report["facts"]] == [True, True, False]


def testOnlyANoticeOfACreatedRecordConcernsReadsThatDoNotHoldIt() -> None:
	item, calls = checks(2)
	asyncio.run(item.open("ClientPage", SEED, [CONFIRMED]))
	asyncio.run(item.notice({"records": [{"type": "Crm/Check", "key": "other"}]}))
	asyncio.run(item.notice({"records": [{"type": "Crm/Other", "key": "other", "created": True}]}))
	assert calls == ["GET"]
	asyncio.run(item.notice({"records": [{"type": "Crm/Check", "key": "other", "created": True}]}))
	assert calls == ["GET", "GET"]


@pytest.mark.parametrize("failing,notice", [
	("storeRead", {"records": [{"type": "Crm/Contact", "key": "c-21"}]}),
	("fetch", {"partitions": [PARTITION]}),
])
def testARefreshRetriesReadsThatFailed(failing: str, notice: dict) -> None:
	host = operator(newStore())
	answer, down = getattr(host.access, failing), [True]

	def flaky(*arguments):
		if not down[0]:
			return answer(*arguments)
		if failing == "fetch":
			raise RuntimeError("503")
		return {"results": [{"error": "unavailable", "status": 503} for _ in arguments[0]["reads"]]}

	setattr(host.access, failing, flaky)
	item = Session(host)
	assert asyncio.run(item.open("ClientPage", SEED))["gaps"]
	down[0] = False
	assert asyncio.run(item.notice(notice))["gaps"] == []


def testANoticeBeforeAViewIsOpenedConcernsNothing() -> None:
	assert asyncio.run(Session(operator(newStore())).notice({"records": [{"type": "Crm/Contact", "key": "c-21"}]})) is None


def testAViewThatCannotBeOpenedLeavesTheOpenedOneInPlace() -> None:
	item, calls = checks(2)
	asyncio.run(item.open("ClientPage", SEED, [CONFIRMED]))
	with pytest.raises(ValueError, match="unknown view field"):
		asyncio.run(item.open("ClientPage", SEED, ["IdentityCheck.Missing"]))
	report = asyncio.run(item.notice({"records": [{"type": "Crm/Contact", "key": "c-21"}]}))
	assert (list(report["fields"]), calls) == ([CONFIRMED], ["GET", "GET"])


# EOF
