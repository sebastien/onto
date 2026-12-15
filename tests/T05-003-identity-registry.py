"""Spec-05 registry snapshots, independent of allocation and log replay."""

import pytest

from onto import FormatError, Source, loadOntology, loadReferential
from onto.referential import loadRegistry, printRegistry
from tests.helpers import specExample

ONTOLOGIES = [loadOntology([Source("finance", specExample("spec-01-ontology"))]),
	loadOntology([Source("exchange", specExample("spec-04-mapping", 1))])]
REF = loadReferential(ONTOLOGIES, [Source("market-ids.ref", specExample("spec-05-identities"))])
ROWS = specExample("spec-05-identities", 2)


def registry(text):
	return loadRegistry(ONTOLOGIES, REF, Source("market-ids.reg", text))


def testRegistryIsASortedIndexOfTheSpecLinksAndKeys():
	index = registry("\n".join(reversed(ROWS.splitlines())) + "\n" + ROWS)
	assert printRegistry(index) == ROWS
	assert index.lookup("Finance/Person", "key:Email", "jo@example.org") == "Person_1"
	assert index.lookup("Finance/Person", "alias", "Person_Broker_2FClient_2F884") == "Person_1"
	assert index.lookup("Finance/Person", "key:Email", "unknown") is None
	assert printRegistry(registry("")) == ""
	assert printRegistry(registry(ROWS.replace("jo@example.org", '"jo@example.org"'))) == ROWS


@pytest.mark.parametrize("row", [
	"Finance/Person\tPerson_2\tkey:Email\t?", "Finance/Person\tPerson_2\tkey:Email\tnull",
	"Finance/Person\tPerson_1\talias", "Finance/Person\tPerson_1\talias\tPerson_1",
	"Finance/Person\tPerson_0\talias\tPerson_2", "Finance/Person\tPerson_2\tkey:Email\tjo@example.org",
	"Finance/Party\tParty_1\talias\tParty_2", "Finance/Person\tPerson_1\tkey:Name\tJo",
	"Finance/Person\tPerson_1\talias\tCompany_1", "Finance/Person\tPerson_2\talias\tPerson_1",
	"Finance/Person\tPerson_1\talias\tPerson_2\textra",
])
def testBadSnapshotFailsWithItsRow(row):
	with pytest.raises(FormatError, match="market-ids.reg:4"):
		registry(ROWS + row + "\n")


def testResolverDraftUsesHistoryAndNeverReassignsAnAlias():
	from onto.referential import IdentityResolver
	base = registry(ROWS)
	draft = IdentityResolver(REF, base, {"Finance/Person": 7})
	request = dict(namespace="MarketIds", type="Finance/Person", minted=True, source="Person_Crm_2FContact_2F42",
		keys={"Email": "new@example.org"}, lookupOnly=False)
	assert draft({**request, "lookupOnly": True})["handle"] == request["source"]
	assert draft(request) == {"handle": "Person_8", "alias": True}
	assert draft(request) == {"handle": "Person_8", "alias": False}
	assert draft({**request, "keys": {"Email": "jo@example.org"}})["conflict"]
	assert draft({**request, "source": "Person_Crm_2FContact_2F43"})["handle"] == "Person_8"
	assert draft.highWater == {"Finance/Person": 8}
	assert printRegistry(base) == ROWS
	assert registry(printRegistry(draft.snapshot())) == draft.snapshot()
	with pytest.raises(ValueError):
		IdentityResolver(REF, base, {"Finance/Person": 0})
	with pytest.raises(ValueError):
		IdentityResolver(REF, registry(""), {})(request)
