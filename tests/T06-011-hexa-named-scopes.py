"""Named repeated targets and presence-selected declarations."""

from __future__ import annotations

import asyncio

import pytest

pytest.importorskip("hexa.shapes")
from hexa.runtime import run
from onto import FormatError, Source, loadMapping, loadObservations, loadOntology, mappingFromJson, mappingToJson, observationsFromJson, observationsToJson, printMapping, reconcileObservations
from onto.integrations.hexa.operations import HexaMappingOperator
from onto.integrations.hexa.runs import outputLog, tokenized

SOURCE = loadOntology([Source("s.onto", """@ontology S
Row
  Main Text
  Short Text
  Minimum Duration
  Maximum Duration
  Period Range<Duration>
  Expected Boolean
  Amount Amount {cur=?}
  App App
  Extra Extra
Extra =
  Note Text
App
Link
  Row Row
""")])
TARGET = loadOntology([Source("t.onto", """@ontology T
Goal
  Description Text
Expectation
  IsExpected Boolean
  Amount Amount {cur=?, period=?}
  Horizon Range<Duration>
App
Link
  Goal Goal
Goal -isGoalOf/hasGoal-> App
Expectation -isRecordedIn/recordsExpectation-> App
""")])
MAPPING = """@mapping S -> T
App -> App
Row -> Goal {name=Main, present=trim(Main)}
  Description <- Main
  isGoalOf <- App
Row -> Goal {name=Short, present=trim(Short)}
  Description <- Short
  isGoalOf <- App
Row -> Expectation {name=Savings, present=Expected}
  IsExpected <- Expected
  Horizon <- "P1Y..P5Y"
  Amount <- Amount {period="Year", when=Expected:true}
  isRecordedIn <- App
"""


def mapped(fields, text=MAPPING):
	mapping = loadMapping(SOURCE, TARGET, Source("m.map", text))
	ops = HexaMappingOperator(SOURCE, TARGET, mode="lenient")
	program = ops.compile(mapping)
	obs = loadObservations(SOURCE, Source("o.obs", "@obs S at=2026-11-17\n@src f=fixture\n@src f\nApp_1:App\nRow_1:Row\n  App App_1\n" + fields))
	result = asyncio.run(run({"ClockRead": lambda context: "2026-11-17"}, program.stages.MappingRead, observationsToJson(reconcileObservations(SOURCE, obs))))
	log, report = ops.result(program, result)
	return observationsToJson(log), report


def testMapColumnsToIndependentRangeBounds():
	text = MAPPING.replace('Horizon <- "P1Y..P5Y"', "Horizon.Low <- Minimum\n  Horizon.High <- Maximum")
	log, report = mapped("  Minimum P1Y\n  Maximum P5Y\n  Expected true\n", text)
	assert not report.gaps
	assert {c["p"]: c["v"] for c in log["claims"] if c.get("p", "").startswith("Horizon")} == {
		"Horizon.Low": "P1Y", "Horizon.High": "P5Y"}


def testMapASingleObservedBound():
	text = MAPPING.replace('Horizon <- "P1Y..P5Y"', "Horizon.High <- Period.High")
	log, report = mapped("  Period.High P3Y\n  Expected true\n", text)
	assert not report.gaps
	assert any(c.get("p") == "Horizon.High" and c["v"] == "P3Y" for c in log["claims"])


def test_repeated_targets_have_distinct_stable_identities_and_links():
	log, report = mapped("  Main General\n  Short Specific\n  Expected true\n  Amount 1000\n")
	assert not report.gaps
	goals = {h for h, item in log["instances"].items() if item["type"] == "T/Goal"}
	assert len(goals) == 2
	assert any("_40Main" in h for h in goals) and any("_40Short" in h for h in goals)
	assert len([c for c in log["claims"] if ".isGoalOf." in c.get("rel", "")]) == 2
	again, _ = mapped("  Main General\n  Short Specific\n  Expected true\n  Amount 1000\n", printMapping(loadMapping(SOURCE, TARGET, Source("m", MAPPING))))
	assert set(again["instances"]) == set(log["instances"])


@pytest.mark.parametrize("fields", ["", "  Main \"   \"\n", "  Main ?\n", "  Expected ?\n"])
def test_absent_blank_unknown_answers_do_not_mint_declarations(fields):
	log, report = mapped(fields)
	assert not report.gaps
	assert not any(item["type"] in ("T/Goal", "T/Expectation") for item in log["instances"].values())


def test_false_is_present_but_does_not_assert_a_stale_positive_amount():
	log, report = mapped("  Expected false\n  Amount 1000\n")
	assert not report.gaps
	assert any(item["type"] == "T/Expectation" for item in log["instances"].values())
	assert any(c.get("p") == "IsExpected" and c["v"] is False for c in log["claims"])
	assert not any(c.get("p") == "Amount" for c in log["claims"])
	assert any(c.get("p") == "Horizon" and c["v"] == "P1Y..P5Y" for c in log["claims"])


def test_conflicting_presence_does_not_mint_goals():
	log, report = mapped("  Short One\n@src g=other\n@src g\nRow_1.Short Two\n")
	assert any(g.reason == "Mapping.InputConflicting" for g in report.gaps)
	assert not any(item["type"] == "T/Goal" for item in log["instances"].values())


def test_invalid_presence_expression_reports_a_gap_instead_of_silently_skipping():
	log, report = mapped("  Main not-a-number\n", MAPPING.replace("present=trim(Main)", "present=number(Main)"))
	assert report.gaps
	assert not any(item["type"] == "T/Goal" for item in log["instances"].values())


@pytest.mark.parametrize(("presence", "initial", "later"), [
	("trim(Main)", "First", "One\n@src g=other\n@src g\nRow_1.Main Two"),
	("number(Main)", "1", "not-a-number"),
])
def test_failed_presence_keeps_prior_existence_and_slots(presence, initial, later):
	text = MAPPING.replace("present=trim(Main)", f"present={presence}")
	first, _ = mapped(f"  Main {initial}\n  Short Remove me\n", text)
	main = next(handle for handle in first["instances"] if "_40Main" in handle)
	short = next(handle for handle in first["instances"] if "_40Short" in handle)
	mapping = loadMapping(SOURCE, TARGET, Source("m.map", text.replace("@mapping S -> T", "@mapping S -> T retract=100%")))
	ops = HexaMappingOperator(SOURCE, TARGET, mode="lenient")
	program = ops.compile(mapping)
	obs = loadObservations(SOURCE, Source("o.obs", "@obs S at=2026-11-18\n@src f=fixture\n@src f\nApp_1:App\nRow_1:Row\n  App App_1\n"
		f"  Main {later}\n"))
	env = {"ClockRead": lambda context: "2026-11-18",
		"OutputPreviousRead": lambda request, context: first if request["src"] == "fixture" else None,
		"RetractionsPendingRead": lambda request, context: []}
	result = asyncio.run(run(env, program.stages.MappingRun, observationsToJson(reconcileObservations(SOURCE, obs))))
	outcome = ops.outcome(program, result)
	assert [(claim["s"], claim["exists"]) for claim in outcome.log["retractions"]] == [(short, True)]
	assert not outcome.held
	assert any(item["s"] == main and item.get("exists") for item in outcome.report.stale)
	claims = [tokenized(claim, log["sources"]) for log in (first, outcome.log) for claim in log["claims"]]
	retractions = [tokenized(claim, outcome.log["sources"]) for claim in outcome.log["retractions"]]
	combined = outputLog({**first, "instances": first["instances"] | outcome.log["instances"]}, claims, retractions)
	state = reconcileObservations(TARGET, observationsFromJson(TARGET, combined))
	assert any(claim.get("s") == main and claim.get("p") == "Description" for claim in state.claims)
	assert not any(claim.get("s") == short for claim in state.claims)


def test_names_and_presence_roundtrip_json_and_text():
	mapping = loadMapping(SOURCE, TARGET, Source("m", MAPPING))
	data = mappingToJson(mapping)
	assert mappingToJson(mappingFromJson(SOURCE, TARGET, data)) == data
	assert printMapping(loadMapping(SOURCE, TARGET, Source("m", printMapping(mapping)))) == printMapping(mapping)


def test_invalid_literal_range_is_rejected_statically():
	with pytest.raises(FormatError):
		loadMapping(SOURCE, TARGET, Source("range.map", MAPPING.replace("P1Y..P5Y", "not-a-duration..P5Y")))


def test_group_exclusions_cover_structure_leaves_without_hiding_reads():
	from onto.mapping.coverage import mappingCoverage
	mapping = loadMapping(SOURCE, TARGET, Source("m", MAPPING + "- Row {reason=out-of-scope}\n"))
	rows = {row.source: row.status for row in mappingCoverage(SOURCE, TARGET, mapping).rows}
	assert rows["Row.Extra.Note"] == "out-of-scope"
	assert rows["Row.Main"] != "out-of-scope"


@pytest.mark.parametrize("text", [
	MAPPING.replace("name=Short", "name=Main"),
	MAPPING.replace("name=Short, ", ""),
	MAPPING + "Link -> Link\n  Goal <- Row\n",
])
def test_unnamed_duplicate_targets_and_ambiguous_incoming_references_fail(text):
	with pytest.raises(FormatError):
		loadMapping(SOURCE, TARGET, Source("bad.map", text))


# -----------------------------------------------------------------------------
#
# UNSELECTED SCOPES
#
# -----------------------------------------------------------------------------


KINDS_SOURCE = loadOntology([Source("k.onto", """@ontology K
Kind = Home|Car
Row
  Kind Kind
  Value Text
""")])
KINDS_TARGET = loadOntology([Source("l.onto", """@ontology L
Kind = Property|Vehicle
Asset
  Kind Kind
""")])
KINDS_MAPPING = """@mapping K -> L
@map Kinds Kind -> Kind
  Home exact Property
Row -> Asset {present=Value}
  Kind <- Kinds(Kind)
"""


def kindsMapped(fields):
	mapping = loadMapping(KINDS_SOURCE, KINDS_TARGET, Source("k.map", KINDS_MAPPING))
	ops = HexaMappingOperator(KINDS_SOURCE, KINDS_TARGET, mode="lenient")
	program = ops.compile(mapping)
	obs = loadObservations(KINDS_SOURCE, Source("o.obs", "@obs K at=2026-11-25\n@src f=fixture\n@src f\nRow_1:Row\n" + fields))
	result = asyncio.run(run({"ClockRead": lambda context: "2026-11-25"}, program.stages.MappingRead, observationsToJson(reconcileObservations(KINDS_SOURCE, obs))))
	log, report = ops.result(program, result)
	return observationsToJson(log), report


def test_an_unselected_scope_reports_no_gaps_for_its_lines():
	# spec-04: a scope `present=` does not select emits nothing and demands nothing of its lines
	log, report = kindsMapped("  Kind Car\n")
	assert not report.gaps and not report.stale
	assert not any(item["type"] == "L/Asset" for item in log["instances"].values())


def test_a_selected_scope_still_reports_its_lines_gaps():
	log, report = kindsMapped("  Kind Car\n  Value 5\n")
	assert [gap.target for gap in report.gaps] == ["L/Asset.Kind"]
	log, report = kindsMapped("  Kind Home\n  Value 5\n")
	assert not report.gaps
	assert [claim["v"] for claim in log["claims"] if claim.get("p") == "Kind"] == ["Property"]

# EOF
