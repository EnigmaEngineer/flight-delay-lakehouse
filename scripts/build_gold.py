"""Silver rows to the gold star schema, written to disk and measured.

    python3 scripts/build_gold.py --year 2026 --month 9

Writes the five tables under landing/gold and the Databricks DDL under warehouse/, then
writes measurements/gold-<date>.json. Every number in that record came out of this run.

Three passes over the month. The first solves the offsets, because nothing can be
transformed until every airport has one. The second normalises and keeps the silver
rows. The third is the chain pass, which needs every leg of a tail number in one place
and so cannot stream.

Holding half a million silver rows in memory is the honest limit of this script and the
README says so. A Spark job would not, and moving the transform there belongs with the Lakeflow pipelines.
"""

from __future__ import annotations

import argparse
import collections
import csv
import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from flightdelay import airport_offsets as ao  # noqa: E402
from flightdelay import attribution, gold, star, warehouse  # noqa: E402
from flightdelay import dashboard  # noqa: E402
from flightdelay import expectations as ex  # noqa: E402
from flightdelay.bts_source import DATASET  # noqa: E402
from flightdelay.expand import bronze_csv  # noqa: E402
from flightdelay.records import write_record  # noqa: E402
from flightdelay.silver import Quarantined, transform  # noqa: E402
from flightdelay.timeofday import parse_hhmm  # noqa: E402

LANDING = ROOT / "landing"
GOLD_ROOT = LANDING / "gold"
QUARANTINE_ROOT = LANDING / "quarantine"
DDL_PATH = ROOT / "warehouse" / "gold_tables.sql"


def silver_flights(
    source: Path, offsets: dict, causes=None, sched_control=None, block_control=None
):
    """Every row that normalised, plus the held rows with their reasons and departures.

    The held rows are kept rather than discarded, because the chain pass needs them. A
    cancelled leg is the most likely reason an aircraft's next departure is from an
    airport its previous arrival does not match, and that is a claim worth measuring
    instead of asserting.

    The date is kept with the tail and the airport. Without it a held leg from any day
    of the month answers for any gap, and on 2026-12-16 that turned out to be 690 of the
    2,637 matches this step was reporting. See `explain_discontinuities`.

    The two accumulators are driven from here because this pass is already reading every
    row. Both grade something other than this pipeline. `causes` grades the publisher's
    own split of an arrival delay, which is the column the attribution is scored
    against, and `sched_control` grades the one derived instant the attribution rests
    on against a column no part of that derivation reads.
    """
    flights = []
    held = []
    reasons = collections.Counter()
    held_departures = set()
    rows = 0
    with open(source, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            rows += 1
            if causes is not None:
                causes.observe(row)
            result = transform(row, offsets)
            if isinstance(result, Quarantined):
                reasons[result.code] += 1
                held.append(result)
                tail = gold.normalise_tail(row.get("Tail_Number"))
                flight_date = row.get("FlightDate", "")
                if tail and flight_date:
                    held_departures.add(
                        (tail, row.get("Origin", ""), dt.date.fromisoformat(flight_date))
                    )
            else:
                flights.append(result)
                if result.arr_delay_minutes is not None:
                    sched_arr = result.arr_utc - dt.timedelta(
                        minutes=result.arr_delay_minutes
                    )
                    published = parse_hhmm(row.get("CRSArrTime"))
                    if sched_control is not None and published is not None:
                        sched_control.observe(
                            attribution.scheduled_arrival_wall_minutes(
                                sched_arr, offsets[result.dest]
                            ),
                            published,
                        )
                    elapsed = row.get("CRSElapsedTime", "").strip()
                    if block_control is not None and elapsed:
                        block_control.observe(
                            sched_arr, result.sched_dep_utc, float(elapsed)
                        )
    return rows, flights, reasons, held_departures, held


def explain_discontinuities(links, held_departures) -> dict:
    """How many chain gaps a held row accounts for, and when it flew.

    A discontinuous link means the previous leg landed at an airport this leg did not
    depart from. If a cancelled or diverted leg for the same tail departs from that
    airport, the gap is this pipeline's own quarantine rather than anything wrong with
    the chain. Anything left over is a leg flown by a carrier the feed does not cover, a
    ferry flight, or a real defect.

    The match has to be in the gap. The first version asked only whether the tail had a
    held leg out of that airport at any point in the month, which for a gap spanning 27
    days is barely a constraint, and it reported 2,637 of 6,899 explained. Requiring the
    held leg to fall between the inbound arrival and this departure gives 1,947. The
    published figure allows a day either side of that interval and gives 2,155.

    The day of slack is not a fudge factor. `FlightDate` is the local calendar date at
    the origin and the two bounds here are UTC instants, so a held leg really can sit one
    calendar day outside an interval it belongs in. Both the strict count and the date
    blind one stay in the record so the cost of that choice is visible rather than
    argued.
    """
    # The date blind figure is only kept to show what the date costs, so it is folded
    # down once here rather than scanned per link.
    held_pairs = {(tail, airport) for tail, airport, _ in held_departures}
    total = 0
    in_gap = 0
    in_gap_with_slack = 0
    anywhere_in_the_month = 0
    for link in links:
        if link.status != gold.DISCONTINUOUS:
            continue
        total += 1
        tail = gold.normalise_tail(link.leg.tail_number)
        airport = link.inbound.dest
        first = link.inbound.arr_utc.date()
        last = link.leg.dep_utc.date()
        if any(
            (tail, airport, first + dt.timedelta(days=offset)) in held_departures
            for offset in range((last - first).days + 1)
        ):
            in_gap += 1
        if any(
            (tail, airport, first + dt.timedelta(days=offset)) in held_departures
            for offset in range(-1, (last - first).days + 2)
        ):
            in_gap_with_slack += 1
        if (tail, airport) in held_pairs:
            anywhere_in_the_month += 1
    return {
        "discontinuous_links": total,
        "with_a_held_leg_inside_the_gap": in_gap,
        "with_a_held_leg_inside_the_gap_or_a_day_either_side": in_gap_with_slack,
        "with_a_held_leg_anywhere_in_the_month": anywhere_in_the_month,
        "unexplained": total - in_gap_with_slack,
    }


def legs_from(flights):
    """Silver flights to the narrow structure the chain logic takes.

    Refuses a duplicate leg id here rather than at the write, because the chain is built
    on these and two legs sharing an id would silently merge two aircraft's histories.
    """
    legs = []
    by_id = {}
    collisions = []
    for flight in flights:
        leg_id = star.leg_id(flight.carrier, flight.flight_number, flight.flight_date, flight.origin)
        if leg_id in by_id:
            collisions.append(leg_id)
            continue
        by_id[leg_id] = flight
        legs.append(
            gold.Leg(
                leg_id=leg_id,
                tail_number=flight.tail_number,
                origin=flight.origin,
                dest=flight.dest,
                dep_utc=flight.dep_utc,
                arr_utc=flight.arr_utc,
            )
        )
    return legs, by_id, collisions


def natural_key_duplicates(flights) -> dict:
    """How far the three field natural key is from the grain.

    (carrier, flight number, date) is what a reader reaches for first. This counts the
    tuples carrying more than one leg and the legs involved, so the README can state the
    reason for putting origin in the key rather than asserting it.
    """
    counts = collections.Counter(
        (f.carrier, f.flight_number, f.flight_date.isoformat()) for f in flights
    )
    repeated = {key: n for key, n in counts.items() if n > 1}
    return {
        "distinct_tuples": len(counts),
        "tuples_with_more_than_one_leg": len(repeated),
        "legs_under_those_tuples": sum(repeated.values()),
        "worst_tuple_leg_count": max(repeated.values(), default=0),
    }


def late_aircraft_coverage(links, by_id) -> dict:
    """Of the legs the carrier blames on a late aircraft, how many have an inbound here.

    This is the attribution's denominator and it is worth knowing before that starts.
    A leg the carrier attributes to a late inbound, with no inbound leg in this data, is
    a row the attribution cannot reproduce for a reason that has nothing to do with the
    model.
    """
    blamed = 0
    blamed_with_inbound = 0
    minutes_blamed = 0.0
    minutes_with_inbound = 0.0
    for link in links:
        flight = by_id[link.leg.leg_id]
        late = flight.late_aircraft_minutes
        if not late:
            continue
        blamed += 1
        minutes_blamed += late
        if link.usable:
            blamed_with_inbound += 1
            minutes_with_inbound += late
    orphan_legs = blamed - blamed_with_inbound
    orphan_minutes = minutes_blamed - minutes_with_inbound
    return {
        "legs_blamed_on_late_aircraft": blamed,
        "of_those_with_a_usable_inbound": blamed_with_inbound,
        "of_those_with_no_inbound_in_this_data": orphan_legs,
        "minutes_blamed": round(minutes_blamed, 1),
        "minutes_with_a_usable_inbound": round(minutes_with_inbound, 1),
        "minutes_with_no_inbound_in_this_data": round(orphan_minutes, 1),
        # The two averages are the point. If the legs the chain cannot explain carry
        # ordinary delays then dropping them costs the attribution almost nothing. If they carry
        # worse ones, dropping them flatters the attribution.
        "mean_minutes_with_a_usable_inbound": (
            round(minutes_with_inbound / blamed_with_inbound, 1) if blamed_with_inbound else None
        ),
        "mean_minutes_with_no_inbound": (
            round(orphan_minutes / orphan_legs, 1) if orphan_legs else None
        ),
    }


def fact_inbound_coverage(facts) -> dict:
    """Fact rows carrying the id of the leg before them, by status.

    This exists because the writer used to blank inbound_leg_id on every link the chain
    could not use, which threw away the only evidence a gap had been found. Nothing in
    this record would have shown that, since the status counts were right either way.
    A status with rows and no ids is the defect coming back.
    """
    out = {}
    for row in facts:
        bucket = out.setdefault(row["inbound_status"], {"rows": 0, "with_an_inbound_leg_id": 0})
        bucket["rows"] += 1
        if row["inbound_leg_id"]:
            bucket["with_an_inbound_leg_id"] += 1
    return dict(sorted(out.items()))


def quarantine_report(reasons, held_rows: int, path: Path) -> dict:
    """Counts by code, with every declared code present even at zero.

    Listing the zeroes is the point. Until today this record reported two buckets and a
    reader had no way to know there were eight rules or that six of them never fired.
    Five of the eight also shared one published key, because the count was taken on the
    reason's first word and five of the reasons start with "no".

    `rows_written` is here so the count and the file cannot drift apart silently.
    """
    by_code = {code: reasons.get(code, 0) for code in ex.CODES}
    unknown = sorted(set(reasons) - set(ex.CODES))
    return {
        "by_code": by_code,
        "total": sum(by_code.values()),
        "rows_written": held_rows,
        "codes_that_never_fired": [c for c, n in by_code.items() if n == 0],
        "codes_with_no_declared_expectation": unknown,
        "path": str(path.relative_to(ROOT)),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", type=int, required=True)
    ap.add_argument("--month", type=int, required=True)
    ap.add_argument("--anchor", default=ao.DEFAULT_ANCHOR)
    ap.add_argument("--anchor-offset", type=int, default=ao.DEFAULT_ANCHOR_OFFSET)
    ap.add_argument("--catalog", default="flightdelay")
    ap.add_argument("--schema", default="gold")
    args = ap.parse_args()

    source = bronze_csv(DATASET, args.year, args.month).as_local(LANDING)
    if not source.is_file():
        print(f"{source} is not there. Run scripts/expand_months.py first.")
        return 2

    solution = ao.solve(ao.graph_from_month(source), args.anchor, args.anchor_offset)
    offsets = dict(solution.offsets)

    causes = attribution.CauseReconciliation()
    sched_control = attribution.ScheduledArrivalControl()
    block_control = attribution.ScheduledBlockControl()
    rows, flights, reasons, held_departures, held = silver_flights(
        source,
        offsets,
        causes=causes,
        sched_control=sched_control,
        block_control=block_control,
    )
    legs, by_id, collisions = legs_from(flights)
    all_links = gold.links(legs)

    airport_rows = warehouse.dim_airport_rows(offsets, args.anchor)
    carrier_rows = warehouse.dim_carrier_rows(f.carrier for f in flights)
    date_rows = warehouse.dim_date_rows(f.flight_date for f in flights)
    aircraft_rows = warehouse.dim_aircraft_rows()
    airports, carriers = warehouse.key_lookups(airport_rows, carrier_rows)
    facts = warehouse.fact_rows(all_links, by_id, airports, carriers)

    turns, attribution_skipped = attribution.turns_from(all_links, by_id)
    attribution_rows = attribution.sweep(turns)
    attribution_fit = attribution.best_fit(turns)

    written = {}
    for table, table_rows in (
        (star.DIM_DATE, date_rows),
        (star.DIM_AIRPORT, airport_rows),
        (star.DIM_CARRIER, carrier_rows),
        (star.DIM_AIRCRAFT, aircraft_rows),
        (star.FACT_FLIGHT_LEG, facts),
    ):
        path = warehouse.write_table(GOLD_ROOT, table, table_rows)
        written[table.name] = {"rows": len(table_rows), "path": str(path.relative_to(ROOT))}

    quarantine_path = warehouse.write_quarantine(QUARANTINE_ROOT, held)

    DDL_PATH.parent.mkdir(parents=True, exist_ok=True)
    # The dashboard's view goes in the same file. It reads the quarantine table and the
    # dashboard principal holds nothing on that schema, so without this the tile reads
    # a name that nothing creates.
    DDL_PATH.write_text(
        star.schema_sql(args.catalog, args.schema) + "\n" + dashboard.view_sql(),
        encoding="utf-8",
    )

    tails = collections.Counter(
        (f.tail_number or "").strip().upper() for f in flights
    )
    placeholders = {
        tail: tails[tail] for tail in gold.PLACEHOLDER_TAILS if tails.get(tail)
    }

    report = {
        "measured_on": dt.date.today().isoformat(),
        "month": f"{args.year}-{args.month:02d}",
        "rows_read": rows,
        "silver_rows": len(flights),
        "quarantined": quarantine_report(reasons, len(held), quarantine_path),
        "leg_id_collisions": len(collisions),
        "tables": written,
        "link_status": gold.status_counts(all_links),
        "fact_inbound_coverage": fact_inbound_coverage(facts),
        "ground_minutes_on_usable_links": gold.ground_time_percentiles(all_links),
        "natural_key": natural_key_duplicates(flights),
        "late_aircraft": late_aircraft_coverage(all_links, by_id),
        "answer_key_reconciliation": causes.report(),
        "scheduled_arrival_control": sched_control.report(),
        "scheduled_block_control": block_control.report(),
        "attribution_denominator": attribution_skipped,
        "attribution_sweep": attribution_rows,
        "attribution_best_fit": attribution_fit,
        "discontinuities": explain_discontinuities(all_links, held_departures),
        "tail_placeholders_found": placeholders,
        "distinct_tails": len([t for t in tails if gold.normalise_tail(t)]),
    }

    out = ROOT / "measurements" / f"gold-{report['measured_on']}.json"
    write_record(out, report)
    print(json.dumps(report, indent=2))
    print(f"wrote {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
