"""Joins the declared expectation set to the transform that actually enforces it.

The Lakeflow pipeline source is rendered from flightdelay.expectations and the local
transform raises codes from the same tuples. Neither of those is evidence that the two
agree, so these read the transform's behaviour and the module's source rather than the
declaration on its own.

What these cannot do is run a Lakeflow pipeline. There is no workspace. The predicates
are graded against real rows by scripts/validate_declarations.py, in SQLite, which is
the closest thing this host has to the engine they are written for.
"""

import dataclasses
import re
from pathlib import Path

import pytest

from flightdelay import expectations as ex
from flightdelay import silver

REPO = Path(__file__).resolve().parents[1]
SILVER_SOURCE = (REPO / "flightdelay" / "silver.py").read_text(encoding="utf-8")


def a_good_row():
    """A row the transform accepts, so a test can spoil one field at a time."""
    return {
        "Cancelled": "0.00",
        "Diverted": "0.00",
        "Origin": "AAA",
        "Dest": "BBB",
        "FlightDate": "2026-09-01",
        "CRSDepTime": "0800",
        "ArrTime": "1000",
        "DepDelay": "0",
        "CRSArrTime": "1000",
        "Reporting_Airline": "XX",
        "Flight_Number_Reporting_Airline": "1",
        "Tail_Number": "N1",
    }


OFFSETS = {"AAA": -300, "BBB": -300}


def test_the_good_row_is_actually_good():
    """Everything below spoils this row, so it has to pass first.

    Without this a typo in the fixture makes every spoiling test pass for the wrong
    reason, which is the shape of a test that cannot fail.
    """
    assert not isinstance(silver.transform(a_good_row(), OFFSETS), silver.Quarantined)


@pytest.mark.parametrize(
    "field,value,code",
    [
        ("Cancelled", "1.00", "cancelled"),
        ("Diverted", "1.00", "diverted"),
        ("Origin", "ZZZ", "no_offset_for_origin"),
        ("Dest", "ZZZ", "no_offset_for_dest"),
        ("CRSDepTime", "", "no_scheduled_departure_time"),
        ("ArrTime", "", "no_actual_arrival_time"),
        ("DepDelay", "", "no_departure_delay"),
    ],
)
def test_each_expressible_rule_is_reachable_in_the_transform(field, value, code):
    """One row per rule, spoiled in one field, reaching the code that rule declares.

    A declared rule the transform can never raise is a rule that describes nothing.
    """
    row = a_good_row()
    row[field] = value
    result = silver.transform(row, OFFSETS)
    assert isinstance(result, silver.Quarantined)
    assert result.code == code


def test_the_inexpressible_rule_is_reachable_too():
    """The arrival day rule, on the real row that trips it.

    This is AA1404 on 2026-08-25, DEN to PHX, reported 4,380 minutes late. That is just
    over three days, and the arrival day search looks one day back and two forward, so
    no candidate day puts the arrival after a departure pushed that far out.

    A real row rather than a crafted one because it is the only row in three landed
    months that reaches this code, and a crafted row would prove the branch runs without
    showing what kind of data gets there. The offsets are the two this project solved
    for DEN and PHX.
    """
    row = {
        "Cancelled": "0.00",
        "Diverted": "0.00",
        "Origin": "DEN",
        "Dest": "PHX",
        "FlightDate": "2026-08-25",
        "CRSDepTime": "0829",
        "ArrTime": "1031",
        "DepDelay": "4380.00",
        "CRSArrTime": "0930",
        "Reporting_Airline": "AA",
        "Flight_Number_Reporting_Airline": "1404",
        "Tail_Number": "N994NN",
    }
    result = silver.transform(row, {"DEN": -360, "PHX": -420})
    assert isinstance(result, silver.Quarantined)
    assert result.code == ex.ARRIVAL_DAY.code
    assert result.carrier == "AA"
    assert result.flight_number == "1404"


def test_every_reject_site_names_a_declared_rule():
    """Counted off the source, which is the only thing that sees an unreachable site.

    A new reject added without an expectation is the drift this module exists to stop,
    and the parametrised tests above cannot catch it because they only walk the rules
    that are declared.
    """
    sites = re.findall(r"return reject\(ex\.([A-Z_]+),", SILVER_SOURCE)
    assert len(sites) == len(ex.EXPECTATIONS)
    assert len(re.findall(r"return reject\(", SILVER_SOURCE)) == len(sites)
    declared = {name for name in dir(ex) if isinstance(getattr(ex, name), ex.Expectation)}
    assert set(sites) <= declared


def test_codes_are_unique_and_every_rule_has_one():
    assert len(set(ex.CODES)) == len(ex.CODES) == len(ex.EXPECTATIONS)
    assert all(rule.code and rule.why for rule in ex.EXPECTATIONS)


def test_exactly_one_rule_has_no_predicate_and_says_why():
    """The count is asserted because it is a claim about the design and not a detail.

    Seven of the eight are a property of one bronze row. The eighth is the answer to a
    search over candidate arrival days, so there is nothing for a per row predicate to
    read. If a second one ever becomes inexpressible that is worth stopping for.
    """
    without = [rule for rule in ex.EXPECTATIONS if not rule.expressible]
    assert [rule.code for rule in without] == [ex.ARRIVAL_DAY.code]
    assert "Derived" in ex.ARRIVAL_DAY.why


def test_every_action_is_one_this_module_declares():
    assert {rule.action for rule in ex.EXPECTATIONS} <= set(ex.ACTIONS)


def test_the_verdict_column_cannot_collide_with_a_feed_column():
    """BTS columns are upper camel and this one starts with an underscore.

    The same reasoning as the rescued column on 2026-12-12. A verdict column colliding
    with a real column would overwrite data rather than annotate it.
    """
    assert ex.VERDICT_COLUMN.startswith("_")
    assert ex.VERDICT_COLUMN not in a_good_row()


def test_the_first_failure_expression_walks_the_rules_in_declaration_order():
    """Order matters because the transform short circuits in that order.

    A CASE in a different order would blame a different rule for the same row, and the
    comparison in scripts/validate_declarations.py is a row by row match on exactly
    that blame. Graded against the declared sequence rather than a literal.
    """
    expression = ex.first_failure_expression()
    positions = [expression.index(f"'{rule.code}'") for rule in ex.expressible()]
    assert positions == sorted(positions)
    assert expression.count("WHEN NOT (") == len(ex.expressible())
    assert ex.ARRIVAL_DAY.code not in expression


def test_the_combined_predicate_holds_every_expressible_rule():
    combined = ex.combined_predicate()
    for rule in ex.expressible():
        assert f"({rule.predicate})" in combined
    assert combined.count(" AND ") == len(ex.expressible()) - 1


def test_the_rendered_pipeline_carries_the_rules_and_names_the_missing_one():
    """The rendered module is the artefact somebody deploys, so it is read as text.

    It also has to carry the rule it cannot enforce, as a comment, because a reader of
    the pipeline would otherwise count seven rules and believe that is all of them.
    """
    source = ex.pipeline_source("flightdelay", "silver")
    for rule in ex.expressible():
        assert rule.predicate in source
        assert rule.code in source
    assert ex.ARRIVAL_DAY.code in source
    assert ex.ARRIVAL_DAY.why in source
    assert "@dlt.expect_all(EXPECTATIONS)" in source
    assert "@dlt.expect_all_or_drop" not in source


def test_the_rendered_pipeline_keeps_both_sides_of_the_split():
    """Quarantine is two tables and one verdict, not a flag.

    Lakeflow has no quarantine action. If this ever renders a drop, the cancelled and
    diverted legs stop reaching the rotation chain pass and the attribution loses its
    inbound for every one of them.
    """
    source = ex.pipeline_source("flightdelay", "silver")
    assert "silver_flight_leg" in source
    assert "quarantine_flight_leg" in source
    assert f"VERDICT = {ex.VERDICT_COLUMN!r}" in source
    assert "filter(F.col(VERDICT))" in source
    assert "filter(~F.col(VERDICT))" in source


def test_a_rule_cannot_be_edited_after_it_is_declared():
    """Three consumers read these and none of them owns them.

    The Lakeflow source is rendered from the predicates, the transform raises the codes
    and the comparison in scripts/validate_declarations.py matches one against the
    other. A consumer that rewrote a predicate in place would leave the comparison
    grading something nobody deployed, and the comparison could not tell.

    Found by mutation testing on 2026-12-18. Flipping frozen to False survived the
    whole suite, which meant nothing here depended on the declaration being a
    declaration.
    """
    with pytest.raises(dataclasses.FrozenInstanceError):
        ex.NOT_CANCELLED.predicate = "1 = 1"
    with pytest.raises(dataclasses.FrozenInstanceError):
        ex.ARRIVAL_DAY.action = ex.DROP
