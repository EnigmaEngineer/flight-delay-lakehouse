import datetime as dt

import pytest

from flightdelay.timeofday import (
    MIDNIGHT_END,
    ArrivalInstant,
    TimeOfDayError,
    arrival_utc,
    as_hhmm,
    departure_utc,
    local_instant,
    parse_hhmm,
    to_utc,
)


@pytest.mark.parametrize(
    "text,expected",
    [("0000", 0), ("0001", 1), ("0855", 535), ("1640", 1000), ("2359", 1439)],
)
def test_ordinary_times(text, expected):
    assert parse_hhmm(text) == expected


def test_2400_is_the_end_of_the_day_and_not_the_start():
    # The whole reason this module exists. Reading it as zero moves the instant back
    # a day and the arrival lands before its own departure.
    assert parse_hhmm("2400") == MIDNIGHT_END
    assert parse_hhmm("2400") != parse_hhmm("0000")


@pytest.mark.parametrize("blank", ["", "   ", None])
def test_blank_is_none_rather_than_zero(blank):
    # Cancelled flights have no actual departure and the column is empty. Zero would
    # be a real midnight departure.
    assert parse_hhmm(blank) is None


@pytest.mark.parametrize("bad", ["2401", "2500", "1260", "abcd", "12345", "-100", "12:30"])
def test_unreadable_values_refuse(bad):
    with pytest.raises(TimeOfDayError):
        parse_hhmm(bad)


def test_as_hhmm_round_trips_including_the_end_of_day():
    for text in ("0000", "0855", "2359", "2400"):
        assert as_hhmm(parse_hhmm(text)) == text


def test_as_hhmm_refuses_a_value_outside_one_day():
    with pytest.raises(TimeOfDayError):
        as_hhmm(1441)


def test_local_instant_rolls_the_end_of_day_into_the_next_date():
    day = dt.date(2026, 9, 30)
    assert local_instant(day, MIDNIGHT_END) == dt.datetime(2026, 10, 1, 0, 0)


def test_to_utc_moves_forward_for_a_western_offset():
    assert to_utc(dt.datetime(2026, 9, 1, 8, 0), -300) == dt.datetime(2026, 9, 1, 13, 0)


def test_a_departure_delayed_past_midnight_lands_on_the_next_date():
    # 2330 scheduled, 45 minutes late. The wall clock reads 0015 and the naive reading
    # puts it fifteen minutes into the same morning, almost a day early.
    out = departure_utc(dt.date(2026, 9, 10), parse_hhmm("2330"), 45, -300)
    assert out == dt.datetime(2026, 9, 11, 5, 15)


def test_a_departure_early_before_midnight_lands_on_the_previous_date():
    out = departure_utc(dt.date(2026, 9, 10), parse_hhmm("0005"), -10, 0)
    assert out == dt.datetime(2026, 9, 9, 23, 55)


def test_arrival_takes_the_same_day_for_an_ordinary_flight():
    dep = departure_utc(dt.date(2026, 9, 10), parse_hhmm("0855"), 1, -300)
    got = arrival_utc(dep, dt.date(2026, 9, 10), parse_hhmm("1609"), -240)
    assert isinstance(got, ArrivalInstant)
    assert got.day_offset == 0
    assert got.block_minutes == 373


def test_arrival_crossing_midnight_takes_the_next_day():
    dep = departure_utc(dt.date(2026, 9, 10), parse_hhmm("2230"), 0, -300)
    got = arrival_utc(dep, dt.date(2026, 9, 10), parse_hhmm("0130"), -300)
    assert got.day_offset == 1
    assert got.block_minutes == 180


def test_an_arrival_at_2400_is_not_pushed_a_day_further():
    # 2400 already means the end of the day, so the same day candidate is correct and
    # a reader that treated it as 0000 would need the next day to get a positive block.
    dep = departure_utc(dt.date(2026, 9, 10), parse_hhmm("2200"), 0, -300)
    got = arrival_utc(dep, dt.date(2026, 9, 10), MIDNIGHT_END, -300)
    assert got.day_offset == 0
    assert got.block_minutes == 120
    assert got.utc == dt.datetime(2026, 9, 11, 5, 0)


def test_a_westbound_dateline_flight_arrives_on_the_previous_date():
    # Guam at plus ten to Honolulu at minus ten. Leaves on its FlightDate and the
    # arrival instant falls on the day before it, which is why minus one is searched.
    dep = departure_utc(dt.date(2026, 9, 10), parse_hhmm("0700"), 0, 600)
    got = arrival_utc(dep, dt.date(2026, 9, 10), parse_hhmm("1900"), -600)
    assert got.day_offset == -1
    assert 0 < got.block_minutes < 1440


def test_no_candidate_day_returns_none_rather_than_raising():
    # A departure far in the future of any arrival candidate. A row, not an error.
    dep = dt.datetime(2026, 9, 20, 0, 0)
    assert arrival_utc(dep, dt.date(2026, 9, 10), parse_hhmm("1200"), 0) is None


def test_the_day_search_never_returns_a_non_positive_block():
    # This is the guarantee the block check in silver rests on, which is also why
    # that check can never report anything. Stated here so it is written down once.
    dep = dt.datetime(2026, 9, 10, 12, 0)
    for wall in (0, 1, 719, 720, 1439, 1440):
        got = arrival_utc(dep, dt.date(2026, 9, 10), wall, -300)
        assert got is None or got.block_minutes > 0


@pytest.mark.parametrize("short", ["855", "0", "25", "100"])
def test_a_value_that_is_not_four_digits_refuses(short):
    # Measured rather than assumed. Every non empty time value in 2026-09 is exactly
    # four characters, so a three digit value is a format change and not a time.
    with pytest.raises(TimeOfDayError):
        parse_hhmm(short)


@pytest.mark.parametrize("text", ["0000", "0059", "0100", "0101", "1000", "2359"])
def test_as_hhmm_splits_the_hour_at_sixty_and_not_near_it(text):
    # 0100 is the value that pins this. Below it an hour divisor of sixty one gives the
    # same answer as sixty on every minute of the day.
    assert as_hhmm(parse_hhmm(text)) == text


def test_an_arrival_two_days_after_the_flight_date_resolves():
    # 16 rows of 2026-09 need this. A departure that slipped most of a day puts the
    # arrival wall clock two calendar days past the scheduled date.
    # Scheduled 2300 and twenty three hours late, landing at 0130 two dates on.
    dep = departure_utc(dt.date(2026, 9, 10), parse_hhmm("2300"), 1380, -300)
    assert dep == dt.datetime(2026, 9, 12, 3, 0)
    got = arrival_utc(dep, dt.date(2026, 9, 10), parse_hhmm("0130"), -300)
    assert got.day_offset == 2
    assert got.block_minutes == 210


def test_an_arrival_instant_cannot_be_edited_after_it_is_built():
    # Frozen on purpose. A resolved instant is evidence and a later layer reaching in
    # to adjust it would be the bug that is hardest to find.
    got = arrival_utc(dt.datetime(2026, 9, 10, 12, 0), dt.date(2026, 9, 10), 900, -300)
    with pytest.raises(Exception):
        got.block_minutes = 1
