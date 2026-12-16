"""Rotation chains, which is one aircraft's flights in the order they happened.

The attribution step walks these chains and grades propagated delay against the
carrier's own LateAircraftDelay column. So the chain is the structure the whole
attribution rests on, and the thing worth building carefully today is not the chain. It
is the honest statement of which legs the chain can serve an inbound flight for.

The construction sorts one tail number's legs on the departure instant. That ordering is
the module's own choice, so any check reading the order back is reading a postcondition.
See the 2026-12-12 note on that. The two properties worth grading come from columns the
sort never touches.

  airport continuity   the previous leg's destination against this leg's origin. An
                       aircraft that lands at ORD and departs from DFW did something in
                       between that this data does not contain.
  ground time          the previous leg's arrival instant against this leg's departure.
                       Negative means the aircraft left before it arrived, which is the
                       chain break the silver layer already counts.

Both can fail on correct code and a correct sort, because the feed is one month of one
set of reporting carriers and an aircraft does not stop flying at a month boundary.

Why a leg has no usable inbound, which is the attribution's denominator and not a diagnostic.

  no_tail              the feed left Tail_Number blank. No chain can be built at all.
  first_in_window      the first leg this tail flew inside the batch. Its inbound is in
                       the previous month or it is the aircraft's first flight.
  discontinuous        the previous leg landed somewhere else. Usually a cancelled or
                       diverted leg that silver quarantined, or a carrier this feed does
                       not cover, or a ferry flight.
  overlapping          the previous leg arrived after this one departed. Either the
                       publisher disagrees with itself or an offset is wrong.
  linked               a previous leg that lands where this one departs, before it
                       departs. This is the only bucket the attribution can work through.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

#: Tail numbers the feed uses to mean "we did not record one". Checked against the real
#: month rather than guessed, and the measurement is in the gold record.
PLACEHOLDER_TAILS = ("", "UNKNOW", "UNKNOWN", "000000", "0")

LINKED = "linked"
NO_TAIL = "no_tail"
FIRST_IN_WINDOW = "first_in_window"
DISCONTINUOUS = "discontinuous"
OVERLAPPING = "overlapping"


@dataclass(frozen=True)
class Leg:
    """What a rotation needs from a silver flight, and nothing else.

    A narrow structure rather than passing SilverFlight around, because the chain logic
    reads six fields and taking the whole row would let a later edit quietly depend on a
    seventh. It also makes the fixtures readable.
    """

    leg_id: str
    tail_number: str
    origin: str
    dest: str
    dep_utc: dt.datetime
    arr_utc: dt.datetime


@dataclass(frozen=True)
class Link:
    """One leg and whatever came before it on the same aircraft.

    `inbound` is populated whenever a previous leg exists, even when the link is not
    usable. A discontinuous previous leg is still the thing that happened before, and
    dropping it would lose the only evidence that the chain has a hole.
    """

    leg: Leg
    inbound: Leg | None
    status: str
    ground_minutes: int | None

    @property
    def usable(self) -> bool:
        return self.status == LINKED


def normalise_tail(raw: str | None) -> str:
    """Blank for anything that is not a real registration.

    The placeholder list is short because the feed is mostly clean. A tail that is only
    whitespace and a tail that is the string UNKNOW both mean the same thing downstream
    and they should not produce two different chains.
    """
    tail = (raw or "").strip().upper()
    return "" if tail in PLACEHOLDER_TAILS else tail


def rotations(legs) -> dict:
    """Legs grouped by tail number and ordered.

    Ordered on the departure instant with the arrival as the tie break, which matches
    the silver chain check so the two cannot disagree about what "previous" means.
    Legs with no tail are not in any rotation and the caller gets them back separately
    through `links`.
    """
    by_tail: dict = {}
    for leg in legs:
        tail = normalise_tail(leg.tail_number)
        if not tail:
            continue
        by_tail.setdefault(tail, []).append(leg)
    for tail_legs in by_tail.values():
        tail_legs.sort(key=lambda leg: (leg.dep_utc, leg.arr_utc, leg.leg_id))
    return by_tail


def classify(previous: Leg | None, leg: Leg) -> str:
    if previous is None:
        return FIRST_IN_WINDOW
    if previous.dest != leg.origin:
        return DISCONTINUOUS
    if previous.arr_utc > leg.dep_utc:
        return OVERLAPPING
    return LINKED


def links(legs) -> list:
    """One Link per leg, in no particular order.

    Every leg gets exactly one, including the ones with no tail number, so a caller
    counting statuses has the whole batch in the denominator. A leg missing from this
    list would be a leg silently excluded from the attribution.
    """
    out = []
    for leg in legs:
        if not normalise_tail(leg.tail_number):
            out.append(Link(leg=leg, inbound=None, status=NO_TAIL, ground_minutes=None))

    for tail_legs in rotations(legs).values():
        previous = None
        for leg in tail_legs:
            status = classify(previous, leg)
            ground = None
            if previous is not None and previous.dest == leg.origin:
                ground = int((leg.dep_utc - previous.arr_utc).total_seconds() // 60)
            out.append(Link(leg=leg, inbound=previous, status=status, ground_minutes=ground))
            previous = leg
    return out


def status_counts(all_links) -> dict:
    counts = {
        name: 0
        for name in (LINKED, NO_TAIL, FIRST_IN_WINDOW, DISCONTINUOUS, OVERLAPPING)
    }
    for link in all_links:
        # A status outside the five is a bug in classify rather than a new bucket, so
        # it raises instead of being counted under a sixth key nobody reads.
        if link.status not in counts:
            raise ValueError(f"unknown link status {link.status!r}")
        counts[link.status] += 1
    return counts


def ground_time_percentiles(all_links, shares=(0.05, 0.5, 0.95)) -> dict:
    """Ground minutes on the usable links only.

    Only the usable ones, because a discontinuous link's ground time is the gap between
    two unrelated airports and putting it in the same distribution makes the number mean
    nothing. The percentile index is the share times the count, which is the convention
    the 2026-12-07 note says to write down rather than leave to the reader.
    """
    values = sorted(link.ground_minutes for link in all_links if link.usable)
    if not values:
        return {}
    out = {}
    for share in shares:
        index = min(int(share * len(values)), len(values) - 1)
        out[f"p{int(share * 100):02d}"] = values[index]
    return out
