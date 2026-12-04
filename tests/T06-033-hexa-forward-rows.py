"""Module: the rows of a population reached forward — their fields, and the links leading on from them, come from the
read stating the link to them, else a read keyed by their own type, before any other read that happens to bind rows of
that type (spec-06 Rooted retrieval)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

pytest.importorskip("hexa.shapes")

from onto import Source, loadBinding, loadMapping, loadOntology  # noqa: E402
from onto.integrations.hexa import HexaViewOperator, ViewRead  # noqa: E402
from onto.integrations.hexa.operations import HexaMappingOperator  # noqa: E402
from onto.ontology import ViewInput  # noqa: E402
from onto.referential import loadReferential  # noqa: E402

# -----------------------------------------------------------------------------
#
# FIXTURES
#
# -----------------------------------------------------------------------------


# A matter names its clients, as a CRM's application names the group it is held under; a client's own record gives
# their name and household, and a list of the people a matter mentions names others, with theirs.
SOURCE = loadOntology([Source("source.onto", """@ontology Source
Household
  Id Text {key}
Client
  Id Text {key}
  Name Text
  Household Household
Matter
  Id Text {key}
  * Clients Client
  * Mentions Client
""")])
TARGET = loadOntology([Source("target.onto", """@ontology Target
@use Source as S
Household
  Id Text {key}
Party
  Id Text {key}
  Name Text
Matter
  Id Text {key}
Matter -concernsClient/hasMatterOnFile-> Party
Matter -mentionsClient-> Party
Party -livesIn/hasResident-> Household
@view MatterClients(matterId: S/Matter.Id)
  matter: Matter
  clients: Party = matter -> concernsClient
  households: Household = clients -> livesIn
  clients.Name
  households.Id
@view NamedClients(matterId: S/Matter.Id)
  matter: Matter
  clients: Party = matter -> concernsClient where Name=Ana
  clients.Name
""")], [SOURCE])
MATTER = """@binding Source name=matter format=json
Matter <- $ {id=id}
  Id <- id
  Clients <- ref(Client, clients[*].id)
%s"""
NAMED = "Client <- clients[*] {id=id}\n  Id <- id\n  Name <- name\n"
MATTER_BINDING = loadBinding(SOURCE, Source("matter.bind", MATTER % ""))
NAMED_MATTER_BINDING = loadBinding(SOURCE, Source("named-matter.bind", MATTER % NAMED))
MENTIONS_BINDING = loadBinding(SOURCE, Source("mentions.bind", """@binding Source name=mentions format=json
Matter <- $ {id=id}
  Mentions <- ref(Client, mentions[*].id)
Client <- mentions[*] {id=id}
  Id <- id
  Name <- name
  Household <- ref(Household, householdId)
"""))
CLIENT_BINDING = loadBinding(SOURCE, Source("client.bind", """@binding Source name=client format=json
Client <- $ {id=id}
  Id <- id
  Name <- name
  Household <- ref(Household, householdId)
"""))
REFERENTIAL = loadReferential([TARGET], [Source("keys.ref", """@referential Keys
@use Target as T
T/Household key=Id
T/Party key=Id
T/Matter key=Id
""")])
MAPPING = loadMapping(SOURCE, TARGET, Source("clients.map", """@mapping Source -> Target referential=Keys
Household -> Household
  Id <- Id

Client -> Party
  Id <- Id
  Name <- Name
  livesIn <- Household

Matter -> Matter
  Id <- Id
  concernsClient <- Clients
  mentionsClient <- Mentions
"""), referentials=[REFERENTIAL])
MATTER_KEY = ViewInput("matterId", "Source/Matter", "Id")
CLIENT_KEY = ViewInput("clientId", "Source/Client", "Id")
SEED = {"matterId": "m1"}


def engine(matter) -> HexaViewOperator:
	"""The matter first, then the people it mentions, then each client it names, in catalogue order."""
	catalogue = {"Matter": ViewRead(MATTER_KEY, [matter], CLIENT_KEY), "Mentions": ViewRead(MATTER_KEY, [MENTIONS_BINDING]),
		"Client": ViewRead(CLIENT_KEY, [CLIENT_BINDING])}
	access = SimpleNamespace(describe=lambda step, value: {}, rootHandle=lambda key, value, kind: "Matter_" + value, fetch=lambda step, value: None)
	return HexaViewOperator(HexaMappingOperator(SOURCE, TARGET, REFERENTIAL), MAPPING, catalogue, access)


def planned(matter, field: str = "clients.Name", view: str = "MatterClients") -> dict:
	plan = asyncio.run(engine(matter).plan(view, SEED, [field]))
	return {"links": [hop["supplier"] for hop in plan["paths"][field]["hops"]], "field": plan["fields"][field],
		"steps": [step["step"] for step in plan["steps"]]}


# -----------------------------------------------------------------------------
#
# TESTS
#
# -----------------------------------------------------------------------------


def test_rows_reached_forward_take_their_fields_from_a_read_keyed_by_their_type():
	# The people the matter mentions are read first, but they are other rows: a client's name comes from their own read.
	assert planned(MATTER_BINDING) == {"links": ["Matter"], "field": "Client", "steps": ["Matter", "Client"]}


def test_rows_reached_forward_take_their_fields_from_the_read_stating_the_link_first():
	# The matter names its clients with their names: no other read is needed for them.
	assert planned(NAMED_MATTER_BINDING) == {"links": ["Matter"], "field": "Matter", "steps": ["Matter"]}


def test_links_leading_on_from_rows_reached_forward_come_from_their_own_read():
	# The people the matter mentions live somewhere too, but a client's household is the one their own record names.
	assert planned(MATTER_BINDING, "households.Id") == {"links": ["Matter", "Client"], "field": None, "steps": ["Matter", "Client"]}


def test_filters_on_rows_reached_forward_take_their_evidence_from_their_own_read():
	assert planned(MATTER_BINDING, view="NamedClients") == {"links": ["Matter", "Client"], "field": "Client", "steps": ["Matter", "Client"]}


def test_reach_explores_forward_populations_whose_links_come_from_different_reads():
	# Both paths end in Party but their households are supplied by different reads.
	reach = engine(MATTER_BINDING).reach(MATTER_KEY, depth=2)
	livesIn, = [link for link in reach["links"] if link["link"] == "-> livesIn"]
	assert livesIn["suppliers"] == ["Mentions", "Client"]

# EOF
