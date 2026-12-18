"""Propagated delay, and the carrier's own opinion about it.

A rotation chain says which flight came before this one on the same aircraft. This
module turns that into minutes. The question it answers is how much of a departure
delay the inbound leg forced, and the thing worth being careful about is that the
answer gets graded against a column the carrier filled in rather than against a
measurement.

The model is one line of arithmetic and one free parameter.

  forced departure   the inbound arrival instant plus the minimum time an aircraft
                     needs on the ground before it can leave again.
  propagated         how far that forced departure falls past the scheduled one.

The minimum turn is the free parameter and the feed does not carry it. BTS does not
publish it and it differs by carrier and by station and by aircraft size. So it is
swept rather than chosen. Every figure here comes with the turn time it was computed
at and `sweep` reports the whole range. A single chosen value would be an invented
constant sitting underneath every published number.

Why the sweep starts at zero. A zero minimum turn claims an aircraft can depart the
instant it lands, which is wrong about the world and is also the only arm free of the
parameter. It is the control rather than a candidate. See the 2026-11-04 note on
sweeping a constant that sets the width of something instead of choosing it.

What the answer key actually is, which matters more than the model.
`LateAircraftDelay` is not an independent measurement of propagation. BTS asks
carriers to divide an arrival delay of fifteen minutes or more into five causes and
this is one of the five. It is an allocation made by the operator. So grading this
model against it measures agreement with that allocation and not correctness.
`reconcile_causes` measures whether the five columns add up to the delay they claim to
partition, because an answer key that does not reconcile with itself is worth knowing
about before anything is graded against it.

The grading is still worth doing. The allocation is made by the carrier from its own
operational knowledge and this model is made from instants, and on the outbound leg
the two share no input at all. That is a real comparison. It is not a proof.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

#: Minimum turn times the sweep runs at, in minutes. Zero is the control and the rest
#: bracket the published industry range for narrowbody turns. Nothing in this feed can
#: choose between them, which is the reason there is a list here rather than a constant.
TURN_CANDIDATES = (0, 15, 20, 25, 30, 45, 60)

#: The five columns BTS asks a carrier to split an arrival delay into. Ordered as the
#: publisher documents them so a reader can check the list against the dictionary.
CAUSE_COLUMNS = (
    "CarrierDelay",
    "WeatherDelay",
    "NASDelay",
    "SecurityDelay",
    "LateAircraftDelay",
)

#: Below this many minutes of arrival delay the publisher does not ask for a split at
#: all, so a row under it carrying no causes is correct rather than missing.
CAUSE_REPORTING_FLOOR = 15


@dataclass(frozen=True)
class Turn:
    """One usable link reduced to the four instants the model reads, and the answer key.

    A narrow structure for the same reason `gold.Leg` is one. The arithmetic below
    reads four instants and one reported figure, and handing it two whole silver rows
    would let a later edit quietly start depending on a fifth field.

    `inbound_sched_arr_utc` is the inbound's computed arrival instant moved back by the
    publisher's own `ArrDelay`. That mixes a derived instant with a published delay on
    purpose. Both describe the same leg, so the subtraction cancels whatever the offset
    solver did to that airport and the scheduled arrival survives an offset error that
    the arrival instant does not.
    """

    leg_id: str
    inbound_leg_id: str
    inbound_sched_arr_utc: dt.datetime
    inbound_arr_utc: dt.datetime
    outbound_sched_dep_utc: dt.datetime
    outbound_dep_utc: dt.datetime
    reported_late_aircraft_minutes: float

    @property
    def inbound_arrival_delay_minutes(self) -> int:
        delta = self.inbound_arr_utc - self.inbound_sched_arr_utc
        return int(delta.total_seconds() // 60)

    @property
    def scheduled_ground_minutes(self) -> int:
        delta = self.outbound_sched_dep_utc - self.inbound_sched_arr_utc
        return int(delta.total_seconds() // 60)

    @property
    def actual_departure_delay_minutes(self) -> int:
        delta = self.outbound_dep_utc - self.outbound_sched_dep_utc
        return int(delta.total_seconds() // 60)


def turn_from(link, outbound, inbound):
    """A Turn for one usable link, or None when the pieces are not all there.

    None rather than an exception. A leg whose inbound has no `ArrDelay` is a property
    of the feed and the batch has to finish so the count is known. The caller counts
    what it got back against what it asked for, which is the only way the denominator
    is visible.
    """
    if not link.usable or inbound is None:
        return None
    if inbound.arr_delay_minutes is None:
        return None
    reported = outbound.late_aircraft_minutes
    if reported is None:
        return None
    sched_arr = inbound.arr_utc - dt.timedelta(minutes=inbound.arr_delay_minutes)
    return Turn(
        leg_id=link.leg.leg_id,
        inbound_leg_id=link.inbound.leg_id,
        inbound_sched_arr_utc=sched_arr,
        inbound_arr_utc=inbound.arr_utc,
        outbound_sched_dep_utc=outbound.sched_dep_utc,
        outbound_dep_utc=outbound.dep_utc,
        reported_late_aircraft_minutes=reported,
    )


def turns_from(links, by_id):
    """Every usable link that has the fields, and a count of the ones that do not.

    The skipped count is returned rather than logged. A model graded on a subset is
    graded on a subset, and the size of what fell out belongs beside the result.
    """
    turns = []
    skipped = {"not_usable": 0, "no_inbound_arrival_delay": 0, "no_reported_cause": 0}
    for link in links:
        if not link.usable:
            skipped["not_usable"] += 1
            continue
        outbound = by_id[link.leg.leg_id]
        inbound = by_id.get(link.inbound.leg_id) if link.inbound else None
        if inbound is None or inbound.arr_delay_minutes is None:
            skipped["no_inbound_arrival_delay"] += 1
            continue
        if outbound.late_aircraft_minutes is None:
            skipped["no_reported_cause"] += 1
            continue
        turn = turn_from(link, outbound, inbound)
        if turn is None:
            # Unreachable, and the mutation pass is what found it. Every condition
            # `turn_from` refuses on is checked above, so this branch used to increment
            # a counter nothing could reach. It raises now rather than counting,
            # because a None arriving here means the two functions have drifted apart
            # and a silent bucket would hide that.
            raise ValueError(
                f"turn_from refused a link that passed every check: {link.leg.leg_id}"
            )
        turns.append(turn)
    return turns, skipped


def propagated_minutes(turn: Turn, minimum_turn_minutes: int) -> int:
    """How many minutes the inbound forced onto this departure.

    The inbound lands late. The aircraft still needs `minimum_turn_minutes` on the
    ground. If that pushes the earliest possible departure past the scheduled one, the
    difference is forced and nothing the station does can recover it.

    Never negative. An inbound that arrives early does not make the outbound leave
    early, it just leaves slack, and reporting a negative here would let early inbounds
    cancel out late ones in any sum.
    """
    earliest = turn.inbound_arr_utc + dt.timedelta(minutes=minimum_turn_minutes)
    forced = earliest - turn.outbound_sched_dep_utc
    return max(0, int(forced.total_seconds() // 60))


def grade(turns, minimum_turn_minutes: int, tolerance_minutes: int = 15) -> dict:
    """The model against the carrier's allocation, at one turn time.

    Four quantities matter and they answer different questions.

      agreement        how close the two are on the legs where both say something.
      model_silent     the carrier blamed a late aircraft and the model found no
                       forced minutes. These are the legs the model cannot explain.
      carrier_silent   the model found forced minutes and the carrier blamed nothing.
      totals           the two sums, which is the only figure an operations reader
                       will ask for first.

    The two silent counts are kept apart rather than folded into one disagreement
    figure. A model that misses real propagation and a model that invents it are
    different defects and a mean absolute difference hides both.
    """
    if not turns:
        return {}
    within = 0
    model_silent = 0
    carrier_silent = 0
    both_speak = 0
    abs_differences = []
    model_total = 0
    carrier_total = 0.0
    for turn in turns:
        model = propagated_minutes(turn, minimum_turn_minutes)
        carrier = turn.reported_late_aircraft_minutes
        if carrier < 0:
            # The three way split below depends on this and used to leave it unsaid.
            # A mutation survivor is what surfaced it. Swapping the `and` in the third
            # branch for an `or` changes nothing over non negative values and moves 20
            # of 2,400 enumerated pairs once a negative is allowed, so the branch was
            # correct only because of a precondition nothing stated. 2026-07 carries no
            # negative value in 173,460 rows, which makes this unreachable on today's
            # feed and not unreachable in principle.
            raise ValueError(
                f"{turn.leg_id} reports {carrier} late aircraft minutes, which is negative"
            )
        model_total += model
        carrier_total += carrier
        if model == 0 and carrier > 0:
            model_silent += 1
            continue
        if model > 0 and carrier == 0:
            carrier_silent += 1
            continue
        if model == 0 and carrier == 0:
            continue
        both_speak += 1
        difference = abs(model - carrier)
        abs_differences.append(difference)
        if difference <= tolerance_minutes:
            within += 1
    abs_differences.sort()
    return {
        "minimum_turn_minutes": minimum_turn_minutes,
        "turns_graded": len(turns),
        "both_report_minutes": both_speak,
        "within_tolerance": within,
        "tolerance_minutes": tolerance_minutes,
        "model_silent_carrier_not": model_silent,
        "carrier_silent_model_not": carrier_silent,
        "model_total_minutes": model_total,
        "carrier_total_minutes": round(carrier_total, 1),
        "median_absolute_difference": (
            abs_differences[len(abs_differences) // 2] if abs_differences else None
        ),
        "mean_absolute_difference": (
            round(sum(abs_differences) / len(abs_differences), 1)
            if abs_differences
            else None
        ),
    }


def sweep(turns, candidates=TURN_CANDIDATES, tolerance_minutes: int = 15) -> list:
    """`grade` at every candidate turn time, in the order given.

    A list rather than a dict keyed on the turn time, because the order is the point. A
    reader is looking for where the figures stop moving and a dict invites reading one
    row out on its own.
    """
    return [grade(turns, minutes, tolerance_minutes) for minutes in candidates]


class CauseReconciliation:
    """Whether the five delay cause columns add up to the delay they partition.

    This grades the answer key rather than the model. BTS asks a carrier to split an
    arrival delay of fifteen minutes or more into five causes, so the five should sum
    to `ArrDelay` on exactly those rows. Where they do not, the column this project
    grades against is not the thing its name claims.

    Fed one bronze row at a time from the pass that is already reading them, because a
    separate pass over half a million rows to answer one question is not worth the
    minute it costs.
    """

    def __init__(self) -> None:
        self.rows_with_all_five = 0
        self.rows_reconciling = 0
        self.rows_disagreeing = 0
        self.worst_disagreement = 0.0
        self.rows_above_floor_with_no_causes = 0
        self.rows_below_floor_with_causes = 0

    def observe(self, row: dict) -> None:
        arr_delay = _number(row.get("ArrDelay"))
        causes = [_number(row.get(name)) for name in CAUSE_COLUMNS]
        if arr_delay is None:
            return
        if any(value is None for value in causes):
            if arr_delay >= CAUSE_REPORTING_FLOOR:
                self.rows_above_floor_with_no_causes += 1
            return
        self.rows_with_all_five += 1
        if arr_delay < CAUSE_REPORTING_FLOOR and sum(causes) > 0:
            self.rows_below_floor_with_causes += 1
        gap = abs(sum(causes) - arr_delay)
        if gap == 0:
            self.rows_reconciling += 1
        else:
            self.rows_disagreeing += 1
            self.worst_disagreement = max(self.worst_disagreement, gap)

    def report(self) -> dict:
        return {
            "rows_carrying_all_five_causes": self.rows_with_all_five,
            "causes_sum_to_the_arrival_delay": self.rows_reconciling,
            "causes_do_not_sum_to_it": self.rows_disagreeing,
            "worst_disagreement_minutes": round(self.worst_disagreement, 1),
            "delayed_past_the_floor_with_no_causes_given": (
                self.rows_above_floor_with_no_causes
            ),
            "causes_given_below_the_floor": self.rows_below_floor_with_causes,
        }


def _number(text):
    if text is None:
        return None
    raw = text.strip() if isinstance(text, str) else text
    if raw == "":
        return None
    return float(raw)


def scheduled_arrival_wall_minutes(sched_arr_utc, dest_offset_minutes: int) -> int:
    """The derived scheduled arrival put back on the destination's own clock.

    Minute of day only. Which calendar day a scheduled arrival falls on is the same
    open question the actual arrival has, and this is a control on the derivation
    rather than on the day. The minute of day asks exactly one thing, which is whether
    taking `ArrDelay` off the computed arrival lands where `CRSArrTime` says it should.
    """
    local = sched_arr_utc + dt.timedelta(minutes=dest_offset_minutes)
    return local.hour * 60 + local.minute


class ScheduledArrivalControl:
    """`ArrTime` minus `ArrDelay` against the publisher's own `CRSArrTime`.

    Read the name of this class and then read what it measures, because the two are
    not the same thing and the first version of this docstring claimed they were.

    It was written to grade `Turn.inbound_sched_arr_utc`, which is the one derived
    quantity the whole attribution rests on. It cannot. It reported 563,591 of 563,591
    on the first run and that score was the tell. The derived instant is built by
    subtracting a destination offset and the wall clock is recovered by adding the same
    offset back, so the offset cancels. The arrival day cancels too, because a minute of
    day is taken modulo 1440. Walked through four offsets and three day offsets the
    answer does not move once. See the 2026-11-03 note on an arm that reports clean
    because nothing it grades can reach it.

    What it does measure is worth keeping and is a different claim. Three of the
    publisher's own columns agree exactly on 2026-09, which is the arrival side of the
    departure identity silver.py already records. It is a statement about the feed.
    `ScheduledBlockControl` is the one that grades the instant.
    """

    #: Gaps larger than this are counted in one bucket. A histogram with a key per
    #: minute of a 1440 minute clock would bury the shape it exists to show.
    LARGE_GAP = 5

    def __init__(self) -> None:
        self.rows = 0
        self.agreeing = 0
        self.gaps: dict = {}
        self.worst_gap_minutes = 0

    def observe(self, derived_wall_minutes: int, published_wall_minutes: int) -> None:
        self.rows += 1
        gap = abs(derived_wall_minutes - published_wall_minutes)
        # A clock is circular, so 1439 and 0 are one minute apart and not 1439.
        gap = min(gap, 1440 - gap)
        if gap == 0:
            self.agreeing += 1
            return
        key = str(gap) if gap <= self.LARGE_GAP else f"over_{self.LARGE_GAP}"
        self.gaps[key] = self.gaps.get(key, 0) + 1
        self.worst_gap_minutes = max(self.worst_gap_minutes, gap)

    def report(self) -> dict:
        return {
            "rows_compared": self.rows,
            "derived_matches_published": self.agreeing,
            "disagreeing": self.rows - self.agreeing,
            "gap_minutes": dict(sorted(self.gaps.items())),
            "worst_gap_minutes": self.worst_gap_minutes,
        }


class ScheduledBlockControl:
    """The derived scheduled arrival instant against the publisher's `CRSElapsedTime`.

    This is the control `ScheduledArrivalControl` was supposed to be. The scheduled
    block time falls out of two instants this project computed, the scheduled departure
    at the origin and the scheduled arrival at the destination. The publisher states
    that same duration in a column nothing here constructs from.

    So this one can fail, and it fails on exactly the things the other one is blind to.
    Both offsets enter it and they do not cancel, because the two instants are converted
    with different airports. The arrival day enters it as a whole multiple of 1440.
    Getting either wrong moves the difference and the published column does not move
    with it.

    `CRSElapsedTime` is kept out of construction on purpose and the 2026-12-12 note says
    why. A day search that picked the arrival day using the elapsed column would agree
    with it for free. Grading is the one place that column belongs.
    """

    #: Gaps past this go in one bucket. The interesting shapes are a handful of minutes
    #: of publisher rounding and a whole multiple of 60 or 1440, not every value between.
    LARGE_GAP = 5

    def __init__(self) -> None:
        self.rows = 0
        self.agreeing = 0
        self.gaps: dict = {}
        self.worst_gap_minutes = 0

    def observe(
        self,
        sched_arr_utc: dt.datetime,
        sched_dep_utc: dt.datetime,
        published_elapsed_minutes: float,
    ) -> None:
        self.rows += 1
        derived = int((sched_arr_utc - sched_dep_utc).total_seconds() // 60)
        gap = abs(derived - int(published_elapsed_minutes))
        if gap == 0:
            self.agreeing += 1
            return
        key = str(gap) if gap <= self.LARGE_GAP else f"over_{self.LARGE_GAP}"
        self.gaps[key] = self.gaps.get(key, 0) + 1
        self.worst_gap_minutes = max(self.worst_gap_minutes, gap)

    def report(self) -> dict:
        return {
            "rows_compared": self.rows,
            "derived_block_matches_published": self.agreeing,
            "disagreeing": self.rows - self.agreeing,
            "gap_minutes": dict(sorted(self.gaps.items())),
            "worst_gap_minutes": self.worst_gap_minutes,
        }


#: The sweep `best_fit` searches. One minute apart, because the two answers it finds
#: turned out ten minutes apart on 2026-09 and a five minute grid would have reported
#: them as the same answer.
FINE_CANDIDATES = tuple(range(0, 61))


def best_fit(turns, candidates=FINE_CANDIDATES, tolerance_minutes: int = 15) -> dict:
    """The turn time that reproduces the carrier's total, and the one that fits legs.

    These are two different questions and on 2026-09 they give two different answers.
    An operations reader wants the month's propagated minutes to come out right. A
    reader checking the model wants it right on the leg in front of them. Reporting one
    turn time as the answer would be picking which of those two readers to serve and
    not saying so.

    `total_crossing_minutes` is the first candidate whose model total reaches the
    carrier's. None when the sweep never gets there, which is a real outcome and not a
    missing value.
    """
    carrier_total = sum(turn.reported_late_aircraft_minutes for turn in turns)
    crossing = None
    best_minutes = None
    best_within = -1
    for minutes in candidates:
        result = grade(turns, minutes, tolerance_minutes)
        if not result:
            continue
        if crossing is None and result["model_total_minutes"] >= carrier_total:
            crossing = minutes
        if result["within_tolerance"] > best_within:
            best_within = result["within_tolerance"]
            best_minutes = minutes
    if best_minutes is None:
        return {}
    at_best = grade(turns, best_minutes, tolerance_minutes)
    return {
        "carrier_total_minutes": round(carrier_total, 1),
        "total_crossing_minutes": crossing,
        "best_agreement_minutes": best_minutes,
        "best_agreement_within_tolerance": best_within,
        "turns_graded": at_best["turns_graded"],
        "best_agreement_share_of_all_turns": round(
            best_within / at_best["turns_graded"], 4
        ),
        "model_total_at_best_agreement": at_best["model_total_minutes"],
        "model_over_carrier_at_best_agreement": round(
            at_best["model_total_minutes"] / carrier_total, 3
        ),
    }
