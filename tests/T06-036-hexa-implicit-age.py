"""Implicit instance ages use surviving evidence on re-run (spec-05)."""

import asyncio
import pytest

pytest.importorskip("hexa.shapes")
from hexa.runtime import run
from onto import Source, loadMapping, loadObservations, loadOntology, loadReferential, observationsToJson, reconcileObservations
from onto.integrations.hexa.operations import HexaMappingOperator


@pytest.mark.parametrize("age,now,warn", [("P7D", "2026-02-07", False), ("P7D", "2026-02-08", True),
	("P1M", "2026-02-28", False), ("P1M", "2026-03-01", True), ("never", "2026-03-01", False)])
def testFirstSurvivingReferenceDeterminesAge(age, now, warn):
	source, target = [loadOntology([Source(name, f"@ontology {name} card=?\nParty\nPerson < Party\nOrder\n  Owner Person\n")]) for name in ("S", "T")]
	ref = loadReferential([source, target], [Source("r", f"@referential R\n@use T as T\nT/Party implicit={age}\n")])
	mapping = loadMapping(source, target, Source("m", "@mapping S -> T referential=R\nPerson -> Person\nOrder -> Order\n  Owner <- Owner\n"), referentials=[ref])
	ops = HexaMappingOperator(source, target, ref)
	program = ops.compile(mapping)

	def snapshot(at, previous=None, explicit=False):
		text = "@obs S at=2026-01-31\n@src f=fixture\n@src f\nOrder_1:Order\n  Owner Person_1:Person\n"
		state = reconcileObservations(source, loadObservations(source, Source("o", text + ("Person_1:Person\n" if explicit else ""))))
		env = {"ClockRead": lambda ctx: at, "OutputPreviousRead": lambda req, ctx: previous,
			"RetractionsPendingRead": lambda req, ctx: []}
		return ops.outcome(program, asyncio.run(run(env, program.stages.MappingRun, observationsToJson(state))))

	first = snapshot("2026-01-31")
	second = snapshot(now, first.log)
	assert second.report.implicitCounts == {"T/Person": 1}
	assert bool(second.report.implicitWarnings) == warn
	assert second.status == "Applied"
	assert snapshot(now, first.log, True).report.implicitCounts == {}
