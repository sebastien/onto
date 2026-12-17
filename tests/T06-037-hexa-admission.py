"""Module: hexa admission tests — response contracts and the absence evidence they give (spec-06).

`tests/js/admission.test.js` checks the same cases on the JavaScript runtime.
"""

from __future__ import annotations

import pytest

pytest.importorskip("hexa.shapes")

from hexa.shapes import Bool, Int, either, nullable  # noqa: E402

from onto.integrations.hexa.admission import bindRead, bindScope  # noqa: E402
from onto.integrations.hexa.bundle import condition  # noqa: E402

# -----------------------------------------------------------------------------
#
# TESTS
#
# -----------------------------------------------------------------------------


@pytest.mark.parametrize("value, absent", [([], True), ({}, True), ("", True), (0, True), (None, True), ([0], False), ({"id": 1}, False), ("x", False)])
def testEmptyMembersAreNoEvidenceOfAPopulation(value, absent):
	check = bindRead({"populations": {"App/Item": {"rows": "item"}}}, Int, {})
	assert check(1, {"rows": [{"item": value}]}).emptyTypes == (("App/Item",) if absent else ())


@pytest.mark.parametrize("row", [{}, {"kind": None}, {"kind": 5}])
def testDiscriminatorsMustBeText(row):
	check = bindRead({"discriminator": "kind", "unknown": "unknown item", "cases": {"5": {}, "None": {}}}, Int, {})
	with pytest.raises(ValueError, match="^Invalid discriminator at kind$"):
		check(1, row)


def testDiscriminatorsSelectByTheirLastNamePart():
	check = bindRead({"discriminator": "kind", "unknown": "unknown item", "cases": {"Note": {}}}, Int, {})
	assert check(1, {"kind": "crm.Note"}).document == {"kind": "crm.Note"}
	with pytest.raises(ValueError, match="^unknown item Task$"):
		check(1, {"kind": "crm.Task"})


def testCollectionsNeedNotDeclareAnEmptyType():
	assert bindRead({"collections": [{"path": "rows"}]}, Int, {})(1, {"rows": []}).emptyTypes == ()



def scopeState(*claims):
	return {"instances": {"b": {"type": "CRM/Item"}, "a": {"type": "CRM/Item"}, "other": {"type": "CRM/Other"}},
		"claims": [{"s": s, "p": p, "v": v} for s, p, v in claims]}


def testScopeAcceptsKnownDiscriminators():
	validate = bindScope([{"type": "CRM/Item", "member": "Kind", "accept": condition(either("Home", "Car")), "message": "kind {value}"}])
	validate(scopeState(("a", "Kind", "Home"), ("b", "Kind", "Car"), ("other", "Kind", "Boat")))
	bindScope([])(scopeState())


@pytest.mark.parametrize("claims, message", [
	([], "a: kind None is unknown"),
	([("a", "Kind", None)], "a: kind None is unknown"),
	([("a", "Kind", "Boat")], "a: kind 'Boat' is unknown"),
	([("a", "Kind", False)], "a: kind false is unknown"),
	([("a", "Kind", {"set": ["Home", 1]})], 'a: kind {"set":["Home",1]} is unknown'),
	([("a", "Kind", "Home"), ("b", "Name", "Home")], "b: kind None is unknown"),
	([("a", "Kind", "Home"), ("a", "Kind", "Boat")], "a: kind 'Boat' is unknown"),
])
def testScopeRefusesUnknownDiscriminators(claims, message):
	validate = bindScope([{"type": "CRM/Item", "member": "Kind", "accept": condition(either("Home", "Car")), "message": "kind {value} is unknown"}])
	with pytest.raises(ValueError) as error:
		validate(scopeState(*claims))
	assert str(error.value) == message


def testScopeReadsAMissingDiscriminatorAsNull():
	bindScope([{"type": "CRM/Item", "member": "Kind", "accept": condition(nullable(Bool)), "message": "kind {value}"}])(scopeState())


# EOF
