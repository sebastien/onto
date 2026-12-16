"""Module: reviewed ontology overlays (spec-03)."""

import json

import pytest

from onto import FormatError, Source, applyOverlay, loadOntology, ontologyDiff, ontologyFromJson, ontologyToJson
from onto.ontology.model import Model
from tests.cli import onto
from tests.helpers import specExample


def base(body):
	return loadOntology([Source("finance.onto", "@ontology Finance rev=2026-11-10\n" + body)])


def overlay(body):
	return Source("review.overlay", "@overlay Finance rev=2026-11-10\n" + body)


def testReviewedImport():
	source = base("""Person
  Name Text
  InvestmentHorizon Text
  RiskTolerance Text
Company
Dividend
  PayerCode Text
Instrument
  BondCouponRate Number
  BondMaturityDate Date
  InterestFrequency Text
  DerivativeExpiryDate Date
  OptionType Text
  StrikePrice Number
""")
	source.ids = {"Finance/Instrument.BondCouponRate": "rate"}
	result = applyOverlay(source, [Source("example", specExample("spec-03-overlay", 0))])
	assert result.ids["Finance/Instrument.Bond.CouponRate"] == "rate"
	assert result.ids["Dimensions/PersonName.Surname"] == result.ids["Finance/Bond"] == "(overlay)"
	assert Model(result).lookup("Finance/Person", "Name").type.path == "Dimensions/PersonName"
	assert Model(source).lookup("Finance/Person", "Name").type.builtin == "Text"
	assert any("CouponRate" in str(change) and "BondCouponRate" in str(change) for change in ontologyDiff(source, result))
	assert ontologyToJson(ontologyFromJson(ontologyToJson(result))) == ontologyToJson(result)


def testRefineBeforeCombiningMovesAndRewriteUses():
	source = base("""Asset
  1 Rate Text -- Original
  Fee Number
  ~ Total Number <- Rate, Fee
  ~ Other Number <- Total
Copy = Asset.Rate
Quote
  Value Asset.Rate
  ~ Price Number <- Asset.Rate
""")
	first = overlay("Terms of Asset -- Pricing\n  Rate => Yield\n  Total\n")
	second = overlay("@refine Asset.Rate Number {status=inferred}\nTerms of Asset\n  Fee\n")
	result = applyOverlay(source, [first, second])
	model = Model(result)
	rate = model.lookup("Finance/Asset", "Terms.Yield")
	assert (rate.card, rate.type.builtin, rate.doc) == ("1", "Number", "Original")
	assert dict(rate.ann)["status"] == "inferred"
	assert model.get("Finance/Copy").definition.attr == "Terms.Yield"
	assert model.lookup("Finance/Quote", "Value").type.attr == "Terms.Yield"
	assert model.lookup("Finance/Quote", "Price").deps[0].attr == "Terms.Yield"
	assert model.lookup("Finance/Asset", "Other").deps[0].attr == "Terms.Total"
	assert ontologyToJson(ontologyFromJson(ontologyToJson(result))) == ontologyToJson(result)


def testInheritedDependenciesAndNestedReuse():
	source = base("Details =\n  Name Text\nAsset\n  Data Details\nBond < Asset\n  Copy Bond.Data.Name\n  ~ Label Text <- Data\n")
	result = applyOverlay(source, [overlay("Terms of Asset\n  Data => Info")])
	model = Model(result)
	assert model.lookup("Finance/Bond", "Copy").type.attr == "Terms.Info.Name"
	assert model.lookup("Finance/Bond", "Label").deps[0].attr == "Terms.Info"


def testReplacedVocabularyDropsOnlyObsoleteIds():
	source = base("Risk = Low|High\nAsset\n  Risk Low|High\n")
	source.ids = {"Finance/Risk:Low": "l", "Finance/Risk:High": "h", "Finance/Asset.Risk:Low": "a"}
	result = applyOverlay(source, [overlay("Risk = Low|Medium\n@refine Asset.Risk Risk")])
	assert result.ids == {"Finance/Risk": "(overlay)", "Finance/Risk:Low": "l"}


def testReplaceStructureAndRefineExistingFacet():
	source = base("Details = -- Details\n  Old Text\n  Kept Text\nAsset\nTerms of Asset\n  Rate Text\n")
	source.ids = {"Finance/Details": "d", "Finance/Details.Kept": "k", "Finance/Details.Old": "o"}
	result = applyOverlay(source, [overlay("@refine Asset.Terms.Rate Low|High\n@refine Details.Kept Number"),
		overlay("Details =\n  Kept Text\n  Added Date")])
	assert result.ids == {"Finance/Details": "d", "Finance/Details.Kept": "k", "Finance/Details.Added": "(overlay)"}
	assert Model(result).get("Finance/Details").doc == "Details"
	assert Model(result).get("Finance/Details").fields[0].type.builtin == "Number"
	assert Model(result).lookup("Finance/Asset", "Terms.Rate").type.values == ["Low", "High"]


@pytest.mark.parametrize("body", [
	"Terms of Unknown", "Terms of Asset\n  Missing", "Terms of Asset\n  Rate\nOther of Asset\n  Rate",
	"Rate of Asset\n  Rate", "Terms of Asset\n  Rate\n  Fee => Rate", "Asset = Number",
	"T = Text\nT = Date", "T = Unknown", "T = U\nU = T", "@refine Asset.Missing Date",
	"Terms of Asset\n  Rate\n@refine Asset.Terms.Rate Date", "@refine Asset.Rate Date\n@refine Asset.Rate Number",
	"Terms of Asset -- A\nTerms of Asset -- B", "Terms of Asset\nTerms of Quote",
	"Terms of Asset {status=inferred}\nTerms of Asset {status=stated}", "@use One as X\n@use Two as X",
	"Terms of Asset\n   Rate", "Terms of Asset\n  Rate => Bad Name", "Quote", "@refine Asset.Rate",
])
def testInvalidBatchLeavesInputAlone(body):
	source = base("Asset\n  Rate Text\n  Fee Text\nQuote\n")
	before = ontologyToJson(source)
	with pytest.raises(FormatError):
		applyOverlay(source, [overlay(body)])
	assert ontologyToJson(source) == before


def testCommand(tmp_path, monkeypatch):
	monkeypatch.chdir(tmp_path)
	(tmp_path / "base.onto").write_text("@ontology Finance rev=1\nAsset\n  Rate Text\n")
	(tmp_path / "Finance.ids").write_text("Finance/Asset.Rate\trate\n")
	review = tmp_path / "review.overlay"
	review.write_text("@overlay Finance rev=2\nTerms of Asset\n  Rate\nEmpty of Asset\n")
	args = ("overlay", "base.onto", "review.overlay")
	status, text, err = onto(*args)
	assert status == 0 and "Terms of Asset" in text and "rev" in err and "Empty" in err
	assert "Finance/Asset.Terms.Rate\trate" in onto(*args, "--ids")[1]
	assert json.loads(onto(*args, "--json")[1])["result"]["ids"]["Finance/Asset.Terms.Rate"] == "rate"
	review.write_text("@overlay Finance\nTerms of Asset\n  Missing\n")
	assert onto(*args)[:2] == (1, "")


# EOF
