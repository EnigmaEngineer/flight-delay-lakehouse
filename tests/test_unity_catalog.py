"""Grades the grants by what a principal can reach, not by what was granted.

A list of GRANT statements says what somebody asked for. Reach says what they get, and
the two differ wherever a privilege inherits, wherever the USE chain is incomplete, and
wherever a row filter is absent from a table that needed one.

Nothing here has been applied to a workspace. There is no subscription. What these
grade is the declaration against itself and against the star schema, which catches a
grant naming a table that is not there and a table no grant reaches.
"""

import dataclasses

import pytest

from flightdelay import star
from flightdelay import unity_catalog as uc


def test_reach_reports_absence_separately_from_refusal():
    """The defect found on 2026-12-18, kept graded.

    The first version walked the grants only. A schema level SELECT made every name
    under that schema answer whole, including names nothing creates, so the probe said
    the dashboard could read flightdelay.gold.table_i_invented. The dashboard's own
    gate then passed for a view no DDL declared.

    Graded both directions. An undeclared name is absent and a declared one that the
    grants turn down is refused, and conflating those is what made the gate useless.
    """
    assert uc.reach(uc.DASHBOARD, "flightdelay.gold.table_i_invented") == uc.ABSENT
    assert uc.reach(uc.DASHBOARD, "flightdelay.gold.does_not_exist") == uc.ABSENT
    assert uc.reach(uc.DASHBOARD, "flightdelay.quarantine.flight_leg") == uc.REFUSED
    assert uc.reach(uc.DASHBOARD, "flightdelay.gold.fact_flight_leg") == uc.WHOLE


def test_the_gold_half_of_the_inventory_is_the_star_schema():
    """So a table added to the star cannot stay invisible to the probe.

    The first inventory was built from star.TABLES and therefore could not see the
    quarantine table added the same day. The inventory is declared by hand now, which
    buys the ability to name a view and costs this check.
    """
    gold = [t for t in uc.INVENTORY if t.startswith(f"{uc.CATALOG}.{uc.GOLD}.")]
    declared = {f"{uc.CATALOG}.{uc.GOLD}.{t.name}" for t in star.TABLES}
    assert declared <= set(gold)
    assert set(uc.VIEWS) <= set(gold)
    assert set(gold) == declared | set(uc.VIEWS)


def test_every_declared_object_is_reachable_by_somebody():
    """A table nobody can read is either a mistake or a decision nobody wrote down."""
    for table in uc.INVENTORY:
        verdicts = {uc.reach(p, table) for p in uc.PRINCIPALS}
        assert verdicts - {uc.REFUSED}, f"nothing reaches {table}"
        assert uc.ABSENT not in verdicts


def test_select_without_the_use_chain_reaches_nothing():
    """Unity Catalog needs USE CATALOG and USE SCHEMA before SELECT does anything.

    Graded by asking about a principal that holds no grants at all, which is the same
    position as one holding SELECT and nothing else. A probe that answered whole here
    would be reading the SELECT and skipping the chain.
    """
    for table in uc.INVENTORY:
        assert uc.reach("nobody_in_particular", table) == uc.REFUSED


def test_the_row_filter_leaves_no_carrier_data_readable_whole():
    """The gross-margin finding of 2026-11-01, asserted here rather than hoped for.

    A row filter is bound to one table. Every other table holding something that names
    a carrier is read whole by a principal the filter claims to narrow, unless a grant
    keeps them out. This answers empty today and a new table in gold changes it without
    anybody editing unity_catalog.py.
    """
    assert uc.unfiltered_exposure() == {uc.CARRIER_ANALYST: []}


def test_the_filtered_table_is_actually_filtered_for_the_scoped_principal():
    """And whole for everyone else, which is the half worth stating.

    A filter that narrowed every reader would be a view. This one decides per caller.
    """
    fact = f"{uc.CATALOG}.{uc.GOLD}.{star.FACT_FLIGHT_LEG.name}"
    assert uc.reach(uc.CARRIER_ANALYST, fact) == uc.FILTERED
    assert uc.reach(uc.ANALYST, fact) == uc.WHOLE
    assert uc.reach(uc.ENGINEER, fact) == uc.WHOLE


def test_a_row_filter_names_a_table_and_a_column_that_exist():
    for row_filter in uc.ROW_FILTERS:
        assert row_filter.table in uc.INVENTORY
        table = star.BY_NAME[row_filter.table.split(".")[-1]]
        assert row_filter.column in table.column_names
        assert set(row_filter.applies_to) <= set(uc.PRINCIPALS)


def test_every_grant_names_a_catalog_or_schema_or_table_this_project_declares():
    """A grant on something that is not there is a statement that will fail to apply."""
    schemas = {f"{uc.CATALOG}.{s}" for s in uc.SCHEMAS}
    for grant in uc.GRANTS:
        if len(grant.parts) == 1:
            assert grant.securable == uc.CATALOG
        elif len(grant.parts) == 2:
            assert grant.securable in schemas
        else:
            assert grant.securable in uc.INVENTORY


def test_the_grant_sql_orders_the_use_chain_before_select():
    """Applied in the wrong order the SELECT statements fail on an unusable schema."""
    sql = uc.grant_sql()
    last_use = max(sql.index(line) for line in sql.splitlines() if "`USE " in line)
    first_select = min(sql.index(line) for line in sql.splitlines() if "`SELECT`" in line)
    assert last_use < first_select
    assert sql.count("GRANT ") == len(uc.GRANTS)


def test_no_principal_reaches_bronze():
    """Bronze is absent from SCHEMAS on purpose and that is worth a check.

    Only the pipeline's own identity reads bronze. A grant appearing on it later would
    mean somebody is reading the rescued column by hand.
    """
    assert "bronze" not in uc.SCHEMAS
    assert not [g for g in uc.GRANTS if ".bronze" in g.securable]


def test_table_names_filters_by_schema_and_returns_everything_without_one():
    """Both branches, because mutation testing found the suite called neither.

    On 2026-12-18 three mutants survived here. The schema argument could be inverted,
    the dotted name could be read at the table position instead of the schema position,
    and the comparison could be negated, and the whole suite stayed green. Nothing had
    ever passed a schema.

    The default is every object on purpose. A survey silently scoped to one schema is
    how the quarantine table went unseen in the first place.
    """
    assert uc.table_names() == uc.INVENTORY
    gold = uc.table_names(uc.GOLD)
    assert set(gold) == {t for t in uc.INVENTORY if t.startswith(f"{uc.CATALOG}.{uc.GOLD}.")}
    assert f"{uc.CATALOG}.{uc.QUARANTINE}.flight_leg" not in gold
    assert uc.table_names(uc.QUARANTINE) == (f"{uc.CATALOG}.{uc.QUARANTINE}.flight_leg",)
    assert uc.table_names("no_such_schema") == ()


def test_reach_matrix_narrows_with_its_schema_argument():
    """The matrix reads table_names, so the same hole reached it.

    Asserted on the column set rather than the verdicts, because which tables are in the
    survey is the thing the argument decides.
    """
    assert set(uc.reach_matrix()[uc.ANALYST]) == set(uc.INVENTORY)
    assert set(uc.reach_matrix(uc.GOLD)[uc.ANALYST]) == set(uc.table_names(uc.GOLD))


def test_a_grant_cannot_be_edited_after_it_is_declared():
    """The grants are read by the probe and rendered into SQL by grant_sql.

    A consumer that rewrote one in place would leave the probe describing an access
    model nobody applied. Found by mutation testing on 2026-12-18, where flipping
    frozen to False on both dataclasses survived the whole suite.
    """
    with pytest.raises(dataclasses.FrozenInstanceError):
        uc.GRANTS[0].principal = "somebody_else"
    with pytest.raises(dataclasses.FrozenInstanceError):
        uc.ROW_FILTERS[0].applies_to = ()
