"""Grades the schema definition that both the DDL and the local writer read.

The reason this module exists is that a column list written twice drifts, so what is
worth checking is that the two outputs really do come from the one definition and that
the rendered SQL says what the model says. The column lists themselves are data and a
test asserting them back would be a copy of the data with extra steps.
"""

import pytest

from flightdelay import star


def test_every_table_declares_its_primary_key_as_a_column():
    # A primary key naming a column that does not exist would only surface at the write,
    # and write_table reads this name to find duplicates.
    for table in star.TABLES:
        assert table.primary_key in table.column_names, table.name


def test_the_primary_key_column_is_not_nullable():
    for table in star.TABLES:
        key = next(c for c in table.columns if c.name == table.primary_key)
        assert key.nullable is False, table.name


def test_every_column_carries_a_comment():
    # These render into the Databricks DDL, which is the only description of the model
    # a reader in the workspace gets.
    for table in star.TABLES:
        for column in table.columns:
            assert column.comment.strip(), f"{table.name}.{column.name}"


def test_no_table_declares_the_same_column_twice():
    for table in star.TABLES:
        names = table.column_names
        assert len(names) == len(set(names)), table.name


def test_the_fact_points_at_every_dimension():
    # A dimension nothing joins to is a table nobody reads. The join column is not
    # always the dimension's own key name, because dim_airport plays two roles on the
    # fact and arrives as origin_airport_key and dest_airport_key. The first draft of
    # this check looked for a bare airport_key and failed on correct code.
    fact = star.FACT_FLIGHT_LEG.column_names
    for dimension in star.DIMENSIONS:
        assert any(name.endswith(dimension.primary_key) for name in fact), dimension.name


def test_the_airport_dimension_is_joined_twice():
    # Origin and destination are the same dimension read in two roles, so a change to
    # one of these column names without the other would silently half break the join.
    fact = star.FACT_FLIGHT_LEG.column_names
    roles = [name for name in fact if name.endswith("airport_key")]
    assert roles == ["origin_airport_key", "dest_airport_key"]


def test_the_lookup_covers_every_table():
    assert set(star.BY_NAME) == {table.name for table in star.TABLES}


def test_the_unknown_member_key_is_negative():
    # So it cannot collide with a surrogate, which this project assigns from one upward.
    assert star.UNKNOWN_KEY < 0


def test_the_leg_id_carries_the_origin():
    # The three field tuple is not unique in this feed. The count of tuples where it
    # disagrees with the grain is in the gold record rather than asserted here.
    import datetime as dt

    out = star.leg_id("AA", "100", dt.date(2026, 9, 1), "ATL")
    assert out == "AA-100-2026-09-01-ATL"


def test_two_legs_of_one_through_flight_get_different_ids():
    import datetime as dt

    first = star.leg_id("AA", "100", dt.date(2026, 9, 1), "ATL")
    second = star.leg_id("AA", "100", dt.date(2026, 9, 1), "ORD")
    assert first != second


def test_the_ddl_renders_every_column_of_the_table_it_is_given():
    sql = star.create_table_sql(star.DIM_CARRIER, "cat", "gold")
    for column in star.DIM_CARRIER.columns:
        assert column.name in sql
        # The escaped form, not the raw comment. This test read the raw one until
        # 2026-12-16 and passed while the rendered DDL was unparseable.
        assert star.sql_string(column.comment) in sql


def test_the_ddl_is_qualified_with_the_catalog_and_schema():
    sql = star.create_table_sql(star.DIM_CARRIER, "cat", "gold")
    assert "cat.gold.dim_carrier" in sql


def test_the_ddl_marks_the_key_not_null():
    sql = star.create_table_sql(star.DIM_CARRIER, "cat", "gold")
    assert "carrier_key" in sql
    assert "NOT NULL" in sql


def test_the_ddl_carries_the_grain_as_a_comment():
    # The grain is the thing a reader needs first and it is the thing a star schema is
    # most often wrong about.
    sql = star.create_table_sql(star.FACT_FLIGHT_LEG, "cat", "gold")
    assert star.FACT_FLIGHT_LEG.grain in sql


def test_the_whole_schema_creates_the_schema_before_the_tables():
    sql = star.schema_sql("cat", "gold")
    assert sql.index("CREATE SCHEMA") < sql.index("CREATE TABLE")


def test_every_table_appears_in_the_whole_schema():
    sql = star.schema_sql("cat", "gold")
    for table in star.TABLES:
        assert f"cat.gold.{table.name}" in sql


def test_the_rendered_ddl_has_one_statement_per_table_plus_the_schema():
    sql = star.schema_sql("cat", "gold")
    assert sql.count(";") == len(star.TABLES) + 1


@pytest.mark.parametrize("table", star.TABLES, ids=lambda t: t.name)
def test_no_comment_carries_punctuation_the_prose_rules_forbid(table):
    # These comments are prose and they ship inside the DDL, so the repo gate cannot
    # see them once they are a string literal in a rendered file.
    for column in table.columns:
        assert "--" not in column.comment
        assert ";" not in column.comment
        assert column.comment.count(",") < 3


# A mutation pass over this module on 2026-12-15 left four sites alive. Three are below.
# The fourth is the value of UNKNOWN_KEY and it is an accepted risk, because a check
# asserting the constant equals the literal beside it restates the source line.


def test_a_column_without_an_explicit_nullable_is_nullable():
    # The default matters more than it looks. Flipping it declares every column NOT NULL
    # in the Databricks DDL, and the fact carries a blank late aircraft figure wherever
    # the carrier reported nothing, so the table would reject real rows.
    sql = star.create_table_sql(star.FACT_FLIGHT_LEG, "cat", "gold")
    line = next(l for l in sql.splitlines() if "late_aircraft_minutes" in l)
    assert "NOT NULL" not in line


def test_exactly_one_column_per_table_is_not_null():
    # The key and nothing else. A second one would be a constraint nobody decided on.
    for table in star.TABLES:
        sql = star.create_table_sql(table, "cat", "gold")
        assert sql.count("NOT NULL") == 1, table.name


def test_a_column_definition_is_frozen():
    # These are module level and both renderers read the same objects, so a writable
    # one would let a caller change the schema for everything else in the process.
    import dataclasses

    with pytest.raises(dataclasses.FrozenInstanceError):
        star.DIM_CARRIER.columns[0].name = "something_else"


def test_a_table_definition_is_frozen():
    import dataclasses

    with pytest.raises(dataclasses.FrozenInstanceError):
        star.DIM_CARRIER.name = "something_else"


def test_a_rendered_comment_survives_a_real_sql_parser():
    # Four of these comments carry an apostrophe. A test of the escaping function
    # against its own rule would restate the function, so the judge here is a parser
    # that was not written for this project and does not know what it is grading.
    import sqlite3

    con = sqlite3.connect(":memory:")
    for table in star.TABLES:
        for column in table.columns:
            literal = star.sql_string(column.comment)
            read_back = con.execute(f"SELECT {literal}").fetchone()[0]
            assert read_back == column.comment, f"{table.name}.{column.name}"


def test_no_line_of_the_rendered_schema_leaves_a_quote_open():
    # The whole file, because the defect was in a shared renderer and showed up on four
    # lines across two tables. A spot check on one table would have missed dim_airport.
    sql = star.schema_sql("flightdelay", "gold")
    unbalanced = [line for line in sql.splitlines() if line.count("'") % 2]
    assert unbalanced == []


def test_an_apostrophe_in_a_comment_is_doubled_and_not_stripped():
    # Dropping the apostrophe would also balance the quotes and would silently edit the
    # documentation shipped to the workspace.
    rendered = star.sql_string("the publisher's DepDelay")
    assert rendered == "'the publisher''s DepDelay'"
