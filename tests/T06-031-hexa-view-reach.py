"""Module: view reach — what views seeded by a source key can retrieve, from the plans of path views: one chain of links
from a root (spec-06 View reach)."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

pytest.importorskip("hexa.shapes")

from onto import Source, loadBinding, loadMapping, loadOntology  # noqa: E402
from onto.handles import sourceQualifiedHandle  # noqa: E402
from onto.integrations.hexa import HexaMappingOperator, HexaViewOperator, ViewDocument, ViewRead  # noqa: E402
from onto.ontology import ViewInput  # noqa: E402
from tests.helpers import specExample  # noqa: E402
from tests.reach import (  # noqa: E402
	ACCESS, ANALYSES_BINDING, ANALYSIS, APPLICATION, CLIENT, CONTACT, CONTACTS, ISSUER, SEARCH, TARGET, analyses, contacts, exchange, links,
)

# -----------------------------------------------------------------------------
#
# TESTS
#
# -----------------------------------------------------------------------------


def test_the_spec_example_lists_what_an_issuers_views_can_retrieve():
	assert exchange().reach(ISSUER, depth=1) == json.loads(specExample("spec-06-hexa", 0, "json"))


@pytest.mark.parametrize("withText", [True, False], ids=["project-value", "project-link"])
def test_a_root_without_projections_can_reach_an_incoming_link(withText):
	source = loadOntology([Source("source.onto", """@ontology Source
Seed
  Id Text {key}
Note
  Parent Seed
  Text Text
""")])
	member = "Text" if withText else "concerns"
	target = loadOntology([Source("target.onto", f"""@ontology Target
@use Source as S
Root
Note
{"  Text Text" if withText else ""}
Note -concerns-> Root
@view Path(id: S/Seed.Id)
  root: Root
  note: Note = root <- concerns
  note.{member}
""")], [source])
	mapping = loadMapping(source, target, Source("notes.map", f"""@mapping Source -> Target
Seed -> Root

Note -> Note
  concerns <- Parent
{"  Text <- Text" if withText else ""}
"""))
	binding = loadBinding(source, Source("notes.bind", """@binding Source format=json
Seed <- $ {id=id}
  Id <- id
Note <- notes[*] {id=id}
  Parent <- ref(Seed, parent)
  Text <- text
"""))
	param = ViewInput("id", "Source/Seed", "Id")
	operator = HexaViewOperator(HexaMappingOperator(source, target), mapping, {"Notes": ViewRead(param, [binding])}, ACCESS)
	plan = asyncio.run(operator.plan("Path", {"id": "1"}, [f"note.{member}"]))
	assert plan["paths"][f"note.{member}"]["hops"][0]["supplier"] == "Notes"
	assert operator.reach(param, depth=0)["links"] == []
	reach = operator.reach(param, depth=1)
	assert reach["links"] == [{"from": "Root", "link": "<- concerns", "to": "Note", "suppliers": ["Notes"]}]
	assert reach["fields"]["Note"] == ({"Text": ["Notes"]} if withText else {})


def test_each_link_and_field_listed_is_supplied_in_the_plan_of_its_path_view():
	result = exchange().reach(ISSUER, depth=1)
	root, = result["roots"]
	for link in result["links"]:
		fields = result["fields"][link["to"]]
		lines = [f"  next.{member}" for member in fields] or [f"  root.{next(iter(result['fields'][root]))}"]
		view = f"@view Path(issuerId: E/Issuer.Id)\n  root: {root}\n  next: {link['to']} = root {link['link']}\n" + "\n".join(lines) + "\n"
		selected = [line.strip() for line in lines]
		plan = asyncio.run(exchange(view).plan("Path", {"issuerId": "C-17"}, selected))
		assert plan["paths"][selected[0]]["hops"][-1]["supplier"] in link["suppliers"], link
		for member, suppliers in fields.items():
			assert plan["fields"][f"next.{member}"] in suppliers, (link, member)
	view = f"@view Root(issuerId: E/Issuer.Id)\n  root: {root}\n" + "".join(f"  root.{member}\n" for member in result["fields"][root])
	plan = asyncio.run(exchange(view).plan("Root", {"issuerId": "C-17"}, [f"root.{member}" for member in result["fields"][root]]))
	assert {member: [plan["fields"][f"root.{member}"]] for member in result["fields"][root]} == result["fields"][root]


def test_a_view_reaches_what_its_records_are_part_of_and_what_the_links_it_follows_discover():
	# The names are in the analysis an application is part of: a path from the application reads them.
	result = analyses().reach(APPLICATION)
	assert ("Application", "-> concernsClient", "Party") in links(result)
	assert result["fields"]["Party"]["Name"] == ["Analysis"]
	# Without the composition, no path from an application discovers the analysis that gives its clients' names; its
	# engagement, reached backwards along the link the analysis is discovered by, still does.
	plain = analyses(TARGET % "").reach(APPLICATION)
	assert ("Application", "-> concernsClient", "Party") in links(plain)
	assert ("Application", "<- resultsIn", "Engagement") in links(plain)
	# A client's analyses, along the link their list is discovered by.
	client = analyses().reach(CLIENT)
	assert client["roots"] == ["Party"]
	assert {(link["from"], link["link"], link["to"]): link["suppliers"] for link in client["links"]}[("Party", "<- hasClient", "Engagement")] == ["ClientAnalyses"]
	assert client["fields"]["Engagement"]["Date"] == ["Analysis"]


def test_a_path_view_the_operator_rejects_lists_nothing():
	# A list of a client's analyses without a link provides their key to every view that reads it: from an application,
	# any path reaching its clients makes it the analysis key's second provider, beside the composition.
	result = analyses(ClientAnalyses=ViewRead(CLIENT, [ANALYSES_BINDING], ANALYSIS)).reach(APPLICATION)
	assert ("Application", "-> concernsClient", "Party") not in links(result)
	assert ("Application", "<- resultsIn", "Engagement") in links(result)
	assert result["fields"]["Engagement"]["Date"] == ["Analysis"]


def test_depth_bounds_the_links_followed_from_a_root():
	result = exchange().reach(ISSUER, depth=0)
	assert (result["roots"], result["links"], result["fields"]) == (["Company"], [], {"Company": {"Code": ["Holdings"], "RegisteredName": ["Holdings"]}})
	deeper = exchange().reach(ISSUER, depth=2)
	assert links(exchange().reach(ISSUER, depth=1)) < links(deeper)
	assert ("Instrument", "<- Instrument", "Dividend") in links(deeper)


def test_a_list_view_is_seeded_by_its_list_read_of_the_keys_rows():
	result = contacts(search=SEARCH).reach(CONTACTS, depth=0)
	assert result["input"] == {"name": "contactIds", "path": "Crm/Contact", "attr": "Id", "many": True}
	assert result["roots"] == ["Person"]
	person = result["fields"]["Person"]
	# The list read gives each row's family name; each contact's own read gives the rest.
	assert (person["Name.Surname"], person["Name.GivenNames"], person["DateOfBirth"]) == (["search"], ["contact"], ["contact"])
	assert contacts(search=SEARCH).reach(CONTACT, depth=0)["fields"]["Person"]["Name.Surname"] == ["contact"]
	with pytest.raises(ValueError, match="no list read of Crm/Contact"):
		contacts().reach(CONTACTS)


def test_reach_needs_a_source_key():
	with pytest.raises(ValueError, match="must be marked"):
		exchange().reach(ViewInput("code", "Exchange/Issuer", "Code"))


@pytest.mark.parametrize(("lines", "found"), [
	("  Price.Low <- Minimum\n", {"Price.Low": "1"}),
	("  Price.High <- Maximum\n", {"Price.High": "2"}),
	("  Price.Low <- Minimum\n  Price.High <- Maximum\n", {"Price.Low": "1", "Price.High": "2"}),
	('  Price <- "3.."\n', {"Price": "3.."}),
], ids=["low", "high", "both", "whole"])
def test_an_open_ended_range_lists_the_bounds_its_lines_write_and_retrieves_them(lines, found):
	source = loadOntology([Source("source.onto", "@ontology Source\nRow\n  Id Text {key}\n  Minimum Number\n  Maximum Number\n")])
	target = loadOntology([Source("target.onto", """@ontology Target
@use Source as S
Offer
  Price Range<Number>
@view Page(id: S/Row.Id)
  offer: Offer
  offer.Price
""")], [source])
	mapping = loadMapping(source, target, Source("offers.map", "@mapping Source -> Target\nRow -> Offer\n" + lines))
	binding = loadBinding(source, Source("rows.bind", "@binding Source format=json\nRow <- $ {id=id}\n  Id <- id\n  Minimum <- min\n  Maximum <- max\n"))
	param = ViewInput("id", "Source/Row", "Id")
	access = SimpleNamespace(rootHandle=lambda key, value, kind: sourceQualifiedHandle(kind, "Source", "Row", value),
		fetch=lambda step, value: ViewDocument({"id": value, "min": 1, "max": 2}, "rows"))
	operator = HexaViewOperator(HexaMappingOperator(source, target), mapping, {"row": ViewRead(param, [binding])}, access)
	# Selecting the range finds it whole or by the bounds it has, which reach names beside it.
	assert operator.reach(param, depth=0)["fields"]["Offer"] == {member: ["row"] for member in sorted({"Price", *found})}
	report = asyncio.run(operator.report("Page", {"id": "r1"}))
	assert {fact.get("member", "Price"): fact["value"] for fact in report["facts"]} == found
	assert (report["coverage"][0]["statuses"], report["gaps"]) == (["supplied"], [])


# EOF
