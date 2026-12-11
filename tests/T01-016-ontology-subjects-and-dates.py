"""Precision, shared facet targets and conditions on association roles."""

import pytest

from onto import FormatError, Source, loadObservations, loadOntology, observationsFromJson, observationsToJson, ontologyFromJson, ontologyToJson
from onto.ontology import Operator
from onto.observations.model import parseInterval


def model(body):
	return loadOntology([Source("test.onto", "@ontology A\n" + body)])


def read(ontology, body):
	return loadObservations(ontology, Source("test.obs", "@obs A\n@src s=local\n@src s\n" + body))


HOLDING = """Party
Person < Party
Company < Party
Position
House < Position
Unit < House
Account < Position
Holding(Owner: Party, Position)
Title of Holding {when=Position:House&Owner:Person}
  Note Text
"""


def testParticipantTypes():
	o = model(HOLDING)
	for value in ("u:Unit", "h:House", "?", "p:Position"):
		assert read(o, f"h1:Holding[Title]\n  Owner a:Person\n  Position {value}\n").claims
	for body in ("Position a:Account", "Owner c:Company", "Position [a:Account]"):
		with pytest.raises(FormatError):
			read(o, f"h1:Holding\n  Title.Note ok\n  {body}\n")
	for condition in ("Missing:House", "Position:Party", "Position:Unknown", "Position:House&Owner:House"):
		with pytest.raises(FormatError):
			model(HOLDING.replace("Position:House&Owner:Person", condition))


SHARED = """Party
Person < Party
Account
Task
Subject of Party, Account {extensible}
Note
MoreSubjects of Note {extends=Subject}
Task -concerns/hasTask-> Subject
Assignment(Work: Task, Target: Subject)
Bookmark
  Target Subject
"""


def testSharedSubjects():
	o = model(SHARED)
	data = ontologyToJson(o)
	assert ontologyToJson(ontologyFromJson(data)) == data
	assert ontologyToJson(loadOntology([Source("test.onto", Operator(o).print())])) == data
	for kind in ("Person", "Account", "Note"):
		log = read(o, f"t:Task\nx:{kind}\nx hasTask t\nt concerns x\na:Assignment\n  Target x\nb:Bookmark\n  Target x\n")
		assert observationsFromJson(o, observationsToJson(log)).claims
	with pytest.raises(FormatError):
		read(o, "t:Task\nt concerns t\n")
	for invalid in (SHARED.replace(" {extensible}", ""), SHARED + "Task -concerns-> Note\n",
			SHARED + "Person -hasTask-> Task\n", SHARED.replace("Party, Account", "Party, Missing")):
		with pytest.raises(FormatError):
			model(invalid)


DATES = """Partial = Date {precision=?}
Record
  Built Date {precision=Year}
  Statement Partial {precision=Month}
  Updated Partial
  Exact Date
"""


def testPartialDates():
	o = model(DATES)
	for date in ("2024", "2024-02", "2024-02-29"):
		log = read(o, f"r:Record\n  Built 2024\n  Statement 2024-02\n  Updated {date} {{valid=2024-02}}\n")
		assert log.claims[-1]["v"] == date
		assert observationsFromJson(o, observationsToJson(log)).claims == log.claims
	assert parseInterval("2024-02") == parseInterval("2024-02-01..2024-02-29")
	assert parseInterval("2024") == parseInterval("2024-01-01..2024-12-31")
	for bad in ("Built 2024-01", "Exact 2024", "Updated 2024-13", "Statement 2024-02-29",
			"Updated 2023-02-29", "Updated 2024 {precision=Month}", "Updated 2024 {valid=2024-13}"):
		with pytest.raises(FormatError):
			read(o, "r:Record\n  " + bad + "\n")
	for bad in ("Text {precision=Month}", "Date {precision=Week}", "Date {precision=Year}"):
		with pytest.raises(FormatError):
			model(DATES.replace("Partial = Date {precision=?}", "Partial = " + bad))


def testPartialDateOrderingAndEvidence():
	from onto import reconcileObservations
	from onto.observations.model import compareDates

	assert compareDates("2024", "2024-01") is None
	assert compareDates("2024-02", "2024-02-29") is None
	assert compareDates("2024", "2025-01") == -1
	assert compareDates("2024-03", "2024-02") == 1
	assert compareDates("2024", "2024") == 0
	o = model(DATES)
	for other, conflict in (("2024-02-29", False), ("2025-01", True)):
		log = read(o, f"r:Record\n  Updated 2024\n@src t=other\nr.Updated {other} {{src=t}}\n")
		claims = [c for c in reconcileObservations(o, log).claims if "v" in c]
		assert [c["v"] for c in claims] == ["2024", other]
		assert all(bool(c.get("conflict")) == conflict for c in claims)


def testParticipantConditionAfterRefinementAndInSets():
	o = model(HOLDING.replace("Owner: Party", "Owner: * Party"))
	with pytest.raises(FormatError, match="when"):
		read(o, "h:Holding[Title]\n  Owner [a:Person,b:Company]\n")
	with pytest.raises(FormatError, match="when"):
		read(o, "h:Holding[Title]\n  Position p:Position\np:Account\n")
	assert read(o, "h:Holding[Title]\n  Owner [a:Person,b:Person]\n  Position p:Position\np:Unit\n").claims


CONDITIONED = """PartyStatus = Active|Closed
Party
  Status PartyStatus
Task
Subject of Party {when=Status:Active}
  Label Text
Task -concerns/hasTask-> Subject
Bookmark
  Target Subject
Assignment(Work: Task, Target: Subject)
"""


def testReferenceTypedByFacetImpliesIt():
	o = model(CONDITIONED)
	# No facet claim is needed: the reference implies the facet, and nothing contradicts its condition.
	assert read(o, "t:Task\nx:Party\nt concerns x\n").claims
	assert read(o, "t:Task\nx:Party\n  Status Active\nt concerns x\n").claims
	for reference in ("t concerns x\n", "b:Bookmark\n  Target x\n", "a:Assignment\n  Work t\n  Target x\n"):
		with pytest.raises(FormatError, match="when"):
			read(o, "t:Task\nx:Party\n  Status Closed\n" + reference)
	# Conditions hold per source: another source's value does not contradict this one's reference.
	assert read(o, "t:Task\nx:Party\nt concerns x\n@src o=other\nx.Status Closed {src=o}\n").claims


def testSharedFacetAttributesAreCheckedOnce():
	with pytest.raises(FormatError) as error:
		model("Party\nAccount\nSubject of Party, Account\n  Note Missing\n")
	assert str(error.value).count("unknown 'A/Missing'") == 1


ALIASED = """@use A/Fin as fin
Party
Fin/Position
Fin/House < Fin/Position
Holding(Owner: Party, Position: Fin/Position)
Title of Holding {when=Position:fin/House&Owner:Party}
"""


def testRoleTypesAreStoredAsFullPaths():
	from onto.ontology.facts import modelJson
	from onto.ontology.model import Model, Ontology

	o = model(ALIASED)
	data = ontologyToJson(o)
	title, = [decl for decl in data["decls"] if decl["path"] == "A/Title"]
	assert title["ann"]["when"] == "Position:A/Fin/House&Owner:A/Party"
	assert "{when=Position:Fin/House&Owner:Party}" in Operator(o).print()
	assert ontologyToJson(ontologyFromJson(data)) == data
	# A mapping's context model keeps neither the namespace nor the aliases of each ontology it merges.
	merged = Model(Ontology(namespace="Other", decls=o.decls))
	assert modelJson(merged, validation=True)["facets"]["A/Holding"][0]["conditions"] == [
		{"role": "Position", "type": "A/Fin/House"}, {"role": "Owner", "type": "A/Party"}]


def testInvalidDatesNameTheDate():
	from onto.observations.model import dateBounds

	for text, message in (("2024-13", "Invalid date '2024-13'"), ("2023-02-29", "Invalid date '2023-02-29'"),
			("24-01", "Invalid date '24-01'"), ("2024", "Expected Month precision for '2024'")):
		with pytest.raises(ValueError, match=message):
			dateBounds(text, "Month" if text == "2024" else "?")
