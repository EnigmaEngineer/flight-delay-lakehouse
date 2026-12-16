"""Grades the rotation chain, which the propagated delay attribution is built on.

The sort inside `rotations` is this module's own choice, so a check reading the order
back is reading a postcondition and proves nothing. See the 2026-12-12 note. What is
graded here is the classification, which reads columns the sort never touches, and the
denominator, which is the thing the attribution actually depends on.
"""

import datetime as dt

import pytest

from flightdelay.gold import (
    DISCONTINUOUS,
    FIRST_IN_WINDOW,
    LINKED,
    NO_TAIL,
    OVERLAPPING,
    Leg,
    classify,
    ground_time_percentiles,
    links,
    normalise_tail,
    rotations,
    status_counts,
)


def leg(leg_id, tail, origin, dest, dep, arr):
    """Minutes past an arbitrary midnight, because only the differences matter."""
    base = dt.datetime(2026, 9, 1)
    return Leg(
        leg_id=leg_id,
        tail_number=tail,
        origin=origin,
        dest=dest,
        dep_utc=base + dt.timedelta(minutes=dep),
        arr_utc=base + dt.timedelta(minutes=arr),
    )


def test_a_continuous_pair_links():
    first = leg("a", "N1", "ATL", "ORD", 0, 120)
    second = leg("b", "N1", "ORD", "DFW", 180, 300)
    assert classify(first, second) == LINKED


def test_landing_somewhere_else_is_discontinuous():
    # The aircraft did something between these two that this feed does not contain.
    first = leg("a", "N1", "ATL", "ORD", 0, 120)
    second = leg("b", "N1", "DFW", "LAX", 180, 300)
    assert classify(first, second) == DISCONTINUOUS


def test_departing_before_the_inbound_landed_is_overlapping():
    first = leg("a", "N1", "ATL", "ORD", 0, 200)
    second = leg("b", "N1", "ORD", "DFW", 180, 300)
    assert classify(first, second) == OVERLAPPING


def test_the_airport_check_is_read_before_the_clock():
    # A leg that is wrong about both should report the airport, because a gap in the
    # chain is a different problem from a disagreement about time.
    first = leg("a", "N1", "ATL", "ORD", 0, 200)
    second = leg("b", "N1", "DFW", "LAX", 180, 300)
    assert classify(first, second) == DISCONTINUOUS


def test_the_first_leg_of_a_tail_has_no_inbound():
    assert classify(None, leg("a", "N1", "ATL", "ORD", 0, 120)) == FIRST_IN_WINDOW


@pytest.mark.parametrize("raw", ["", "   ", "UNKNOW", "UNKNOWN", "000000", "0", None])
def test_a_placeholder_tail_is_not_a_registration(raw):
    assert normalise_tail(raw) == ""


def test_a_real_tail_is_upper_cased_and_trimmed():
    assert normalise_tail(" n123ab ") == "N123AB"


def test_two_tails_do_not_share_a_rotation():
    legs = [
        leg("a", "N1", "ATL", "ORD", 0, 120),
        leg("b", "N2", "ORD", "DFW", 180, 300),
    ]
    assert sorted(rotations(legs)) == ["N1", "N2"]


def test_a_leg_with_no_tail_is_in_no_rotation():
    assert rotations([leg("a", "", "ATL", "ORD", 0, 120)]) == {}


def test_every_leg_gets_exactly_one_link():
    # A leg missing here is a leg silently excluded from the attribution's denominator.
    legs = [
        leg("a", "N1", "ATL", "ORD", 0, 120),
        leg("b", "N1", "ORD", "DFW", 180, 300),
        leg("c", "", "LAX", "SFO", 0, 60),
    ]
    out = links(legs)
    assert len(out) == 3
    assert sorted(link.leg.leg_id for link in out) == ["a", "b", "c"]


def test_a_leg_with_no_tail_reports_no_tail_and_not_first_in_window():
    # These two mean different things to the attribution and collapsing them would overstate how
    # much of the month the chain can reach.
    (link,) = links([leg("a", "", "ATL", "ORD", 0, 120)])
    assert link.status == NO_TAIL
    assert link.inbound is None


def test_an_unusable_link_still_carries_the_leg_that_came_before_it():
    # The only evidence the chain has a hole. The gold writer blanked this on 6,904
    # rows of the September month before 2026-12-15.
    legs = [
        leg("a", "N1", "ATL", "ORD", 0, 120),
        leg("b", "N1", "DFW", "LAX", 180, 300),
    ]
    second = next(link for link in links(legs) if link.leg.leg_id == "b")
    assert second.status == DISCONTINUOUS
    assert second.usable is False
    assert second.inbound is not None
    assert second.inbound.dest == "ORD"


def test_ground_minutes_is_absent_when_the_airports_disagree():
    # The gap between two unrelated airports is not a ground time.
    legs = [
        leg("a", "N1", "ATL", "ORD", 0, 120),
        leg("b", "N1", "DFW", "LAX", 180, 300),
    ]
    second = next(link for link in links(legs) if link.leg.leg_id == "b")
    assert second.ground_minutes is None


def test_ground_minutes_is_negative_when_the_two_legs_overlap():
    legs = [
        leg("a", "N1", "ATL", "ORD", 0, 200),
        leg("b", "N1", "ORD", "DFW", 180, 300),
    ]
    second = next(link for link in links(legs) if link.leg.leg_id == "b")
    assert second.status == OVERLAPPING
    assert second.ground_minutes == -20


def test_status_counts_refuses_a_status_it_does_not_know():
    # A sixth bucket is a bug in classify rather than a new category, and counting it
    # under a key nobody reads is how it would survive.
    class Fake:
        status = "invented"

    with pytest.raises(ValueError):
        status_counts([Fake()])


def test_status_counts_reports_every_bucket_even_at_zero():
    # A caller reading a percentage needs the zero rather than a missing key.
    counts = status_counts(links([leg("a", "N1", "ATL", "ORD", 0, 120)]))
    assert counts[FIRST_IN_WINDOW] == 1
    assert counts[NO_TAIL] == 0
    assert set(counts) == {LINKED, NO_TAIL, FIRST_IN_WINDOW, DISCONTINUOUS, OVERLAPPING}


def test_an_aircraft_that_departs_the_instant_it_arrives_is_linked():
    # The zero minute turnaround. A mutation flipping the overlap comparison survived
    # until this check existed, because nothing stood on the boundary. Zero ground time
    # is tight rather than impossible and the attribution can work through it.
    first = leg("a", "N1", "ATL", "ORD", 0, 120)
    second = leg("b", "N1", "ORD", "DFW", 120, 300)
    assert classify(first, second) == LINKED
    link = next(x for x in links([first, second]) if x.leg.leg_id == "b")
    assert link.ground_minutes == 0


def test_one_minute_short_of_the_turnaround_is_overlapping():
    first = leg("a", "N1", "ATL", "ORD", 0, 121)
    second = leg("b", "N1", "ORD", "DFW", 120, 300)
    assert classify(first, second) == OVERLAPPING


def test_a_leg_is_frozen_so_a_chain_pass_cannot_edit_the_batch():
    # rotations sorts the caller's own list and links walks it twice. A writable Leg
    # would let a later edit change the batch under the second pass.
    import dataclasses

    with pytest.raises(dataclasses.FrozenInstanceError):
        leg("a", "N1", "ATL", "ORD", 0, 120).origin = "LAX"


def test_a_link_is_frozen_too():
    import dataclasses

    (link,) = links([leg("a", "N1", "ATL", "ORD", 0, 120)])
    with pytest.raises(dataclasses.FrozenInstanceError):
        link.status = "linked"


def _twenty_usable_links_with_distinct_ground_times():
    """Twenty tails of two legs each, with ground times 10 through 200.

    Distinct on purpose. The first version of the percentile check used one ground time
    repeated, so every index returned the same number and none of the index arithmetic
    was graded. Three mutation sites survived on that.
    """
    legs = []
    for i, ground in enumerate(range(10, 210, 10)):
        tail = f"N{i}"
        legs.append(leg(f"a{i}", tail, "ATL", "ORD", 0, 120))
        legs.append(leg(f"b{i}", tail, "ORD", "DFW", 120 + ground, 300 + ground))
    return links(legs)


def test_each_percentile_reads_its_own_position():
    # Twenty values from 10 to 200. The fifth percentile is the second of them, the
    # median is the eleventh and the ninety fifth is the last.
    out = ground_time_percentiles(_twenty_usable_links_with_distinct_ground_times())
    assert out == {"p05": 20, "p50": 110, "p95": 200}


def test_the_top_of_the_range_is_clamped_rather_than_running_off_the_end():
    # The whole job of the upper bound. A caller asking for the hundredth percentile
    # gets the largest value instead of an IndexError.
    out = ground_time_percentiles(
        _twenty_usable_links_with_distinct_ground_times(), shares=(1.0,)
    )
    assert out == {"p100": 200}


def test_percentiles_ignore_the_links_the_attribution_cannot_use():
    # One usable link at 60 minutes and one discontinuous gap of 600. If the gap got
    # in, the median would not be 60.
    legs = [
        leg("a", "N1", "ATL", "ORD", 0, 120),
        leg("b", "N1", "ORD", "DFW", 180, 300),
        leg("c", "N2", "ATL", "ORD", 0, 120),
        leg("d", "N2", "DFW", "LAX", 720, 800),
    ]
    assert ground_time_percentiles(links(legs)) == {"p05": 60, "p50": 60, "p95": 60}


def test_percentiles_on_nothing_are_empty_rather_than_zero():
    # A zero here would publish as a measured ground time.
    assert ground_time_percentiles(links([leg("a", "", "ATL", "ORD", 0, 60)])) == {}
