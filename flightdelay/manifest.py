"""The landing manifest.

The landed files are not committed. They belong to the publisher and one month is
roughly 30 MB. So the manifest is the committed record of what landed, and it is the
thing later layers and later runs read.

Every number in it came from somewhere outside this repository. The publisher's
response headers and the CRC32 values its own zipper wrote. A manifest full of
numbers this code computed about itself would prove nothing.
"""

from __future__ import annotations

import json
from pathlib import Path

SCHEMA = "landing-manifest/1"


def member_entry(check) -> dict:
    return {
        "name": check.name,
        "declared_crc32": f"{check.declared_crc32:08x}",
        "declared_size": check.declared_size,
        "recomputed_crc32": f"{check.recomputed_crc32:08x}",
        "recomputed_size": check.recomputed_size,
        "agrees": check.ok,
        "note": check.note,
    }


def landing_entry(landing) -> dict:
    return {
        "month": landing.month,
        "url": landing.url,
        "container": landing.container,
        "key": landing.key,
        "bytes_written": landing.bytes_written,
        "publisher_identity": landing.publisher_identity,
        "republication": dict(landing.republication),
        "routes": dict(landing.report.route_results),
        "members": [member_entry(m) for m in landing.report.members],
        "schema": {
            "member": landing.schema.member,
            "column_count": landing.schema.column_count,
            "missing_required": list(landing.schema.missing_required),
            "grading_column_present": landing.schema.grading_column_present,
            "first_columns": list(landing.schema.first_columns),
        },
    }


def recorded_identities(previous: dict | None) -> dict:
    """The publisher identity each month carried in an earlier manifest.

    Keyed by month so a landing can be handed what was recorded for it. An absent
    previous manifest gives an empty mapping, which makes the comparison silent
    rather than making it guess.
    """
    if not previous:
        return {}
    return {m["month"]: m.get("publisher_identity", {}) for m in previous.get("months", [])}


def build(landings: list, dataset: str, landed_on: str) -> dict:
    """Assemble the manifest. Nothing here is rounded or summarised away.

    route_coverage is the honest part. It says which routes ran and which could not,
    rather than reporting a single pass or fail that hides a route that was skipped.
    """
    entries = [landing_entry(x) for x in landings]
    routes_seen: dict = {}
    for entry in entries:
        for name, passed in entry["routes"].items():
            bucket = routes_seen.setdefault(name, {"passed": 0, "failed": 0})
            bucket["passed" if passed else "failed"] += 1

    return {
        "schema": SCHEMA,
        "dataset": dataset,
        "landed_on": landed_on,
        "months": entries,
        "route_coverage": routes_seen,
        "totals": {
            "months": len(entries),
            "bytes": sum(e["bytes_written"] for e in entries),
            "members": sum(len(e["members"]) for e in entries),
        },
        "republished": {
            e["month"]: e["republication"] for e in entries if e["republication"]
        },
        "what_this_cannot_catch": [
            "a corrected republication carrying fresh validators",
            "a republication reusing the recorded etag and length",
        ],
    }


def write(manifest: dict, path: Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def read(path: Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))
