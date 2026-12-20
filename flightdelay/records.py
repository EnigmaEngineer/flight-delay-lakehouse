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

There are two kinds of file under measurements/ and they do not want the same rule. A
dated record is a day's output and no other day may replace it. latest.json is a pointer
at the newest record and its whole job is to move. Guarding the pointer with the dated
rule freezes it on the first day it is written, which is what happened here: it carried
2026-12-11 and every re-measure after that died on the guard rather than on anything
real. The pointer gets guard_forward instead, which refuses only a move backwards in
time.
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


def guard_forward(path: Path, today: str) -> None:
    """Guard a pointer file, which may be replaced by the same day or a later one.

    Refuses only a move backwards. An older run reaching this would make the pointer
    name a record that is not the newest, and a reader of the pointer has no way to
    tell. Replacing today's own pointer is normal and is how a second pass in one run
    behaves.
    """
    path = Path(path)
    if not path.exists():
        return
    existing = json.loads(path.read_text(encoding="utf-8"))
    was = existing.get(DATE_KEY)
    if not was:
        raise RefusedOverwrite(
            f"{path} carries no {DATE_KEY}, so whether it is older than {today} "
            "cannot be decided. A pointer this code did not write is not ours to move."
        )
    if was > today:
        raise RefusedOverwrite(
            f"{path} carries {was} and today is {today}. A pointer does not move backwards."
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
