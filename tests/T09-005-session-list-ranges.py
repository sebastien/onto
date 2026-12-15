"""List query bounds and their exact reversal (spec-09 "Key queries", DEC0040), a date-time's by day (DEC0045)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("hexa.shapes")

from onto import Source, loadBinding, loadMapping, loadOntology  # noqa: E402
from onto.integrations.hexa import HexaViewOperator, ListFilter, ListPage, ListRead  # noqa: E402
from onto.integrations.hexa.operations import HexaMappingOperator  # noqa: E402


CRM = loadOntology([Source("crm.onto", """
@ontology Crm card=?
Contract
  1 Id Text {key}
  Due Date
  CapturedAt DateTime
  Ratio Percent {scale=1}
  Term Duration {unit=Year}
  Elapsed Duration {unit=Month}
  Count Integer
  Name Text
""".lstrip())])
APP = loadOntology([Source("app.onto", """
@ontology App card=?
@use Crm as C
Contract
  Due Date
  CapturedAt DateTime
  Rate Percent {scale=100}
  Term Duration {unit=Month}
  Elapsed Duration {unit=Year}
  * Terms Duration {unit=Month}
  Count Integer
  Name Text

@view Contracts(ids: * C/Contract.Id) {page=2}
  contracts: Contract
  contracts.Due
  contracts.CapturedAt
  contracts.Rate
  contracts.Term
  contracts.Elapsed
  contracts.Terms
  contracts.Count
  contracts.Name
""".lstrip())], [CRM])
MAPPING_TEXT = """
@mapping Crm -> App
Contract -> Contract
  Due <- Due
  CapturedAt <- CapturedAt
  Rate <- Ratio
  Term <- Term
  Elapsed <- Elapsed
  Terms <- Term
  Count <- Count
  Name <- Name
""".lstrip()
MAPPING = loadMapping(CRM, APP, Source("contracts.map", MAPPING_TEXT))
BINDING = loadBinding(CRM, Source("contracts.bind", """
@binding Crm format=json
Contract <- rows[*] {id=id}
  Id <- id
  Due <- due
  CapturedAt <- capturedAt
  Ratio <- ratio
  Term <- term
  Elapsed <- elapsed
  Count <- count
  Name <- name
""".lstrip()))


def contracts(*, mapping=MAPPING, absent="omit", rateAbsent=None, extra=None, request=None):
	parameters = {"dueFrom": ListFilter("Due", "gte"), "dueUntil": ListFilter("Due", "lte"),
		"capturedBefore": ListFilter("CapturedAt", "lt"),
		"rateAbove": ListFilter("Ratio", "gt", spelling={"mode": "MoreThan", "value": "{value}"}, absent=rateAbsent),
		"termFrom": ListFilter("Term", "gte"), "elapsedFrom": ListFilter("Elapsed", "gte"), "countAbove": ListFilter("Count", "gt"),
		"page": ListPage("number"), "size": ListPage("size"), **(extra or {})}
	read = ListRead("Crm/Contract", [BINDING],
		{"method": "POST", "path": "/contracts", "body": {"due": {"from": "{dueFrom}", "until": "{dueUntil}"},
			"capturedBefore": "{capturedBefore}", "rate": "{rateAbove}", "term": "{termFrom}", "elapsed": "{elapsedFrom}", "count": "{countAbove}",
			"page": "{page}", "size": "{size}", **(request or {})}},
		parameters, total="count", absent=absent)
	return HexaViewOperator(HexaMappingOperator(CRM, APP), mapping, {},
		SimpleNamespace(rootHandle=lambda _input, value, _kind: value), lists={"contracts": read})


def plan(operator, *predicates):
	query = {"filter": {"and": list(predicates)}} if predicates else {}
	return asyncio.run(operator.plan("Contracts", {"ids": query}))


def testConditionalBoundsRequireTheMatchingRowType():
	mapping = loadMapping(CRM, APP, Source("m", MAPPING_TEXT.replace("Due <- Due", "Due <- Due {when=Name:Fixed}")))
	operator = contracts(mapping=mapping, extra={"kind": ListFilter("Name", "eq")}, request={"kind": "{kind}"})
	start = {"field": "Contract.Due", "gte": "2026-12-01"}
	end = {"field": "Contract.Due", "lte": "2026-12-31"}
	assert plan(operator, start, end)["steps"][0]["body"]["kind"] == "Fixed"
	assert "kind" not in plan(operator)["steps"][0]["body"]
	for predicates in ([start, {"field": "Contract.Name", "eq": "Floating"}], [{"field": "Contract.Name", "eq": "Floating"}, start]):
		assert operator.compileQuery("Contracts", {"filter": {"and": predicates}})["empty"]
	with pytest.raises(ValueError, match="Unfilterable"):
		plan(contracts(mapping=mapping), start)


def testRepeatedBoundsKeepTheNarrowerSourceValue():
	operator = contracts()
	for values in (["9", "10"], ["10", "9"]):
		filters = [{"field": "Contract.Count", "gt": value} for value in values]
		filters += [{"field": "Contract.CapturedAt", "lt": value} for value in ("2026-12-01T00:00Z", "2026-12-01T01:00+13:00")]
		params = operator.compileQuery("Contracts", {"filter": {"and": filters}})["parameters"]
		assert params["countAbove"] == "10"
		assert params["capturedBefore"] == "2026-12-01T01:00+13:00"


def testTwoDateBoundsFillTheSameRequestMember() -> None:
	result = plan(contracts(), {"field": "Contract.Due", "gte": "2026-12-01"}, {"field": "Contract.Due", "lte": "2026-12-31"},
		{"field": "Contract.CapturedAt", "lt": "2026-12-20T10:30:00+13:00"})
	assert result["steps"][0]["body"] == {"due": {"from": "2026-12-01", "until": "2026-12-31"},
		"capturedBefore": "2026-12-20T10:30:00+13:00", "page": 0, "size": 2}


def testSpelledAndConvertedBoundsReachTheRequestExactly() -> None:
	result = plan(contracts(), {"field": "Contract.Rate", "gt": "5"}, {"field": "Contract.Term", "gte": "18"},
		{"field": "Contract.Count", "gt": "1"})
	assert result["steps"][0]["body"] == {"rate": {"mode": "MoreThan", "value": "0.05"}, "term": "1.5", "count": "1",
		"page": 0, "size": 2}
	assert plan(contracts(absent="null"))["steps"][0]["body"]["rate"] is None
	assert "rate" not in plan(contracts())["steps"][0]["body"]


def testAForwardConversionThatCanRoundDoesNotOfferBounds() -> None:
	operator = contracts()
	# NOTE: Two months round to this value in years, but the exact inverse is greater than two months.
	with pytest.raises(ValueError, match="Session.Unfilterable: .* cannot filter Contract.Elapsed by gte"):
		plan(operator, {"field": "Contract.Elapsed", "gte": "0.1666666666666667"})
	assert "Contract.Elapsed" not in operator.listQueries["Contracts"]["filters"]


def testASpelledParameterCanBeOmittedWhileOtherParametersStayNull() -> None:
	operator = contracts(absent="null", rateAbsent="omit")
	body = plan(operator)["steps"][0]["body"]
	assert "rate" not in body
	assert body["term"] is None
	assert plan(operator, {"field": "Contract.Rate", "gt": "5"})["steps"][0]["body"]["rate"] == {"mode": "MoreThan", "value": "0.05"}


def testAFilterSpellingCannotPutAPlaceholderInAnObjectKey() -> None:
	spelling = {"mode-{value}": "MoreThan", "value": "{value}"}
	with pytest.raises(ValueError, match="filter spelling takes only"):
		contracts(extra={"rateAbove": ListFilter("Ratio", "gt", spelling=spelling)})


@pytest.mark.parametrize("part", [{"body": {"{dueFrom}": "start"}}, {"api": "{dueFrom}"}], ids=["object-key", "api"])
def testAListRequestPlaceholderMustBeInAnInterpolatedValue(part: dict) -> None:
	read = ListRead("Crm/Contract", [BINDING], {"path": "/contracts", **part}, {"dueFrom": ListFilter("Due", "gte")})
	with pytest.raises(ValueError, match="placeholders.*request values"):
		HexaViewOperator(HexaMappingOperator(CRM, APP), MAPPING, {}, SimpleNamespace(), lists={"contracts": read})


def testADeclaredFilterNeedsARequestPlaceholder() -> None:
	read = ListRead("Crm/Contract", [BINDING], {"path": "/contracts"}, {"dueFrom": ListFilter("Due", "gte")})
	with pytest.raises(ValueError, match="no list placeholder for dueFrom"):
		HexaViewOperator(HexaMappingOperator(CRM, APP), MAPPING, {}, SimpleNamespace(), lists={"contracts": read})


@pytest.mark.parametrize("predicate", [
	{"field": "Contract.Term", "gte": "1"},
	{"field": "Contract.Terms", "gte": "18"},
	{"field": "Contract.Rate", "gt": 5},
	{"field": "Contract.Rate", "gt": None},
	{"field": "Contract.Due", "gte": "2026-11-31"},
	{"field": "Contract.Due", "gte": "2026-12-01T09:30:00"},
	{"field": "Contract.CapturedAt", "lt": "2026-12-01"},
	{"field": "Contract.Count", "gt": "2.5"},
	{"field": "Contract.Count", "gt": "10\n"},
	{"field": "Contract.Rate", "gt": "1e999999999999999999999999"},
	{"field": "Contract.Name", "gt": "Z"},
])
def testInvalidInexactAndUnsupportedBoundsAreRefused(predicate) -> None:
	with pytest.raises(ValueError, match="Session.Unfilterable"):
		plan(contracts(), predicate)


def testAReadCannotDeclareABoundOnText() -> None:
	with pytest.raises(ValueError, match="range filter.*Name"):
		contracts(extra={"name": ListFilter("Name", "gt")})


def days(lower="gte", upper="lte"):
	"""A list read whose endpoint compares the capture date-times by day, both bounds in one member."""
	return contracts(extra={"capturedFrom": ListFilter("CapturedAt", lower, days=True), "capturedUntil": ListFilter("CapturedAt", upper, days=True)},
		request={"captured": {"from": "{capturedFrom}", "until": "{capturedUntil}"}})


@pytest.mark.parametrize(("lower", "upper"), [("gte", "lte"), ("gt", "lt")])
def testADayFilterTakesDatesOnADateTime(lower, upper) -> None:
	operator = days(lower, upper)
	lowerBound = {"field": "Contract.CapturedAt", lower: "2026-12-01"}
	upperBound = {"field": "Contract.CapturedAt", upper: "2026-12-31"}
	result = plan(operator, lowerBound, upperBound)
	assert result["steps"][0]["body"]["captured"] == {"from": "2026-12-01", "until": "2026-12-31"}
	assert operator.listQueries["Contracts"]["filters"]["Contract.CapturedAt"][lower]["bound"] == {"type": "Date"}


def testADayFilterRefusesADateTimeBound() -> None:
	with pytest.raises(ValueError, match="Session.Unfilterable"):
		plan(days(), {"field": "Contract.CapturedAt", "gte": "2026-12-01T09:30:00+13:00"})


@pytest.mark.parametrize("parameter", [ListFilter("Due", "gte", days=True), ListFilter("CapturedAt", "eq", days=True)], ids=["date", "eq"])
def testADayFilterIsARangeOnADateTime(parameter) -> None:
	with pytest.raises(ValueError, match="day filter"):
		contracts(extra={"day": parameter}, request={"day": "{day}"})


def testABoundCannotOverwriteAnotherBound() -> None:
	result = plan(contracts(), {"field": "Contract.Due", "gte": "2026-12-02"}, {"field": "Contract.Due", "gte": "2026-12-01"})
	assert result["steps"][0]["body"]["due"]["from"] == "2026-12-02"


# EOF
