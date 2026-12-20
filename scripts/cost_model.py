"""Writes what one load carries and what a backfill multiplies it by.

    python scripts/cost_model.py

Not a measurement of Databricks consumption. Nothing in this project has run on
Databricks and the bundle is serverless throughout, so units per load is a rate times a
duration and this repository has neither. What the record carries is the work per load,
measured from the files on this disk, the billable surfaces read out of databricks.yml,
and the two inputs a reader has to supply before any unit figure exists.

The record names which of its own figures are measured, because a file under
measurements/ is read by a document and a reader is entitled to know which half is which.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from flightdelay import cost  # noqa: E402
from flightdelay.records import write_record  # noqa: E402

MEASUREMENTS = REPO / "measurements"
BUNDLE = REPO / "databricks.yml"


def build(bundle: dict) -> dict:
    work = cost.work_per_load()
    surfaces = cost.surfaces_from_bundle(bundle)
    return {
        "measured_on": date.today().isoformat(),
        "what_this_is": (
            "The work one load carries and the surfaces that would bill for it. Not a "
            "consumption figure. The bundle is serverless throughout, so units are a "
            "rate times a duration, and this project has never run on Databricks."
        ),
        "measured_here": {
            "work_per_load": [asdict(w) for w in work],
            "note": "Rows and bytes read from landing/ on this machine.",
        },
        "derived_from_the_bundle": {
            "surfaces": [asdict(s) for s in surfaces],
            "billable_runs_per_load": sum(s.runs_per_load for s in surfaces),
            "note": (
                "Read out of databricks.yml rather than listed, so a task added to the "
                "bundle appears here. The pipeline task inside build_gold is left out "
                "because the pipeline it triggers is already counted, and counting both "
                "bills the same compute twice."
            ),
        },
        "exact_arithmetic": {
            "months_landed": cost.LANDED_MONTHS,
            "loads_per_backfill": cost.backfill_multiple(),
            "note": (
                "The gold job builds one month per run and the feed publishes one month "
                "at a time, so a backfill of n months is n loads."
            ),
        },
        "not_available": {
            "dbu_per_hour": None,
            "hours_per_load": None,
            "units_per_load": None,
            "units_for_backfill": None,
            "why": (
                "The rate is a published vendor figure per compute type and region that "
                "nothing here has checked. The duration needs one load to have run. "
                "flightdelay/cost.py raises rather than defaulting either, so no figure "
                "in this file was invented to fill the gap."
            ),
        },
    }


def render(doc: dict) -> str:
    lines = ["work per load, measured on this machine"]
    for w in doc["measured_here"]["work_per_load"]:
        lines.append(f"  {w['layer']:32s} {w['rows']:>9} rows  {w['bytes_on_disk']:>11} bytes")
    lines.append("")
    lines.append("billable surfaces, read out of databricks.yml")
    for s in doc["derived_from_the_bundle"]["surfaces"]:
        lines.append(f"  {s['key']:28s} {s['billing']:24s} x{s['runs_per_load']} per load")
    lines.append(f"  {'':28s} {'total runs per load':24s} x{doc['derived_from_the_bundle']['billable_runs_per_load']}")
    lines.append("")
    ex = doc["exact_arithmetic"]
    lines.append(f"backfill                         {ex['months_landed']} months, {ex['loads_per_backfill']} loads")
    lines.append("")
    lines.append("units per load                   not available, no rate and no duration")
    lines.append("units for the backfill           not available, same two inputs")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    try:
        import yaml
    except ImportError:
        raise SystemExit("pyyaml is needed to read the bundle")

    doc = build(yaml.safe_load(BUNDLE.read_text(encoding="utf-8")))
    out = Path(args.out) if args.out else MEASUREMENTS / f"cost-{doc['measured_on']}.json"
    written = write_record(out, doc)
    print(render(doc))
    print(f"\nwrote {written.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
