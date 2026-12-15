"""Spec-05 composite identity policies."""

import pytest

from onto import FormatError, Source, loadOntology, loadReferential, printReferential, referentialFromJson, referentialToJson
from tests.helpers import schemaValidator

MODEL = loadOntology([Source("t", """@ontology T
Company
  Country Text {key}
  Number Text {key}
  * Codes Text {key}
""")])


def policy(options):
	return loadReferential([MODEL], [Source("ids.ref", f"@referential Ids\n@use T as T\nT/Company {options}\n")])


def testCompositePartsRoundTripSeparatelyFromAlternateKeys():
	for sep, member in [("+", "parts"), (",", "keys")]:
		text = f"key=Number{sep}Country from=T"
		ref = policy(text)
		data = referentialToJson(ref)
		schemaValidator("referential").validate(data)
		assert data["policies"][0][member] == ["Number", "Country"]
		assert text in printReferential(referentialFromJson([MODEL], data))


@pytest.mark.parametrize("options", ["key=Number+Number", "key=Country+", "key=Country+Number,Codes",
	"minted key=Country+Number", "key=Country+Codes", "key=Country+Missing"])
def testInvalidCompositePolicy(options):
	with pytest.raises(FormatError):
		policy(options)
