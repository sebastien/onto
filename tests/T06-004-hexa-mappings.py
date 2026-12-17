"""Module: hexa mapping tests — handles, unfolding, metadata, conflict variants and re-running of mappings (spec-06)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

pytest.importorskip("hexa.shapes")

from hexa.runtime import run  # noqa: E402

from onto import (  # noqa: E402
	Source, loadBinding, loadFunctions, loadMapping, loadOntology, observationsToJson, printObservationsState, reconcileObservations,
)
from onto.integrations.hexa import HexaViewOperator, ViewDocument, ViewRead  # noqa: E402
from onto.integrations.hexa.operations import HexaBindingOperator, HexaMappingOperator, mappingCompile, mappingResult  # noqa: E402
from onto.integrations.hexa.unfold import StateIndex, Unfolder, intersect  # noqa: E402
from onto.ontology import ViewInput  # noqa: E402
from onto.referential import loadReferential  # noqa: E402
from tests.helpers import specExample  # noqa: E402

# -----------------------------------------------------------------------------
#
# FIXTURES
#
# -----------------------------------------------------------------------------


EXCHANGE = loadOntology([Source("exchange.onto", specExample("spec-04-mapping", 1))])
FINANCE = loadOntology([Source("finance.onto", specExample("spec-01-ontology"))])
MARKETS = loadFunctions([FINANCE], [Source("markets.fn", specExample("spec-04-mapping", 3))])
REFERENTIAL = loadReferential([FINANCE, EXCHANGE], [Source("market-ids.ref", specExample("spec-04-mapping", 4))])
BINDING = loadBinding(EXCHANGE, Source("exchange.bind", specExample("spec-04-mapping", 2)))
MAPPING = loadMapping(EXCHANGE, FINANCE, Source("exchange-finance.map", specExample("spec-04-mapping", 5)), libraries=[MARKETS], referentials=[REFERENTIAL])
FEED = json.loads(specExample("spec-04-mapping", 0, "json"))
TREE = json.loads(specExample("spec-06-hexa", 2, "json"))
SRC = "feed:instruments/2026-11-10"
FREQUENCIES = {"1": "Monthly", "3": "Quarterly", "6": "Biannually", "12": "Yearly"}
IMPLEMENTATIONS = {
	"Markets/FrequencyFromInterval": lambda value: FREQUENCIES[value],
	"Markets/IntervalFromFrequency": lambda value: {name: key for key, name in FREQUENCIES.items()}[value],
}
CLOCK = {"ClockRead": lambda context: "2026-11-11"}
BOND = "Instrument_US0000000019"


def state(*documents) -> dict:
	"""The reconciled state of the feed's documents, read by the spec-04 binding."""
	ops = HexaBindingOperator(EXCHANGE)
	program = ops.compile(BINDING)
	log, _ = ops.result(program, asyncio.run(run({}, program.stages.BindingRead, list(documents or [{"src": SRC, "document": FEED}]))))
	return observationsToJson(reconcileObservations(EXCHANGE, log))


def operator(mode="strict", referential=REFERENTIAL):
	return HexaMappingOperator(EXCHANGE, FINANCE, referential=referential, mode=mode, libraries=[MARKETS], implementations=IMPLEMENTATIONS)


def mapped(data, ops=None):
	ops = ops or operator()
	program = ops.compile(MAPPING)
	result = asyncio.run(run(CLOCK, program.stages.MappingRead, data))
	return program, result, *ops.result(program, result)


def values(log, handle) -> dict:
	return {claim["p"]: claim["v"] for claim in log.claims if claim.get("s") == handle and "p" in claim}


# -----------------------------------------------------------------------------
#
# UNFOLDING AND HANDLES
#
# -----------------------------------------------------------------------------


def test_handle_selection_is_sorted_and_isolated_for_repeated_scopes():
	program = operator().compile(MAPPING)
	index = StateIndex(state(), program.model)
	for plan in program.plans:
		expected = sorted(h for h, item in index.instances.items() if program.model.isA(item["type"], plan.source))
		selected = index.handlesOf(plan.source)
		assert selected == expected
		selected.clear()
		assert index.handlesOf(plan.source) == expected


def test_bond_unfolds_into_the_spec06_tree():
	program = operator().compile(MAPPING)
	plan = next(item for item in program.plans if item.name == "InstrumentInstrument")
	index = StateIndex(state(), program.model)
	occurrence = Unfolder(index, {"Issuer_C_2D17": "Company_ACME", BOND: BOND}).occurrence(plan, BOND)
	assert occurrence["value"] == TREE
	assert occurrence["meta"]["/Class"] == {"src": SRC, "at": "2026-11-10"}
	assert occurrence["conflicts"] == {} and occurrence["location"] == "/InstrumentInstrument/Instrument_US0000000019"


def test_handles_follow_the_referential_or_are_source_qualified():
	_, result, _, report = mapped(state())
	correspondence = result["value"]["correspondence"]
	assert correspondence["Issuer_C_2D17"] == "Company_ACME"
	assert correspondence[BOND] == BOND
	# Finance/Dividend has no policy: its handle is qualified by the input's scope.
	assert correspondence["Dividend_US0000000001_2F2026_2D09_2D01"] == "Dividend_Exchange_2FDividend_2FUS0000000001_2F2026_2D09_2D01"
	assert report.correspondence == correspondence
	_, result, _, _ = mapped(state(), operator(referential=None))
	assert result["value"]["correspondence"]["Issuer_C_2D17"] == "Company_Exchange_2FIssuer_2FC_2D17"


def test_a_minted_policy_compiles_with_the_identity_host_contract():
	minted = loadReferential([FINANCE, EXCHANGE], [Source("m.ref", "@referential Minted rev=2026-11-10\n@use Finance as F\n\nF/Company minted\n")])
	text = specExample("spec-04-mapping", 5).replace("referential=MarketIds", "referential=Minted")
	mapping = loadMapping(EXCHANGE, FINANCE, Source("m", text), libraries=[MARKETS], referentials=[minted])
	program = HexaMappingOperator(EXCHANGE, FINANCE, referential=minted, libraries=[MARKETS]).compile(mapping)
	assert any(plan.registry and plan.registry["minted"] for plan in program.plans)


# -----------------------------------------------------------------------------
#
# CLAIMS
#
# -----------------------------------------------------------------------------


def test_exchange_to_finance_gives_the_spec04_claims():
	_, _, log, report = mapped(state())
	text = printObservationsState(FINANCE, reconcileObservations(FINANCE, log))
	for line in ("Company_ACME:Company", "  Code ACME", "  RegisteredName Acme Corporation Ltd", "Instrument_US0000000019:Instrument[Bond]",
		"  AssetClass Bond", "  Bond.CouponRate 5.25", "  Bond.InterestFrequency Biannually", "  Bond.MaturityDate 2030-06-15",
		"  Code ACM30", "  Isin US0000000019", "  Name Acme 5.25% 2030", "Company_ACME issues Instrument_US0000000019"):
		assert line in text
	data = observationsToJson(log)
	assert {(claim["at"], claim["by"], data["sources"][claim["src"]]) for claim in data["claims"]} == {("2026-11-11", "map:Exchange->Finance", SRC)}
	assert values(log, "Dividend_Exchange_2FDividend_2FUS0000000001_2F2026_2D09_2D01")["Payer"] == {"ref": "Company_ACME"}
	assert report.gaps == [] and report.mixed == []


@pytest.mark.parametrize("catalogue,steps", [("single", ["Feed"]), ("split", ["Link", "Class", "Name"]), ("missingLink", [])])
def test_rooted_view_selects_only_the_issuers_bonds_from_the_exchange_feed(catalogue, steps):
	target = loadOntology([Source("finance.onto", specExample("spec-01-ontology") + """
@use Exchange as E
@view IssuerBonds(issuerId: E/Issuer.Id)
  issuer: Company
  bonds: Instrument = issuer -> issues where AssetClass=Bond
  issuer.issues: Instrument
  bonds.Name
""")], [EXCHANGE])
	mapper = HexaMappingOperator(EXCHANGE, target, REFERENTIAL, libraries=[MARKETS], implementations=IMPLEMENTATIONS)
	codes = {row["id"]: row["code"] for row in FEED["issuers"]}
	calls = []

	def fetch(step, value):
		calls.append(step)
		return ViewDocument(FEED, SRC)

	access = SimpleNamespace(describe=lambda step, value: {},
		rootHandle=lambda key, value, kind: "Company_" + codes[value], discover=lambda state, key: (),
		fetch=fetch)
	key = ViewInput("id", "Exchange/Issuer", "Id")
	reads = {"Wrong": ViewRead(ViewInput("issuerId", "Exchange/Instrument", "Isin"), [BINDING])}
	fields = None
	if catalogue == "single":
		reads["Feed"] = ViewRead(key, [BINDING])
	else:
		fields = ["bonds.Name"]
		if catalogue == "split":
			links = specExample("spec-04-mapping", 2).replace("  Name <- trim(name)\n", "").replace("  Class <- class\n", "")
			reads["Link"] = ViewRead(key, [loadBinding(EXCHANGE, Source("link.bind", links))])
			reads["Class"] = ViewRead(key, [loadBinding(EXCHANGE, Source("class.bind", """@binding Exchange format=json
@at <- asOf
Instrument <- instruments[*] {id=isin}
  Class <- class
"""))])
		reads["Name"] = ViewRead(key, [loadBinding(EXCHANGE, Source("name.bind", """@binding Exchange format=json
@at <- asOf
Instrument <- instruments[*] {id=isin}
  Name <- trim(name)
"""))])
	engine = HexaViewOperator(mapper, MAPPING, reads, access)
	with pytest.raises(ValueError, match="issuerId requires Text for Exchange/Issuer.Id"):
		asyncio.run(engine.plan("IssuerBonds", {"issuerId": 17}))
	seed = {"issuerId": "C-17"}
	plan = asyncio.run(engine.plan("IssuerBonds", seed, fields))
	assert [s["step"] for s in plan["steps"]] == steps
	assert not calls
	obs = asyncio.run(engine.retrieve("IssuerBonds", seed, fields))
	assert calls == steps
	if catalogue == "missingLink":
		assert plan["gaps"] == [{"field": "bonds.Name", "reason": "SelectionRequest.NotSupplied", "stoppedAt": "Company.issues"}]
		assert not obs.claims
		return
	assert [(c["p"], c["v"]) for c in obs.claims if "p" in c] == [("AssetClass", "Bond"), ("Name", "Acme 5.25% 2030")]
	link, = (c for c in obs.claims if "rel" in c)
	assert set(link["roles"].values()) == set(obs.instances) == {"Company_ACME", BOND}
	assert len(obs.claims) == 3 and set(obs.sources.values()) == {SRC}
	if catalogue == "split":
		report = asyncio.run(engine.report("IssuerBonds", seed, fields))
		fact, = json.loads(json.dumps(report))["facts"]
		assert fact["path"] == [
			{"from": "Company_ACME", "via": "Company.issues", "to": BOND, "source": SRC},
			{"from": BOND, "where": "Instrument.AssetClass", "value": "Bond", "source": SRC},
		]


def test_rooted_view_read_of_a_subtype_supplies_its_inherited_mapping_slots():
	source = loadOntology([Source("source.onto", """@ontology Source
Record
  Id Text {key}
  Name Text
Special < Record
""")])
	target = loadOntology([Source("target.onto", """@ontology Target
@use Source as S
Entry
  Id Text {key}
  Name Text
@view Summary(id: S/Special.Id)
  entry: Entry
  entry.Name
""")], [source])
	binding = loadBinding(source, Source("source.bind", """@binding Source format=json
Special <- rows[*] {id=id}
  Id <- id
  Name <- name
"""))
	referential = loadReferential([target], [Source("keys.ref", """@referential Keys
@use Target as T
T/Entry key=Id
""")])
	mapping = loadMapping(source, target, Source("source.map", """@mapping Source -> Target referential=Keys
Record -> Entry
  Id <- Id
  Name <- Name
"""), referentials=[referential])
	access = SimpleNamespace(describe=lambda step, value: {},
		rootHandle=lambda key, value, kind: "Entry_" + value, discover=lambda state, key: (),
		fetch=lambda step, value: ViewDocument({"rows": [{"id": value, "name": "Special record"}]}, SRC))
	engine = HexaViewOperator(HexaMappingOperator(source, target, referential), mapping, {
		"Feed": ViewRead(ViewInput("id", "Source/Special", "Id"), [binding])}, access)
	obs = asyncio.run(engine.retrieve("Summary", {"id": "r1"}))
	assert [(c["s"], c["p"], c["v"]) for c in obs.claims] == [("Entry_r1", "Name", "Special record")]


def testRootRejectsAnUnrelatedSourceKeyBeforePlanning():
	target = loadOntology([Source("finance.onto", specExample("spec-01-ontology") + """
@use Exchange as E
@view IssuerSummary(issuerId: E/Instrument.Isin)
  issuer: Company
  issuer.RegisteredName
""")], [EXCHANGE])
	mapper = HexaMappingOperator(EXCHANGE, target, REFERENTIAL, libraries=[MARKETS], implementations=IMPLEMENTATIONS)
	with pytest.raises(ValueError, match="no root correspondence from Exchange/Instrument.Isin to Finance/Company"):
		HexaViewOperator(mapper, MAPPING, {}, None)


def test_conditions_qualifiers_and_existence_validity():
	_, _, log, _ = mapped(state())
	equity = values(log, "Instrument_US0000000001")
	assert "Bond.CouponRate" not in equity and equity["AssetClass"] == "Equity"
	assert not any(claim.get("facet") == "Bond" and claim["s"] == "Instrument_US0000000001" for claim in log.claims)
	dividend = next(claim for claim in log.claims if claim.get("exists") and claim["s"].startswith("Dividend_"))
	assert dividend["valid"] == "2026-09-01"


@pytest.mark.parametrize(("code", "name", "expected"), [
	(None, {"unknown": True}, None),
	({"unknown": True}, None, None),
	({"unknown": True}, "Name", {"unknown": True}),
])
def test_mapping_functions_propagate_null_before_unknown(code, name, expected):
	text = specExample("spec-04-mapping", 5).replace("  Name <- Name\n", "  Name <- concat(Code, Name)\n")
	mapping = loadMapping(EXCHANGE, FINANCE, Source("m", text), libraries=[MARKETS], referentials=[REFERENTIAL])
	data = state()
	for claim in data["claims"]:
		if claim.get("s") == BOND and claim.get("p") in ("Code", "Name"):
			claim["v"] = code if claim["p"] == "Code" else name
	before = json.dumps(data, sort_keys=True)
	ops = operator()
	program = ops.compile(mapping)
	log, report = ops.result(program, asyncio.run(run(CLOCK, program.stages.MappingRead, data)))
	assert values(log, BOND)["Name"] == expected
	assert report.gaps == []
	assert json.dumps(data, sort_keys=True) == before


@pytest.mark.parametrize("differentSource", [False, True])
def test_mapping_facet_statements_share_an_existence_ordinal(differentSource):
	data = state()
	if differentSource:
		data["sources"]["classes"] = "classifications:1"
		for claim in data["claims"]:
			if claim.get("s") == BOND and claim.get("p") == "Class":
				claim["src"] = "classes"
	_, _, log, _ = mapped(data)
	facet = next(claim for claim in log.claims if claim.get("s") == BOND and claim.get("facet") == "Bond")
	existence = next(claim for claim in log.claims if claim.get("s") == BOND and claim.get("exists") and claim["n"] == facet["n"])
	assert {key: value for key, value in facet.items() if key != "facet"} == {key: value for key, value in existence.items() if key != "exists"}
	assert "valid" not in facet and "ctx" not in existence
	assert observationsToJson(log)["sources"][facet["src"]] == ("classifications:1" if differentSource else SRC)


def test_conflicting_class_fans_out_asset_class_and_gaps_the_bond_lines():
	other = json.loads(json.dumps(FEED))
	other["instruments"][1]["class"] = "E"
	data = state({"src": SRC, "document": FEED}, {"src": "feed:other", "document": other})
	_, result, log, report = mapped(data)
	classes = sorted((claim["v"], observationsToJson(log)["sources"][claim["src"]]) for claim in log.claims if claim.get("s") == BOND and claim.get("p") == "AssetClass")
	assert classes == [("Bond", SRC), ("Equity", "feed:other")]
	bond = values(log, BOND)
	assert not any(key.startswith("Bond.") for key in bond)
	assert not any(claim.get("facet") == "Bond" for claim in log.claims if claim.get("s") == BOND)
	assert sorted(gap.target for gap in report.gaps if gap.reason == "Mapping.InputConflicting") == [
		"Finance/Instrument.Bond.CouponRate", "Finance/Instrument.Bond.InterestFrequency", "Finance/Instrument.Bond.MaturityDate", "Finance/Instrument[Bond]"]
	assert all(item["s"] == BOND for item in report.stale)
	reconcileObservations(FINANCE, log)


def test_mixed_provenance_takes_the_source_input_and_is_reported():
	text = specExample("spec-04-mapping", 5).replace("  Name <- Name\n", "  Name <- concat(Code, Name) {src=Name}\n")
	mapping = loadMapping(EXCHANGE, FINANCE, Source("m", text), libraries=[MARKETS], referentials=[REFERENTIAL])
	data = state()
	for claim in data["claims"]:
		if claim.get("s") == BOND and claim.get("p") == "Name":
			claim["src"] = "n"
	data["sources"]["n"] = "names:1"
	ops = operator()
	program = ops.compile(mapping)
	log, report = ops.result(program, asyncio.run(run(CLOCK, program.stages.MappingRead, data)))
	claim = next(claim for claim in log.claims if claim.get("s") == BOND and claim.get("p") == "Name")
	assert observationsToJson(log)["sources"][claim["src"]] == "names:1"
	assert report.mixed == [{"target": "Finance/Instrument.Name", "handle": BOND, "src": "names:1", "sources": [SRC]}]


def test_unmapped_references_and_failed_functions_are_gaps():
	data = state()
	for claim in data["claims"]:
		if claim.get("s") == BOND and claim.get("p") == "PaymentInterval":
			claim["v"] = "5"
	data["claims"] = [claim for claim in data["claims"] if not (claim.get("s") == "Issuer_C_2D17" and claim.get("p") == "Code")]
	_, _, log, report = mapped(data)
	reasons = {(gap.target, gap.reason) for gap in report.gaps}
	assert ("Finance/Instrument.Bond.InterestFrequency", "Markets.FrequencyFromInterval.Invalid") in reasons
	# spec-05: a company without its key keeps a source-qualified handle, and references reach it
	assert not any(target in ("Finance/Company", "Finance/Instrument.issuedBy") for target, _ in reasons)
	issued = [claim for claim in log.claims if ".issues." in claim.get("rel", "")]
	assert issued and "Company_Exchange_2FIssuer_2FC_2D17" in issued[0]["roles"].values()


def test_validity_intersection():
	assert intersect(["2026-01-01..2026-12-31", "2026-06-01.."]) == "2026-06-01..2026-12-31"
	assert intersect(["2026-01-01", "2026-01-01"]) == "2026-01-01"
	assert intersect(["..2026-01-01", "2026-02-01.."]) is None


def test_disjoint_inputs_do_not_emit_an_unrestricted_value():
	text = specExample("spec-04-mapping", 5).replace("  Name <- Name\n", "  Name <- concat(Code, Name)\n")
	mapping = loadMapping(EXCHANGE, FINANCE, Source("m", text), libraries=[MARKETS], referentials=[REFERENTIAL])
	data = state()
	for claim in data["claims"]:
		if claim.get("s") == BOND and claim.get("p") in ("Code", "Name"):
			claim["valid"] = "..2026-01-01" if claim["p"] == "Code" else "2026-02-01.."
	ops = operator()
	program = ops.compile(mapping)
	log, _ = ops.result(program, asyncio.run(run(CLOCK, program.stages.MappingRead, data)))
	assert "Name" not in values(log, BOND)


def test_functional_forms_and_json_mappings():
	from onto import mappingToJson
	program = mappingCompile(EXCHANGE, FINANCE, mappingToJson(MAPPING), REFERENTIAL, libraries=[MARKETS], implementations=IMPLEMENTATIONS)
	log, _ = mappingResult(EXCHANGE, FINANCE, program, asyncio.run(run(CLOCK, program.stages.MappingRead, state())))
	assert len(log.claims) == len(mapped(state())[2].claims)


# -----------------------------------------------------------------------------
#
# RE-RUNNING
#
# -----------------------------------------------------------------------------


def test_mapping_runs_retract_what_the_input_no_longer_says():
	ops = operator()
	program = ops.compile(MAPPING)
	first = ops.outcome(program, asyncio.run(run(CLOCK | {"OutputPreviousRead": lambda request, context: None, "RetractionsPendingRead": lambda request, context: []},
		program.stages.MappingRun, state())))
	assert first.status == "Applied" and first.log["retractions"] == []
	changed = json.loads(json.dumps(FEED))
	del changed["instruments"][1]["name"]
	env = CLOCK | {"OutputPreviousRead": lambda request, context: first.log if request == {"by": "map:Exchange->Finance", "src": SRC} else None,
		"RetractionsPendingRead": lambda request, context: []}
	second = ops.outcome(program, asyncio.run(run(env, program.stages.MappingRun, state({"src": SRC, "document": changed}))))
	assert [(item["s"], item["p"]) for item in second.log["retractions"]] == [(BOND, "Name")]
	assert second.log["claims"] == []


# EOF
