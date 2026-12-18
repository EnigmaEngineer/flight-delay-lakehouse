"""Bronze strings to silver rows, with every instant in UTC.

This is the layer the rest of the project rests on. A rotation chain is one aircraft's
flights in the order they happened, and ordering them needs instants rather than wall
clocks. Get the zone or the day wrong on one leg and the chain reorders, which does
not raise anything. It produces a propagated delay attributed to the wrong inbound
flight, and that is the number this project exists to compute.

The construction is deliberately thin on inputs.

  departure   FlightDate plus CRSDepTime plus DepDelay, converted with the origin's
              offset. The delay carries the calendar day.
  arrival     ArrTime placed on the earliest day that puts it after the departure,
              converted with the destination's offset.
  block       the difference between those two instants.

Nothing in that uses CRSElapsedTime or ActualElapsedTime or the taxi columns, which is
what lets those columns grade the result afterwards.

What the three checks actually see, measured rather than reasoned. The first version of
this docstring claimed the taxi identity catches an offset that is wrong by any amount
including a whole day. That was wrong and one control run said so. The numbers below
come from perturbing one airport's solved offset over 563,591 rows of 2026-09 and
counting what each check refused. Rows refused, not rows changed.

                     correct   DEN out    DEN out    Guam and Saipan
                     offsets   one hour   one day    left wrapped
  block > 0                0          0          0                 0
  taxi identity            5     53,666          5                 5
  chain monotonic          5        583     19,023                10

The five in the first column are the publisher's own rows and not a defect here. Four
have an ActualElapsedTime that disagrees with its own arrival time by two to sixty
minutes, and the fifth is a 433 minute Dallas to Baltimore leg that overlaps the one
before it by 150 minutes.

  block > 0            Reports nothing, ever, because it cannot. arrival_utc only
                       returns a day whose instant is after the departure, so a
                       non positive block is unreachable from here. The spec asked
                       for this assertion and in this construction it is the day
                       search's postcondition rather than a check on the data. Kept
                       as an invariant and not counted as evidence.
  taxi identity        TaxiOut plus AirTime plus TaxiIn against the block time. Three
                       measured durations that no clock reading touches, so an offset
                       that is wrong by a partial day shows up on every flight
                       touching that airport. Blind to a whole day, because the day
                       search moves the arrival by the same day and the difference
                       survives untouched. That blindness is the thing worth knowing.
  chain monotonic      An aircraft departing before it had arrived. The only one of
                       the three that sees a whole day error, which is the error a
                       date line wrap makes. It is also the slowest, since it needs
                       every flight of a tail number in one place.

So the two checks are not ranked. They fail on different things and neither covers the
other. The taxi identity is the sensitive one and the chain is the only one that can
see the error that costs a day.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from . import expectations as ex
from .timeofday import arrival_utc, departure_utc, parse_hhmm


@dataclass(frozen=True)
class SilverFlight:
    flight_date: dt.date
    carrier: str
    flight_number: str
    tail_number: str
    origin: str
    dest: str
    sched_dep_utc: dt.datetime
    dep_utc: dt.datetime
    arr_utc: dt.datetime
    block_minutes: int
    arrival_day_offset: int
    dep_delay_minutes: int
    arr_delay_minutes: int | None
    late_aircraft_minutes: float | None


@dataclass(frozen=True)
class Quarantined:
    """A row that could not be normalised, and why.

    A reason string rather than an exception. One bad row out of half a million is a
    property of the feed and not an error in the run, and the batch has to finish so
    the count is known. See the 12-06 decision on batch level findings.

    `reason` is prose for a human and carries the airport code where there is one.
    `code` is the stable key the measurement record counts by. Before 2026-12-18 there
    was no code and the record keyed on the reason's first word, which put five of
    these eight under one bucket called "no". It had fired once in three landed months.
    """

    reason: str
    code: str
    origin: str = ""
    dest: str = ""
    flight_date: str = ""
    carrier: str = ""
    flight_number: str = ""
    tail_number: str = ""


def _number(text: str | None):
    if text is None:
        return None
    raw = text.strip()
    if not raw:
        return None
    return float(raw)


def transform(row: dict, offsets: dict):
    """One bronze row to one silver row, or to a quarantine reason.

    Cancelled and diverted flights are quarantined rather than dropped. A cancelled
    flight has no actual times and is still a real scheduled rotation, so the rotation
    chains need it and silver is not where it gets discarded.
    """
    origin, dest = row.get("Origin", ""), row.get("Dest", "")
    flight_date_text = row.get("FlightDate", "")

    def reject(rule, reason):
        return Quarantined(
            reason=reason,
            code=rule.code,
            origin=origin,
            dest=dest,
            flight_date=flight_date_text,
            carrier=row.get("Reporting_Airline", ""),
            flight_number=row.get("Flight_Number_Reporting_Airline", ""),
            tail_number=(row.get("Tail_Number") or "").strip(),
        )

    if str(row.get("Cancelled", "")).startswith("1"):
        return reject(ex.NOT_CANCELLED, "cancelled")
    if str(row.get("Diverted", "")).startswith("1"):
        return reject(ex.NOT_DIVERTED, "diverted")
    if origin not in offsets:
        return reject(ex.ORIGIN_OFFSET_KNOWN, f"no offset for origin {origin}")
    if dest not in offsets:
        return reject(ex.DEST_OFFSET_KNOWN, f"no offset for dest {dest}")

    sched_dep = parse_hhmm(row.get("CRSDepTime"))
    arr_wall = parse_hhmm(row.get("ArrTime"))
    dep_delay = _number(row.get("DepDelay"))
    if sched_dep is None:
        return reject(ex.SCHEDULED_DEPARTURE_PRESENT, "no scheduled departure time")
    if arr_wall is None:
        return reject(ex.ACTUAL_ARRIVAL_PRESENT, "no actual arrival time")
    if dep_delay is None:
        return reject(ex.DEPARTURE_DELAY_PRESENT, "no departure delay")

    flight_date = dt.date.fromisoformat(flight_date_text)
    dep = departure_utc(flight_date, sched_dep, int(dep_delay), offsets[origin])
    arrival = arrival_utc(dep, flight_date, arr_wall, offsets[dest])
    if arrival is None:
        return reject(ex.ARRIVAL_DAY, "no arrival day puts the arrival after the departure")

    return SilverFlight(
        flight_date=flight_date,
        carrier=row.get("Reporting_Airline", ""),
        flight_number=row.get("Flight_Number_Reporting_Airline", ""),
        tail_number=row.get("Tail_Number", "").strip(),
        origin=origin,
        dest=dest,
        sched_dep_utc=departure_utc(flight_date, sched_dep, 0, offsets[origin]),
        dep_utc=dep,
        arr_utc=arrival.utc,
        block_minutes=arrival.block_minutes,
        arrival_day_offset=arrival.day_offset,
        dep_delay_minutes=int(dep_delay),
        arr_delay_minutes=None if _number(row.get("ArrDelay")) is None else int(_number(row.get("ArrDelay"))),
        late_aircraft_minutes=_number(row.get("LateAircraftDelay")),
    )


def taxi_identity(row: dict, block_minutes: int):
    """Block time against TaxiOut plus AirTime plus TaxiIn.

    Returns None when any of the three is missing, True on agreement and the signed
    difference on disagreement. The difference rather than False, because a two minute
    gap and an hour gap are the same boolean and very different findings.

    This does not see an offset that is out by a whole day. Measured. See the module
    docstring for the control that established it.
    """
    out, air, into = (_number(row.get(k)) for k in ("TaxiOut", "AirTime", "TaxiIn"))
    if None in (out, air, into):
        return None
    total = int(out + air + into)
    return True if total == block_minutes else block_minutes - total


def elapsed_identity(row: dict, block_minutes: int):
    """Block time against the publisher's own ActualElapsedTime.

    Kept separate from the taxi identity because the two are independent in principle
    and turned out identical in practice. On 2026-09 they agreed row for row in every
    configuration tried, including both perturbation controls. The publisher derives
    this column from the same two wall clocks this module reads, so the agreement is
    not a surprise and the column is not a second opinion.

    TODO: if these two never diverge on another month either, one of them is dead
    weight and it is this one. Decide after 2026-07 and 2026-08 have been run.
    """
    elapsed = _number(row.get("ActualElapsedTime"))
    if elapsed is None:
        return None
    return True if int(elapsed) == block_minutes else block_minutes - int(elapsed)


@dataclass(frozen=True)
class ChainBreak:
    tail_number: str
    overlap_minutes: int
    previous: SilverFlight
    following: SilverFlight


def chain_breaks(flights) -> list:
    """Legs where an aircraft departed before it had arrived.

    Chains are built per tail number across the whole batch rather than per day,
    because a rotation that runs past midnight is the case this is here to grade and a
    per day grouping cannot see it.

    Sorted on the departure instant, which is the only ordering available before the
    chain is believed. Sorting on arrival would assume the thing being checked.
    """
    by_tail = {}
    for flight in flights:
        if not flight.tail_number:
            continue
        by_tail.setdefault(flight.tail_number, []).append(flight)

    breaks = []
    for tail, legs in by_tail.items():
        legs.sort(key=lambda f: (f.dep_utc, f.arr_utc))
        for earlier, later in zip(legs, legs[1:]):
            if later.dep_utc < earlier.arr_utc:
                overlap = int((earlier.arr_utc - later.dep_utc).total_seconds() // 60)
                breaks.append(ChainBreak(tail, overlap, earlier, later))
    return breaks


def chain_link_count(flights) -> int:
    """How many consecutive pairs the monotonicity check actually looked at.

    A violation count with no denominator says nothing, and the denominator is pairs
    rather than flights.
    """
    counts = {}
    for flight in flights:
        if flight.tail_number:
            counts[flight.tail_number] = counts.get(flight.tail_number, 0) + 1
    return sum(max(0, n - 1) for n in counts.values())
