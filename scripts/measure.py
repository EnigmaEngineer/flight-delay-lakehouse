"""Measures what the landing path actually costs and writes the figure manifest.

    python scripts/measure.py
    python scripts/measure.py --probe-live

Every figure printed here is computed in this process from files on disk or from a
live response. The README quotes this stdout verbatim and a test rebuilds each line
from the manifest, so a figure cannot drift between the document and the record.

The overwrite guard is deliberately narrower than refusing any untracked file. A
manifest already carrying today's date is this run's earlier output or a dead run's
output from today, and in both cases today's run is the authority on today's figures.
A manifest carrying an older date is a previous day's record and gets refused.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from flightdelay import manifest, schema_probe, verify  # noqa: E402
from flightdelay.bts_source import DATASET, Month  # noqa: E402
from flightdelay import fetch  # noqa: E402

MEASUREMENTS = REPO / "measurements"
MISSING_MONTH = Month(2026, 10)


class RefusedOverwrite(Exception):
    pass


def landing_manifest_path() -> Path:
    found = sorted(MEASUREMENTS.glob("landing-*.json"))
    if not found:
        raise SystemExit("no landing manifest, run scripts/land_months.py first")
    return found[-1]


def guard_overwrite(path: Path, today: str) -> None:
    if not path.exists():
        return
    existing = json.loads(path.read_text(encoding="utf-8"))
    was = existing.get("measured_on")
    if was != today:
        raise RefusedOverwrite(
            f"{path} carries {was} and today is {today}. "
            "A previous day's record is not this run's to replace."
        )


def compression(landing: dict) -> dict:
    """Compressed against expanded, per month, from the publisher's own numbers."""
    rows = []
    for month in landing["months"]:
        csv_members = [m for m in month["members"] if m["name"].lower().endswith(".csv")]
        expanded = sum(m["declared_size"] for m in csv_members)
        rows.append(
            {
                "month": month["month"],
                "archive_bytes": month["bytes_written"],
                "csv_bytes": expanded,
                "ratio": round(expanded / month["bytes_written"], 2),
            }
        )
    return {
        "per_month": rows,
        "archive_bytes": sum(r["archive_bytes"] for r in rows),
        "csv_bytes": sum(r["csv_bytes"] for r in rows),
    }


def time_header_probe(landing: dict, repeats: int = 5) -> dict:
    """Cost of reading a header out of an archive without expanding it.

    Repeated because the first read warms the page cache and the figure a reader
    cares about is the steady one. Both are reported.
    """
    newest = landing["months"][-1]
    path = REPO / "landing" / newest["container"] / newest["key"]
    if not path.is_file():
        return {"available": False, "reason": "the landed archive is not on this disk"}

    timings = []
    for _ in range(repeats):
        start = time.perf_counter()
        report = schema_probe.probe(path)
        timings.append(time.perf_counter() - start)

    csv_bytes = next(
        m["declared_size"] for m in newest["members"] if m["name"].lower().endswith(".csv")
    )
    return {
        "available": True,
        "month": newest["month"],
        "repeats": repeats,
        "first_ms": round(timings[0] * 1000, 1),
        "best_ms": round(min(timings) * 1000, 1),
        "columns": report.column_count,
        "csv_bytes": csv_bytes,
    }


def time_member_verification(landing: dict) -> dict:
    """Cost of recomputing every CRC32 in one archive.

    This is the expensive route. It decompresses the whole member, so the figure is
    what a full integrity check costs per month rather than per byte on the wire.
    """
    newest = landing["months"][-1]
    path = REPO / "landing" / newest["container"] / newest["key"]
    if not path.is_file():
        return {"available": False, "reason": "the landed archive is not on this disk"}

    start = time.perf_counter()
    checks = verify.check_members(path)
    elapsed = time.perf_counter() - start
    expanded = sum(c.recomputed_size for c in checks)
    return {
        "available": True,
        "month": newest["month"],
        "seconds": round(elapsed, 2),
        "members": len(checks),
        "expanded_bytes": expanded,
        "mb_per_second": round(expanded / elapsed / 1_000_000, 1),
        "all_agree": all(c.ok for c in checks),
    }


def probe_missing_month() -> dict:
    """What the publisher says about a month it has not released.

    The point of the figure is the size. A refusal of roughly 100 KB is a plausible
    file, so a landing step that reads the status as advisory lands this under a
    month prefix and nothing downstream notices.
    """
    result = fetch.head(MISSING_MONTH.url)
    return {
        "month": str(MISSING_MONTH),
        "status": result.status,
        "content_length": result.content_length,
        "content_type": result.content_type,
    }


def git_head() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, timeout=20
        )
        return out.stdout.strip() or "unborn"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def render(doc: dict) -> str:
    lines = []
    land = doc["landing"]
    lines.append(f"months landed                  {land['months']}")
    lines.append(f"archive bytes on disk          {land['archive_bytes']}")
    lines.append(f"expanded csv bytes            {land['csv_bytes']}")
    lines.append(f"members checked               {land['members']}")
    lines.append(f"members agreeing              {land['members_agreeing']}")

    for row in doc["compression"]["per_month"]:
        lines.append(
            f"  {row['month']}  archive {row['archive_bytes']}  "
            f"csv {row['csv_bytes']}  ratio {row['ratio']}"
        )

    probe = doc["header_probe"]
    if probe["available"]:
        lines.append(
            f"header probe {probe['month']}        {probe['best_ms']} ms best of "
            f"{probe['repeats']}, {probe['columns']} columns from {probe['csv_bytes']} bytes"
        )
    else:
        lines.append(f"header probe                  not measured, {probe['reason']}")

    crc = doc["member_verification"]
    if crc["available"]:
        lines.append(
            f"crc recheck {crc['month']}         {crc['seconds']} s over "
            f"{crc['expanded_bytes']} bytes, {crc['mb_per_second']} MB per second"
        )
    else:
        lines.append(f"crc recheck                   not measured, {crc['reason']}")

    missing = doc.get("missing_month")
    if missing:
        lines.append(
            f"missing month {missing['month']}      status {missing['status']}, "
            f"{missing['content_length']} bytes of {missing['content_type']}"
        )
    else:
        lines.append("missing month                 not probed on this run")

    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe-live", action="store_true", help="ask the publisher about a missing month")
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    today = date.today().isoformat()
    landing = manifest.read(landing_manifest_path())

    members = [m for month in landing["months"] for m in month["members"]]
    doc = {
        "measured_on": today,
        "dataset": DATASET,
        "git_head": git_head(),
        "landing_manifest": landing_manifest_path().name,
        "landing": {
            "months": landing["totals"]["months"],
            "archive_bytes": landing["totals"]["bytes"],
            "csv_bytes": sum(
                m["declared_size"] for m in members if m["name"].lower().endswith(".csv")
            ),
            "members": len(members),
            "members_agreeing": sum(1 for m in members if m["agrees"]),
        },
        "compression": compression(landing),
        "header_probe": time_header_probe(landing),
        "member_verification": time_member_verification(landing),
        "missing_month": probe_missing_month() if args.probe_live else None,
    }

    out = Path(args.out) if args.out else MEASUREMENTS / f"{today}.json"
    guard_overwrite(out, today)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    latest = MEASUREMENTS / "latest.json"
    guard_overwrite(latest, today)
    latest.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    print(render(doc))
    print(f"\nwrote {out.name} and latest.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
