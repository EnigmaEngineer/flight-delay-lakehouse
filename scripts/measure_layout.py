"""Run the layout model over the real gold fact rows and write the record.

Usage:

    python scripts/measure_layout.py

Reads landing/gold/fact_flight_leg/fact_flight_leg.csv, which build_gold.py wrote from
the landed month, and measures how many files each predicate opens under each layout.
Writes measurements/layout-<date>.json.

The predicates are not invented for this script. Each one is a filter this repository
already performs somewhere, and the record says where, because a layout comparison
against predicates nobody runs is a comparison of two layouts on a workload that does
not exist.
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

from flightdelay import layout  # noqa: E402
from flightdelay.records import write_record  # noqa: E402

FACT_CSV = ROOT / "landing" / "gold" / "fact_flight_leg" / "fact_flight_leg.csv"

#: Target file size, in mebibytes and labelled as such. Delta aims at roughly 128 MiB
#: data files for a table this size and the rows per file below is derived from that and
#: the measured bytes per row, not assumed. See rows_per_file().
#:
#: The unit is spelled out because it was wrong. This was 128 * 1024 * 1024 under the
#: name megabytes, so the record published target_mb and the README published 84 MB for
#: a fact table of 88,661,346 bytes, which is 84.6 MiB and 88.7 MB. No conclusion moved,
#: because every arm is compared against the same target and the ratio is what the model
#: reports. The published figure was still the mebibyte value wearing a megabyte label.
TARGET_FILE_BYTES = 128 * 1024 * 1024

#: Columns the model needs as integers. Everything else stays a string, which compares
#: lexicographically, and for the columns used here that is the right order anyway
#: because they are fixed width codes and ISO timestamps.
INT_COLUMNS = ("date_key", "origin_airport_key", "dest_airport_key", "carrier_key")


def load_rows(path: Path) -> list:
    rows = []
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            for column in INT_COLUMNS:
                row[column] = int(row[column])
            rows.append(row)
    return rows


def rows_per_file(path: Path, row_count: int) -> int:
    """Rows in one file, from the real file size rather than from a guess.

    The CSV is wider than the Parquet the real table would hold, because Parquet
    encodes the repeated carrier and airport keys and CSV does not. So this
    overestimates bytes per row and therefore underestimates rows per file, which
    produces more and smaller files than reality in BOTH layouts. The comparison is
    between the layouts and the bias lands on both sides of it.
    """
    size = path.stat().st_size
    per_row = size / row_count
    return max(1, int(TARGET_FILE_BYTES / per_row))


def predicates() -> list:
    """Every filter in this list is one the repository already runs.

    Named with where it comes from, because that is the part a reader has to be able to
    check. A predicate here that no caller runs would make this whole record a claim
    about an imaginary workload.
    """
    return [
        (
            layout.Predicate("date_key", 20260915, 20260915),
            "one day of the month, which is what the daily_late_aircraft tile groups over",
            "dashboard.DAILY_LATE_AIRCRAFT",
        ),
        (
            layout.Predicate("date_key", 20260901, 20260907),
            "the first week, which is the shape a replay of a partial month filters on",
            "replay.checkpoint_for, a bounded re-read",
        ),
        (
            layout.Predicate("carrier_key", 3, 3),
            "one carrier, which the carrier_late_aircraft tile groups over",
            "dashboard.CARRIER_LATE_AIRCRAFT",
        ),
        (
            layout.Predicate("origin_airport_key", 200, 200),
            "one origin airport, which the worst_origins tile groups over",
            "dashboard.WORST_ORIGINS",
        ),
        (
            layout.Predicate("inbound_status", "linked", "linked"),
            "the linked legs, which every attribution figure is computed over",
            "attribution.turns_from",
        ),
        (
            layout.Predicate("tail_number", "N402AS", "N402AS"),
            "one aircraft, which is how a rotation chain is read back by hand",
            "gold.rotations",
        ),
    ]


#: The control. block_minutes is neither a partition key nor a cluster key under any
#: arm below, so both layouts must read nearly everything. If an arm reports a high
#: skip rate here the model is skipping on something other than the key it was given,
#: and every other figure in the record is suspect.
CONTROL = (
    layout.Predicate("block_minutes", "60", "60"),
    "a column no arm partitions or clusters on, so neither layout can skip",
    "control",
)


def arms(rows, per_file: int) -> dict:
    """The layouts being compared.

    date_key is the partition column because it is the only column in the table with a
    cardinality a human would partition on. Partitioning on origin or carrier is in here
    to show what it costs rather than because anybody would choose it.
    """
    return {
        "partitioned_by_date": layout.partitioned(rows, "date_key", per_file),
        "partitioned_by_origin": layout.partitioned(rows, "origin_airport_key", per_file),
        "clustered_date_carrier": layout.clustered(
            rows, ("date_key", "carrier_key"), per_file
        ),
        "clustered_date_origin": layout.clustered(
            rows, ("date_key", "origin_airport_key"), per_file
        ),
        "unpartitioned": layout.clustered(rows, ("leg_id",), per_file),
    }


def sweep(rows) -> dict:
    """The same comparison at several target file sizes.

    The reason this exists is in sweep_note. At the real file size the fact table is a
    single file and a single file is skipped or read whole, so every clustered arm
    reports a skip rate of zero and the comparison says nothing. Shrinking the target
    file while holding the rows fixed is not the same as having more data, because more
    months would widen the date range and change the clustering too. It is the cheaper
    half of the question and the record says which half it is.

    The predicate is one day, because that is the one filter in the set that both a date
    partition and a date cluster key can act on.
    """
    one_day = layout.Predicate("date_key", 20260915, 20260915)
    out = []
    for mebibytes in (128, 32, 8, 2):
        per_file = max(1, int(mebibytes * 1024 * 1024 / (FACT_CSV.stat().st_size / len(rows))))
        row = {"target_mib": mebibytes, "rows_per_file": per_file}
        for name, files in (
            ("partitioned_by_date", layout.partitioned(rows, "date_key", per_file)),
            ("clustered_date_carrier", layout.clustered(rows, ("date_key", "carrier_key"), per_file)),
        ):
            comparison = layout.compare(rows, files, one_day, "date_key")
            row[name] = {
                "files": comparison.files_total,
                "opened": comparison.files_opened,
                "skip_rate": round(comparison.skip_rate, 4),
                "rows_read_per_row_wanted": round(comparison.wasted_row_ratio, 1),
            }
        out.append(row)
    return out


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
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    if not FACT_CSV.is_file():
        print(f"{FACT_CSV} is not there. Run scripts/build_gold.py first.")
        return 2

    rows = load_rows(FACT_CSV)
    per_file = rows_per_file(FACT_CSV, len(rows))
    layouts = arms(rows, per_file)

    measured = {}
    for name, files in layouts.items():
        results = {}
        for predicate, why, source in list(predicates()) + [CONTROL]:
            comparison = layout.compare(rows, files, predicate, predicate.column)
            results[f"{predicate.column}:{predicate.low}:{predicate.high}"] = {
                "why": why,
                "runs_in": source,
                "files_total": comparison.files_total,
                "files_opened": comparison.files_opened,
                "skip_rate": round(comparison.skip_rate, 4),
                "rows_matched": comparison.rows_matched,
                "rows_scanned": comparison.rows_scanned,
                "rows_read_per_row_wanted": (
                    None
                    if comparison.rows_matched == 0
                    else round(comparison.wasted_row_ratio, 1)
                ),
            }
        measured[name] = {
            "files": len(files),
            "smallest_file_rows": min(f.rows for f in files),
            "largest_file_rows": max(f.rows for f in files),
            "predicates": results,
        }

    record = {
        "measured_on": dt.date.today().isoformat(),
        "source": str(FACT_CSV.relative_to(ROOT)),
        "fact_rows": len(rows),
        "fact_bytes": FACT_CSV.stat().st_size,
        "target_file_bytes": TARGET_FILE_BYTES,
        "rows_per_file": per_file,
        "what_this_is": (
            "a file skipping model over the real gold rows, not a Databricks "
            "measurement. Clustering is modelled as a sort on the key tuple, which is "
            "the best case for the first key and not what a space filling curve does. "
            "No wall time is reported because none was measured."
        ),
        "layouts": measured,
        "file_size_sweep": sweep(rows),
        "sweep_note": (
            "At the real size this table is one file, so the clustered arms can skip "
            "nothing and the comparison the sweep exists to settle has no answer at "
            "128 MiB. The sweep holds the rows fixed and shrinks the target file, which "
            "is a stand in for the table growing. It says how many files the table has "
            "to reach before clustering can skip anything at all."
        ),
    }

    out = Path(args.out) if args.out else ROOT / "measurements" / f"layout-{record['measured_on']}.json"
    write_record(out, record)
    print(json.dumps(record, indent=2))
    print(f"wrote {_shown(out)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
