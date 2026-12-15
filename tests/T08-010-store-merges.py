"""Spec-08 confirmed partition merges."""

import pytest
from onto.store.runtime import StoreError
from tests.store import CHECK, USER, appended, batch

KEEP = "Client/Person_U2"
OLD = "Client/Person_U1"
MERGE = {"requestId": "m-12", "absorbed": OLD, "confirmed": True}


def pair():
	store = appended(CHECK)
	store.append(USER, KEEP, {"requestId": "r", "observations": batch("Person_U2.Phones[Home].Number 123", {"Person_U2": "Person"})})
	return store


def testConfirmedMergePreservesHistoryAndRewritesReferences():
	store = pair()
	before = store.log(USER, OLD)["entries"]
	result = store.merge(USER, KEEP, MERGE)
	assert result["head"] == 10 and result["from"] == 2
	assert store.merge(USER, KEEP, MERGE) == result
	entries = store.log(USER, KEEP)["entries"]
	assert len(entries) == 10
	for old, copied in zip(before, entries[1:9], strict=True):
		assert copied == {**old, "seq": old["seq"] + 1, "origin": {"partition": OLD, "generation": 1, "seq": old["seq"]}}
	assert entries[-1]["same"] == ["Person_U2", "Person_U1"]
	assert entries[-1]["by"] == "store:merge"
	assert entries[-1]["src"] == "edit:adviser-app"
	claims = store.state(USER, KEEP)["observations"]["claims"]
	assert any(c.get("v") == {"ref": "Person_U2"} for c in claims)
	assert store.state(USER, OLD)["state"] == "orphaned"
	assert not store.state(USER, OLD)["observations"]["claims"]
	assert store.state(USER, OLD, {"include": ["orphaned"]})["observations"]["claims"]
	assert store.log(USER, OLD)["entries"][-1]["survivor"] == KEEP
	with pytest.raises(StoreError):
		store.append(USER, OLD, {**CHECK, "requestId": "blocked"})


@pytest.mark.parametrize("change", [{"confirmed": False}, {"absorbed": KEEP}, {"requestId": ""}, {"absorbed": "Client/Unknown"}])
def testInvalidMergeDoesNotMoveEitherHead(change):
	store = pair()
	with pytest.raises(StoreError):
		store.merge(USER, KEEP, MERGE | change)
	assert store.state(USER, OLD)["head"] == 8
	assert store.state(USER, KEEP)["head"] == 1


def testBothMergeGrantsAreRequired():
	store = pair()
	for denied in [OLD, KEEP]:
		with pytest.raises(StoreError) as error:
			store.merge(USER | {"deny": denied}, KEEP, MERGE)
		assert error.value.status == 403
	assert store.state(USER, OLD)["state"] == "active"


def testMergeMovesAnchorVersionsAndRetainsOriginalProvenance():
	store = pair()
	store.append(USER, OLD, {"requestId": "phone", "observations": batch("Person_U1.Phones[Home].Number 456", {"Person_U1": "Person"})})
	store.merge(USER, KEEP, MERGE)
	assert store.state(USER, OLD, {"asOf": 9})["observations"]["claims"]
	with pytest.raises(StoreError) as stale:
		store.append(USER, KEEP, {"requestId": "later", "expect": [{"s": "Person_U2", "p": "Phones[Home].Number", "version": 1}],
			"observations": batch("Person_U2.Phones[Home].Number 789", {"Person_U2": "Person"})})
	assert stale.value.status == 409
	third = "Client/Person_U3"
	store.append(USER, third, {"requestId": "r", "observations": batch("Person_U3.Phones[Home].Number 123", {"Person_U3": "Person"})})
	with pytest.raises(StoreError) as reused:
		store.merge(USER, KEEP, MERGE | {"absorbed": third})
	assert reused.value.status == 409
	store.merge(USER, third, MERGE | {"absorbed": KEEP})
	assert store.log(USER, third)["entries"][2]["origin"]["partition"] == OLD
	assert any(c.get("v") == {"ref": "Person_U3"} for c in store.state(USER, third)["observations"]["claims"])


def testAppendCannotForgeMergeAuthor():
	store = pair()
	data = batch("Person_U2.Phones[Home].Number 456", {"Person_U2": "Person"})
	data["claims"][0]["by"] = "store:merge"
	with pytest.raises(StoreError) as forged:
		store.append(USER, KEEP, {"requestId": "fake", "observations": data})
	assert forged.value.status == 400
