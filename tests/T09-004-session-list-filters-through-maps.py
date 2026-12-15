"""Module: list filters through value maps — spec-09 "Key queries": a field filled through a value map that is not one-to-one
filters by the source values each target value stands for, its map line and literal lines conditioned on the source
attribute together (DEC0039)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

pytest.importorskip("hexa.shapes")

from onto import Source, loadBinding, loadMapping, loadOntology  # noqa: E402
from onto.handles import sourceQualifiedHandle  # noqa: E402
from onto.integrations.hexa import ListFilter, ListPage, ListRead, ViewDocument, ViewRead  # noqa: E402
from onto.integrations.hexa.operations import HexaMappingOperator  # noqa: E402
from onto.integrations.hexa.sessions import SessionViewOperator, sessionBundle  # noqa: E402
from onto.ontology import ViewInput  # noqa: E402
from onto.store import StoreOperator  # noqa: E402
from onto.store.runtime import ObservationStore  # noqa: E402

from tests.helpers import specExample  # noqa: E402
from tests.sessions import VIEWS  # noqa: E402
from tests.store import EXTRA, SCOPE, USER, authorize, financeText  # noqa: E402

# -----------------------------------------------------------------------------
#
# FIXTURES
#
# -----------------------------------------------------------------------------


# NOTE: Spec-09's CRM, whose contacts are on a plan: several plans give one risk tolerance, a private plan gives one by
# a literal line, and a closed plan gives none.
CRM = loadOntology([Source("crm.onto", specExample("spec-09-sessions", 0).replace("  Id Text {key}", "  Id Text {key}\n  Plan Plan\n  Risk Risk", 1)
	+ "\nPlan = Starter|Basic|Standard|Premium|Private|Closed -- A contact's plan\nRisk = Low|Medium|High -- The risk a contact takes\n")])
TOLERANCE = "Person.Investor.RiskTolerance"
PLANS = """
@view ClientPlans(contactIds: * CRM/Contact.Id) {page=25, max=100} -- Clients, by their risk tolerance
  clients: Person
  clients.Name.Surname
  clients.Investor.RiskTolerance
"""
FINANCE = loadOntology([Source("finance.onto", financeText(EXTRA).replace("@use Dimensions as D\n", "@use Dimensions as D\n@use Crm as CRM\n", 1)
	+ "\n" + VIEWS + PLANS)], [CRM])
TOLERANCES = """
@map Tolerance Plan -> D/RiskTolerance
  Starter broader Low
  Basic broader Low
  Standard exact Medium
  Premium exact High
"""
LINES = """
  [Investor] {when=Plan}
  Investor.RiskTolerance <- Tolerance(Plan) {when=Plan:Starter|Basic|Standard|Premium}
  Investor.RiskTolerance <- "High" {when=Plan:Private}
"""
STORE = """@store AdviserApp rev=2026-11-26 edit=edit:adviser-app
@use Finance as F
@system Crm -> Finance

@partition Client(client: F/Person) {archived=P7Y}
"""
ROW = """
  Id <- id
  BirthDate <- birthDate
  FamilyName <- familyName
  GivenNames <- givenNames
  Plan <- plan
  Risk <- risk
"""
LIST_BINDING = loadBinding(CRM, Source("contacts.bind", "@binding Crm format=json\nContact <- rows[*] {id=id}" + ROW))
CONTACT_BINDING = loadBinding(CRM, Source("contact.bind", "@binding Crm format=json\nContact <- $ {id=id}" + ROW))
CONTACTS = [{"id": f"c-{index}", "familyName": plan, "givenNames": "A", "birthDate": "1980-01-01", "plan": plan, "risk": risk}
	for index, (plan, risk) in enumerate([("Starter", "Low"), ("Basic", "Low"), ("Standard", "Medium"), ("Premium", "High"), ("Private", "High"),
		("Closed", "Medium")], 1)]
PAGES = {"page": ListPage("number"), "size": ListPage("size")}
BOTH = ListRead("Crm/Contact", [LIST_BINDING], request={"method": "POST", "path": "/contacts/search",
	"body": {"plan": "{plan}", "plans": "{plans}", "risks": "{risks}", "surnames": "{surnames}", "page": "{page}", "pageSize": "{size}"}},
	parameters={"plan": ListFilter("Plan", "eq"), "plans": ListFilter("Plan", "in"), "risks": ListFilter("Risk", "in"),
		"surnames": ListFilter("FamilyName", "in"), **PAGES}, total="count")
ONE = ListRead(BOTH.rows, BOTH.bindings, {**BOTH.request, "body": {key: value for key, value in BOTH.request["body"].items() if key not in ("plans", "risks", "surnames")}},
	{"plan": ListFilter("Plan", "eq"), **PAGES}, total="count")


def mapping(lines: str = LINES, maps: str = TOLERANCES, ontologies=None):
	text = specExample("spec-09-sessions", 1).replace("@mapping Crm -> Finance\n", "@mapping Crm -> Finance\n@use Dimensions as D\n" + maps, 1)
	return loadMapping(CRM, FINANCE, Source("crm-finance.map", text.replace("  Name.Surname <- FamilyName", "  Name.Surname <- FamilyName" + lines.rstrip("\n"), 1)),
		ontologies=ontologies)


def lister(read: ListRead = BOTH, lines: str = LINES, maps: str = TOLERANCES, *, ontologies=None):
	"""A session operator over a contact search filtering by plan, recording the requests it sends."""
	crmFinance = mapping(lines, maps, ontologies)
	store = StoreOperator([FINANCE], [crmFinance], [])
	observations, requests = ObservationStore(store.bundle(store.load([Source("adviser-app.store", STORE)])), FINANCE, authorize), []

	def send(request, context=None):
		requests.append(request)
		body = request.get("body", {})
		rows = [row for row in CONTACTS if body.get("plan") in (None, row["plan"]) and row["plan"] in body.get("plans", [row["plan"]])
			and row["risk"] in body.get("risks", [row["risk"]])]
		return {"status": 200, "data": {"rows": rows, "count": len(rows)}}

	access = SimpleNamespace(rootHandle=lambda key, value, kind: sourceQualifiedHandle(kind, "Crm", "Contact", value),
		fetch=lambda step, value: ViewDocument(next(row for row in CONTACTS if row["id"] == value), f"crm:contacts/{value}"),
		storeRead=lambda body: observations.stateMany(USER, body), storeAppend=lambda partition, body: observations.append(USER, partition, body))
	operator = SessionViewOperator(HexaMappingOperator(CRM, FINANCE, ontologies=ontologies), crmFinance,
		{"contact": ViewRead(ViewInput("contactId", "Crm/Contact", "Id"), [CONTACT_BINDING])}, access, observations.bundle, SCOPE,
		operations={"RequestSend": send}, lists={"search": read})
	return operator, requests


def report(operator, query: dict) -> dict:
	return json.loads(json.dumps(asyncio.run(operator.report("ClientPlans", {"contactIds": query}))))


def keys(result: dict) -> list[str]:
	return [row["key"] for row in result["rows"]]


# -----------------------------------------------------------------------------
#
# TESTS
#
# -----------------------------------------------------------------------------


def testATargetValueStandsForEverySourceValueGivingIt() -> None:
	operator, _ = lister()
	values = {"Low": ["Starter", "Basic"], "Medium": ["Standard"], "High": ["Premium", "Private"]}
	# NOTE: A query's `eq` takes the list read's `in`, since a target value may stand for several source values.
	assert operator.listQueries["ClientPlans"]["filters"][TOLERANCE] == {"in": {"parameter": "plans", "values": values},
		"eq": {"parameter": "plans", "values": values}}
	assert sessionBundle(operator)["views"]["ClientPlans"]["list"]["filters"][TOLERANCE]["eq"]["values"] == values


def testAnEqualityFiltersByTheValuesSourceValues() -> None:
	operator, requests = lister()
	result = report(operator, {"filter": {"field": TOLERANCE, "eq": "High"}})
	assert requests[-1]["body"]["plans"] == ["Premium", "Private"] and "plan" not in requests[-1]["body"]
	assert keys(result) == ["c-4", "c-5"]
	assert {fact["value"] for fact in result["facts"] if fact["field"] == TOLERANCE} == {"High"}


def testAMembershipFiltersByAllTheirSourceValues() -> None:
	operator, requests = lister()
	assert keys(report(operator, {"filter": {"field": TOLERANCE, "in": ["Low", "Medium"]}})) == ["c-1", "c-2", "c-3"]
	assert requests[-1]["body"]["plans"] == ["Starter", "Basic", "Standard"]


def testMappedPredicatesIntersectAfterReversal() -> None:
	operator, requests = lister()
	predicates = [{"field": TOLERANCE, "eq": "Medium"}, {"field": TOLERANCE, "in": ["Low", "Medium"]}]
	for ordered in (predicates, predicates[::-1]):
		assert keys(report(operator, {"filter": {"and": ordered}})) == ["c-3"]
		assert requests[-1]["body"]["plans"] == ["Standard"]
	requests.clear()
	assert not keys(report(operator, {"filter": {"and": [predicates[0], {"field": TOLERANCE, "eq": "Low"}]}}))
	assert not requests


def testAnEqualityOnlyListReadTakesTheValuesWithOneSourceValue() -> None:
	operator, requests = lister(ONE)
	assert operator.listQueries["ClientPlans"]["filters"][TOLERANCE] == {"eq": {"parameter": "plan", "values": {"Medium": "Standard"}}}
	assert keys(report(operator, {"filter": {"field": TOLERANCE, "eq": "Medium"}})) == ["c-3"]
	assert requests[-1]["body"]["plan"] == "Standard"
	with pytest.raises(ValueError, match="Session.Unfilterable: Person.Investor.RiskTolerance has no source value"):
		report(operator, {"filter": {"field": TOLERANCE, "eq": "Low"}})
	with pytest.raises(ValueError, match="Session.Unfilterable"):
		report(operator, {"filter": {"field": TOLERANCE, "in": ["Medium"]}})


@pytest.mark.parametrize(("read", "admitted"), [(ONE, "Starter|Basic"), (BOTH, "Closed")], ids=["eq-only", "no-source-values"])
def testUnusableMappedFiltersAreNotAdvertised(read: ListRead, admitted: str) -> None:
	lines = f"\n  [Investor] {{when=Plan}}\n  Investor.RiskTolerance <- Tolerance(Plan) {{when=Plan:{admitted}}}\n"
	operator, requests = lister(read, lines=lines)
	with pytest.raises(ValueError, match="Session.Unfilterable: .* cannot filter .* by eq"):
		report(operator, {"filter": {"field": TOLERANCE, "eq": "Low"}})
	assert TOLERANCE not in sessionBundle(operator)["views"]["ClientPlans"]["list"]["filters"]
	assert requests == []


def testAnImportedValueMapUsesTheSameTableForFilteringAndMapping() -> None:
	plans = loadOntology([Source("plans.onto", "@ontology Plans\nPlan = Starter|Basic|Standard|Premium|Private|Closed\nRisk = Low|Medium|High\n"
		+ TOLERANCES.replace("D/RiskTolerance", "Risk"))])
	operator, requests = lister(lines=LINES.replace("Tolerance(Plan)", "P/Tolerance(Plan)"), maps="@use Plans as P\n", ontologies=[plans])
	result = report(operator, {"filter": {"field": TOLERANCE, "eq": "Low"}})
	assert requests[-1]["body"]["plans"] == ["Starter", "Basic"]
	assert keys(result) == ["c-1", "c-2"]
	assert {fact["value"] for fact in result["facts"] if fact["field"] == TOLERANCE} == {"Low"}


def testAOneToOneMapKeepsOneSourceValueEach() -> None:
	maps = "\n@map Tolerance Plan -> D/RiskTolerance\n  Starter exact Low\n  Standard exact Medium\n  Premium exact High\n"
	operator, requests = lister(lines="\n  [Investor] {when=Plan}\n  Investor.RiskTolerance <- Tolerance(Plan)\n", maps=maps)
	values = {"Low": "Starter", "Medium": "Standard", "High": "Premium"}
	assert operator.listQueries["ClientPlans"]["filters"][TOLERANCE] == {"eq": {"parameter": "plan", "values": values},
		"in": {"parameter": "plans", "values": values}}
	report(operator, {"filter": {"field": TOLERANCE, "eq": "High"}})
	assert requests[-1]["body"]["plan"] == "Premium"


def testCrossAttributeLiteralOverrideDoesNotFilter() -> None:
	lines = "\n  [Investor] {when=Plan}\n  Investor.RiskTolerance <- Tolerance(Plan)\n  Investor.RiskTolerance <- \"High\" {when=FamilyName:Ngata}\n"
	operator, requests = lister(lines=lines)
	assert TOLERANCE not in operator.listQueries["ClientPlans"]["filters"]
	with pytest.raises(ValueError, match="Session.Unfilterable"):
		report(operator, {"filter": {"field": TOLERANCE, "eq": "High"}})
	assert requests == []


def testConditionalMapRestrictsTheOtherAttributeBeforePaging() -> None:
	operator, _ = lister(lines="\n  [Investor] {when=Plan}\n  Investor.RiskTolerance <- Tolerance(Plan) {when=FamilyName:Ngata}\n")
	high = {"field": TOLERANCE, "eq": "High"}
	for names, empty in [(["Ngata", "Smith"], False), (["Smith"], True)]:
		result = operator.compileQuery("ClientPlans", {"filter": {"and": [high, {"field": "Person.Name.Surname", "in": names}]}})
		assert bool(result.get("empty")) == empty
		assert result["parameters"]["surnames"] == ([] if empty else ["Ngata"])


def testAPlainLineWithLiteralsFiltersThroughItsAttributesVocabulary() -> None:
	# NOTE: The value passes unchanged but where a literal line's condition lists it: a medium risk is taken for high.
	operator, requests = lister(lines="\n  [Investor] {when=Risk}\n  Investor.RiskTolerance <- Risk\n"
		"  Investor.RiskTolerance <- \"High\" {when=Risk:Medium}\n")
	assert operator.listQueries["ClientPlans"]["filters"][TOLERANCE]["in"] == {"parameter": "risks", "values": {"Low": ["Low"], "High": ["Medium", "High"]}}
	assert keys(report(operator, {"filter": {"field": TOLERANCE, "eq": "High"}})) == ["c-3", "c-4", "c-5", "c-6"]
	assert requests[-1]["body"]["risks"] == ["Medium", "High"]
	with pytest.raises(ValueError, match="Session.Unfilterable: Person.Investor.RiskTolerance has no source value"):
		report(operator, {"filter": {"field": TOLERANCE, "eq": "Medium"}})


def testLiteralLinesAloneFilterByTheValuesTheirConditionsList() -> None:
	operator, requests = lister(lines="\n  [Investor] {when=Plan}\n  Investor.RiskTolerance <- \"High\" {when=Plan:Premium|Private}\n"
		"  Investor.RiskTolerance <- \"Low\" {when=Plan:Starter|Basic}\n")
	assert operator.listQueries["ClientPlans"]["filters"][TOLERANCE]["in"]["values"] == {"High": ["Premium", "Private"], "Low": ["Starter", "Basic"]}
	assert keys(report(operator, {"filter": {"field": TOLERANCE, "eq": "Low"}})) == ["c-1", "c-2"]
	assert requests[-1]["body"]["plans"] == ["Starter", "Basic"]


def testAnOpenAttributesPlainLineWithALiteralDoesNotFilter() -> None:
	# NOTE: Text has no list of values to take the literal's out of: only an unconditioned line alone passes its value.
	operator, _ = lister(lines=LINES + "  Name.Surname <- \"Unknown\" {when=FamilyName:Closed}\n")
	assert "Person.Name.Surname" not in operator.listQueries["ClientPlans"]["filters"]
	assert "Person.Name.Surname" in lister()[0].listQueries["ClientPlans"]["filters"]


# EOF
