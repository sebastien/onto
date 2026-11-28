"""Module: tests.reach — fixtures for view reach (spec-06 View reach): the mapping example's feed read in two steps, needs
analyses that applications are part of, and spec-09's contact search."""

from __future__ import annotations

from types import SimpleNamespace

from onto import Source, loadBinding, loadFunctions, loadMapping, loadOntology
from onto.integrations.hexa import HexaViewOperator, ListPage, ListRead, ViewRead
from onto.integrations.hexa.operations import HexaMappingOperator
from onto.ontology import ViewInput
from onto.referential import loadReferential

from tests.helpers import specExample
from tests.sessions import BINDING as CONTACT_BINDING, CRM, FINANCE as SESSION_FINANCE, MAPPING as SESSION_MAPPING

# -----------------------------------------------------------------------------
#
# FIXTURES
#
# -----------------------------------------------------------------------------


# The mapping example's feed read in two steps (spec-06 View reach): an issuer's holdings, which give its instruments
# without their class or name, then each instrument's own record.
FINANCE_TEXT = specExample("spec-01-ontology")
EXCHANGE = loadOntology([Source("exchange.onto", specExample("spec-04-mapping", 1))])
FINANCE = loadOntology([Source("finance.onto", FINANCE_TEXT)])
MARKETS = loadFunctions([FINANCE], [Source("markets.fn", specExample("spec-04-mapping", 3))])
REFERENTIAL = loadReferential([FINANCE, EXCHANGE], [Source("market-ids.ref", specExample("spec-04-mapping", 4))])
MAPPING = loadMapping(EXCHANGE, FINANCE, Source("exchange-finance.map", specExample("spec-04-mapping", 5)), libraries=[MARKETS], referentials=[REFERENTIAL])
HOLDINGS = loadBinding(EXCHANGE, Source("holdings.bind", specExample("spec-04-mapping", 2).replace("  Name <- trim(name)\n", "").replace("  Class <- class\n", "")))
DETAILS = loadBinding(EXCHANGE, Source("details.bind", """@binding Exchange format=json
@at <- asOf
Instrument <- instruments[*] {id=isin}
  Class <- class
  Name <- trim(name)
"""))
ISSUER, ISIN = ViewInput("issuerId", "Exchange/Issuer", "Id"), ViewInput("isin", "Exchange/Instrument", "Isin")
READS = {"Holdings": ViewRead(ISSUER, [HOLDINGS], ISIN), "Instrument": ViewRead(ISIN, [DETAILS])}
FREQUENCIES = {"1": "Monthly", "3": "Quarterly", "6": "Biannually", "12": "Yearly"}
IMPLEMENTATIONS = {
	"Markets/FrequencyFromInterval": lambda value: FREQUENCIES[value],
	"Markets/IntervalFromFrequency": lambda value: {name: key for key, name in FREQUENCIES.items()}[value],
}
ACCESS = SimpleNamespace(rootHandle=lambda key, value, kind: kind.rsplit("/", 1)[-1] + "_" + value, fetch=lambda step, value: None)


def exchange(views: str = "") -> HexaViewOperator:
	target = loadOntology([Source("finance.onto", FINANCE_TEXT + ("\n@use Exchange as E\n" + views if views else ""))], [EXCHANGE])
	return HexaViewOperator(HexaMappingOperator(EXCHANGE, target, REFERENTIAL, libraries=[MARKETS], implementations=IMPLEMENTATIONS), MAPPING, READS, ACCESS)


# An application is part of the needs analysis it results from, which states its clients' names; a client's analyses are
# listed by client (as in T06-025 "compositions in rooted retrieval").
SOURCE = loadOntology([Source("source.onto", """@ontology Source
Client
  Id Text {key}
  Name Text
Analysis
  Id Text {key}
  Date Date
  * Clients Client
Application
  Id Text {key}
  Analysis Analysis
  * Clients Client
""")])
TARGET = """@ontology Target
@use Source as S
Party
  Id Text {key}
  Name Text
Engagement
  Id Text {key}
  Date Date
Application
  Id Text {key}
Engagement -resultsIn/resultsFromEngagement-> Application ?:*%s
Engagement -hasClient/isClientIn-> Party
Application -concernsClient/hasApplication-> Party
"""
COMPOSED = TARGET % " {part}"
APPLICATION_BINDING = loadBinding(SOURCE, Source("application.bind", """@binding Source name=application format=json
Analysis <- analysis {id=id}
  Id <- id
Application <- $ {id=id}
  Analysis <- ref(Analysis, analysis.id)
  Clients <- ref(Client, clients[*].id)
  Id <- id
Client <- clients[*] {id=id}
  Id <- id
"""))
ANALYSES_BINDING = loadBinding(SOURCE, Source("analyses.bind", """@binding Source name=analyses format=json
Analysis <- analyses[*] {id=id}
  Clients <- ref(Client, clients[*].id)
  Id <- id
"""))
ANALYSIS_BINDING = loadBinding(SOURCE, Source("analysis.bind", """@binding Source name=analysis format=json
Analysis <- $ {id=id}
  Clients <- ref(Client, clients[*].id)
  Date <- date
  Id <- id
Client <- clients[*] {id=id}
  Id <- id
  Name <- name
"""))
APPLICATION = ViewInput("applicationId", "Source/Application", "Id")
ANALYSIS = ViewInput("analysisId", "Source/Analysis", "Id")
CLIENT = ViewInput("clientId", "Source/Client", "Id")


def analyses(target: str = COMPOSED, **changed: ViewRead) -> HexaViewOperator:
	reads = {"Application": ViewRead(APPLICATION, [APPLICATION_BINDING], ANALYSIS, via="Target/Application.resultsFromEngagement"),
		"ApplicationClients": ViewRead(APPLICATION, [APPLICATION_BINDING], CLIENT, via="Target/Application.concernsClient"),
		"ClientAnalyses": ViewRead(CLIENT, [ANALYSES_BINDING], ANALYSIS, via="Target/Party.isClientIn"),
		"Analysis": ViewRead(ANALYSIS, [ANALYSIS_BINDING]), **changed}
	targetOntology = loadOntology([Source("target.onto", target)], [SOURCE])
	referential = loadReferential([targetOntology], [Source("keys.ref", "@referential Keys\n@use Target as T\nT/Party key=Id\nT/Engagement key=Id\nT/Application key=Id\n")])
	mapping = loadMapping(SOURCE, targetOntology, Source("analyses.map", """@mapping Source -> Target referential=Keys
Analysis -> Engagement
  Date <- Date
  Id <- Id
  hasClient <- Clients

Application -> Application
  Id <- Id
  concernsClient <- Clients
  resultsFromEngagement <- Analysis

Client -> Party
  Id <- Id
  Name <- Name
"""), referentials=[referential])
	return HexaViewOperator(HexaMappingOperator(SOURCE, targetOntology, referential), mapping, reads, ACCESS)


def links(result: dict) -> set[tuple[str, str, str]]:
	return {(link["from"], link["link"], link["to"]) for link in result["links"]}


# A CRM's contact search lists contacts by family name; each contact's own record gives the rest (spec-09's example).
CONTACT = ViewInput("contactId", "Crm/Contact", "Id")
CONTACTS = ViewInput("contactIds", "Crm/Contact", "Id", many=True)
SEARCH = ListRead("Crm/Contact", [loadBinding(CRM, Source("contacts.bind", "@binding Crm format=json\nContact <- rows[*] {id=id}\n  Id <- id\n  FamilyName <- familyName\n"))],
	request={"method": "POST", "path": "/contacts/search", "body": {"page": "{page}", "pageSize": "{size}"}},
	parameters={"page": ListPage("number"), "size": ListPage("size")}, total="count")


def contacts(**lists: ListRead) -> HexaViewOperator:
	return HexaViewOperator(HexaMappingOperator(CRM, SESSION_FINANCE), SESSION_MAPPING, {"contact": ViewRead(CONTACT, [CONTACT_BINDING])}, ACCESS, lists=lists)


# EOF
