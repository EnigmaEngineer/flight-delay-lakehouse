"""Grades the two functions in the validation script that decide what gets published.

`compare` produces the number the whole day rests on, which is how many rows the SQL
expectations and the Python transform disagree about. `column_types` is the fix for the
tile that ran clean and was wrong in every row.

The rest of that script is driving. It reads a month, loads SQLite and prints, and the
figures it publishes come out of these two.
"""

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import validate_declarations as vd  # noqa: E402

from flightdelay import expectations as ex  # noqa: E402
from flightdelay import star  # noqa: E402
from flightdelay import warehouse  # noqa: E402

KEPT = ""
INEXPRESSIBLE = ex.ARRIVAL_DAY.code


def test_two_identical_verdict_lists_disagree_about_nothing():
    codes = ["cancelled", KEPT, "diverted", KEPT]
    got = vd.compare(codes, list(codes))
    assert got["disagreements"] == 0
    assert got["disagreements_by_pair"] == {}
    assert got["rows"] == 4
    assert got["sql_held"] == got["python_held"] == 2


def test_the_rule_with_no_predicate_disagrees_and_is_not_a_defect():
    """The SQL cannot evaluate it, so it never blames it. That is by construction.

    This is the 2026-08 case, where one leg reported 4,380 minutes late reached a code
    the CASE expression has no branch for.
    """
    got = vd.compare([KEPT, KEPT], [KEPT, INEXPRESSIBLE])
    assert got["disagreements"] == 1
    assert got["disagreements_by_pair"] == {f"sql=kept python={INEXPRESSIBLE}": 1}
    assert got["unexpected_disagreements"] == {}


def test_two_sides_blaming_different_rules_is_a_defect():
    """The 4,864 row case. Both sides held the row and they disagree about why.

    This is the one the first version of the comparison could not see, because it
    compared two booleans and both sides said held. The totals matched exactly.
    """
    got = vd.compare(["no_actual_arrival_time"] * 3, ["cancelled"] * 3)
    assert got["disagreements"] == 3
    assert got["unexpected_disagreements"] == {
        "sql=no_actual_arrival_time python=cancelled": 3
    }
    assert got["sql_held"] == got["python_held"] == 3


def test_a_predicate_that_holds_a_row_the_transform_keeps_is_a_defect():
    got = vd.compare(["cancelled"], [KEPT])
    assert got["unexpected_disagreements"] == {"sql=cancelled python=kept": 1}


def test_a_length_mismatch_stops_rather_than_comparing_what_it_can():
    """Two lists of different length would silently grade the shorter one.

    zip stops at the shorter list, so without this a truncated read would report zero
    disagreements over however many rows it managed.
    """
    with pytest.raises(SystemExit):
        vd.compare([KEPT, KEPT], [KEPT])


def test_the_exercised_rule_list_is_the_union_of_what_both_sides_blamed():
    """A rule that refuses nothing is not graded, whatever the row count says.

    This exists because zero disagreements over 570,266 rows reads as seven predicates
    verified and on 2026-09 it is two. Measured by perturbing a rule that never fires
    and watching the comparison stay clean.
    """
    got = vd.compare(["cancelled", KEPT], [KEPT, "diverted"])
    assert got["rules_this_month_exercised"] == ["cancelled", "diverted"]
    assert INEXPRESSIBLE in got["rules_this_month_did_not_exercise"]
    assert "no_departure_delay" in got["rules_this_month_did_not_exercise"]


def test_the_unexercised_list_keeps_the_declared_order():
    """So two records can be read side by side without sorting them first."""
    got = vd.compare([KEPT], [KEPT])
    assert got["rules_this_month_did_not_exercise"] == list(ex.CODES)


def test_nothing_held_by_either_side_is_still_a_valid_comparison():
    got = vd.compare([KEPT] * 5, [KEPT] * 5)
    assert got["rows"] == 5
    assert got["sql_held"] == 0
    assert got["python_held"] == 0
    assert got["rules_this_month_exercised"] == []


def test_the_fact_table_numeric_columns_are_numeric_in_sqlite():
    """The defect this function exists for.

    ground_minutes as TEXT made the band comparisons lexicographic and every figure in
    that tile wrong. The assertion is on the specific columns the tiles compare against
    a numeric literal, not on the whole table.
    """
    columns = star.FACT_FLIGHT_LEG.column_names
    types = dict(zip(columns, vd.column_types("fact_flight_leg", columns)))
    assert types["ground_minutes"] == "INTEGER"
    assert types["block_minutes"] == "INTEGER"
    assert types["dep_delay_minutes"] == "INTEGER"
    assert types["late_aircraft_minutes"] == "REAL"
    assert types["leg_id"] == "TEXT"
    assert types["inbound_status"] == "TEXT"


def test_every_type_the_star_schema_uses_is_mapped():
    """A type this does not know about has to stop the run.

    Falling back to TEXT is exactly the defect, so a silent fallback would reintroduce
    it the first time a column gains a type nobody mapped.
    """
    used = {column.sql_type for table in star.TABLES for column in table.columns}
    assert used <= set(vd.SQLITE_TYPES)
    for table in star.TABLES:
        assert len(vd.column_types(table.name, table.column_names)) == len(table.columns)


def test_an_unmapped_type_stops_the_run():
    import dataclasses

    original = star.BY_NAME["dim_carrier"]
    spoiled = dataclasses.replace(
        original,
        columns=original.columns[:-1]
        + (star.Column("odd", "GEOGRAPHY", "a type nobody mapped"),),
    )
    star.BY_NAME["dim_carrier"] = spoiled
    try:
        with pytest.raises(SystemExit):
            vd.column_types("dim_carrier", spoiled.column_names)
    finally:
        star.BY_NAME["dim_carrier"] = original


def test_the_quarantine_table_is_all_text_and_is_not_in_the_star():
    """It has no surrogate keys, because a quarantined row never reached silver."""
    types = vd.column_types("quarantine_flight_leg", warehouse.QUARANTINE_COLUMNS)
    assert set(types) == {"TEXT"}
    assert len(types) == len(warehouse.QUARANTINE_COLUMNS)
    assert "quarantine_flight_leg" not in star.BY_NAME


def test_every_numeric_sqlite_type_is_one_the_loader_nulls_an_empty_field_for():
    """CSV has no null and the writer spells one as an empty string.

    An empty string left in an INTEGER column keeps text affinity for that one value,
    which is the same comparison defect one row at a time.
    """
    assert set(vd.NUMERIC_SQLITE_TYPES) == {"INTEGER", "REAL"}
    assert set(vd.SQLITE_TYPES.values()) - set(vd.NUMERIC_SQLITE_TYPES) == {"TEXT"}
