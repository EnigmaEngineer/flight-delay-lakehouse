"""Grades the cost model, and mostly grades its refusals.

The blueprint asked for units per load and a backfill figure. The bundle is serverless
throughout so a unit figure is a rate times a duration, and this project has neither.
Most of what is worth checking here is that nothing invents one.
"""

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))

from flightdelay import cost  # noqa: E402

yaml = pytest.importorskip("yaml")

import cost_model  # noqa: E402


@pytest.fixture
def bundle():
    return yaml.safe_load((REPO / "databricks.yml").read_text(encoding="utf-8"))


def test_a_quote_without_a_rate_is_refused():
    with pytest.raises(cost.CannotQuote) as exc:
        cost.quote(None, 0.5)
    assert "rate" in str(exc.value)


def test_a_quote_without_a_duration_is_refused():
    with pytest.raises(cost.CannotQuote) as exc:
        cost.quote(2.0, None)
    assert "duration" in str(exc.value)


def test_a_quote_refuses_a_zero_or_negative_input():
    for rate, hours in ((0, 1.0), (-1, 1.0), (2.0, 0), (2.0, -0.5)):
        with pytest.raises(cost.CannotQuote):
            cost.quote(rate, hours)


def test_a_quote_is_never_marked_measured():
    """Nothing this repository can produce is a measurement of consumption, and the
    flag is a field rather than a comment so a caller has to see it."""
    q = cost.quote(2.0, 0.5, months=3)
    assert q.measured is False


def test_the_quote_arithmetic_is_rate_times_duration():
    q = cost.quote(4.0, 0.25, months=3)
    assert q.units_per_load == 1.0
    assert q.units_for_backfill == 3.0


def test_a_backfill_of_one_month_is_one_load():
    assert cost.backfill_multiple(1) == 1


def test_a_backfill_of_no_months_is_refused():
    with pytest.raises(cost.CannotQuote):
        cost.backfill_multiple(0)
    with pytest.raises(cost.CannotQuote):
        cost.quote(2.0, 0.5, months=0)


def test_the_backfill_multiple_scales_with_months():
    """A constant cannot be graded, so this grades the relationship instead."""
    assert [cost.backfill_multiple(n) for n in (1, 3, 12)] == [1, 3, 12]
    rate, hours = 2.0, 0.5
    one = cost.quote(rate, hours, months=1).units_for_backfill
    twelve = cost.quote(rate, hours, months=12).units_for_backfill
    assert twelve == one * 12


def test_every_surface_in_this_bundle_is_serverless(bundle):
    """The reason there is no unit figure. A classic compute surface would have a node
    type and a node type is something this model could cost."""
    surfaces = cost.surfaces_from_bundle(bundle)
    assert surfaces
    assert all("serverless" in s.billing for s in surfaces)


def test_the_pipeline_task_is_not_billed_twice(bundle):
    """build_gold has a task that triggers the silver pipeline. The pipeline is already
    a surface, so counting the task as well bills the same compute twice."""
    surfaces = cost.surfaces_from_bundle(bundle)
    keys = [s.key for s in surfaces]
    assert "flight_delay_silver" in keys
    assert "build_gold.silver" not in keys
    assert sum(1 for s in surfaces if s.kind == "pipeline") == 1


def test_an_unscheduled_job_costs_nothing_per_load(bundle):
    surfaces = {s.key: s for s in cost.surfaces_from_bundle(bundle)}
    assert surfaces["replay_month.replay"].runs_per_load == 0
    assert surfaces["build_gold.gold"].runs_per_load == 1


def test_a_continuous_pipeline_is_not_billed_per_load():
    """A load is not the billing unit for something that never stops."""
    b = {"resources": {"pipelines": {"p": {"serverless": True, "continuous": True}}}}
    s = cost.surfaces_from_bundle(b)[0]
    assert "not the billing unit" in s.because


def test_a_surface_added_to_the_bundle_shows_up(bundle):
    """Derived rather than listed. A task added without anybody updating this model is
    the failure the derivation exists to stop."""
    before = len(cost.surfaces_from_bundle(bundle))
    bundle["resources"]["jobs"]["build_gold"]["tasks"].append(
        {"task_key": "invented", "environment_key": "standard",
         "spark_python_task": {"python_file": "scripts/nothing.py"}}
    )
    after = cost.surfaces_from_bundle(bundle)
    assert len(after) == before + 1
    assert any(s.key == "build_gold.invented" for s in after)


def test_the_work_per_load_is_read_from_disk():
    work = {w.layer: w for w in cost.work_per_load()}
    assert "gold fact" in work
    assert work["gold fact"].rows > 500_000
    assert work["gold fact"].bytes_on_disk > 80_000_000
    assert work["quarantine"].rows > 0
    for w in work.values():
        assert w.rows >= 0 and w.bytes_on_disk > 0


def test_work_per_load_reports_nothing_for_an_empty_tree(tmp_path):
    """Absence is its own answer. An empty list is the right result and a crash is not."""
    assert cost.work_per_load(tmp_path) == []


def test_the_record_declares_what_it_cannot_say(bundle):
    doc = cost_model.build(bundle)
    missing = doc["not_available"]
    for key in ("dbu_per_hour", "hours_per_load", "units_per_load", "units_for_backfill"):
        assert missing[key] is None, f"{key} was filled in"
    assert "never run on Databricks" in doc["what_this_is"]
    assert missing["why"]


def test_the_record_separates_measured_from_derived(bundle):
    doc = cost_model.build(bundle)
    assert doc["measured_here"]["work_per_load"]
    assert doc["derived_from_the_bundle"]["surfaces"]
    assert doc["exact_arithmetic"]["loads_per_backfill"] == doc["exact_arithmetic"]["months_landed"]


def test_the_rendered_block_publishes_no_unit_figure(bundle):
    """The specific failure guarded against. A number here would be read as a cost."""
    block = cost_model.render(cost_model.build(bundle))
    assert "units per load                   not available" in block
    assert "DBU per hour" not in block
    assert "$" not in block


def test_the_committed_cost_record_carries_no_invented_rate():
    """Over the file on disk, not over a fresh build. A rate typed into the record by
    hand after the fact is the way this would come apart."""
    found = sorted((REPO / "measurements").glob("cost-*.json"))
    assert found, "no cost record committed"
    record = json.loads(found[-1].read_text(encoding="utf-8"))
    assert record["not_available"]["dbu_per_hour"] is None
    assert record["not_available"]["units_per_load"] is None
    blob = json.dumps(record)
    assert "$" not in blob


def test_the_row_count_is_taken_again_when_the_file_changes(tmp_path):
    """The memo is keyed on size and mtime, so a changed file is re-read. A cache keyed
    on the path alone would serve the old count for the rest of the process."""
    import time
    f = tmp_path / "gold" / "fact_flight_leg" / "fact_flight_leg.csv"
    f.parent.mkdir(parents=True)
    f.write_text("a,b\n1,2\n", encoding="utf-8")
    first = cost.work_per_load(tmp_path)
    assert first[0].rows == 1

    time.sleep(0.01)
    f.write_text("a,b\n1,2\n3,4\n5,6\n", encoding="utf-8")
    second = cost.work_per_load(tmp_path)
    assert second[0].rows == 3


def test_a_quoted_newline_is_one_row_and_not_two(tmp_path):
    """Why this counts with the csv module instead of counting newlines. A newline count
    would report two rows here and inflate a published figure."""
    f = tmp_path / "gold" / "fact_flight_leg" / "fact_flight_leg.csv"
    f.parent.mkdir(parents=True)
    f.write_text('carrier,note\nAA,"line one\nline two"\n', encoding="utf-8")
    assert cost.work_per_load(tmp_path)[0].rows == 1


def test_a_quote_built_directly_is_not_measured_either():
    """Grades the dataclass default rather than the argument quote() passes. The two
    said the same thing, so flipping the default broke nothing and the claim that
    nothing here is a measurement rested on a line no check could see."""
    q = cost.Quote(dbu_per_hour=2.0, hours_per_load=0.5, months=1)
    assert q.measured is False


# The README publishes the block render() produces. A substring test against a
# serialised document is not a gate, so this rebuilds the block from the record and
# compares it line for line, which is the strictly stronger form.

README = REPO / "README.md"


def _published_cost_block() -> list[str]:
    text = README.read_text(encoding="utf-8")
    marker = "work per load, measured on this machine"
    assert marker in text, "the cost block is not in the README"
    start = text.index(marker)
    end = text.index("```", start)
    return text[start:end].rstrip("\n").splitlines()


def test_the_cost_block_is_the_scripts_own_output():
    """A hand edit to any figure in the published block fails here, because the block is
    rebuilt from the committed record rather than searched for tokens."""
    found = sorted((REPO / "measurements").glob("cost-*.json"))
    record = json.loads(found[-1].read_text(encoding="utf-8"))
    assert _published_cost_block() == cost_model.render(record).splitlines()


def test_the_published_cost_block_names_no_unit_figure():
    """The one claim worth checking twice. A number against either of the two blank
    lines would read as a cost that somebody measured."""
    for line in _published_cost_block():
        if line.startswith("units "):
            assert "not available" in line, line


def test_the_readme_says_the_cost_figure_is_absent_rather_than_pending():
    text = README.read_text(encoding="utf-8")
    assert "There is no cost figure." in text
    assert "run on Databricks exactly never" in text
