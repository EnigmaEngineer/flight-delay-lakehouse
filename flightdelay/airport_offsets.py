"""Per airport UTC offsets, derived from the publisher's own schedule.

The feed ships no timezone for any airport and the FAA registry is not reachable from
this host, so the obvious route is a committed table of three hundred airport codes
typed by hand. That table would be unverifiable, wrong at every daylight saving
boundary, and the single largest source of silent error in the project.

The schedule already contains the answer. For a scheduled flight,

    CRSElapsedTime = (CRSArrTime - CRSDepTime) + (origin_offset - dest_offset)

because the elapsed time is a real duration while the two wall clocks are read off
clocks that disagree. Rearranged, every scheduled route states the difference between
its two airports' offsets. Treat airports as nodes and routes as edges and one known
offset propagates to everything connected to it.

Measured on 2026-09. 5,786 routes over 353 airports. Every one of the 353 was reached
from a single anchor. No edge contradicted an assignment already made and every solved
offset came out a whole number of hours.
Phoenix came out at UTC minus seven and Honolulu at UTC minus ten while the rest of
their longitudes came out an hour further forward, which is the daylight saving
exception those two places are famous for. Nothing in this module was told about it.

Two limits, both real.

The solution is only determined modulo a day. An edge states a difference of wall
clocks, so an airport reached across the date line resolves a full day out. Guam and
Saipan land at minus fourteen hours instead of plus ten. Both describe the same clock
face and they are twenty four hours apart as instants. See canonicalise.

One offset per airport per month. A month containing a daylight saving transition has
two answers for most of its airports and this returns one of them. All three landed
months sit inside the US daylight saving period, so the assumption holds for them and
breaks the first time a March or November month is landed. check_single_regime is the
guard and it is not clever. It asks whether any route disagrees with itself.
"""

from __future__ import annotations

import collections
import csv
from dataclasses import dataclass, field

from .timeofday import MINUTES_PER_DAY, parse_hhmm

#: The anchor. One airport's offset has to come from outside the data, and one is all
#: the graph needs. Atlanta is Eastern, and these months are inside the US daylight
#: saving period, so Eastern is UTC minus four. Written here rather than inferred
#: because it is the one number in this module that is not derived.
DEFAULT_ANCHOR = "ATL"
DEFAULT_ANCHOR_OFFSET = -240

#: Real UTC offsets run from about minus twelve hours to plus fourteen. The graph
#: answers modulo a day, so a value at or below the low edge is a date line wrap and
#: gets a day added. Nothing in this feed sits east of Guam, so one lift is enough.
OFFSET_FLOOR = -720


def centred(delta: int) -> int:
    """A minute difference folded into the half day either side of zero.

    The raw subtraction of two wall clocks can be a day out when the scheduled
    arrival falls after midnight. No real pair of US airports differs by more than six
    hours, so folding is unambiguous here.
    """
    return (delta + MINUTES_PER_DAY // 2) % MINUTES_PER_DAY - MINUTES_PER_DAY // 2


def route_shift(sched_dep: int, sched_arr: int, sched_elapsed: int) -> int:
    """dest_offset minus origin_offset, from one scheduled flight."""
    return centred((sched_arr - sched_dep) - sched_elapsed)


@dataclass
class OffsetGraph:
    """Routes accumulated from the schedule, then solved.

    A route is kept as a tally of every shift seen on it rather than the last one.
    Thirteen routes out of 5,786 in 2026-09 report more than one value, with one
    reading on 231 flights and a stray five minute reading on a single flight. The
    modal value is the route's shift and the disagreement is reported, because a route
    that cannot make up its mind is the tell for a daylight saving transition inside
    the month.
    """

    shifts: dict = field(default_factory=lambda: collections.defaultdict(collections.Counter))

    def add(self, origin: str, dest: str, sched_dep: int, sched_arr: int, sched_elapsed: int) -> None:
        self.shifts[(origin, dest)][route_shift(sched_dep, sched_arr, sched_elapsed)] += 1

    @property
    def airports(self) -> set:
        out = set()
        for origin, dest in self.shifts:
            out.add(origin)
            out.add(dest)
        return out

    def modal_shifts(self) -> dict:
        return {route: tally.most_common(1)[0][0] for route, tally in self.shifts.items()}

    def disagreeing_routes(self) -> dict:
        """Routes reporting more than one shift, with their tallies.

        Kept whole rather than counted. A single stray reading and an even split mean
        different things and the count cannot tell them apart.
        """
        return {route: dict(tally) for route, tally in self.shifts.items() if len(tally) > 1}


@dataclass
class OffsetSolution:
    offsets: dict
    #: Airports in the graph that the anchor could not reach.
    unreachable: list
    #: Airport, the offset already assigned, and the one an edge then implied.
    conflicts: list
    #: Airports lifted by a day because they resolved past the date line.
    wrapped: dict
    #: Offsets that are not a whole number of hours. Always a defect.
    fractional: dict


def solve(
    graph: OffsetGraph,
    anchor: str = DEFAULT_ANCHOR,
    anchor_offset: int = DEFAULT_ANCHOR_OFFSET,
) -> OffsetSolution:
    """Propagate the anchor's offset across the route graph.

    Breadth first rather than anything cleverer. The graph is small and a conflict is
    worth reporting at the edge that caused it, which a solver optimising over the
    whole graph would smooth away.
    """
    shifts = graph.modal_shifts()
    adjacent = collections.defaultdict(list)
    for (origin, dest), shift in shifts.items():
        adjacent[origin].append((dest, shift))
        adjacent[dest].append((origin, -shift))

    offsets = {anchor: anchor_offset}
    conflicts = []
    queue = collections.deque([anchor])
    while queue:
        here = queue.popleft()
        for neighbour, shift in adjacent[here]:
            implied = offsets[here] + shift
            if neighbour not in offsets:
                offsets[neighbour] = implied
                queue.append(neighbour)
            elif offsets[neighbour] != implied:
                conflicts.append((neighbour, offsets[neighbour], implied))

    wrapped = {}
    for code, value in list(offsets.items()):
        lifted = canonicalise(value)
        if lifted != value:
            wrapped[code] = (value, lifted)
            offsets[code] = lifted

    return OffsetSolution(
        offsets=offsets,
        unreachable=sorted(graph.airports - set(offsets)),
        conflicts=conflicts,
        wrapped=wrapped,
        fractional={c: v for c, v in offsets.items() if v % 60 != 0},
    )


def canonicalise(offset: int) -> int:
    """Lift a date line wrap into the range real UTC offsets occupy.

    This is not a plausibility filter and it is not clamping an outlier. The graph
    determines an offset modulo a day and this picks the representative that is a real
    offset. Guam resolves to minus 840 and that is plus 600, the same clock face one
    day apart as an instant.

    The day it moves is the entire point. Two airports a day apart in UTC put every
    flight between them a day out, and the only check in silver.py that notices is the
    rotation chain. Measured on 2026-09, lifting Guam and Saipan took the non monotonic
    links from 10 to 5.
    """
    value = offset
    while value <= OFFSET_FLOOR:
        value += MINUTES_PER_DAY
    return value


def check_single_regime(graph: OffsetGraph, tolerance: int = 0) -> list:
    """Routes whose shift moved inside the month, which daylight saving would do.

    Returns the routes where the gap between the most and least common shift is more
    than the tolerance. A transition moves a route by exactly sixty minutes on every
    flight after it, so the tell is a route split between two readings an hour apart
    rather than a single stray.

    TODO: the tolerance argument is a stub. Grading a real split needs a month that
    contains a transition and none is landed. Do not land a March or November month
    without finishing this.
    """
    out = []
    for route, tally in graph.disagreeing_routes().items():
        values = sorted(tally)
        if values[-1] - values[0] > tolerance:
            out.append((route, tally))
    return out

def graph_from_schedule(rows) -> OffsetGraph:
    """Build the route graph from scheduled rows.

    This lived in scripts/normalise_month.py until 2026-12-14, when a third script
    needed it. The 2026-12-01 note says the builder between the code and a published
    number is the one nobody grades, and a function copied into three scripts is that
    with extra steps. Moved here so a mutation pass reaches it.

    Takes rows rather than a path so the tests can hand it dicts. Use
    graph_from_month for a file.

    A row missing any of the three schedule columns is skipped. A scheduled flight with
    no scheduled elapsed time states nothing about the two offsets.
    """
    graph = OffsetGraph()
    for row in rows:
        dep = parse_hhmm(row.get("CRSDepTime"))
        arr = parse_hhmm(row.get("CRSArrTime"))
        elapsed = (row.get("CRSElapsedTime") or "").strip()
        if dep is None or arr is None or not elapsed:
            continue
        graph.add(row["Origin"], row["Dest"], dep, arr, int(float(elapsed)))
    return graph


def graph_from_month(path) -> OffsetGraph:
    """Stream one bronze month into the graph.

    utf-8-sig because the publisher ships a byte order mark and the first column name
    is otherwise unmatchable.
    """
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return graph_from_schedule(csv.DictReader(fh))
