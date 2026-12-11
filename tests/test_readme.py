"""Rebuilds the README's measured block from the committed record.

The block in the document is the measurement script's stdout. This imports the
renderer, feeds it the committed manifest, and compares line for line. A figure
edited in the document and not in the record fails here, and so does the reverse.
"""

import json
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
README = REPO / "README.md"
LATEST = REPO / "measurements" / "latest.json"


def readme_text() -> str:
    return README.read_text(encoding="utf-8")


def measured_fence() -> list:
    body = re.search(r"## Measured\n\n.*?\n```\n(.*?)\n```\n", readme_text(), re.S)
    assert body, "the README has no measured block"
    return body.group(1).splitlines()


def record() -> dict:
    return json.loads(LATEST.read_text(encoding="utf-8"))


def test_the_fence_is_the_scripts_own_output():
    import sys

    sys.path.insert(0, str(REPO / "scripts"))
    import measure

    rebuilt = measure.render(record()).splitlines()
    assert measured_fence() == rebuilt


def test_the_record_and_the_landing_manifest_agree_on_the_months():
    doc = record()
    landing = json.loads((REPO / "measurements" / doc["landing_manifest"]).read_text())
    assert doc["landing"]["months"] == landing["totals"]["months"]
    assert doc["landing"]["archive_bytes"] == landing["totals"]["bytes"]
    assert doc["landing"]["members"] == landing["totals"]["members"]


def test_every_landed_member_agreed():
    """A record published with a member that disagreed would be a published failure."""
    doc = record()
    assert doc["landing"]["members_agreeing"] == doc["landing"]["members"]


def test_the_missing_month_figure_is_a_refusal_and_not_a_file():
    """This is the figure the shape route exists for. A 200 here would mean the
    month was released and the example in the document is stale."""
    probe = record()["missing_month"]
    assert probe is not None
    assert probe["status"] != 200
    assert probe["content_type"].startswith("text/html")


def test_the_readme_says_no_cloud_resource_exists():
    """Said in the document because it is the first thing a reader assumes otherwise.

    A claim about what exists is checkable against the repository, and this one is
    checked against the absence of any state file.
    """
    text = readme_text()
    assert "No cloud resource exists" in text
    assert not list((REPO / "infra").glob("*.tfstate"))


def test_the_readme_quotes_no_figure_the_record_does_not_hold():
    """Every standalone number in the measured block has to appear in the record.

    Catches a hand edited figure, which is the specific way a document and its
    record come apart.
    """
    doc = json.dumps(record())
    missing = []
    for line in measured_fence():
        for token in re.findall(r"\b\d[\d.]*\b", line):
            if token not in doc:
                missing.append((line, token))
    assert missing == []


def test_the_limitations_section_names_the_registry_block():
    """The aircraft dimension is unbuilt for an external reason and the document
    has to say so rather than leave it looking unfinished."""
    text = readme_text()
    assert "Known limitations" in text
    assert "403" in text


@pytest.mark.parametrize("word", ["Excited to share", "deep dive", "seamless", "robust"])
def test_the_readme_avoids_the_phrases_that_read_as_generated(word):
    assert word.lower() not in readme_text().lower()
