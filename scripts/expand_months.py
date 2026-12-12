"""Expands every landed archive in raw into bronze.

Auto Loader cannot open a zip, so nothing downstream can read raw as it stands.

    python3 scripts/expand_months.py

Writes measurements/bronze-<date>.json with the declared and written byte counts per
month. Already expanded months are rebuilt, because bronze is derived and a stale copy
is worse than the cost of writing it again.
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from flightdelay.bts_source import DATASET  # noqa: E402
from flightdelay.expand import expand_landed_month  # noqa: E402
from flightdelay.records import write_record  # noqa: E402

LANDING = ROOT / "landing"


def main() -> int:
    raw_root = LANDING / "raw" / DATASET
    archives = sorted(raw_root.glob("year=*/month=*/*.zip"))
    if not archives:
        print(f"no archives under {raw_root}")
        return 2

    results = []
    for archive in archives:
        year = int(archive.parent.parent.name.split("=")[1])
        month = int(archive.parent.name.split("=")[1])
        result = expand_landed_month(LANDING, year, month, archive.name)
        record = asdict(result)
        record["month"] = f"{year}-{month:02d}"
        record["source"] = str(archive.relative_to(ROOT))
        results.append(record)
        print(f"{record['month']}  {result.written_size} bytes  ok={result.ok}")

    report = {
        "measured_on": dt.date.today().isoformat(),
        "months": results,
        "total_bronze_bytes": sum(r["written_size"] for r in results),
    }
    out = ROOT / "measurements" / f"bronze-{report['measured_on']}.json"
    write_record(out, report)
    print(f"wrote {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
