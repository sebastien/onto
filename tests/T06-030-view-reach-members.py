"""Module: view reach members — the links a population can follow and the fields it can project, as view lines write
them (spec-06 View reach, spec-01 Rooted views)."""

from __future__ import annotations

import pytest

from onto import Source, loadOntology
from onto.ontology.model import Decl, Model, ViewInput, ViewLine, ViewPopulation
from onto.ontology.rooted import RootedView, viewFields, viewLinks
from tests.helpers import specExample

# -----------------------------------------------------------------------------
#
# FIXTURES
#
# -----------------------------------------------------------------------------


FINANCE = Model(loadOntology([Source("finance.onto", specExample("spec-01-ontology"))]))
# A scenario's own treatment of an income: a contextual facet, whose members need a scenario before the income.
ADVICE = Model(loadOntology([Source("advice.onto", """@ontology Advice
Scenario
Income
  Amount Amount
IncomeTreatment of Income {ctx=Scenario}
  IsIncluded Boolean
Scenario -considers-> Income
""")]))
RANGES = Model(loadOntology([Source("ranges.onto", """@ontology Ranges
Size = Small|Large {ordered}
Window =
  Open Range<Date>
Offer
  Price Range<Number>
  * Bands Range<Number>
  Window Window
Terms of Offer
  Sizes Range<Size>
""")]))


def bound(model: Model, owner: str, link: tuple[str, str, str], member: str | None) -> RootedView:
	"""A view binding a population of `owner`, then one along `link`, projecting `member` of the latter or the former."""
	direction, via, kind = link
	populations = [ViewPopulation("a", owner), ViewPopulation("b", kind, "a", via, direction == "<-")]
	line = ViewLine("b", member=member) if member else ViewLine("a", member=viewFields(model, owner)[0])
	return RootedView(model, Decl("view", f"{model.ontology.namespace}/Probe", viewInput=ViewInput("id", "Source/Row", "Id"),
		viewPopulations=populations, viewLines=[line]))


# -----------------------------------------------------------------------------
#
# TESTS
#
# -----------------------------------------------------------------------------


def test_a_population_projects_its_attributes_structured_fields_and_facet_attributes():
	assert viewFields(FINANCE, "Finance/Person") == ["Age", "DateOfBirth", "Email", "Name.FullName", "Name.GivenNames", "Name.Surname",
		"Investor.Horizon", "Investor.RiskTolerance"]
	# Associations project their own attributes; their roles are links.
	assert viewFields(FINANCE, "Finance/Dividend") == ["Amount", "PayableDate"]


def test_a_single_range_projects_whole_or_by_either_bound():
	assert viewFields(RANGES, "Ranges/Offer") == ["Price", "Price.Low", "Price.High", "Bands", "Window.Open", "Window.Open.Low", "Window.Open.High",
		"Terms.Sizes", "Terms.Sizes.Low", "Terms.Sizes.High"]


def test_a_contextual_facets_members_are_not_projected_without_their_context():
	assert viewFields(ADVICE, "Advice/Income") == ["Amount"]


def test_a_population_follows_verbs_roles_and_references_either_way():
	assert viewLinks(FINANCE, "Finance/Company") == [("->", "issues", "Finance/Instrument"), ("<-", "Company", "Finance/Directorship"),
		("<-", "Payer", "Finance/Dividend"), ("<-", "Owner", "Finance/Ownership"), ("<-", "Counterparty", "Finance/Trade")]
	assert viewLinks(FINANCE, "Finance/Dividend") == [("->", "Instrument", "Finance/Instrument"), ("->", "Payer", "Finance/Company")]
	# A link to a type also reaches the types specialising it: a party owning an account may be a person or a company.
	assert {kind for direction, member, kind in viewLinks(FINANCE, "Finance/Ownership") if member == "Owner"} == {
		"Finance/Party", "Finance/Organisation", "Finance/Company", "Finance/Person"}


@pytest.mark.parametrize(("subject", "member", "other", "field"), [
	("Work/Person", "Employer.Office", "Work/Company", "Name"),
	("Work/Job", "Manager", "Work/Person", "Title"),
	("Work/Job", "Details.Office", "Work/Company", "Title"),
], ids=["facet", "association", "structure"])
def test_reference_attributes_are_links_in_both_directions(subject, member, other, field):
	model = Model(loadOntology([Source("work.onto", """@ontology Work
Person
  Name Text
Company
  Name Text
Employer of Person
  Office Company
JobDetails =
  Office Company
Job(Person, Company)
  Details JobDetails
  Manager Person
  Title Text
""")]))
	for owner, link, projection in ((subject, ("->", member, other), "Name"), (other, ("<-", member, subject), field)):
		bound(model, owner, link, projection)
		assert link in viewLinks(model, owner)


@pytest.mark.parametrize("model", [FINANCE, ADVICE, RANGES], ids=["finance", "advice", "ranges"])
def test_every_link_and_field_resolves_as_a_views_lines_resolve_them(model):
	types = [decl.path for decl in model.ontology.decls if decl.kind == "entity" or decl.kind == "relation" and decl.arrow is None]
	for owner in types:
		for link in viewLinks(model, owner):
			members = viewFields(model, link[2])
			if members or viewFields(model, owner):
				bound(model, owner, link, members[0] if members else None)
		for member in viewFields(model, owner):
			RootedView(model, Decl("view", f"{model.ontology.namespace}/Probe", viewInput=ViewInput("id", "Source/Row", "Id"),
				viewPopulations=[ViewPopulation("a", owner)], viewLines=[ViewLine("a", member=member)]))

# EOF
