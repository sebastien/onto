"""Module: learn binding formats without overwriting unapproved choices."""

import json

import pytest

from tests.cli import onto

pytest.importorskip("hexa.runtime")


@pytest.fixture
def sidecar(tmp_path, monkeypatch):
	monkeypatch.chdir(tmp_path)
	(tmp_path / "rows.onto").write_text("@ontology Rows\nRow\n  Day Date\n")
	(tmp_path / "rows.bind").write_text("@binding Rows\n@at <- at\nRow <- rows[*] {id=id}\n  Day <- date(day, $format)\n")
	for name, value in [("a", "2026-01-13"), ("b", "2026-02-14"), ("bad", "nonsense")]:
		(tmp_path / f"{name}.json").write_text(json.dumps({"at": "2026-02-15", "rows": [{"id": name, "day": value}]}))
	return tmp_path / "rows.formats"


ARGS = ("formats", "update", "rows.bind", "a.json", "b.json")
PREVIOUS = "path\tformat\tseen\tpin\nrows[*].day\tYYYYMMDD\tYYYYMMDD 1\n"


def testPreviewAndWrite(sidecar):
	status, text, err = onto(*ARGS)
	assert (status, err) == (0, "")
	assert "rows[*].day\tYYYY-MM-DD\tYYYY-MM-DD 2" in text
	assert not sidecar.exists()
	assert onto(*ARGS, "-w")[0] == 0
	assert sidecar.read_text() == text
	assert "YYYY-MM-DD 4" in onto(*ARGS)[1]


def testSwitchNeedsApprovalInStrictMode(sidecar):
	sidecar.write_text(PREVIOUS)
	status, _, err = onto(*ARGS, "-w", "--strict")
	assert status == 1 and "--approve" in err and sidecar.read_text() == PREVIOUS
	assert "formats.change" in onto(*ARGS)[2]
	assert onto(*ARGS, "-w", "--strict", "--approve")[0] == 0
	assert "YYYY-MM-DD 2; YYYYMMDD 1" in sidecar.read_text()


def testRunUsesTheSidecarWithoutUpdatingIt(sidecar):
	previous = "path\tformat\tseen\tpin\nrows[*].day\tDD/MM/YYYY\tDD/MM/YYYY 1\tpin\n"
	sidecar.write_text(previous)
	(sidecar.parent / "ambiguous.json").write_text('{"at":"2026-02-15","rows":[{"id":"a","day":"01/02/2026"}]}')
	status, text, _ = onto("run", "rows.bind", "ambiguous.json")
	assert status == 0 and "2026-02-01" in text
	assert sidecar.read_text() == previous
	assert "formats.mixed" in onto(*ARGS, "ambiguous.json")[2]


def testPinnedAndFailedRuns(sidecar):
	pinned = PREVIOUS.rstrip() + "\tpin\n"
	sidecar.write_text(pinned)
	assert "rows[*].day\tYYYYMMDD\tYYYY-MM-DD 2; YYYYMMDD 1\tpin" in onto(*ARGS, "--strict")[1]
	for path in ("bad.json", "missing.json"):
		assert onto(*ARGS, path, "--strict", "--approve", "-w")[0] == 1
		assert sidecar.read_text() == pinned
	sidecar.write_text("broken")
	assert onto(*ARGS, "-w")[0] == 1
	assert sidecar.read_text() == "broken"


# EOF
