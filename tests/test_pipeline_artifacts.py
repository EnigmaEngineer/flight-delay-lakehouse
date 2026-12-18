"""Fails when a generated file on disk disagrees with what generates it.

Three files in this repository are rendered rather than written. The Databricks DDL,
the Lakeflow pipeline module and its settings, and the grant statements. Each is
committed because it is the artefact somebody deploys, and each can therefore be
committed stale.

That is not hypothetical here. The DDL was committed as invalid SQL on 2026-12-16 and
every check passed, because the checks read the column comments and nothing read the
output as SQL. This file reads the output.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import render_pipeline  # noqa: E402

from flightdelay import dashboard, star  # noqa: E402
from flightdelay import unity_catalog as uc  # noqa: E402

DDL = REPO / "warehouse" / "gold_tables.sql"


@pytest.mark.parametrize("path", sorted(render_pipeline.render(uc.CATALOG, uc.SILVER)))
def test_the_rendered_file_on_disk_matches_what_renders_it(path):
    """One case per generated file so a failure names the file.

    The default arguments are the ones scripts/render_pipeline.py uses, so a file
    rendered with other arguments reads as stale here. That is the intended reading.
    """
    expected = render_pipeline.render(uc.CATALOG, uc.SILVER)[path]
    assert path.is_file(), f"{path.name} has never been rendered"
    assert path.read_text(encoding="utf-8") == expected


def test_the_committed_ddl_matches_the_schema_and_the_view():
    """build_gold.py writes this file and the arguments it uses by default are these.

    The view is in the same file because the dashboard reads it and nothing else would
    create it. That is the 2026-12-18 defect, where TABLE_SOURCES named a view and no
    DDL declared one.
    """
    expected = star.schema_sql("flightdelay", "gold") + "\n" + dashboard.view_sql()
    assert DDL.read_text(encoding="utf-8") == expected


def test_the_ddl_declares_the_view_the_dashboard_reads():
    text = DDL.read_text(encoding="utf-8")
    assert f"CREATE VIEW IF NOT EXISTS {dashboard.TABLE_SOURCES['quarantine_flight_leg']}" in text


def test_the_settings_name_every_declared_expectation():
    """Split into the two groups, because the pipeline enforces only one of them.

    Somebody reading the pipeline configuration to find out what it guarantees should
    not have to open the Python to learn that one rule is not in there.
    """
    from flightdelay import expectations as ex

    configuration = render_pipeline.settings(uc.CATALOG, uc.SILVER)["configuration"]
    declared = configuration["expectations.declared"].split(",")
    assert declared == list(ex.CODES)
    by_predicate = configuration["expectations.enforced_by_predicate"].split(",")
    in_transform = configuration["expectations.enforced_in_the_transform"].split(",")
    assert sorted(by_predicate + in_transform) == sorted(declared)
    assert in_transform == [ex.ARRIVAL_DAY.code]


def test_the_pipeline_is_not_left_in_development_mode():
    """Development mode keeps compute warm between runs and does not retry.

    This project has to report Databricks units per load and a pipeline in development
    mode would make that number meaningless.
    """
    configured = render_pipeline.settings(uc.CATALOG, uc.SILVER)
    assert configured["development"] is False
    assert configured["serverless"] is True
    assert "clusters" not in configured
