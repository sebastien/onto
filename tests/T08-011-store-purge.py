"""Module: store purge — old requests cannot cross the generation boundary (spec-08)."""

import pytest

from onto.store.runtime import ObservationStore, StoreError
from tests.store import BUNDLE, CHECK, FINANCE, NOW, SCOPE, USER, authorize, batch

ID = "Client/Person_U1"
PURGE = {"generation": 1, "reason": "retention"}


def testPurgeAndExplicitRecreation():
	store = ObservationStore(BUNDLE, FINANCE, authorize, clock=lambda: NOW, authorizeServer=lambda request: {**USER, "scope": SCOPE})
	store.append(USER, ID, CHECK)
	store.state(USER, ID)
	with pytest.raises(StoreError) as denied:
		store.purge(USER | {"deny": True}, ID, PURGE)
	assert denied.value.status == 403
	assert store.log(USER, ID)["head"] == 8
	assert store.purge(USER, ID, PURGE)["generation"] == 1
	for table in ("entries", "instances", "versions", "merges", "retries", "reads", "indexed"):
		assert store.db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
	entry, = store.changes(USER)["entries"]
	assert entry["purged"] and entry["generation"] == 1
	for call in (lambda: store.state(USER, ID), lambda: store.log(USER, ID), lambda: store.append(USER, ID, CHECK),
		lambda: store.append(USER, ID, CHECK | {"generation": 1})):
		with pytest.raises(StoreError) as gone:
			call()
		assert gone.value.status == 410
	with pytest.raises(StoreError):
		store.append(USER, ID, CHECK | {"generation": 3})
	body = {"requestId": CHECK["requestId"], "generation": 2,
		"observations": batch("Person_U1.Phones[Home].Number 456", {"Person_U1": "Person"})}
	answer = store.append(USER, ID, body)
	assert answer["generation"] == 2 and answer["head"] == 1
	assert store.append(USER, ID, body) == answer
	for call in (lambda: store.append(USER, ID, CHECK), lambda: store.append(USER, ID, CHECK | {"generation": 1}),
		lambda: store.purge(USER, ID, PURGE), lambda: store.state(USER, ID, {"generation": 1}),
		lambda: store.log(USER, ID, after=1), lambda: store.log(USER, ID, generation=1)):
		with pytest.raises(StoreError) as stale:
			call()
		assert stale.value.status == 410
	assert store.log(USER, ID, generation=2)["entries"][0]["v"] == "456"
	assert store.state(USER, ID)["generation"] == 2
	entry, = store.changes(USER)["entries"]
	assert not entry["purged"] and entry["generation"] == 2


# EOF
