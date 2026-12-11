"""Lands BTS months into the raw container and writes the landing manifest.

    python scripts/land_months.py --months 3 --through 2026-9
    python scripts/land_months.py --months 1 --through 2026-9 --root /tmp/landing

The newest published month is roughly two to three months behind the calendar, so
--through is explicit rather than derived from today. A default that guessed would
land a 404 page on the first of a month and this is the step that refuses those.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from flightdelay import fetch, manifest  # noqa: E402
from flightdelay.bts_source import DATASET, months_back  # noqa: E402
from flightdelay.verify import VerifyFailed  # noqa: E402

DEFAULT_ROOT = Path(__file__).resolve().parents[1] / "landing"


def parse_through(text: str):
    year, month = text.split("-")
    return int(year), int(month)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--months", type=int, default=3)
    ap.add_argument("--through", required=True, help="newest month to land, as YYYY-M")
    ap.add_argument("--root", default=str(DEFAULT_ROOT))
    ap.add_argument("--out", default=None, help="manifest path, defaults to a dated file")
    ap.add_argument("--force", action="store_true", help="re land a month already on disk")
    ap.add_argument(
        "--compare-against",
        default=None,
        help="an earlier landing manifest. Its recorded publisher identities are "
        "compared against a fresh probe, so a month the publisher rebuilt is visible.",
    )
    args = ap.parse_args()

    year, month = parse_through(args.through)
    wanted = months_back(year, month, args.months)
    root = Path(args.root)

    previous = manifest.read(Path(args.compare_against)) if args.compare_against else None
    recorded = manifest.recorded_identities(previous)
    if args.compare_against:
        print(f"comparing against {len(recorded)} months recorded in {args.compare_against}")

    landings = []
    for m in wanted:
        print(f"landing {m} from {m.url}")
        try:
            landed = fetch.land_month(
                m, root, force=args.force, recorded_identity=recorded.get(str(m))
            )
        except VerifyFailed as exc:
            print(f"  REFUSED {exc}")
            return 1
        routes = ", ".join(f"{k}={v}" for k, v in landed.report.route_results.items())
        print(f"  {landed.bytes_written} bytes, {routes}")
        if landed.republication:
            moved = ", ".join(sorted(landed.republication))
            print(f"  REPUBLISHED since the recorded landing, {moved} moved")
        elif str(m) in recorded:
            print("  publisher validators unchanged since the recorded landing")
        print(
            f"  header {landed.schema.column_count} columns, "
            f"missing {landed.schema.missing_required or 'none'}, "
            f"grading column {landed.schema.grading_column_present}"
        )
        for member in landed.report.members:
            state = "agrees" if member.ok else "DISAGREES"
            print(
                f"  member {member.name} crc {member.declared_crc32:08x} "
                f"{member.declared_size} bytes {state}"
            )
        landings.append(landed)

    doc = manifest.build(landings, DATASET, date.today().isoformat())
    out = Path(args.out) if args.out else Path("measurements") / f"landing-{date.today().isoformat()}.json"
    manifest.write(doc, out)
    print(f"wrote {out}")
    print(
        f"totals {doc['totals']['months']} months "
        f"{doc['totals']['bytes']} bytes {doc['totals']['members']} members"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
