"""Measures what the landing path actually costs and writes the figure manifest.

    python scripts/measure.py
    python scripts/measure.py --probe-live

Every figure printed here is computed in this process from files on disk or from a
live response. The README quotes this stdout verbatim and a test rebuilds each line
from the manifest, so a figure cannot drift between the document and the record.

The overwrite guard moved to flightdelay/records.py once three other scripts here
started writing records of their own. Its rule and the reasoning are in that module.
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
from flightdelay.records import RefusedOverwrite, guard_forward, guard_overwrite  # noqa: E402
from flightdelay.bts_source import DATASET, Month  # noqa: E402
from flightdelay import fetch  # noqa: E402

MEASUREMENTS = REPO / "measurements"
#: Where the walk for an unreleased month starts. The publisher ships months as it
#: closes them, so a constant naming one specific absent month goes stale the week
#: that month is released. 2026-10 was that constant and it answered 200 on 2026-12-20.
FIRST_PROBE_MONTH = Month(2026, 10)
MAX_PROBE_MONTHS = 18


def landing_manifest_path() -> Path:
    found = sorted(MEASUREMENTS.glob("landing-*.json"))
    if not found:
        raise SystemExit("no landing manifest, run scripts/land_months.py first")
    return found[-1]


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
    """What reading a header out of an archive answers, and what it costs.

    The counts go in the record and the milliseconds do not. A committed figure has
    to re-derive on another machine and a millisecond does not, which is the
    2026-10-13 rule. Five runs here spanned 4.0 to 5.3 ms across three calls on one
    machine, and the gate that rebuilds the README block from this record fired on
    that spread rather than on anything real. The timings are returned under
    wall_times for a caller that wants to print them and are stripped before the
    record is written.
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
        "columns": report.column_count,
        "csv_bytes": csv_bytes,
        "wall_times": {
            "first_ms": round(timings[0] * 1000, 1),
            "best_ms": round(min(timings) * 1000, 1),
            "worst_ms": round(max(timings) * 1000, 1),
        },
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
        "members": len(checks),
        "expanded_bytes": expanded,
        "all_agree": all(c.ok for c in checks),
        "wall_times": {
            "seconds": round(elapsed, 2),
            "mb_per_second": round(expanded / elapsed / 1_000_000, 1),
        },
    }


def next_month(m: Month) -> Month:
    return Month(m.year + 1, 1) if m.month == 12 else Month(m.year, m.month + 1)


def probe_missing_month() -> dict:
    """What the publisher says about a month it has not released.

    The point of the figure is the size. A refusal of roughly 100 KB is a plausible
    file, so a landing step that reads the status as advisory lands this under a
    month prefix and nothing downstream notices.

    The month is found rather than named. It walks forward from FIRST_PROBE_MONTH and
    stops at the first month the publisher refuses, recording how many it had to pass
    on the way. A hard coded month was what this used to do and it published a 404 for
    2026-10 for nine days after that month was released.
    """
    m = FIRST_PROBE_MONTH
    released = []
    for _ in range(MAX_PROBE_MONTHS):
        result = fetch.head(m.url)
        if result.status != 200:
            return {
                "month": str(m),
                "status": result.status,
                "content_length": result.content_length,
                "content_type": result.content_type,
                "released_months_passed": len(released),
                "newest_released": released[-1] if released else None,
                "probe_started_at": str(FIRST_PROBE_MONTH),
            }
        released.append(str(m))
        m = next_month(m)
    raise SystemExit(
        f"walked {MAX_PROBE_MONTHS} months from {FIRST_PROBE_MONTH} and the publisher "
        f"released every one. Either the walk is wrong or the dataset moved."
    )


def git_head() -> str:
    """The commit these figures were measured at, or why there is not one.

    The return code decides this and not the output. On a repository with no commits
    yet, rev-parse exits 128 and prints the argument it could not resolve, so stdout
    holds the literal string HEAD. Reading stdout alone pins the record to a sha that
    is not a sha, and latest.json carried exactly that from 2026-12-11 until 2026-12-20.
    """
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True, timeout=20
        )
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    if out.returncode != 0:
        return "unborn"
    head = out.stdout.strip()
    if len(head) != 40 or not all(c in "0123456789abcdef" for c in head):
        return "unborn"
    return head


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
            f"header probe {probe['month']}        {probe['columns']} columns from "
            f"{probe['csv_bytes']} bytes, {probe['repeats']} reads"
        )
    else:
        lines.append(f"header probe                  not measured, {probe['reason']}")

    crc = doc["member_verification"]
    if crc["available"]:
        lines.append(
            f"crc recheck {crc['month']}         {crc['members']} members over "
            f"{crc['expanded_bytes']} bytes, all agree {crc['all_agree']}"
        )
    else:
        lines.append(f"crc recheck                   not measured, {crc['reason']}")

    missing = doc.get("missing_month")
    if missing:
        lines.append(
            f"missing month {missing['month']}      status {missing['status']}, "
            f"{missing['content_length']} bytes of {missing['content_type']}"
        )
        lines.append(
            f"  walked from {missing['probe_started_at']}, "
            f"{missing['released_months_passed']} released month(s) passed"
        )
    else:
        lines.append("missing month                 not probed on this run")

    return "\n".join(lines)


def render_wall_times(doc: dict) -> str:
    """The timings, for prose. Never committed and never gated.

    Named separately from render() because the two have different rules. render()
    produces a block a test rebuilds from the record, and anything in it has to be
    reproducible. These are a property of one machine on one afternoon.
    """
    lines = []
    probe = doc["header_probe"]
    if probe.get("wall_times"):
        w = probe["wall_times"]
        lines.append(
            f"header probe {probe['month']}        {w['best_ms']} to {w['worst_ms']} ms "
            f"over {probe['repeats']} reads, first {w['first_ms']} ms"
        )
    crc = doc["member_verification"]
    if crc.get("wall_times"):
        w = crc["wall_times"]
        lines.append(
            f"crc recheck {crc['month']}         {w['seconds']} s, "
            f"{w['mb_per_second']} MB per second"
        )
    return "\n".join(lines)


def strip_wall_times(doc: dict) -> dict:
    """Take the timings out before the record is written.

    The 2026-10-13 rule is that a manifest carries counts and never wall times,
    because a committed figure has to re-derive on another machine. This repository
    committed milliseconds for nine days and the only reason the gate over them
    stayed green is that a separate defect froze the record so they never changed.
    """
    out = json.loads(json.dumps(doc))
    for key in ("header_probe", "member_verification"):
        if isinstance(out.get(key), dict):
            out[key].pop("wall_times", None)
    return out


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

    record = strip_wall_times(doc)

    out = Path(args.out) if args.out else MEASUREMENTS / f"{today}.json"
    guard_overwrite(out, today)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    latest = MEASUREMENTS / "latest.json"
    guard_forward(latest, today)
    latest.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    print(render(record))
    timings = render_wall_times(doc)
    if timings:
        print("\nwall times, this machine, not committed and not gated:")
        print(timings)
    print(f"\nwrote {out.name} and latest.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
