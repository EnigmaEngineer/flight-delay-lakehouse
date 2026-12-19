"""Plan a replay of one or more landed months and report what each target would do.

    python scripts/replay_month.py --months 2026-09 --label fix-utc-2026-12-19

This prints the plan and writes measurements/replay-<date>.json. It does not move any
data, and the reason is worth being plain about rather than burying in a flag name.

A replay re-reads months Auto Loader has already seen and re-delivers them downstream.
Nothing in this repository can execute that half. Auto Loader is a Databricks source and
the local gold writer rewrites its CSV from scratch, so running the local build twice
does not reproduce what a replay does to a Delta target. What this script does instead
is resolve the plan: the checkpoint the replay would use, and the write mode each target
gets with the reason it gets that one. That is the part a person has to get right before
running a replay, and it is the part that is wrong by default.

The one number it reports from real data is how many rows a replay of the named months
would re-deliver, taken from the gold fact table on disk.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from flightdelay import bronze, replay  # noqa: E402
from flightdelay.records import write_record  # noqa: E402

FACT_CSV = ROOT / "landing" / "gold" / "fact_flight_leg" / "fact_flight_leg.csv"


def months_in_fact(path: Path) -> dict:
    """Row counts per month from the fact table, for the re-delivery count.

    date_key is yyyymmdd as an integer, so the month is the first six digits. Read as
    text and sliced rather than parsed, because the column is a key and not a date.
    """
    counts = {}
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            key = row["date_key"]
            month = f"{key[:4]}-{key[4:6]}"
            counts[month] = counts.get(month, 0) + 1
    return counts


def parse_months(raw: str) -> list:
    months = [m.strip() for m in raw.split(",") if m.strip()]
    for month in months:
        if len(month) != 7 or month[4] != "-":
            raise ValueError(f"{month!r} is not yyyy-mm")
    return months


def _shown(path: Path) -> str:
    """The path as a reader should see it.

    relative_to raises when --out points outside the repository, which it does on any
    run writing to a scratch directory. That turned a finished run into a traceback
    after the record had already been written, which reads as a failed run.
    """
    try:
        return str(path.relative_to(ROOT))
    except ValueError:
        return str(path)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--months", default="2026-09", help="comma separated, yyyy-mm")
    ap.add_argument("--label", default="", help="why this replay is happening")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    if not args.label.strip():
        print("a replay needs a --label. The checkpoint path is built from it.")
        return 2

    months = parse_months(args.months)
    checkpoint = replay.checkpoint_for(args.label, bronze.CHECKPOINT_SUBPATH)

    available = months_in_fact(FACT_CSV) if FACT_CSV.is_file() else {}
    redelivered = {month: available.get(month, 0) for month in months}
    missing = [month for month, rows in redelivered.items() if rows == 0]

    plan = replay.replay_plan()
    not_idempotent = [mode.target for mode in plan if not mode.idempotent]

    record = {
        "measured_on": dt.date.today().isoformat(),
        "label": args.label,
        "months": months,
        "live_checkpoint": bronze.CHECKPOINT_SUBPATH,
        "replay_checkpoint": checkpoint,
        "rows_redelivered_per_month": redelivered,
        "rows_redelivered": sum(redelivered.values()),
        "months_not_in_gold": missing,
        "targets": [
            {
                "target": mode.target,
                "mode": mode.mode,
                "key": mode.key,
                "idempotent": mode.idempotent,
                "why": mode.why,
            }
            for mode in plan
        ],
        "targets_not_idempotent": not_idempotent,
        "what_this_is": (
            "a plan and not an execution. Auto Loader is a Databricks source and the "
            "local writer rewrites its CSV, so no run here reproduces what a replay "
            "does to a Delta target."
        ),
    }

    out = Path(args.out) if args.out else ROOT / "measurements" / f"replay-{record['measured_on']}.json"
    write_record(out, record)
    print(json.dumps(record, indent=2))
    if missing:
        print(f"warning: {missing} are not in the gold fact table, so nothing is landed for them")
    if not_idempotent:
        print(f"warning: {not_idempotent} will gain rows on every replay. See the README limitations.")
    print(f"wrote {_shown(out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
