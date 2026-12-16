"""Module: field lines — the mapping lines writing a view's field, found through an index of what each line writes as
testing every line with `writesViewField` finds them; and a model's verbs, found through an index of the relations as
a scan of the declarations finds them (spec-06 Rooted retrieval)."""

from __future__ import annotations

from dataclasses import replace

import pytest

pytest.importorskip("hexa.shapes")

from onto.integrations.hexa.correspondence import writesViewField  # noqa: E402
from onto.ontology.model import Model, isAssociation  # noqa: E402
from onto.ontology.rooted import fieldFor, viewFields, viewLinks  # noqa: E402
from tests.reach import COMPOSED, analyses, contacts, exchange  # noqa: E402

OPERATORS = {"exchange": exchange, "analyses": lambda: analyses(COMPOSED), "contacts": contacts}


def types(model: Model) -> list[str]:
	return [decl.path for decl in model.ontology.decls if decl.kind == "entity" or isAssociation(decl)]


def everyField(model: Model):
	"""Each field a view can name: a population's fields, and its links as a population line resolves them, before and
	after narrowing to the type reached."""
	for owner in types(model):
		for member in viewFields(model, owner):
			yield fieldFor(model, owner, member)
		for direction, member, kind in viewLinks(model, owner):
			subject, other = (kind, owner) if direction == "<-" else (owner, kind)
			field = fieldFor(model, subject, member, endpoint=other)
			yield from (field, replace(field, other=other))


def scanned(operator, field) -> list[tuple[int, int]]:
	return [(s, l) for s, reader in enumerate(operator.scopes) for l, line in enumerate(reader.scope.lines)
		if not line.candidate and writesViewField(operator.targetModel, reader.scope, line, field)]


@pytest.mark.parametrize("name", OPERATORS)
def test_the_lines_writing_a_field_are_those_writes_view_field_accepts(name):
	operator = OPERATORS[name]()
	fields = list(everyField(operator.targetModel))
	assert fields
	for field in fields:
		assert operator.correspondence.fieldLines(field) == scanned(operator, field), field


@pytest.mark.parametrize("name", OPERATORS)
def test_a_models_verbs_are_those_a_scan_of_its_relations_finds(name):
	model = OPERATORS[name]().targetModel
	relations = [decl for decl in model.ontology.decls if decl.kind == "relation" and decl.arrow]
	verbs = {verb for decl in relations for verb in (decl.arrow.verb, decl.arrow.inverse) if verb}
	for path in types(model):
		lineage = model.lineage(path)
		for verb in verbs:
			expected = []
			for decl in relations:
				if decl.arrow.verb == verb and decl.participants[0].type in lineage:
					expected.append((decl, False))
				elif decl.arrow.inverse == verb and decl.participants[1].type in lineage:
					expected.append((decl, True))
			assert model.verbs(path, verb) == expected, (path, verb)

# EOF
