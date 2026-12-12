"""Runs bronze to silver over one landed month and writes what it measured.

Two passes over the CSV. The first builds the route graph and solves the offsets,
because the transform cannot start until every airport has one. The second normalises
every row and runs the three checks. Streamed both times, so a 280 MB month never sits
in memory.

    python3 scripts/normalise_month.py --year 2026 --month 9

Writes measurements/silver-<date>.json. Every number in that file came out of this run
and nothing in it is typed by hand.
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
from flightdelay.bts_source import DATASET  # noqa: E402
from flightdelay.records import write_record  # noqa: E402
from flightdelay.expand import bronze_csv  # noqa: E402
from flightdelay.silver import (  # noqa: E402
    Quarantined,
    chain_breaks,
    chain_link_count,
    elapsed_identity,
    taxi_identity,
    transform,
)
from flightdelay.timeofday import parse_hhmm  # noqa: E402

LANDING = ROOT / "landing"


def graph_from(path: Path) -> ao.OffsetGraph:
    graph = ao.OffsetGraph()
    with open(path, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            dep = parse_hhmm(row.get("CRSDepTime"))
            arr = parse_hhmm(row.get("CRSArrTime"))
            elapsed = (row.get("CRSElapsedTime") or "").strip()
            if dep is None or arr is None or not elapsed:
                continue
            graph.add(row["Origin"], row["Dest"], dep, arr, int(float(elapsed)))
    return graph


CONTROL_ORDER = (
    "correct offsets",
    "DEN out one hour",
    "DEN out one day high",
    "DEN out one day low",
    "Guam and Saipan left wrapped",
)


def render_controls(record: dict) -> str:
    """The controls table as the README and the silver docstring publish it.

    One renderer so the document, the docstring and the record cannot drift apart.
    tests/test_readme.py rebuilds the README fence from this and compares line for
    line, which is the only thing standing between a figure and somebody editing it
    in prose.
    """
    rows = record["configurations"]
    width = max(len(name) for name in CONTROL_ORDER)
    lines = [f"{'offsets used':<{width}}  block > 0   taxi identity   chain monotonic"]
    for name in CONTROL_ORDER:
        got = rows[name]
        lines.append(
            f"{name:<{width}}  {got['block_positive_violations']:>9d}   "
            f"{got['taxi_disagrees']:>13d}   {got['chain_violations']:>15d}"
        )
    first = rows[CONTROL_ORDER[0]]
    lines.append("")
    lines.append(
        f"rows checked {first['rows_checked']}, rotation links {first['chain_links']}"
    )
    return "\n".join(lines)


def merge_control(report: dict, label: str) -> None:
    """Add one configuration's counts to the shared controls file.

    One row per configuration, merged rather than overwritten, so the whole table has
    a committed source instead of being retyped from five separate runs. The README
    and the silver docstring both read their numbers from here.
    """
    path = ROOT / "measurements" / f"offset-controls-{report['measured_on']}.json"
    existing = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {
        "measured_on": report["measured_on"],
        "month": report["month"],
        "note": "rows refused by each check, per offset configuration",
        "configurations": {},
    }
    existing["configurations"][label] = {
        "perturbed": report["perturbed"],
        "canonicalised": report["canonicalised"],
        "rows_checked": report["silver_rows"],
        "block_positive_violations": report["checks"]["block_positive"]["violations"],
        "taxi_disagrees": report["checks"]["taxi_identity"].get("disagrees", 0),
        "chain_violations": report["checks"]["chain_monotonic"]["violations"],
        "chain_links": report["checks"]["chain_monotonic"]["links"],
        "arrival_day_offsets": report["arrival_day_offsets"],
    }
    write_record(path, existing)
    print(f"merged {label} into {path.relative_to(ROOT)}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", type=int, required=True)
    ap.add_argument("--month", type=int, required=True)
    ap.add_argument("--anchor", default=ao.DEFAULT_ANCHOR)
    ap.add_argument("--anchor-offset", type=int, default=ao.DEFAULT_ANCHOR_OFFSET)
    ap.add_argument("--no-canonicalise", action="store_true",
                    help="leave a date line wrap in place, to show what it costs")
    ap.add_argument("--label", help="name this configuration in the controls file")
    ap.add_argument("--perturb", metavar="AIRPORT:MINUTES",
                    help="shift one airport's solved offset, as a control that must "
                         "make a check disagree")
    args = ap.parse_args()

    source = bronze_csv(DATASET, args.year, args.month).as_local(LANDING)
    if not source.is_file():
        print(f"{source} is not there. Run scripts/expand_months.py first.")
        return 2

    graph = graph_from(source)
    solution = ao.solve(graph, args.anchor, args.anchor_offset)
    offsets = dict(solution.offsets)
    if args.no_canonicalise:
        for code, (before, _after) in solution.wrapped.items():
            offsets[code] = before
    perturbed = None
    if args.perturb:
        code, shift = args.perturb.split(":")
        if code not in offsets:
            print(f"{code} is not in the solved offsets")
            return 2
        perturbed = {"airport": code, "minutes": int(shift), "was": offsets[code]}
        offsets[code] = offsets[code] + int(shift)

    flights = []
    reasons = collections.Counter()
    taxi = collections.Counter()
    taxi_gaps = collections.Counter()
    elapsed = collections.Counter()
    with open(source, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        rows = 0
        for row in reader:
            rows += 1
            result = transform(row, offsets)
            if isinstance(result, Quarantined):
                reasons[result.reason.split(" ")[0]] += 1
                continue
            flights.append(result)
            verdict = taxi_identity(row, result.block_minutes)
            if verdict is None:
                taxi["not_checkable"] += 1
            elif verdict is True:
                taxi["agrees"] += 1
            else:
                taxi["disagrees"] += 1
                taxi_gaps[verdict] += 1
            verdict = elapsed_identity(row, result.block_minutes)
            if verdict is None:
                elapsed["not_checkable"] += 1
            elif verdict is True:
                elapsed["agrees"] += 1
            else:
                elapsed["disagrees"] += 1

    breaks = chain_breaks(flights)
    report = {
        "measured_on": dt.date.today().isoformat(),
        "month": f"{args.year}-{args.month:02d}",
        "source": str(source.relative_to(ROOT)),
        "canonicalised": not args.no_canonicalise,
        "perturbed": perturbed,
        "rows_read": rows,
        "silver_rows": len(flights),
        "quarantined": dict(sorted(reasons.items())),
        "offsets": {
            "routes": len(graph.shifts),
            "airports": len(graph.airports),
            "resolved": len(solution.offsets),
            "unreachable": solution.unreachable,
            "conflicts": len(solution.conflicts),
            "fractional": solution.fractional,
            "wrapped": {k: list(v) for k, v in solution.wrapped.items()},
            "routes_disagreeing_with_themselves": len(graph.disagreeing_routes()),
            "distribution": dict(sorted(collections.Counter(solution.offsets.values()).items())),
        },
        "checks": {
            "block_positive": {"violations": sum(1 for f in flights if f.block_minutes <= 0)},
            "taxi_identity": dict(sorted(taxi.items())),
            "taxi_disagreement_minutes": dict(sorted(taxi_gaps.items())),
            "elapsed_identity": dict(sorted(elapsed.items())),
            "chain_monotonic": {
                "chains": len({f.tail_number for f in flights if f.tail_number}),
                "links": chain_link_count(flights),
                "violations": len(breaks),
                "worst_overlap_minutes": max((b.overlap_minutes for b in breaks), default=0),
            },
        },
        "arrival_day_offsets": dict(
            sorted(collections.Counter(f.arrival_day_offset for f in flights).items())
        ),
    }

    out = ROOT / "measurements" / f"silver-{report['measured_on']}.json"
    if args.no_canonicalise:
        out = out.with_name(out.stem + "-unwrapped.json")
    if args.perturb:
        # The perturbation goes in the name. Four configurations written to one
        # "-perturbed" file left only the last one on disk, which is how the first
        # version of this script lost three of its own controls.
        out = out.with_name(out.stem + "-" + args.perturb.replace(":", "") + ".json")
    write_record(out, report)
    print(json.dumps(report, indent=2))
    print(f"wrote {out.relative_to(ROOT)}")

    if args.label:
        merge_control(report, args.label)

    for brk in breaks[:10]:
        print(
            f"  chain break {brk.tail_number} overlap {brk.overlap_minutes} min "
            f"{brk.previous.origin}->{brk.previous.dest} then "
            f"{brk.following.origin}->{brk.following.dest}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
