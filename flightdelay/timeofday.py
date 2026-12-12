"""Local wall clock times out of the BTS feed, and the instants behind them.

Every time column in this feed is four digits of local wall clock at the airport it
belongs to. There is no date on them and no zone. The departure columns carry the
origin's clock and the arrival columns carry the destination's, so two values on one
row can be eleven hours apart and both read as morning.

Three things bite and all three are counted in measurements/.

  2400      An actual time can read 2400, meaning midnight at the end of the day
            rather than the start of it. Parsing that as zero moves the instant back
            a whole day. In 2026-09 it appears on 251 arrival times and 50 departure
            times, and on no scheduled time at all.

  the date  A row carries one FlightDate and the arrival can fall on the next day
            with nothing on the row saying so. Comparing the two wall clocks is the
            obvious rule for spotting that. It is wrong whenever the zone shift is
            bigger than the flight, which is most of the westbound schedule.

  the zone  UTC needs a per airport offset and the feed ships none. See
            airport_offsets.py, which derives them out of the schedule itself.

The departure side is resolved without guessing. DepDelay is the publisher's own
signed minute difference between the actual and the scheduled departure, so adding it
to the scheduled local time gives the actual local time with the day already in it.
That held on 565,612 of the 565,614 rows of 2026-09 that carry both columns. The two
that did not are reported rather than absorbed.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

MINUTES_PER_DAY = 1440

#: 2400 parses to this rather than to zero. It is a real value in the actual time
#: columns and it means the end of the day, not the beginning.
MIDNIGHT_END = 1440


class TimeOfDayError(ValueError):
    """A wall clock value that cannot be read as one."""


def parse_hhmm(text: str | None) -> int | None:
    """Minutes since local midnight, or None when the field is empty.

    Empty is a real and frequent value. A cancelled flight has no actual departure
    and the column is blank rather than zero, so None travels and the caller decides.
    """
    if text is None:
        return None
    raw = text.strip()
    if not raw:
        return None
    # Exactly four, not at most four. Measured across six time columns of 2026-09 and
    # all 3,401,824 non empty values are four characters. A three digit value would
    # otherwise parse as a plausible morning time, and a format change is the thing
    # this project exists to surface rather than absorb.
    if not raw.isdigit() or len(raw) != 4:
        raise TimeOfDayError(f"{text!r} is not a four digit local time")
    value = int(raw)
    if value == 2400:
        return MIDNIGHT_END
    hours, minutes = divmod(value, 100)
    if hours > 23 or minutes > 59:
        raise TimeOfDayError(f"{text!r} is not a valid local time")
    return hours * 60 + minutes


def as_hhmm(minutes: int) -> str:
    """Back to the feed's own spelling, including 2400 for the end of the day.

    Only the tests and the quarantine report use this. It exists so a disagreement
    can be printed in the publisher's vocabulary instead of in minutes.
    """
    if minutes == MIDNIGHT_END:
        return "2400"
    if not 0 <= minutes < MINUTES_PER_DAY:
        raise TimeOfDayError(f"{minutes} is outside one day")
    return f"{minutes // 60:02d}{minutes % 60:02d}"


def local_instant(flight_date: dt.date, wall_minutes: int) -> dt.datetime:
    """A wall clock value placed on a date, still naive and still local.

    Minute arithmetic from midnight rather than a time object, because MIDNIGHT_END
    is 1440 and no time object can hold it. Rolling into the next date is the whole
    point of that value.
    """
    return dt.datetime.combine(flight_date, dt.time()) + dt.timedelta(minutes=wall_minutes)


def to_utc(local_naive: dt.datetime, offset_minutes: int) -> dt.datetime:
    """Local naive to UTC naive, given the airport's offset east of UTC.

    US offsets are negative, so this subtracts a negative number and moves forward.
    """
    return local_naive - dt.timedelta(minutes=offset_minutes)


def departure_utc(
    flight_date: dt.date,
    sched_dep_wall: int,
    dep_delay_minutes: int,
    origin_offset: int,
) -> dt.datetime:
    """The instant the aircraft left the gate.

    The delay carries the day, so a departure that slipped past midnight lands on the
    next date without anybody comparing wall clocks to notice.
    """
    scheduled = local_instant(flight_date, sched_dep_wall)
    return to_utc(scheduled + dt.timedelta(minutes=dep_delay_minutes), origin_offset)


#: Day offsets tried when placing an arrival wall clock on a date. Minus one is not
#: defensive padding. A westbound flight out of Guam leaves on its own FlightDate and
#: arrives at a UTC instant on the day before it, because the origin sits ten hours
#: east of UTC and the destination sits ten hours west.
ARRIVAL_DAY_CANDIDATES = (-1, 0, 1, 2)


@dataclass(frozen=True)
class ArrivalInstant:
    utc: dt.datetime
    #: Whole days added to FlightDate to place the arrival wall clock.
    day_offset: int
    #: Gate to gate minutes implied by the two instants.
    block_minutes: int


def arrival_utc(
    departure: dt.datetime,
    flight_date: dt.date,
    arr_wall: int,
    dest_offset: int,
) -> ArrivalInstant | None:
    """Place an arrival wall clock on a date, and report the block time it implies.

    A wall clock repeats every day, so the column alone names a set of instants and
    not one. The rule here is the earliest of them that is strictly after the
    departure, which needs nothing but the two wall clocks and the two offsets.

    What that deliberately does not use is CRSElapsedTime or ActualElapsedTime. Either
    would pick the day more reliably on a badly delayed row, and both are the columns
    the result gets graded against in silver.py. A selector built from the answer key
    agrees with it for free.

    None means no candidate day puts the arrival after the departure. That is a row
    for quarantine and not an exception, because it is a property of the data.
    """
    for days in ARRIVAL_DAY_CANDIDATES:
        candidate = to_utc(
            local_instant(flight_date, arr_wall) + dt.timedelta(days=days), dest_offset
        )
        if candidate > departure:
            block = int((candidate - departure).total_seconds() // 60)
            return ArrivalInstant(utc=candidate, day_offset=days, block_minutes=block)
    return None
