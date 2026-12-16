"""Grades the discontinuity explanation, which decides a figure the README publishes.

This lives in `scripts/build_gold.py` and had no test until 2026-12-16. On that date the
match was found to be date blind. It asked whether the tail had ever departed the missing
airport in the month, and a gap in this feed runs as long as 27 days, so for the worst
cases the question was close to unconditional. It was answering 2,637 of 6,899 explained
and the figure that survives asking when the held leg flew is 1,947.

The fixtures here are three legs and one held row, which is the smallest shape that can
tell the two readings apart.
"""

import datetime as dt
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import build_gold  # noqa: E402

from flightdelay import gold  # noqa: E402


def leg(leg_id, tail, origin, dest, dep, arr):
    return gold.Leg(
        leg_id=leg_id,
        tail_number=tail,
        origin=origin,
        dest=dest,
        dep_utc=dep,
        arr_utc=arr,
    )


def at(day, hour):
    return dt.datetime(2026, 9, day, hour, 0)


#: The aircraft lands at ORD on the 3rd and next departs from DFW on the 9th. The leg
#: that would have taken it ORD to DFW is the one a quarantine would hold.
INBOUND = leg("in", "N1", "ATL", "ORD", at(3, 8), at(3, 10))
GAPPED = leg("out", "N1", "DFW", "LAX", at(9, 8), at(9, 11))

LINKS = [
    gold.Link(leg=GAPPED, inbound=INBOUND, status=gold.DISCONTINUOUS, ground_minutes=None)
]


def explain(held):
    return build_gold.explain_discontinuities(LINKS, held)


def test_a_held_leg_in_the_gap_explains_it_on_every_reading():
    out = explain({("N1", "ORD", dt.date(2026, 9, 5))})
    assert out["with_a_held_leg_inside_the_gap"] == 1
    assert out["with_a_held_leg_inside_the_gap_or_a_day_either_side"] == 1
    assert out["with_a_held_leg_anywhere_in_the_month"] == 1
    assert out["unexplained"] == 0


def test_a_held_leg_elsewhere_in_the_month_does_not_explain_the_gap():
    # The 26th is nowhere near a gap that closed on the 9th. This is the case the date
    # blind version counted as explained, and it is the whole reason for the fix.
    out = explain({("N1", "ORD", dt.date(2026, 9, 26))})
    assert out["with_a_held_leg_inside_the_gap"] == 0
    assert out["with_a_held_leg_inside_the_gap_or_a_day_either_side"] == 0
    assert out["with_a_held_leg_anywhere_in_the_month"] == 1
    assert out["unexplained"] == 1


def test_a_held_leg_a_day_before_the_gap_is_in_the_published_figure_only():
    # FlightDate is a local calendar date and the bounds are UTC instants, so a day
    # outside is real. The strict count is kept so the slack is visible.
    out = explain({("N1", "ORD", dt.date(2026, 9, 2))})
    assert out["with_a_held_leg_inside_the_gap"] == 0
    assert out["with_a_held_leg_inside_the_gap_or_a_day_either_side"] == 1


def test_a_held_leg_two_days_before_the_gap_is_outside_the_slack():
    # The slack is one day and not an open bound. Widening it is a decision and this is
    # what makes widening it fail here rather than pass quietly.
    out = explain({("N1", "ORD", dt.date(2026, 9, 1))})
    assert out["with_a_held_leg_inside_the_gap_or_a_day_either_side"] == 0


def test_a_held_leg_at_the_wrong_airport_explains_nothing():
    out = explain({("N1", "DEN", dt.date(2026, 9, 5))})
    assert out["with_a_held_leg_anywhere_in_the_month"] == 0
    assert out["unexplained"] == 1


def test_a_held_leg_of_another_aircraft_explains_nothing():
    out = explain({("N2", "ORD", dt.date(2026, 9, 5))})
    assert out["with_a_held_leg_anywhere_in_the_month"] == 0


def test_a_gap_with_no_held_leg_is_unexplained():
    out = explain(set())
    assert out["discontinuous_links"] == 1
    assert out["unexplained"] == 1


def test_a_link_that_is_not_discontinuous_is_not_counted():
    linked = [gold.Link(leg=GAPPED, inbound=INBOUND, status=gold.LINKED, ground_minutes=10)]
    out = build_gold.explain_discontinuities(linked, {("N1", "ORD", dt.date(2026, 9, 5))})
    assert out["discontinuous_links"] == 0
    assert out["unexplained"] == 0


@pytest.mark.parametrize("day", [3, 5, 9])
def test_the_gap_bounds_are_inclusive(day):
    # A leg held on the arrival day or the departure day is in the gap. An exclusive
    # bound would drop the two most likely days of the interval.
    out = explain({("N1", "ORD", dt.date(2026, 9, day))})
    assert out["with_a_held_leg_inside_the_gap"] == 1


def test_the_three_readings_are_ordered():
    # Strict cannot exceed slack and slack cannot exceed date blind, by construction of
    # the intervals. This is a postcondition and it is asserted as a guard on a later
    # edit rather than counted as evidence. See the 2026-12-12 note.
    out = explain({("N1", "ORD", dt.date(2026, 9, 2))})
    assert (
        out["with_a_held_leg_inside_the_gap"]
        <= out["with_a_held_leg_inside_the_gap_or_a_day_either_side"]
        <= out["with_a_held_leg_anywhere_in_the_month"]
    )


# late_aircraft_coverage produces five of the figures this project leans on, including
# the two means that say what dropping the unexplained legs would cost. A mutation pass
# on 2026-12-16 killed none of its fourteen sites, because nothing called it outside the
# build. Published figures out of an ungraded function is the thing this program keeps
# finding, so it is graded here.


class FakeFlight:
    """Only the field the coverage function reads.

    A stub rather than a SilverFlight, because building a real one needs offsets and a
    parsed row and the function under test reads exactly one attribute.
    """

    def __init__(self, late):
        self.late_aircraft_minutes = late


def coverage(rows):
    """rows is (leg_id, late_minutes, usable)."""
    links = []
    by_id = {}
    for leg_id, late, usable in rows:
        this = leg(leg_id, "N1", "ATL", "ORD", at(3, 8), at(3, 10))
        links.append(
            gold.Link(
                leg=this,
                inbound=INBOUND if usable else None,
                status=gold.LINKED if usable else gold.FIRST_IN_WINDOW,
                ground_minutes=10 if usable else None,
            )
        )
        by_id[leg_id] = FakeFlight(late)
    return build_gold.late_aircraft_coverage(links, by_id)


def test_a_leg_the_carrier_does_not_blame_is_not_in_the_denominator():
    out = coverage([("a", None, True), ("b", 0.0, True), ("c", 30.0, True)])
    assert out["legs_blamed_on_late_aircraft"] == 1
    assert out["minutes_blamed"] == 30.0


def test_a_blamed_leg_with_a_usable_inbound_is_counted_on_both_sides():
    out = coverage([("a", 40.0, True)])
    assert out["legs_blamed_on_late_aircraft"] == 1
    assert out["of_those_with_a_usable_inbound"] == 1
    assert out["of_those_with_no_inbound_in_this_data"] == 0
    assert out["minutes_with_a_usable_inbound"] == 40.0
    assert out["minutes_with_no_inbound_in_this_data"] == 0.0


def test_a_blamed_leg_with_no_usable_inbound_lands_in_the_orphan_figures():
    # This is the number the attribution cannot reproduce for a reason that has nothing
    # to do with the model, so it has to come out separately and not as a remainder.
    out = coverage([("a", 90.0, False)])
    assert out["of_those_with_a_usable_inbound"] == 0
    assert out["of_those_with_no_inbound_in_this_data"] == 1
    assert out["minutes_with_a_usable_inbound"] == 0.0
    assert out["minutes_with_no_inbound_in_this_data"] == 90.0


def test_the_two_means_are_each_over_their_own_count():
    # The whole point of reporting both is comparing them. A mean taken over the wrong
    # denominator would make the comparison say the opposite of what it says.
    out = coverage([("a", 10.0, True), ("b", 30.0, True), ("c", 100.0, False)])
    assert out["mean_minutes_with_a_usable_inbound"] == 20.0
    assert out["mean_minutes_with_no_inbound"] == 100.0


def test_the_counts_and_the_minutes_both_split_without_remainder():
    out = coverage([("a", 10.0, True), ("b", 30.0, False), ("c", 5.0, True)])
    assert (
        out["of_those_with_a_usable_inbound"] + out["of_those_with_no_inbound_in_this_data"]
        == out["legs_blamed_on_late_aircraft"]
    )
    assert (
        out["minutes_with_a_usable_inbound"] + out["minutes_with_no_inbound_in_this_data"]
        == out["minutes_blamed"]
    )


def test_a_mean_with_nothing_under_it_is_none_and_not_zero():
    # Zero would read as a bucket of legs carrying no delay. There are no legs in it at
    # all. The month populates both buckets so this case never reaches the record, which
    # is why it is pinned here rather than left to the build.
    out = coverage([("a", 40.0, True)])
    assert out["mean_minutes_with_no_inbound"] is None
    assert out["mean_minutes_with_a_usable_inbound"] == 40.0


def test_no_blamed_legs_at_all_gives_two_empty_means():
    out = coverage([("a", None, True)])
    assert out["legs_blamed_on_late_aircraft"] == 0
    assert out["mean_minutes_with_a_usable_inbound"] is None
    assert out["mean_minutes_with_no_inbound"] is None


def test_the_minutes_are_rounded_to_one_place_and_not_truncated():
    # 52.4 and 134.4 are published to one decimal. Truncation would move them.
    out = coverage([("a", 10.06, True), ("b", 10.06, True)])
    assert out["minutes_blamed"] == 20.1
    assert out["mean_minutes_with_a_usable_inbound"] == 10.1
