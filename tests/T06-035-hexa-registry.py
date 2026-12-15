"""Spec-06 IdentityResolve through mapping and re-runs."""

import asyncio

import pytest

pytest.importorskip("hexa.shapes")
from hexa.runtime import run
from onto import Source, loadOntology, loadMapping, loadObservations, loadReferential, observationsToJson, reconcileObservations
from onto.integrations.hexa.operations import HexaMappingOperator
from onto.referential import IdentityResolver, loadRegistry

S = loadOntology([Source("s", "@ontology S card=?\nContact\n  Email Text\n  Code Text\n")])
T = loadOntology([Source("t", "@ontology T card=?\nPerson\n  Email Text {key}\n  Code Text {key}\n")])


def setup(policy="minted key=Email", mode="strict"):
	ref = loadReferential([S, T], [Source("ids", f"@referential Ids\n@use T as T\nT/Person {policy}\n")])
	mapping = loadMapping(S, T, Source("m", "@mapping S -> T referential=Ids\nContact -> Person\n  Email <- Email\n  Code <- Code\n"), referentials=[ref])
	ops = HexaMappingOperator(S, T, ref, mode=mode)
	host = IdentityResolver(ref, loadRegistry([S, T], ref, Source("r", "")), {"T/Person": 0})
	return ops, ops.compile(mapping), host


def read(parts, rows):
	ops, program, host = parts
	obs = loadObservations(S, Source("o", "@obs S at=2026-12-15\n@src f=fixture\n@src f\n" + rows))
	state = observationsToJson(reconcileObservations(S, obs))
	result = asyncio.run(run({"ClockRead": lambda context: "2026-12-15", "IdentityResolve": host}, program.stages.MappingRead, state))
	return ops.result(program, result)


def testMintedIdentityFollowsBothSourceAndAlternateKey():
	parts = setup()
	log, report = read(parts, "Contact_1:Contact\n  Email a@example.org\nContact_2:Contact\n  Email a@example.org\n")
	assert report.correspondence == {"Contact_1": "Person_1", "Contact_2": "Person_1"}
	assert [c["same"] for c in log.claims if c.get("by") == "ref:Ids"] == [
		["Person_1", "Person_S_2FContact_2F1"], ["Person_1", "Person_S_2FContact_2F2"]]
	log, report = read(parts, "Contact_2:Contact\n  Code A\n")
	assert report.correspondence["Contact_2"] == "Person_1"
	assert not any("same" in c for c in log.claims)


def testAlternateKeyAndConflict():
	parts = setup("key=Code,Email")
	_, report = read(parts, "Contact_1:Contact\n  Code X\n  Email a@example.org\nContact_2:Contact\n  Email a@example.org\n")
	assert set(report.correspondence.values()) == {"Person_X"}
	log, report = read(parts, "Contact_3:Contact\n  Code Y\n  Email a@example.org\n")
	assert report.identityConflicts and not log.claims


@pytest.mark.parametrize("mode,status", [("strict", "Pending"), ("lenient", "Applied")])
def testConflictsHoldStrictRunsAndProtectEarlierRegistrations(mode, status):
	parts = setup("key=Code,Email", mode)
	ops, program, host = parts
	prior, _ = read(parts, "Contact_1:Contact\n  Code X\n  Email a@example.org\n")
	snapshot = host.snapshot()
	obs = loadObservations(S, Source("o", "@obs S at=2026-12-15\n@src f=fixture\n@src f\nContact_2:Contact\n  Code Y\n  Email a@example.org\n"))
	env = {"ClockRead": lambda context: "2026-12-15", "IdentityResolve": host,
		"OutputPreviousRead": lambda request, context: observationsToJson(prior), "RetractionsPendingRead": lambda request, context: []}
	result = ops.outcome(program, asyncio.run(run(env, program.stages.MappingRun, observationsToJson(reconcileObservations(S, obs)))))
	assert result.status == status
	assert result.report.identityConflicts and "identity" in result.report.safeguards
	assert host.snapshot() == snapshot
	assert not result.log["claims"] and not result.log["retractions"]


def testRetainedLogRebuildsAliasesAndKeepsRetiredNumbersReserved():
	from onto import observationsFromJson
	parts = setup()
	log, _ = read(parts, "Contact_4:Contact\n  Email user@example.org\n")
	ref = parts[0].referential
	restored = IdentityResolver.fromLog(T, ref, log)
	assert restored.snapshot() == parts[2].snapshot()
	assert restored.highWater == {"T/Person": 1}
	data = observationsToJson(log)
	link = next(c for c in data["claims"] if "same" in c)
	data["retractions"].append({**link, "n": link["n"] + 1, "at": "2026-12-16"})
	retired = IdentityResolver.fromLog(T, ref, observationsFromJson(T, data))
	assert retired.snapshot().lookup("T/Person", "alias", "Person_S_2FContact_2F4") is None
	_, report = read((*parts[:2], retired), "Contact_5:Contact\n  Email new@example.org\n")
	assert report.correspondence["Contact_5"] == "Person_2"


def testNamespaceRestrictionOnlyPreventsDerivingThePrimaryKey():
	parts = setup("key=Code,Email from=T")
	parts[2]({"namespace": "Ids", "type": "T/Person", "source": "Person_T_2FPerson_2F8",
		"minted": False, "primary": "Person_X", "keys": {"Email": "shared@example.org"}, "lookupOnly": False})
	_, report = read(parts, "Contact_1:Contact\n  Code Y\n  Email shared@example.org\n")
	assert report.correspondence == {"Contact_1": "Person_X"}
