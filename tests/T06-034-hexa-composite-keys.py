"""Composite identities resolve referenced providers before their contracts."""

import asyncio
import pytest

pytest.importorskip("hexa.shapes")
from hexa.runtime import run
from onto import Source, FormatError, loadOntology, loadMapping, loadObservations, loadReferential, observationsToJson, reconcileObservations
from onto.integrations.hexa.operations import HexaMappingOperator

TYPES = """
Company
  Country Text {key}
  Number Text {key}
Contract
  Provider Company {key}
  Number Text {key}
"""
S, T = [loadOntology([Source(name, "@ontology " + name + " card=?\n" + TYPES)]) for name in ("S", "T")]
MAPPING = """@mapping S -> T referential=Ids
Contract -> Contract
  Provider <- Provider
  Number <- Number
Company -> Company
  Country <- Country
  Number <- Number
"""


def compileMapping(text=MAPPING, restriction="", companyKey="Country+Number"):
	ref = loadReferential([S, T], [Source("ids", "@referential Ids\n@use T as T\nT/Company key=" + companyKey + restriction + "\nT/Contract key=Provider+Number\n")])
	mapping = loadMapping(S, T, Source("map", text), referentials=[ref])
	ops = HexaMappingOperator(S, T, referential=ref)
	return ops, ops.compile(mapping)


def mapped(rows, restriction="", companyKey="Country+Number"):
	ops, program = compileMapping(restriction=restriction, companyKey=companyKey)
	obs = loadObservations(S, Source("o", "@obs S at=2026-12-15\n@src f=fixture\n@src f\n" + rows))
	result = asyncio.run(run({"ClockRead": lambda context: "2026-12-15"}, program.stages.MappingRead, observationsToJson(reconcileObservations(S, obs))))
	log, report = ops.result(program, result)
	assert not report.gaps
	return observationsToJson(log)


def testProviderNumberIsScopedByCanonicalCompany():
	log = mapped("""Contract_1:Contract
  Provider Company_8
  Number 0042
Contract_2:Contract
  Provider Company_9
  Number 0042
Company_8:Company
  Country NZ
  Number 42
Company_9:Company
  Country AU
  Number 42
""")
	contracts = {c["s"]: c["v"]["ref"] for c in log["claims"] if c.get("p") == "Provider"}
	assert len(contracts) == 2
	assert set(contracts.values()) == {"Company__21Text_3ANZ_2BText_3A42", "Company__21Text_3AAU_2BText_3A42"}
	assert all(handle.startswith("Contract__21ref") and handle.endswith("0042") for handle in contracts)


@pytest.mark.parametrize("country,restriction", [("", ""), ("  Country ?\n", ""), ("  Country null\n", ""), ("  Country NZ\n", " from=T")])
def testIncompleteKeysStaySourceQualified(country, restriction):
	log = mapped("Company_8:Company\n  Number 42\n" + country + "Contract_1:Contract\n  Provider Company_8\n  Number 0042\n", restriction)
	assert {c["s"] for c in log["claims"]} == {"Company_S_2FCompany_2F8", "Contract_S_2FContract_2F1"}


def testMissingKeyAssignment():
	with pytest.raises(FormatError, match="key"):
		compileMapping(MAPPING.replace("  Country <- Country\n", ""))


def testSimpleProviderKeyAndRepeatedContractAcrossRows():
	def contract(row):
		log = mapped(f"Company_{row}:Company\n  Number 42\nContract_{row}:Contract\n  Provider Company_{row}\n  Number 0007\n", companyKey="Number")
		return next(c["s"] for c in log["claims"] if c.get("p") == "Provider")
	assert contract("8") == contract("9") == "Contract__21ref_5F3AT_5F2FCompany_3ACompany_5F5F42_2BText_3A0007"


def testEmbeddedSeparatorsCannotCollide():
	log = mapped("""Company_1:Company
  Country A+Text:B
  Number C
Company_2:Company
  Country A
  Number B+Text:C
Company_3:Company
  Country 東京/NZ
  Number 02
""")
	handles = {c["s"] for c in log["claims"]}
	assert len(handles) == 3 and all(h.startswith("Company__21") for h in handles)


def testCyclicReferenceKeyIsRejected():
	from onto.integrations.hexa.compiler import CompileError
	model = "@ontology {} card=?\nCompany\n  Parent Company {{key}}\n  Number Text {{key}}\n"
	source, target = [loadOntology([Source(name, model.format(name))]) for name in ("S", "T")]
	ref = loadReferential([source, target], [Source("ids", "@referential Ids\n@use T as T\nT/Company key=Parent+Number\n")])
	mapping = loadMapping(source, target, Source("map", "@mapping S -> T referential=Ids\nCompany -> Company\n  Parent <- Parent\n  Number <- Number\n"), referentials=[ref])
	with pytest.raises(CompileError, match="Cyclic composite"):
		HexaMappingOperator(source, target, referential=ref).compile(mapping)
