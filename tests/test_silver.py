"""Grades the silver transform, including what each check cannot see.

The controls at the bottom are the point of this file. Two checks that agree on every
fixture anybody builds prove nothing until an input exists where one of them refuses,
so each check here is shown failing on an offset that is wrong in the specific way it
is sensitive to, and shown staying quiet on the one it is blind to.
"""

import datetime as dt

import pytest

from flightdelay.silver import (
    Quarantined,
    SilverFlight,
    chain_breaks,
    chain_link_count,
    elapsed_identity,
    taxi_identity,
    transform,
)

OFFSETS = {"ATL": -240, "ORD": -300, "DEN": -360, "LAX": -420, "GUM": 600, "HNL": -600}


def row(**over):
    base = {
        "FlightDate": "2026-09-10",
        "Reporting_Airline": "DL",
        "Flight_Number_Reporting_Airline": "1372",
        "Tail_Number": "N699DL",
        "Origin": "ATL",
        "Dest": "ORD",
        "CRSDepTime": "1400",
        "DepTime": "1403",
        "DepDelay": "3.00",
        "CRSArrTime": "1500",
        "ArrTime": "1505",
        "ArrDelay": "5.00",
        "CRSElapsedTime": "120.00",
        "ActualElapsedTime": "122.00",
        "AirTime": "100.00",
        "TaxiOut": "15.00",
        "TaxiIn": "7.00",
        "Cancelled": "0.00",
        "Diverted": "0.00",
        "LateAircraftDelay": "",
    }
    base.update(over)
    return base


def test_an_ordinary_flight_normalises():
    got = transform(row(), OFFSETS)
    assert isinstance(got, SilverFlight)
    assert got.dep_utc == dt.datetime(2026, 9, 10, 18, 3)
    assert got.arr_utc == dt.datetime(2026, 9, 10, 20, 5)
    assert got.block_minutes == 122
    assert got.arrival_day_offset == 0


def test_the_scheduled_departure_is_kept_without_the_delay_in_it():
    got = transform(row(), OFFSETS)
    assert got.sched_dep_utc == dt.datetime(2026, 9, 10, 18, 0)
    assert got.dep_utc - got.sched_dep_utc == dt.timedelta(minutes=3)


def test_a_departure_slipping_past_midnight_keeps_its_own_flight_date():
    # FlightDate stays the scheduled day. The instant moves and the label does not,
    # because the publisher keys everything downstream on the scheduled date.
    got = transform(row(CRSDepTime="2340", DepTime="0025", DepDelay="45.00",
                        CRSArrTime="0040", ArrTime="0130", ArrDelay="50.00",
                        ActualElapsedTime="125.00", AirTime="103.00"), OFFSETS)
    assert got.flight_date == dt.date(2026, 9, 10)
    assert got.dep_utc == dt.datetime(2026, 9, 11, 4, 25)
    assert got.block_minutes == 125


def test_an_arrival_at_2400_is_not_read_as_the_start_of_the_day():
    got = transform(row(CRSDepTime="2200", DepTime="2200", DepDelay="0.00",
                        CRSArrTime="2400", ArrTime="2400", ActualElapsedTime="180.00",
                        AirTime="158.00"), OFFSETS)
    # 2200 Eastern to 2400 Central is two hours on the clock and three in the air.
    assert got.block_minutes == 180
    assert got.arr_utc == dt.datetime(2026, 9, 11, 5, 0)
    assert got.arrival_day_offset == 0
    assert taxi_identity(
        row(ActualElapsedTime="180.00", AirTime="158.00"), got.block_minutes
    ) is True


def test_a_dateline_flight_resolves_to_the_previous_utc_day():
    got = transform(row(Origin="GUM", Dest="HNL", CRSDepTime="0700", DepTime="0700",
                        DepDelay="0.00", ArrTime="1900", CRSArrTime="1900",
                        ActualElapsedTime="480.00", AirTime="458.00"), OFFSETS)
    # Leaves Guam at 0700 on its own FlightDate, which is the evening of the day
    # before in UTC, and lands in Honolulu on the previous local date.
    assert got.arrival_day_offset == -1
    assert got.block_minutes == 480
    assert got.dep_utc == dt.datetime(2026, 9, 9, 21, 0)
    assert got.arr_utc == dt.datetime(2026, 9, 10, 5, 0)


def test_cancelled_and_diverted_are_quarantined_rather_than_dropped():
    # Still real scheduled rotations. The rotation chains need them.
    assert transform(row(Cancelled="1.00"), OFFSETS).reason == "cancelled"
    assert transform(row(Diverted="1.00"), OFFSETS).reason == "diverted"


def test_an_airport_with_no_offset_is_quarantined_with_its_code():
    got = transform(row(Dest="XXX"), OFFSETS)
    assert isinstance(got, Quarantined)
    assert "XXX" in got.reason
    assert got.origin == "ATL"


def test_a_missing_actual_arrival_is_quarantined():
    assert transform(row(ArrTime=""), OFFSETS).reason == "no actual arrival time"


def test_a_missing_departure_delay_is_quarantined():
    assert transform(row(DepDelay=""), OFFSETS).reason == "no departure delay"


def test_the_quarantine_carries_enough_to_find_the_row_again():
    got = transform(row(DepDelay=""), OFFSETS)
    assert (got.origin, got.dest, got.flight_date) == ("ATL", "ORD", "2026-09-10")


def test_taxi_identity_agrees_when_the_three_durations_add_up():
    assert taxi_identity(row(), 122) is True


def test_taxi_identity_returns_the_signed_gap_rather_than_false():
    # An hour out and two minutes out are very different findings.
    assert taxi_identity(row(), 182) == 60
    assert taxi_identity(row(), 120) == -2


def test_taxi_identity_is_not_checkable_without_all_three_columns():
    assert taxi_identity(row(AirTime=""), 122) is None


def test_elapsed_identity_reads_the_publishers_own_column():
    assert elapsed_identity(row(), 122) is True
    assert elapsed_identity(row(), 123) == 1
    assert elapsed_identity(row(ActualElapsedTime=""), 122) is None


def _leg(tail, dep, arr, origin="ATL", dest="ORD"):
    return SilverFlight(
        flight_date=dep.date(), carrier="DL", flight_number="1", tail_number=tail,
        origin=origin, dest=dest, sched_dep_utc=dep, dep_utc=dep, arr_utc=arr,
        block_minutes=int((arr - dep).total_seconds() // 60), arrival_day_offset=0,
        dep_delay_minutes=0, arr_delay_minutes=0, late_aircraft_minutes=None,
    )


def test_a_clean_rotation_has_no_chain_break():
    legs = [
        _leg("N1", dt.datetime(2026, 9, 10, 12, 0), dt.datetime(2026, 9, 10, 14, 0)),
        _leg("N1", dt.datetime(2026, 9, 10, 15, 0), dt.datetime(2026, 9, 10, 17, 0)),
    ]
    assert chain_breaks(legs) == []
    assert chain_link_count(legs) == 1


def test_an_aircraft_departing_before_it_arrived_is_a_chain_break():
    legs = [
        _leg("N1", dt.datetime(2026, 9, 10, 12, 0), dt.datetime(2026, 9, 10, 16, 0)),
        _leg("N1", dt.datetime(2026, 9, 10, 15, 0), dt.datetime(2026, 9, 10, 17, 0)),
    ]
    breaks = chain_breaks(legs)
    assert len(breaks) == 1
    assert breaks[0].overlap_minutes == 60
    assert breaks[0].tail_number == "N1"


def test_chains_are_built_across_midnight_and_not_per_day():
    # A rotation running past midnight is the case this exists for, so a per day
    # grouping would never look at the pair that matters.
    legs = [
        _leg("N1", dt.datetime(2026, 9, 10, 23, 0), dt.datetime(2026, 9, 11, 3, 0)),
        _leg("N1", dt.datetime(2026, 9, 11, 1, 0), dt.datetime(2026, 9, 11, 5, 0)),
    ]
    assert len(chain_breaks(legs)) == 1


def test_an_aircraft_with_no_tail_number_is_not_chained():
    # A blank tail would otherwise collect every carrier's unidentified flights into
    # one impossible rotation.
    legs = [
        _leg("", dt.datetime(2026, 9, 10, 12, 0), dt.datetime(2026, 9, 10, 16, 0)),
        _leg("", dt.datetime(2026, 9, 10, 15, 0), dt.datetime(2026, 9, 10, 17, 0)),
    ]
    assert chain_breaks(legs) == []
    assert chain_link_count(legs) == 0


def test_two_aircraft_are_not_chained_together():
    legs = [
        _leg("N1", dt.datetime(2026, 9, 10, 12, 0), dt.datetime(2026, 9, 10, 16, 0)),
        _leg("N2", dt.datetime(2026, 9, 10, 15, 0), dt.datetime(2026, 9, 10, 17, 0)),
    ]
    assert chain_breaks(legs) == []


def _rotation_leg(origin, dest, dep_hhmm, arr_hhmm, elapsed, offsets):
    """One leg built through the real transform, for the rotation controls."""
    return transform(
        row(Origin=origin, Dest=dest, CRSDepTime=dep_hhmm, DepTime=dep_hhmm,
            DepDelay="0.00", CRSArrTime=arr_hhmm, ArrTime=arr_hhmm,
            ActualElapsedTime=f"{elapsed}.00", AirTime=f"{elapsed - 22}.00"),
        offsets,
    )


def test_control_an_offset_wrong_by_an_hour_makes_the_taxi_identity_refuse():
    # The sensitivity claim. Without this the taxi identity is a check that has never
    # disagreed with anything.
    wrong = dict(OFFSETS, ORD=-240)
    got = transform(row(), wrong)
    assert got.block_minutes == 62
    assert taxi_identity(row(), got.block_minutes) == -60


def test_control_an_offset_wrong_by_a_whole_day_is_invisible_to_the_taxi_identity():
    # The blind spot, asserted rather than described. The day search moves the arrival
    # by the same day it moved the departure and the difference survives untouched.
    # This is why the rotation chain check is not redundant with this one.
    wrong = dict(OFFSETS, ATL=-240 - 1440)
    got = transform(row(), wrong)
    assert taxi_identity(row(), got.block_minutes) is True
    assert elapsed_identity(row(), got.block_minutes) is True


def test_control_an_offset_wrong_by_a_whole_day_breaks_the_rotation_chain():
    # The same error, caught by the one check that can see it. Denver is a day out in
    # both legs of an out and back, so the aircraft appears to fly the return leg
    # before the outbound one has landed.
    wrong = dict(OFFSETS, DEN=-360 + 1440)
    outbound = _rotation_leg("ATL", "DEN", "1400", "1600", 240, wrong)
    inbound = _rotation_leg("DEN", "ATL", "1800", "2000", 120, wrong)
    breaks = chain_breaks([outbound, inbound])
    assert len(breaks) == 1
    assert breaks[0].overlap_minutes == 360
    # And the sensitive check sees nothing at all on the same pair.
    assert taxi_identity(row(ActualElapsedTime="240.00", AirTime="218.00"),
                         outbound.block_minutes) is True


def test_the_other_direction_of_the_same_error_needs_more_than_two_legs():
    # Denver a day low instead of a day high. The whole rotation shifts together and
    # stays monotonic, so this fixture reports nothing. On the real month the same
    # perturbation produced 18,643 broken links out of 557,889, which is the number
    # that says the check works and this fixture is simply too small to show it.
    wrong = dict(OFFSETS, DEN=-360 - 1440)
    outbound = _rotation_leg("ATL", "DEN", "1400", "1600", 240, wrong)
    inbound = _rotation_leg("DEN", "ATL", "1800", "2000", 120, wrong)
    assert chain_breaks([outbound, inbound]) == []


def test_control_the_block_check_cannot_refuse_anything_the_others_catch():
    # Stated as a test because it is a property of the construction and not a result.
    # Every offset error leaves the block time positive, so a run reporting zero
    # violations here has learned nothing.
    for wrong in (dict(OFFSETS, ORD=-240), dict(OFFSETS, ATL=-240 - 1440)):
        got = transform(row(), wrong)
        assert got.block_minutes > 0


def test_the_arrival_delay_is_carried_through_and_a_missing_one_is_not_invented():
    assert transform(row(), OFFSETS).arr_delay_minutes == 5
    assert transform(row(ArrDelay=""), OFFSETS).arr_delay_minutes is None


def test_the_late_aircraft_minutes_come_through_unrounded():
    # This column is the answer key the attribution gets graded against, so it is kept
    # as the publisher wrote it rather than cast to an int here.
    assert transform(row(LateAircraftDelay="17.00"), OFFSETS).late_aircraft_minutes == 17.0
    assert transform(row(), OFFSETS).late_aircraft_minutes is None


def test_a_zero_minute_turnaround_is_not_a_chain_break():
    # The boundary. An aircraft whose next departure is stamped at the same minute as
    # its arrival is implausible and it is not evidence of a reordering, which is what
    # this check exists to find.
    legs = [
        _leg("N1", dt.datetime(2026, 9, 10, 12, 0), dt.datetime(2026, 9, 10, 14, 0)),
        _leg("N1", dt.datetime(2026, 9, 10, 14, 0), dt.datetime(2026, 9, 10, 16, 0)),
    ]
    assert chain_breaks(legs) == []
    # One minute earlier is.
    legs[1] = _leg("N1", dt.datetime(2026, 9, 10, 13, 59), dt.datetime(2026, 9, 10, 16, 0))
    assert len(chain_breaks(legs)) == 1


def test_an_aircraft_with_one_flight_contributes_no_link():
    # A tail number with a single flight has no consecutive pair in it, so it must not
    # inflate the denominator the violation count is read against.
    assert chain_link_count([_leg("N1", dt.datetime(2026, 9, 10, 12, 0),
                                  dt.datetime(2026, 9, 10, 14, 0))]) == 0


def test_a_silver_row_and_a_quarantine_cannot_be_edited_after_the_fact():
    # Both frozen on purpose. A later layer adjusting an instant or rewriting a
    # quarantine reason would be the hardest bug here to trace back.
    good = transform(row(), OFFSETS)
    with pytest.raises(Exception):
        good.arr_utc = dt.datetime(2026, 1, 1)
    bad = transform(row(Cancelled="1.00"), OFFSETS)
    with pytest.raises(Exception):
        bad.reason = "something else"


def test_a_chain_break_record_cannot_be_edited():
    legs = [
        _leg("N1", dt.datetime(2026, 9, 10, 12, 0), dt.datetime(2026, 9, 10, 16, 0)),
        _leg("N1", dt.datetime(2026, 9, 10, 15, 0), dt.datetime(2026, 9, 10, 17, 0)),
    ]
    with pytest.raises(Exception):
        chain_breaks(legs)[0].overlap_minutes = 0
