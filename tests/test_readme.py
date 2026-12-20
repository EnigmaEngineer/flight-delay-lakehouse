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


CONTROLS = REPO / "measurements" / "offset-controls-2026-12-12.json"


def controls_record() -> dict:
    return json.loads(CONTROLS.read_text(encoding="utf-8"))


def controls_fence() -> list:
    body = re.search(
        r"### What each check can see\n\n.*?\n```\n(.*?)\n```\n", readme_text(), re.S
    )
    assert body, "the README has no controls block"
    return body.group(1).splitlines()


def test_the_controls_fence_is_the_renderers_own_output():
    # The same shape as the measured block above. Nine figures in the document and one
    # place they are allowed to come from.
    import sys

    sys.path.insert(0, str(REPO / "scripts"))
    import normalise_month

    assert controls_fence() == normalise_month.render_controls(controls_record()).splitlines()


def test_the_silver_docstring_table_matches_the_record():
    # The module publishes the same table in its own words and that is a second copy.
    # This reads the numbers back out of the docstring and compares them.
    from flightdelay import silver

    rows = controls_record()["configurations"]
    wanted = {
        "block > 0": [
            rows["correct offsets"]["block_positive_violations"],
            rows["DEN out one hour"]["block_positive_violations"],
            rows["DEN out one day high"]["block_positive_violations"],
            rows["Guam and Saipan left wrapped"]["block_positive_violations"],
        ],
        "taxi identity": [
            rows["correct offsets"]["taxi_disagrees"],
            rows["DEN out one hour"]["taxi_disagrees"],
            rows["DEN out one day high"]["taxi_disagrees"],
            rows["Guam and Saipan left wrapped"]["taxi_disagrees"],
        ],
        "chain monotonic": [
            rows["correct offsets"]["chain_violations"],
            rows["DEN out one hour"]["chain_violations"],
            rows["DEN out one day high"]["chain_violations"],
            rows["Guam and Saipan left wrapped"]["chain_violations"],
        ],
    }
    for label, expected in wanted.items():
        line = next(
            ln for ln in silver.__doc__.splitlines() if ln.strip().startswith(label)
        )
        # The label itself ends in a digit on one of these rows, so the counts start
        # after it rather than at the first number on the line.
        counts = line.strip()[len(label):]
        got = [int(tok.replace(",", "")) for tok in counts.split() if _is_count(tok)]
        assert got == expected, f"{label} reads {got} and the record says {expected}"


def _is_count(token: str) -> bool:
    return token.replace(",", "").isdigit()


def test_the_rows_checked_figure_appears_once_and_agrees():
    # 563,591 is quoted in the silver docstring and rendered into the README. Both
    # come from the same run and this is what says so.
    from flightdelay import silver

    rows = controls_record()["configurations"]["correct offsets"]["rows_checked"]
    assert f"{rows:,}" in silver.__doc__
    assert str(rows) in readme_text()


# The gold section was prose that nothing read until 2026-12-16. The run that wrote it
# said so in the README's own limitations list, which is an honest note and not a gate.
# Thirteen figures sat in it and any of them could be edited with the suite still green.

GOLD_SECTION_HEADING = "## The gold star schema"


def gold_record() -> dict:
    records = sorted((REPO / "measurements").glob("gold-*.json"))
    assert records, "no gold record to grade the README against"
    return json.loads(records[-1].read_text(encoding="utf-8"))


def gold_section() -> str:
    text = readme_text()
    start = text.index(GOLD_SECTION_HEADING)
    rest = text[start + len(GOLD_SECTION_HEADING):]
    end = rest.find("\n## ")
    return rest if end == -1 else rest[:end]


#: Figure in the newest gold record against the way the section writes it. The spelled
#: ones are spelled in the prose because they are small, so they are graded as words.
SPELLED = {5: "Five", 7: "seven"}


def _as_written(value: int) -> str:
    return SPELLED.get(value, f"{value:,}")


def gold_figures(record: dict) -> list:
    status = record["link_status"]
    gaps = record["discontinuities"]
    key = record["natural_key"]
    ground = record["ground_minutes_on_usable_links"]
    return [
        ("silver_rows", record["silver_rows"]),
        ("link_status.linked", status["linked"]),
        ("link_status.first_in_window", status["first_in_window"]),
        ("link_status.discontinuous", status["discontinuous"]),
        ("link_status.overlapping", status["overlapping"]),
        ("discontinuities.held_leg_in_the_gap_with_slack", gaps["with_a_held_leg_inside_the_gap_or_a_day_either_side"]),
        ("discontinuities.held_leg_in_the_gap", gaps["with_a_held_leg_inside_the_gap"]),
        ("discontinuities.held_leg_anywhere_in_the_month", gaps["with_a_held_leg_anywhere_in_the_month"]),
        ("discontinuities.unexplained", gaps["unexplained"]),
        ("natural_key.tuples_with_more_than_one_leg", key["tuples_with_more_than_one_leg"]),
        ("natural_key.legs_under_those_tuples", key["legs_under_those_tuples"]),
        ("natural_key.worst_tuple_leg_count", key["worst_tuple_leg_count"]),
        ("ground.p05", ground["p05"]),
        ("ground.p50", ground["p50"]),
        ("ground.p95", ground["p95"]),
    ]


@pytest.mark.parametrize(
    "name,value",
    gold_figures(gold_record()),
    ids=[name for name, _ in gold_figures(gold_record())],
)
def test_a_gold_figure_in_the_prose_matches_the_record(name, value):
    assert _as_written(value) in gold_section(), (
        f"{name} is {_as_written(value)} in the record and the gold section does not say it"
    )


def test_the_gold_section_quotes_no_count_the_record_does_not_carry():
    # The other direction. A figure deleted from the record, or invented in the prose,
    # is invisible to the check above because that one only looks for what is there.
    known = {_as_written(value) for _, value in gold_figures(gold_record())}
    known |= {f"{value:,}" for _, value in gold_figures(gold_record())}
    # Counts only. A year, a percentile label and a bare small number in a sentence are
    # not claims about the batch, and the figures this section makes are all four digits
    # or more or are in the spelled set.
    quoted = set(re.findall(r"\b\d{1,3}(?:,\d{3})+\b", gold_section()))
    assert quoted <= known, f"the gold section quotes {sorted(quoted - known)} and the record does not"


# The attribution section, gated the same way and for the same reason. It was written
# on 2026-12-17 and every figure in it comes out of the newest gold record.

ATTRIBUTION_HEADING = "## Propagated delay against the carrier's own number"


def attribution_section() -> str:
    text = readme_text()
    start = text.index(ATTRIBUTION_HEADING)
    rest = text[start + len(ATTRIBUTION_HEADING):]
    end = rest.find("\n## ")
    return rest if end == -1 else rest[:end]


def attribution_figures(record: dict) -> list:
    fit = record["attribution_best_fit"]
    denominator = record["attribution_denominator"]
    key = record["answer_key_reconciliation"]
    block = record["scheduled_block_control"]
    wall = record["scheduled_arrival_control"]
    late = record["late_aircraft"]
    return [
        ("fit.turns_graded", f"{fit['turns_graded']:,}"),
        ("denominator.not_usable", f"{denominator['not_usable']:,}"),
        ("denominator.no_reported_cause", f"{denominator['no_reported_cause']:,}"),
        ("fit.total_crossing_minutes", str(fit["total_crossing_minutes"])),
        ("fit.best_agreement_minutes", str(fit["best_agreement_minutes"])),
        ("fit.best_agreement_within_tolerance", f"{fit['best_agreement_within_tolerance']:,}"),
        ("fit.model_total_at_best_agreement", f"{fit['model_total_at_best_agreement']:,}"),
        ("fit.carrier_total_minutes", f"{int(fit['carrier_total_minutes']):,}"),
        ("fit.model_over_carrier", str(fit["model_over_carrier_at_best_agreement"])),
        ("fit.best_agreement_share", str(fit["best_agreement_share_of_all_turns"])),
        ("key.rows_carrying_all_five_causes", f"{key['rows_carrying_all_five_causes']:,}"),
        ("key.causes_sum_to_the_arrival_delay", f"{key['causes_sum_to_the_arrival_delay']:,}"),
        ("key.causes_do_not_sum_to_it", str(key["causes_do_not_sum_to_it"])),
        ("key.worst_disagreement_minutes", str(int(key["worst_disagreement_minutes"]))),
        ("block.rows_compared", f"{block['rows_compared']:,}"),
        ("block.disagreeing", str(block["disagreeing"])),
        ("wall.derived_matches_published", f"{wall['derived_matches_published']:,}"),
        ("late.legs_blamed", f"{late['legs_blamed_on_late_aircraft']:,}"),
        ("late.with_a_usable_inbound", f"{late['of_those_with_a_usable_inbound']:,}"),
        ("late.with_no_inbound", f"{late['of_those_with_no_inbound_in_this_data']:,}"),
        ("late.mean_with_a_usable_inbound", str(late["mean_minutes_with_a_usable_inbound"])),
        ("late.mean_with_no_inbound", str(late["mean_minutes_with_no_inbound"])),
    ]


@pytest.mark.parametrize(
    "name,written",
    attribution_figures(gold_record()),
    ids=[name for name, _ in attribution_figures(gold_record())],
)
def test_an_attribution_figure_in_the_prose_matches_the_record(name, written):
    # Bounded so a two digit turn time is not found inside a larger number, and not so
    # tightly that a figure ending a sentence or followed by a comma stops matching.
    # The first version of this pattern refused both and the suite said so.
    pattern = (
        r"(?<![\d.,])" + re.escape(written) + r"(?!,?\d)(?!\.\d)"
    )
    assert re.search(pattern, attribution_section()), (
        f"{name} is {written} in the record and the attribution section does not say it"
    )


def test_the_attribution_section_quotes_no_count_the_record_does_not_carry():
    # The other direction, same as the gold section. Separated counts only, because a
    # turn time and a percentile label are not claims about the batch.
    known = {written for _, written in attribution_figures(gold_record())}
    quoted = set(re.findall(r"\b\d{1,3}(?:,\d{3})+\b", attribution_section()))
    assert quoted <= known, (
        f"the attribution section quotes {sorted(quoted - known)} and the record does not"
    )


# The newest section, gated both directions like the two before it. Figures come out
# of measurements/declarations-*.json and the newest gold record, because the section
# quotes from both. The quarantine counts are gold's and the comparison arms are the
# declaration record's.

DECLARATIONS_HEADING = "## Expectations, grants and the dashboard"


def declarations_record() -> dict:
    records = sorted((REPO / "measurements").glob("declarations-*.json"))
    assert records, "no declaration record has been written"
    return json.loads(records[-1].read_text(encoding="utf-8"))


def declarations_section() -> str:
    text = readme_text()
    start = text.index(DECLARATIONS_HEADING)
    rest = text[start + len(DECLARATIONS_HEADING):]
    end = rest.find("\n## ")
    return rest if end == -1 else rest[:end]


def _every_number_in(value) -> set:
    """Every integer anywhere in a record, as a flat set.

    A flat walk rather than a named list of keys. These two records nest four deep and
    carry per tile rows, and a named list would be a third copy of the same figures that
    goes stale the first time a tile is added.
    """
    found = set()
    if isinstance(value, bool):
        return found
    if isinstance(value, int):
        found.add(value)
    elif isinstance(value, float) and value == int(value):
        found.add(int(value))
    elif isinstance(value, dict):
        for key, item in value.items():
            found |= _every_number_in(key)
            found |= _every_number_in(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            found |= _every_number_in(item)
    elif isinstance(value, str) and value.isdigit():
        found.add(int(value))
    return found


@pytest.mark.parametrize(
    "name,written",
    [
        ("bronze rows compared", "570266"),
        ("rows held", "6,675"),
        ("wrong rule under the loosened predicate", "4,864"),
        ("discontinuous legs banded as slack", "6,899"),
        ("60 to 179 after the fix", "220,097"),
        ("30 to 59 after the fix", "174,884"),
        ("180 or more after the fix", "146,167"),
        ("under 30 after the fix", "9,837"),
        ("30 to 59 before the fix", "245,817"),
        ("180 or more before the fix", "216,176"),
        ("under 30 before the fix", "88,992"),
        ("overlaps reported before the fix", "6,904"),
    ],
)
def test_a_declarations_figure_in_the_prose_matches_a_record(name, written):
    """Each of these has to be in one of the two records, and in the prose.

    Both halves are asserted here, so a figure deleted from a record fails rather than
    quietly stopping being checked.
    """
    known = _every_number_in(declarations_record()) | _every_number_in(gold_record())
    assert int(written.replace(",", "")) in known, f"{name} is not in either record"
    assert written in declarations_section(), f"{name} is {written} and the prose omits it"


def test_the_declarations_section_quotes_no_count_neither_record_carries():
    """The other direction. An invented or stale separated number fails here.

    Graded on 2026-12-18 by changing 220,097 to 220,098, which this refused.
    """
    known = _every_number_in(declarations_record()) | _every_number_in(gold_record())
    separated = {f"{value:,}" for value in known}
    quoted = set(re.findall(r"\b\d{1,3}(?:,\d{3})+\b", declarations_section()))
    assert quoted <= separated, (
        f"the declarations section quotes {sorted(quoted - separated)} and no record does"
    )


def test_the_declarations_section_says_nothing_has_been_deployed():
    """The section describes a pipeline, a grant set and a dashboard, none of which run.

    The same rule as test_the_readme_says_no_cloud_resource_exists, applied to the one
    section most likely to read as though something was shipped.
    """
    section = declarations_section()
    assert "never deployed" in section
    assert "There is no workspace" in section
    assert "has never run" in section
    assert "never been applied" in section


def test_the_declarations_section_names_the_rules_the_pipeline_does_not_enforce():
    """Seven of eight render as expectations and the eighth does not.

    A reader counting rules in the pipeline source would otherwise count seven and
    believe that is the guard.
    """
    from flightdelay import expectations as ex

    section = declarations_section()
    assert "Eight rules" in section
    assert "Seven are a property of one row" in section
    assert len(ex.CODES) == 8
    assert len(ex.expressible()) == 7


def _newest(prefix: str) -> Path:
    """The newest record of a kind, not a record named by hand.

    These were pinned to layout-2026-12-19.json and replay-2026-12-19.json. A re-measure
    writes a new dated file, so the gate went on grading the README against the old one
    and the fresh record was read by nothing. On 2026-12-20 the figures happened to be
    identical and the staleness was invisible. On any day they move, the gate passes the
    README against yesterday.
    """
    found = sorted((REPO / "measurements").glob(f"{prefix}-*.json"))
    assert found, f"no {prefix} record under measurements/"
    return found[-1]


LAYOUT_RECORD = _newest("layout")
REPLAY_RECORD = _newest("replay")


def layout_fences() -> list:
    """Both fenced blocks under the clustering section.

    Two blocks rather than one, because the layout table and the file size sweep are
    separate arms of the same record and a gate reading only the first would leave the
    sweep figures ungated. That is how the 2026-12-18 banding figures got published.
    """
    body = re.search(
        r"## Liquid clustering against partitioning, measured\n(.*?)\n## ",
        readme_text(),
        re.S,
    )
    assert body, "the README has no clustering section"
    return re.findall(r"```\n(.*?)\n```", body.group(1), re.S)


def numeric_values(node, found=None) -> set:
    """Every number the record actually holds, as text.

    Written because the substring form this file used was not a gate. It asked whether
    a token appeared anywhere in the serialised JSON, and in a document of this size
    every one and two digit number appears somewhere, so changing a published figure
    from 1 to 9 passed. Found by making that exact edit and watching 73 checks stay
    green. Values are compared as values here, and a float is matched in both the forms
    a document writes it in.
    """
    if found is None:
        found = set()
    if isinstance(node, bool):
        return found
    if isinstance(node, int):
        found.add(str(node))
    elif isinstance(node, float):
        found.add(repr(node))
        found.add(f"{node:.1f}")
        if node == int(node):
            found.add(str(int(node)))
    elif isinstance(node, str):
        for token in re.findall(r"\b\d[\d.]*\b", node):
            found.add(token.rstrip("."))
    elif isinstance(node, dict):
        for key, value in node.items():
            for token in re.findall(r"\b\d[\d.]*\b", str(key)):
                found.add(token.rstrip("."))
            numeric_values(value, found)
    elif isinstance(node, list):
        for value in node:
            numeric_values(value, found)
    return found


def test_the_clustering_section_has_both_of_its_blocks():
    assert len(layout_fences()) == 2


def test_every_figure_in_the_clustering_blocks_is_in_the_record():
    """The same gate the measured block gets, over today's two blocks.

    Column headings carry no digits so nothing in them is matched. A figure here that
    the record does not hold is a hand edit, which is the one way a document and its
    measurement come apart without anything failing.
    """
    held = numeric_values(json.loads(LAYOUT_RECORD.read_text(encoding="utf-8")))
    missing = []
    for fence in layout_fences():
        for line in fence.splitlines():
            for token in re.findall(r"\b\d[\d.]*\b", line):
                if token.rstrip(".") not in held:
                    missing.append((line.strip(), token))
    assert missing == []


def test_the_clustering_prose_figures_are_in_the_record():
    """The numbers in the sentences, not only the ones in the blocks.

    The row count and the two ratios are quoted in prose and the blocks do not carry
    all of them, so a gate over the blocks alone would miss a reworded figure.
    """
    held = numeric_values(json.loads(LAYOUT_RECORD.read_text(encoding="utf-8")))
    for figure in ("563591", "11501.9", "31.5", "31.6", "1.5"):
        assert figure in held, f"the README quotes {figure} and the record does not hold it"


def test_the_replay_section_names_the_target_that_is_not_idempotent():
    """The README has to carry the defect rather than only the design.

    The quarantine append is the one target a replay damages, and a document that
    described the merge and left that out would be describing a pipeline that is safer
    than the one here.
    """
    record_text = json.loads(REPLAY_RECORD.read_text(encoding="utf-8"))
    assert record_text["targets_not_idempotent"] == ["quarantine_flight_leg"]
    section = re.search(
        r"## Replay, and which targets survive one\n(.*?)\n## ", readme_text(), re.S
    )
    assert section, "the README has no replay section"
    text = section.group(1)
    assert "quarantine_flight_leg" in text
    assert "append" in text


def test_the_readme_does_not_call_the_layout_model_a_benchmark():
    """No wall time was measured and the document must not imply one was."""
    section = re.search(
        r"## Liquid clustering against partitioning, measured\n(.*?)\n## ",
        readme_text(),
        re.S,
    )
    text = section.group(1).lower()
    for word in ("faster", "speedup", "latency", "seconds", "benchmark"):
        assert word not in text, f"the clustering section says {word!r} and nothing timed it"
