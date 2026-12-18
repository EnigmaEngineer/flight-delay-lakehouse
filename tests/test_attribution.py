"""Grades the propagated delay attribution and the control underneath it.

Three things here are worth saying before the checks.

The model is `max(0, inbound lateness minus the slack the schedule left)`. A check that
asserts the result is never negative is reading what `max` guarantees, so it is a
postcondition and it is labelled as one below rather than counted as evidence. See the
2026-12-12 note.

The minimum turn time is swept and not chosen, so the arms at zero and at sixty are
both real cases and neither is a default. The boundary where a forced minute first
appears is tested from both sides, because a model that is off by one at the boundary
is wrong on every short turn in the feed and right everywhere else.

`ScheduledArrivalControl` compares a minute of day on a circular clock. The case that
breaks a naive subtraction is 23:59 against 00:00, which is one minute apart and reads
as 1,439. It is tested from both directions.
"""

import datetime as dt

from flightdelay.attribution import (
    CAUSE_COLUMNS,
    CAUSE_REPORTING_FLOOR,
    TURN_CANDIDATES,
    CauseReconciliation,
    ScheduledArrivalControl,
    Turn,
    grade,
    propagated_minutes,
    scheduled_arrival_wall_minutes,
    sweep,
    turn_from,
    turns_from,
)
from flightdelay.gold import LINKED, NO_TAIL, Leg, Link
from flightdelay.silver import SilverFlight

BASE = dt.datetime(2026, 9, 1, 12, 0)


def turn(sched_arr=0, actual_arr=0, sched_dep=60, actual_dep=60, reported=0.0):
    """A Turn in minutes past one arbitrary instant, because only differences matter."""
    return Turn(
        leg_id="out",
        inbound_leg_id="in",
        inbound_sched_arr_utc=BASE + dt.timedelta(minutes=sched_arr),
        inbound_arr_utc=BASE + dt.timedelta(minutes=actual_arr),
        outbound_sched_dep_utc=BASE + dt.timedelta(minutes=sched_dep),
        outbound_dep_utc=BASE + dt.timedelta(minutes=actual_dep),
        reported_late_aircraft_minutes=reported,
    )


def test_an_on_time_inbound_with_ample_ground_forces_nothing():
    # Lands at 0, scheduled out at 60, needs 30 on the ground. Thirty to spare.
    assert propagated_minutes(turn(actual_arr=0, sched_dep=60), 30) == 0


def test_a_late_inbound_forces_exactly_what_it_ate_past_the_slack():
    # Lands 50 late, scheduled out 60 after the scheduled arrival, needs 30 on the
    # ground. Earliest out is 50 + 30 = 80, which is 20 past the scheduled 60.
    assert propagated_minutes(turn(actual_arr=50, sched_dep=60), 30) == 20


def test_the_boundary_where_the_first_forced_minute_appears():
    # Slack is 60 and the turn needs 30, so 30 minutes of lateness is absorbed exactly
    # and the thirty first is not. Both sides, because off by one here is wrong on
    # every short turn in the feed.
    assert propagated_minutes(turn(actual_arr=30, sched_dep=60), 30) == 0
    assert propagated_minutes(turn(actual_arr=31, sched_dep=60), 30) == 1


def test_an_early_inbound_does_not_make_the_outbound_leave_early():
    # A postcondition of max() rather than evidence, kept so a later edit that returns
    # the signed difference fails here instead of quietly letting early inbounds cancel
    # late ones out of any sum.
    assert propagated_minutes(turn(actual_arr=-40, sched_dep=60), 30) == 0


def test_the_zero_turn_arm_is_the_only_one_free_of_the_parameter():
    # At zero the model says an aircraft can leave the instant it lands, so the forced
    # minutes are the lateness past the whole scheduled ground time and nothing else.
    assert propagated_minutes(turn(actual_arr=90, sched_dep=60), 0) == 30
    assert propagated_minutes(turn(actual_arr=59, sched_dep=60), 0) == 0


def test_a_longer_minimum_turn_never_forces_fewer_minutes():
    one = turn(actual_arr=70, sched_dep=60)
    values = [propagated_minutes(one, minutes) for minutes in TURN_CANDIDATES]
    assert values == sorted(values)
    # And it has to actually move across the sweep, or the sweep is reporting one
    # number seven times and nobody would notice.
    assert values[0] != values[-1]


def test_the_turn_reports_the_lateness_and_the_slack_it_was_built_from():
    one = turn(sched_arr=0, actual_arr=25, sched_dep=60, actual_dep=75)
    assert one.inbound_arrival_delay_minutes == 25
    assert one.scheduled_ground_minutes == 60
    assert one.actual_departure_delay_minutes == 15


def silver(leg_id, arr_delay, late_aircraft, arr=0, sched_dep=60, dep=60):
    return SilverFlight(
        flight_date=dt.date(2026, 9, 1),
        carrier="AA",
        flight_number="1",
        tail_number="N1",
        origin="ATL",
        dest="ORD",
        sched_dep_utc=BASE + dt.timedelta(minutes=sched_dep),
        dep_utc=BASE + dt.timedelta(minutes=dep),
        arr_utc=BASE + dt.timedelta(minutes=arr),
        block_minutes=100,
        arrival_day_offset=0,
        dep_delay_minutes=dep - sched_dep,
        arr_delay_minutes=arr_delay,
        late_aircraft_minutes=late_aircraft,
    )


def leg(leg_id):
    return Leg(
        leg_id=leg_id,
        tail_number="N1",
        origin="ATL",
        dest="ORD",
        dep_utc=BASE,
        arr_utc=BASE + dt.timedelta(minutes=100),
    )


def usable_link():
    return Link(leg=leg("out"), inbound=leg("in"), status=LINKED, ground_minutes=30)


def test_a_turn_needs_the_inbound_arrival_delay():
    inbound = silver("in", None, None)
    outbound = silver("out", 10, 20.0)
    assert turn_from(usable_link(), outbound, inbound) is None


def test_a_turn_needs_the_carrier_to_have_reported_a_cause():
    inbound = silver("in", 10, None)
    outbound = silver("out", 10, None)
    assert turn_from(usable_link(), outbound, inbound) is None


def test_an_unusable_link_never_becomes_a_turn():
    unusable = Link(leg=leg("out"), inbound=None, status=NO_TAIL, ground_minutes=None)
    outbound = silver("out", 10, 20.0)
    assert turn_from(unusable, outbound, None) is None


def test_the_scheduled_arrival_comes_off_the_published_delay():
    # Arrived at minute 40 having been 25 late, so the schedule said minute 15.
    inbound = silver("in", 25, None, arr=40)
    outbound = silver("out", 10, 20.0)
    built = turn_from(usable_link(), outbound, inbound)
    assert built.inbound_sched_arr_utc == BASE + dt.timedelta(minutes=15)
    assert built.inbound_arrival_delay_minutes == 25


def test_the_denominator_counts_every_leg_that_fell_out_and_why():
    by_id = {
        "out": silver("out", 10, 20.0),
        "in": silver("in", 25, None, arr=40),
        "nocause": silver("nocause", 10, None),
    }
    all_links = [
        usable_link(),
        Link(leg=leg("nocause"), inbound=leg("in"), status=LINKED, ground_minutes=30),
        Link(leg=leg("out"), inbound=None, status=NO_TAIL, ground_minutes=None),
    ]
    turns, skipped = turns_from(all_links, by_id)
    assert len(turns) == 1
    assert skipped["not_usable"] == 1
    assert skipped["no_reported_cause"] == 1
    # Every link is accounted for in one bucket or in the result. A link in neither
    # would be a leg silently dropped from the attribution.
    assert len(turns) + sum(skipped.values()) == len(all_links)


def test_the_two_kinds_of_disagreement_are_counted_apart():
    # One leg the carrier blames and the model does not, one the reverse. A mean
    # absolute difference would report one number and hide both.
    model_silent = turn(actual_arr=0, sched_dep=60, reported=30.0)
    carrier_silent = turn(actual_arr=90, sched_dep=60, reported=0.0)
    result = grade([model_silent, carrier_silent], 30)
    assert result["model_silent_carrier_not"] == 1
    assert result["carrier_silent_model_not"] == 1
    assert result["both_report_minutes"] == 0


def test_agreement_is_counted_only_where_both_report_minutes():
    # Forced 20 against a reported 25 is five apart and inside a fifteen minute band.
    close = turn(actual_arr=50, sched_dep=60, reported=25.0)
    far = turn(actual_arr=50, sched_dep=60, reported=120.0)
    result = grade([close, far], 30, tolerance_minutes=15)
    assert result["both_report_minutes"] == 2
    assert result["within_tolerance"] == 1
    assert result["median_absolute_difference"] in (5, 100)
    assert result["mean_absolute_difference"] == 52.5


def test_both_totals_cover_every_graded_leg_and_not_only_the_agreeing_ones():
    turns = [
        turn(actual_arr=0, sched_dep=60, reported=30.0),
        turn(actual_arr=90, sched_dep=60, reported=0.0),
    ]
    result = grade(turns, 30)
    assert result["carrier_total_minutes"] == 30.0
    assert result["model_total_minutes"] == 60
    assert result["turns_graded"] == 2


def test_grading_nothing_returns_nothing_rather_than_a_clean_report():
    # A report of zeroes reads as a pass. See the 2026-10-26 note on an empty
    # comparison not being a passing comparison.
    assert grade([], 30) == {}


def test_the_sweep_keeps_the_order_it_was_given():
    turns = [turn(actual_arr=70, sched_dep=60, reported=40.0)]
    rows = sweep(turns, candidates=(0, 30, 60))
    assert [row["minimum_turn_minutes"] for row in rows] == [0, 30, 60]


def row(arr_delay, carrier=0, weather=0, nas=0, security=0, late=0):
    values = {
        "ArrDelay": str(arr_delay),
        "CarrierDelay": str(carrier),
        "WeatherDelay": str(weather),
        "NASDelay": str(nas),
        "SecurityDelay": str(security),
        "LateAircraftDelay": str(late),
    }
    return values


def test_the_five_causes_adding_up_is_the_reconciling_case():
    recon = CauseReconciliation()
    recon.observe(row(60, carrier=20, late=40))
    assert recon.report()["causes_sum_to_the_arrival_delay"] == 1
    assert recon.report()["causes_do_not_sum_to_it"] == 0


def test_a_split_that_does_not_add_up_is_counted_with_its_worst_gap():
    recon = CauseReconciliation()
    recon.observe(row(60, carrier=20, late=10))
    report = recon.report()
    assert report["causes_do_not_sum_to_it"] == 1
    assert report["worst_disagreement_minutes"] == 30.0


def test_a_row_delayed_past_the_floor_with_no_split_is_its_own_finding():
    # Blank rather than zero. The publisher leaves the columns empty when it has not
    # allocated, and a blank read as zero would reconcile against nothing.
    recon = CauseReconciliation()
    blank = {"ArrDelay": str(CAUSE_REPORTING_FLOOR + 5)}
    for name in CAUSE_COLUMNS:
        blank[name] = ""
    recon.observe(blank)
    report = recon.report()
    assert report["delayed_past_the_floor_with_no_causes_given"] == 1
    assert report["rows_carrying_all_five_causes"] == 0


def test_a_split_given_below_the_floor_is_counted_separately():
    recon = CauseReconciliation()
    recon.observe(row(5, carrier=5))
    assert recon.report()["causes_given_below_the_floor"] == 1


def test_an_early_arrival_is_not_a_reporting_failure():
    recon = CauseReconciliation()
    early = {"ArrDelay": "-20"}
    for name in CAUSE_COLUMNS:
        early[name] = ""
    recon.observe(early)
    assert recon.report()["delayed_past_the_floor_with_no_causes_given"] == 0


def test_the_derived_scheduled_arrival_goes_back_to_the_local_clock():
    # 17:30 UTC at an airport four hours west of UTC is 13:30 local, so 810 minutes.
    utc = dt.datetime(2026, 9, 1, 17, 30)
    assert scheduled_arrival_wall_minutes(utc, -240) == 810


def test_the_control_treats_the_clock_as_circular_in_both_directions():
    control = ScheduledArrivalControl()
    control.observe(1439, 0)
    control.observe(0, 1439)
    report = control.report()
    # One minute apart, not 1,439. A naive subtraction reports the whole clock.
    assert report["worst_gap_minutes"] == 1
    assert report["gap_minutes"] == {"1": 2}


def test_the_control_buckets_the_long_tail_rather_than_keying_every_minute():
    control = ScheduledArrivalControl()
    control.observe(0, 0)
    control.observe(0, 3)
    control.observe(0, 400)
    report = control.report()
    assert report["derived_matches_published"] == 1
    assert report["gap_minutes"] == {"3": 1, f"over_{control.LARGE_GAP}": 1}
    assert report["disagreeing"] == 2
    assert report["rows_compared"] == 3


def test_the_wall_clock_control_cannot_see_an_offset_error_at_all():
    """The reason `ScheduledArrivalControl` scored 563,591 of 563,591 on the real month.

    Not a demonstration that the pipeline is right. A demonstration that this
    particular check is blind, which is why `ScheduledBlockControl` exists. The offset
    is subtracted on the way in and added back on the way out, so it cancels, and the
    day cancels because a minute of day is taken modulo 1440.
    """
    from flightdelay.timeofday import local_instant, to_utc

    answers = set()
    for offset in (-240, -300, -600, 0):
        for days in (0, 1, 2):
            arr = to_utc(
                local_instant(dt.date(2026, 9, 1), 1000) + dt.timedelta(days=days),
                offset,
            )
            sched = arr - dt.timedelta(minutes=40)
            answers.add(scheduled_arrival_wall_minutes(sched, offset))
    assert answers == {960}


def test_the_block_control_sees_an_hour_and_a_day_where_the_other_sees_nothing():
    from flightdelay.attribution import ScheduledBlockControl
    from flightdelay.timeofday import local_instant, to_utc

    date = dt.date(2026, 9, 1)
    sched_dep = to_utc(local_instant(date, 600), -240)

    def gap(dest_offset, days):
        control = ScheduledBlockControl()
        sched_arr = to_utc(
            local_instant(date, 720) + dt.timedelta(days=days), dest_offset
        )
        control.observe(sched_arr, sched_dep, 180)
        return control.report()["worst_gap_minutes"]

    assert gap(-300, 0) == 0
    assert gap(-360, 0) == 60
    assert gap(-300, 1) == 1440


def test_the_block_control_reports_a_clean_row_as_agreeing_rather_than_as_nothing():
    from flightdelay.attribution import ScheduledBlockControl

    control = ScheduledBlockControl()
    base = dt.datetime(2026, 9, 1, 14, 0)
    control.observe(base + dt.timedelta(minutes=180), base, 180.0)
    report = control.report()
    assert report["rows_compared"] == 1
    assert report["derived_block_matches_published"] == 1
    assert report["disagreeing"] == 0


def test_the_two_answers_are_found_separately_and_can_disagree():
    """A fixture built so the aggregate and the per leg fit land on different arms.

    This is the shape found on the real month and it is the reason `best_fit` returns
    two numbers. One turn absorbs everything until late and then overshoots, the other
    two are matched exactly at a short turn. So the total crosses early and the leg
    agreement peaks later.
    """
    from flightdelay.attribution import best_fit

    turns = [
        # Lands exactly on its scheduled departure, so it forces one minute per minute
        # of turn time and the carrier blames nothing. This is what drives the total up.
        turn(actual_arr=60, sched_dep=60, reported=0.0),
        # Two legs with real slack that the model matches exactly at a long turn.
        turn(actual_arr=20, sched_dep=60, reported=10.0),
        turn(actual_arr=21, sched_dep=60, reported=11.0),
    ]
    result = best_fit(turns, candidates=tuple(range(0, 61)), tolerance_minutes=2)
    assert result["carrier_total_minutes"] == 21.0
    assert result["total_crossing_minutes"] == 21
    assert result["best_agreement_minutes"] == 48
    assert result["best_agreement_within_tolerance"] == 2
    # The whole reason the function returns two numbers rather than one.
    assert result["total_crossing_minutes"] != result["best_agreement_minutes"]


def test_a_sweep_that_never_reaches_the_carrier_total_says_so():
    # None rather than the last candidate. A model that cannot reach the total at any
    # turn time in the sweep is a finding and not a missing value.
    from flightdelay.attribution import best_fit

    turns = [turn(actual_arr=0, sched_dep=600, reported=5000.0)]
    result = best_fit(turns, candidates=(0, 15, 30))
    assert result["total_crossing_minutes"] is None
    assert result["carrier_total_minutes"] == 5000.0


def test_best_fit_on_nothing_returns_nothing():
    from flightdelay.attribution import best_fit

    assert best_fit([]) == {}


# The first mutation pass over this module came back 93 of 145 and the survivors fell
# into five groups. Four of them were real gaps and the checks below close them. The
# fifth is recorded as an accepted risk in the audit rather than padded over here.
#
# The groups were the swept constants and the default arguments, which nothing called
# without naming, the three way split inside `grade`, whose boundaries were never sat
# on, the reporting floor comparison, and the gap bucketing including the subtraction
# that makes a gap a gap.


def test_the_sweep_runs_the_published_arms_when_nobody_names_them():
    # Every other check in this file passes its own candidates, so the shipped tuple
    # was graded by nothing. These are the arms the measurement record publishes.
    one = [turn(actual_arr=70, sched_dep=60, reported=40.0)]
    assert [row["minimum_turn_minutes"] for row in sweep(one)] == [0, 15, 20, 25, 30, 45, 60]


def test_the_fine_sweep_covers_every_whole_minute_up_to_an_hour():
    from flightdelay.attribution import FINE_CANDIDATES

    assert FINE_CANDIDATES[0] == 0
    assert FINE_CANDIDATES[-1] == 60
    assert len(FINE_CANDIDATES) == 61


def test_the_default_tolerance_is_a_quarter_of_an_hour():
    # Sat either side of it rather than asserted against the literal beside it.
    one = [turn(actual_arr=50, sched_dep=60, reported=35.0)]  # forced 20, so 15 apart
    assert grade(one, 30)["within_tolerance"] == 1
    other = [turn(actual_arr=50, sched_dep=60, reported=36.0)]  # 16 apart
    assert grade(other, 30)["within_tolerance"] == 0


def test_a_carrier_minute_of_one_is_not_silence():
    # `carrier > 0` against `carrier > 1`. One reported minute is the carrier speaking.
    one = [turn(actual_arr=0, sched_dep=60, reported=1.0)]
    assert grade(one, 30)["model_silent_carrier_not"] == 1


def test_a_single_forced_minute_is_not_silence_either():
    # `model > 0` against `model > 1`, from the other side of the same split.
    one = [turn(actual_arr=31, sched_dep=60, reported=0.0)]
    assert propagated_minutes(one[0], 30) == 1
    assert grade(one, 30)["carrier_silent_model_not"] == 1


def test_a_leg_both_sides_call_quiet_is_counted_in_none_of_the_three_buckets():
    one = [turn(actual_arr=0, sched_dep=60, reported=0.0)]
    result = grade(one, 30)
    assert result["model_silent_carrier_not"] == 0
    assert result["carrier_silent_model_not"] == 0
    assert result["both_report_minutes"] == 0
    # Still in the denominator. A quiet leg is a leg the model got right.
    assert result["turns_graded"] == 1


def test_the_median_difference_is_the_middle_one_and_not_a_third_of_the_way_in():
    turns = [
        turn(actual_arr=50, sched_dep=60, reported=20.0),   # forced 20, apart 0
        turn(actual_arr=50, sched_dep=60, reported=30.0),   # apart 10
        turn(actual_arr=50, sched_dep=60, reported=40.0),   # apart 20
        turn(actual_arr=50, sched_dep=60, reported=50.0),   # apart 30
    ]
    # The four differences sort to 0 and 10 and 20 and 30. The middle index is two
    # rather than one.
    assert grade(turns, 30)["median_absolute_difference"] == 20


def test_the_reported_minutes_keep_one_decimal_and_not_two():
    # LateAircraftDelay is a float in the feed, so the rounding is reachable.
    one = [turn(actual_arr=0, sched_dep=60, reported=10.25)]
    assert grade(one, 30)["carrier_total_minutes"] == 10.2


def test_the_mean_difference_keeps_one_decimal_and_not_two():
    turns = [
        turn(actual_arr=50, sched_dep=60, reported=20.0),   # apart 0
        turn(actual_arr=50, sched_dep=60, reported=25.0),   # apart 5
        turn(actual_arr=50, sched_dep=60, reported=40.0),   # apart 20
        turn(actual_arr=50, sched_dep=60, reported=52.0),   # apart 32
    ]
    # 57 over 4 is 14.25, which is 14.2 at one decimal and 14.25 at two.
    assert grade(turns, 30)["mean_absolute_difference"] == 14.2


def test_the_reporting_floor_is_fifteen_minutes_and_is_inclusive():
    # Sat on 14, 15 and 16 rather than asserted against the literal.
    def blank_at(delay):
        recon = CauseReconciliation()
        row_in = {"ArrDelay": str(delay)}
        for name in CAUSE_COLUMNS:
            row_in[name] = ""
        recon.observe(row_in)
        return recon.report()["delayed_past_the_floor_with_no_causes_given"]

    assert blank_at(14) == 0
    assert blank_at(15) == 1
    assert blank_at(16) == 1


def test_a_split_exactly_at_the_floor_is_not_counted_as_given_below_it():
    recon = CauseReconciliation()
    recon.observe(row(15, carrier=15))
    assert recon.report()["causes_given_below_the_floor"] == 0
    below = CauseReconciliation()
    below.observe(row(14, carrier=14))
    assert below.report()["causes_given_below_the_floor"] == 1


def test_a_zero_split_below_the_floor_is_not_a_finding():
    # `sum(causes) > 0` against `>= 0`. All five zero below the floor is the ordinary
    # case and counting it would report most of the month as a finding.
    recon = CauseReconciliation()
    recon.observe(row(5))
    assert recon.report()["causes_given_below_the_floor"] == 0


def test_the_reconciliation_counts_rows_and_not_pairs_of_rows():
    recon = CauseReconciliation()
    recon.observe(row(60, carrier=20, late=40))
    recon.observe(row(30, late=30))
    report = recon.report()
    assert report["rows_carrying_all_five_causes"] == 2
    assert report["causes_sum_to_the_arrival_delay"] == 2


def test_a_gap_is_a_difference_and_not_a_sum():
    # `abs(a - b)` against `abs(a + b)`. The circular clock case cannot see this,
    # because 1439 and 0 give the same answer either way.
    control = ScheduledArrivalControl()
    control.observe(10, 3)
    assert control.report()["worst_gap_minutes"] == 7


def test_the_large_gap_bucket_starts_one_minute_past_the_threshold():
    control = ScheduledArrivalControl()
    control.observe(0, 5)
    control.observe(0, 6)
    gaps = control.report()["gap_minutes"]
    assert gaps == {"5": 1, f"over_{control.LARGE_GAP}": 1}


def test_two_rows_in_one_bucket_count_as_two():
    # `get(key, 0) + 1` against `+ 2` and against a subtraction.
    control = ScheduledArrivalControl()
    control.observe(0, 2)
    control.observe(0, 2)
    assert control.report()["gap_minutes"] == {"2": 2}


def test_the_block_control_buckets_the_same_way_and_counts_the_same_way():
    from flightdelay.attribution import ScheduledBlockControl

    base = dt.datetime(2026, 9, 1, 14, 0)
    control = ScheduledBlockControl()
    control.observe(base + dt.timedelta(minutes=185), base, 180.0)
    control.observe(base + dt.timedelta(minutes=186), base, 180.0)
    control.observe(base + dt.timedelta(minutes=186), base, 180.0)
    gaps = control.report()["gap_minutes"]
    assert gaps == {"5": 1, f"over_{control.LARGE_GAP}": 2}


def test_a_turn_cannot_be_edited_after_it_is_built():
    # The dataclass is frozen on purpose. A model that rewrote its own inputs while
    # sweeping would report a different answer per arm for the wrong reason.
    import pytest as _pytest

    one = turn()
    with _pytest.raises(Exception):
        one.reported_late_aircraft_minutes = 99.0


def test_an_unusable_link_is_refused_even_when_an_inbound_leg_exists():
    # `not usable or inbound is None` against `and`. A discontinuous link has an
    # inbound leg and must still be refused, and that is the common case in this feed.
    from flightdelay.gold import DISCONTINUOUS

    link = Link(
        leg=leg("out"), inbound=leg("in"), status=DISCONTINUOUS, ground_minutes=30
    )
    assert turn_from(link, silver("out", 10, 20.0), silver("in", 10, None)) is None


def test_the_share_and_the_ratio_are_divisions():
    from flightdelay.attribution import best_fit

    turns = [
        turn(actual_arr=60, sched_dep=60, reported=0.0),
        turn(actual_arr=20, sched_dep=60, reported=10.0),
        turn(actual_arr=21, sched_dep=60, reported=11.0),
    ]
    result = best_fit(turns, candidates=tuple(range(0, 61)), tolerance_minutes=2)
    assert result["best_agreement_share_of_all_turns"] == round(2 / 3, 4)
    assert 0 < result["best_agreement_share_of_all_turns"] < 1


def test_a_usable_link_whose_inbound_is_missing_from_the_lookup_is_counted():
    # `inbound is None or arr_delay is None` against `and`. A link can be usable and
    # still have no row in the lookup, because the lookup refuses duplicate leg ids.
    by_id = {"out": silver("out", 10, 20.0)}
    turns, skipped = turns_from([usable_link()], by_id)
    assert turns == []
    assert skipped["no_inbound_arrival_delay"] == 1


def test_an_inbound_with_no_arrival_delay_is_counted_in_its_own_bucket():
    by_id = {"out": silver("out", 10, 20.0), "in": silver("in", None, None)}
    turns, skipped = turns_from([usable_link()], by_id)
    assert turns == []
    assert skipped["no_inbound_arrival_delay"] == 1
    assert skipped["no_reported_cause"] == 0


def test_the_sweep_and_the_fit_both_default_to_the_quarter_hour_band():
    from flightdelay.attribution import best_fit

    one = [turn(actual_arr=70, sched_dep=60, reported=40.0)]
    assert {row["tolerance_minutes"] for row in sweep(one)} == {15}
    # And the fit's default has to be the same one, or the two disagree about what
    # agreement means while both publish a number called agreement.
    tight = best_fit(one, candidates=(0, 30, 60), tolerance_minutes=15)
    assert best_fit(one, candidates=(0, 30, 60)) == tight


def test_a_single_minute_of_cause_below_the_floor_is_still_a_split():
    recon = CauseReconciliation()
    recon.observe(row(5, carrier=1))
    assert recon.report()["causes_given_below_the_floor"] == 1


def test_the_worst_disagreement_keeps_one_decimal():
    recon = CauseReconciliation()
    # Causes sum to 20.25 against an arrival delay of 20, so the gap carries decimals.
    recon.observe(row(20, carrier=20.25))
    assert recon.report()["worst_disagreement_minutes"] == 0.2


def test_a_control_with_nothing_wrong_reports_a_worst_gap_of_zero():
    control = ScheduledArrivalControl()
    control.observe(600, 600)
    report = control.report()
    assert report["worst_gap_minutes"] == 0
    assert report["derived_matches_published"] == 1


def test_the_fit_keeps_one_decimal_on_the_carrier_total_and_three_on_the_ratio():
    from flightdelay.attribution import best_fit

    turns = [
        turn(actual_arr=60, sched_dep=60, reported=0.0),
        turn(actual_arr=20, sched_dep=60, reported=10.25),
        turn(actual_arr=21, sched_dep=60, reported=11.0),
    ]
    result = best_fit(turns, candidates=tuple(range(0, 61)), tolerance_minutes=2)
    assert result["carrier_total_minutes"] == 21.2
    assert result["model_over_carrier_at_best_agreement"] < 10


def test_the_ratio_is_a_division_rounded_to_three_places():
    """Pinned on a fixture whose ratio actually needs the third decimal.

    The first version of this check used a fixture where the ratio came out at 3.2
    exactly, so it could not tell three decimals from four and the mutation pass said
    so by surviving. 68 over 21 is 3.238095, which reads 3.238 at three places and
    3.0952 at four.
    """
    from flightdelay.attribution import best_fit

    turns = [
        turn(actual_arr=60, sched_dep=60, reported=0.0),
        turn(actual_arr=20, sched_dep=60, reported=10.0),
        turn(actual_arr=21, sched_dep=60, reported=11.0),
    ]
    result = best_fit(turns, candidates=tuple(range(0, 61)), tolerance_minutes=2)
    assert result["carrier_total_minutes"] == 21.0
    assert result["best_agreement_minutes"] == 48
    assert result["model_total_at_best_agreement"] == 65
    assert result["model_over_carrier_at_best_agreement"] == 3.095


def test_the_band_the_fit_defaults_to_excludes_a_sixteen_minute_gap():
    """Sat exactly either side of the default, on one arm so nothing else can move.

    A forced 20 against a reported 36 is 16 apart. The shipped default has to refuse
    it and a band of 16 has to accept it, which is the only way the default itself is
    graded rather than the literal beside it.
    """
    from flightdelay.attribution import best_fit

    one = [turn(actual_arr=50, sched_dep=60, reported=36.0)]
    assert best_fit(one, candidates=(30,))["best_agreement_within_tolerance"] == 0
    assert (
        best_fit(one, candidates=(30,), tolerance_minutes=16)[
            "best_agreement_within_tolerance"
        ]
        == 1
    )


def test_a_negative_reported_value_is_refused_rather_than_quietly_bucketed():
    """The precondition the three way split in `grade` rests on.

    Found by a mutation survivor rather than by reading the code. The third branch
    reads `model == 0 and carrier == 0` and an `or` there is identical over every non
    negative pair. Enumerated over model 0 to 39 against carrier 0 to 39 the two agree
    on all 1,600 pairs, and allowing carrier down to minus 20 they disagree on 20. The
    branch was right for a reason that was never written down.
    """
    import pytest as _pytest

    with _pytest.raises(ValueError, match="negative"):
        grade([turn(actual_arr=0, sched_dep=60, reported=-5.0)], 30)


def test_a_reported_value_of_zero_is_not_refused():
    # Zero is the ordinary case and the overwhelming majority of the feed.
    assert grade([turn(actual_arr=0, sched_dep=60, reported=0.0)], 30)["turns_graded"] == 1
