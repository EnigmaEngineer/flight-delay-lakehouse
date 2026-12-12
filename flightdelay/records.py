"""Writing a measurement record, and the one rule about replacing one.

Four scripts in this repository now write a record under measurements/ and the guard
against clobbering one used to live in only the first of them. Three writers with no
guard is how a previous day's figures get replaced by a half finished run, so the rule
lives here and every writer goes through it.

The rule is narrower than refusing to overwrite anything git does not already track.
That wider version refuses this run's own earlier output, which costs a staging step
on every re-run and has fired for that reason rather than for a real one. A record
already carrying today's date is either this run's earlier output or a dead run's
output from today, and in both cases today's run is the authority on today's figures.
A record carrying an older date belongs to a previous day and is not this run's to
replace.

This disagrees with the guard the other repositories in the portfolio use, which is an
open question about shared tooling rather than something to settle here.
"""

from __future__ import annotations

import json
from pathlib import Path

#: Every record written through here carries this key, because the guard reads it.
DATE_KEY = "measured_on"


class RefusedOverwrite(Exception):
    """A record from an earlier day was about to be replaced."""


def guard_overwrite(path: Path, today: str) -> None:
    path = Path(path)
    if not path.exists():
        return
    existing = json.loads(path.read_text(encoding="utf-8"))
    was = existing.get(DATE_KEY)
    if was != today:
        raise RefusedOverwrite(
            f"{path} carries {was} and today is {today}. "
            "A previous day's record is not this run's to replace."
        )


def write_record(path: Path, record: dict) -> Path:
    """Guard, then write, then return where it went.

    The record has to carry its own date. A writer that forgets is refused rather than
    given today's, because a record whose date this function supplied would pass the
    guard forever.
    """
    today = record.get(DATE_KEY)
    if not today:
        raise ValueError(f"a record needs a {DATE_KEY} and this one has none")
    path = Path(path)
    guard_overwrite(path, today)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path
