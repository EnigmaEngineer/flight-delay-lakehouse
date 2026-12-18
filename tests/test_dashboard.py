"""Grades the dashboard tiles by what they return, not by whether they run.

The reason this file is larger than the tile list deserves is that running clean turned
out to mean very little. On 2026-12-18 all six tiles executed, returned plausible rows,
and one of them was wrong in every row, because the loader declared every column TEXT
and a comparison against a numeric literal stayed lexicographic. So the banding tile is
graded against an answer key computed in Python over the same fixture, and the fixture
carries the two cases that produced the wrong numbers.

The tiles also stay inside the SQL subset SQLite and Databricks both read, which is what
makes any of this possible on a host with no Spark. A tile needing a Databricks only
construct could not be graded here. There is no such tile and the README says so.
"""

import collections
import csv
import re
import sqlite3

import pytest

from flightdelay import dashboard, star
from flightdelay import unity_catalog as uc
from flightdelay import warehouse

ALIASES = {"f": "fact_flight_leg", "d": "dim_date", "c": "dim_carrier", "a": "dim_airport",
           "q": "quarantine_flight_leg"}

COLUMNS = {t.name: set(t.column_names) for t in star.TABLES}
COLUMNS["quarantine_flight_leg"] = set(warehouse.QUARANTINE_COLUMNS)


def test_every_column_a_tile_names_exists_on_the_table_it_names():
    """Read off the SQL, because a declared column list would be a second copy.

    This is the check that catches a typo before whoever opened the page does.
    """
    for tile in dashboard.TILES:
        for alias, column in re.findall(r"\b([a-z])\.([a-z_][a-z0-9_]*)", tile.sql):
            assert alias in ALIASES, f"{tile.name} uses alias {alias}"
            table = ALIASES[alias]
            assert column in COLUMNS[table], f"{tile.name} reads {table}.{column}"


def test_every_table_a_tile_reads_is_mapped_to_a_catalog_name():
    for tile in dashboard.TILES:
        for table in tile.tables:
            assert table in dashboard.TABLE_SOURCES, f"{tile.name} reads {table}"


def test_the_dashboard_principal_can_reach_every_table_the_tiles_read():
    """The gate that passed for a view nothing created.

    It passes honestly now because reach reports absence, and because the view is
    rendered into the DDL. Kept as a tuple comparison so a failure names the table.
    """
    assert dashboard.unreachable_for_dashboard() == ()


def test_the_quarantine_tile_reads_the_view_and_not_the_table_directly():
    """Which is the whole reason the view exists.

    The dashboard's service principal holds SELECT on gold only. Pointed at the
    quarantine schema this tile would be refused, and that refusal would surface as a
    broken tile rather than as a failing check.
    """
    source = dashboard.TABLE_SOURCES["quarantine_flight_leg"]
    assert source == f"{uc.CATALOG}.{uc.GOLD}.quarantine_flight_leg"
    assert uc.reach(uc.DASHBOARD, source) == uc.WHOLE
    assert uc.reach(uc.DASHBOARD, f"{uc.CATALOG}.{uc.QUARANTINE}.flight_leg") == uc.REFUSED


def test_the_view_selects_every_column_the_quarantine_table_has():
    """A view narrower than its table silently drops a column from the tile."""
    sql = dashboard.view_sql()
    for column in warehouse.QUARANTINE_COLUMNS:
        assert f"  {column}" in sql
    assert f"FROM {uc.CATALOG}.{uc.QUARANTINE}.flight_leg" in sql


def test_tile_names_and_titles_are_unique():
    names = [t.name for t in dashboard.TILES]
    assert len(set(names)) == len(names)
    assert len({t.title for t in dashboard.TILES}) == len(names)
    assert all(t.question.endswith("?") for t in dashboard.TILES)


# The fixture below is eleven legs. Six of them exist to put a row in each ground time
# band and the other five are the cases that produced the wrong numbers on 2026-12-18.
FIXTURE_LEGS = [
    # ground_minutes, inbound_leg_id, band this row belongs in
    (-5, "x1", "negative, the legs overlap"),
    (5, "x2", "under 30"),
    (29, "x3", "under 30"),
    (30, "x4", "30 to 59"),
    (59, "x5", "30 to 59"),
    (60, "x6", "60 to 179"),
    # 100 is the row that made the defect visible. As text it sorts below '30', so a
    # lexicographic comparison puts it in the under 30 band.
    (100, "x7", "60 to 179"),
    (179, "x8", "60 to 179"),
    (180, "x9", "180 or more"),
    (2000, "x10", "180 or more"),
]

#: A discontinuous link. It carries an inbound leg id and no ground minutes, because the
#: previous arrival was at another airport. The tile filtered on the id alone and these
#: fell to the ELSE and were counted as three hours or more of slack.
FIXTURE_DISCONTINUOUS = ("x11", None)


def build_fixture(conn):
    """The fact table, typed the way the gold loader types it, with eleven rows."""
    columns = star.FACT_FLIGHT_LEG.column_names
    types = []
    for column in star.FACT_FLIGHT_LEG.columns:
        types.append({"INT": "INTEGER", "DOUBLE": "REAL"}.get(column.sql_type, "TEXT"))
    conn.execute(
        "CREATE TABLE fact_flight_leg ("
        + ", ".join(f"{c} {t}" for c, t in zip(columns, types))
        + ")"
    )
    rows = []
    for index, (ground, inbound, _band) in enumerate(FIXTURE_LEGS):
        row = {c: None for c in columns}
        row["leg_id"] = f"leg{index}"
        row["ground_minutes"] = ground
        row["inbound_leg_id"] = inbound
        row["inbound_status"] = "linked"
        rows.append(tuple(row[c] for c in columns))
    row = {c: None for c in columns}
    row["leg_id"] = "leg-discontinuous"
    row["inbound_leg_id"] = FIXTURE_DISCONTINUOUS[0]
    row["ground_minutes"] = FIXTURE_DISCONTINUOUS[1]
    row["inbound_status"] = "discontinuous"
    rows.append(tuple(row[c] for c in columns))
    conn.executemany(
        f"INSERT INTO fact_flight_leg VALUES ({', '.join('?' for _ in columns)})", rows
    )
    return conn


def test_the_ground_time_bands_match_an_answer_key_computed_in_python():
    """The check that would have caught every wrong number in that tile.

    Python is the answer key because the thing under test is the SQL, and a second SQL
    query would share whatever the first one got wrong about types.
    """
    conn = build_fixture(sqlite3.connect(":memory:"))
    rows = conn.execute(dashboard.GROUND_TIME_BANDS.sql).fetchall()
    conn.close()
    got = {band: legs for band, legs in rows}

    expected = collections.Counter(band for _g, _i, band in FIXTURE_LEGS)
    assert got == dict(expected)
    assert sum(got.values()) == len(FIXTURE_LEGS)


def test_the_banding_tile_leaves_out_a_leg_with_no_ground_time():
    """The discontinuous row, which has an inbound leg id and no ground minutes.

    Asserted as a total rather than as a band, because the defect was that it landed in
    a band rather than that it landed in the wrong one.
    """
    conn = build_fixture(sqlite3.connect(":memory:"))
    rows = conn.execute(dashboard.GROUND_TIME_BANDS.sql).fetchall()
    total = conn.execute("SELECT COUNT(*) FROM fact_flight_leg").fetchone()[0]
    conn.close()
    assert total == len(FIXTURE_LEGS) + 1
    assert sum(legs for _band, legs in rows) == len(FIXTURE_LEGS)


def test_a_text_column_would_put_a_three_digit_ground_time_in_the_wrong_band():
    """The defect itself, reproduced, so the reason for the typed loader stays visible.

    Builds the same fixture with ground_minutes as TEXT and asserts the tile gets it
    wrong. A test asserting the fix without being able to show the break is the shape
    this repository stopped trusting on 2026-12-17.
    """
    conn = sqlite3.connect(":memory:")
    conn.execute(
        "CREATE TABLE fact_flight_leg (leg_id TEXT, ground_minutes TEXT, "
        "inbound_leg_id TEXT, inbound_status TEXT)"
    )
    conn.executemany(
        "INSERT INTO fact_flight_leg VALUES (?, ?, ?, ?)",
        [("a", "100", "x", "linked"), ("b", "60", "x", "linked")],
    )
    rows = dict(conn.execute(dashboard.GROUND_TIME_BANDS.sql).fetchall())
    conn.close()
    # Both legs belong in 60 to 179 and neither lands there. As text '100' sorts below
    # '30' and goes to the first band it clears, and '60' sorts above '180' and falls
    # all the way to the ELSE. Two legs an hour apart, two different wrong answers, and
    # a tile that returned rows and raised nothing.
    assert rows == {"under 30": 1, "180 or more": 1}
    assert "60 to 179" not in rows


def test_a_tile_cannot_be_edited_after_it_is_declared():
    """The SQL is read by the column check, the reach gate and the validation run.

    All three would keep agreeing with each other while describing a query the
    dashboard does not have. Found by mutation testing on 2026-12-18.
    """
    import dataclasses

    with pytest.raises(dataclasses.FrozenInstanceError):
        dashboard.GROUND_TIME_BANDS.sql = "SELECT 1"
