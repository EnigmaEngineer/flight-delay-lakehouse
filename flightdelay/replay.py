"""Re-running the stream over months it has already read, and what that costs downstream.

A replay happens for an ordinary reason. A transform was wrong, a rule was added, a
month was landed twice. The stream is pointed at data it has already processed and run
again. Auto Loader makes the source half easy, because the files it has seen live in a
checkpoint and a fresh checkpoint sees all of them again. The hard half is the target,
which is about to receive rows it already holds.

The answer is not one write mode for the pipeline. It is a write mode per target,
derived from whether that target has a key to merge on. This project has two kinds of
target and they do not get the same answer:

- The star tables declare a primary key. `MERGE` on it is idempotent, so a replay
  settles back to the same rows however many times it runs.
- The quarantine table has no primary key by construction. A held row never reached
  silver and has no surrogate keys, and two legs of a through flight genuinely share
  carrier, flight number and date. So there is nothing to merge on, and an append
  doubles it.

WHY THIS CANNOT BE GRADED BY RUNNING THE BUILD TWICE. `warehouse.write_table` opens
its CSV with mode `w`, so a second run truncates the file and rewrites it. Both targets
come back with the row counts they started with and both look idempotent. That is a
check which cannot fail in the direction it was written to catch, which is the 2026-12-18
finding in a new costume. The local writer is a full overwrite and Delta's append is not,
so the overwrite is what hides the defect rather than evidence against it.

What is graded instead is the declared mode applied to a target that accumulates, which
is what `apply_replay` is. It is a model of the target and the module says so.
"""

from __future__ import annotations

from dataclasses import dataclass

from . import star

#: A replay must not share the live stream's checkpoint. Two separate reasons and both
#: of them are enough on their own. The checkpoint records which files have been seen,
#: so a replay reading it processes nothing and reports success over zero rows. And the
#: live stream's own progress is in there, so a replay that writes to it moves the
#: production stream's position.
REPLAY_CHECKPOINT_PREFIX = "checkpoint/replay"

#: The quarantine target's name. Not a star table, so it is not in star.BY_NAME.
QUARANTINE_TARGET = "quarantine_flight_leg"

#: Write modes a target can be replayed under.
MERGE = "merge"
APPEND = "append"
OVERWRITE = "overwrite"


class CheckpointCollision(Exception):
    """A replay was about to read or write the live stream's checkpoint."""


@dataclass(frozen=True)
class TargetMode:
    """How one target is written during a replay, and the reason it is that one."""

    target: str
    mode: str
    key: str
    why: str

    @property
    def idempotent(self) -> bool:
        """Whether re-delivering a row the target already holds leaves it unchanged.

        An append is the only mode here that is not. Overwrite replaces the whole
        target and merge matches on a key, and both settle.
        """
        return self.mode in (MERGE, OVERWRITE)


def checkpoint_for(replay_label: str, live_checkpoint: str) -> str:
    """Where a replay keeps its own progress.

    The label is usually the reason for the replay plus a date. It only has to be
    unique against the live path and against the other replays, because a second replay
    reusing a first replay's checkpoint has the same read nothing problem.
    """
    label = replay_label.strip().strip("/")
    if not label:
        raise ValueError("a replay needs a label, because the path is built from it")
    path = f"{REPLAY_CHECKPOINT_PREFIX}/{label}"
    if path == live_checkpoint or live_checkpoint.startswith(path + "/"):
        raise CheckpointCollision(
            f"{path} is the live checkpoint {live_checkpoint} or contains it. "
            "A replay sharing it reads nothing and moves the live stream's position."
        )
    return path


def mode_for(target: str) -> TargetMode:
    """The replay write mode for one target, from what that target declares.

    Driven by the star schema rather than by a list here, so a table added to the model
    gets an answer without this function being edited. A target the model does not
    declare raises, because guessing a mode for an unknown target is how the quarantine
    table would have been given a merge it cannot do.
    """
    table = star.BY_NAME.get(target)
    if table is not None:
        return TargetMode(
            target=target,
            mode=MERGE,
            key=table.primary_key,
            why=f"{target} declares {table.primary_key} as its primary key, so a replay matches on it",
        )
    if target == QUARANTINE_TARGET:
        return TargetMode(
            target=target,
            mode=APPEND,
            key="",
            why=(
                "a held row has no primary key by construction, so there is nothing to "
                "match on and a replay adds its rows again"
            ),
        )
    raise KeyError(
        f"{target!r} is not a declared target. Add it to the star schema or to this "
        f"function before replaying it."
    )


#: Every target a replay of this pipeline touches.
TARGETS = tuple(table.name for table in star.TABLES) + (QUARANTINE_TARGET,)


def apply_replay(held_rows: list, incoming: list, target_mode: TargetMode) -> list:
    """What the target holds after a replay delivers `incoming` into it.

    A model of a Delta target and not a Delta target. It exists because the local CSV
    writer truncates, so the real writer cannot show the difference between the modes.
    Rows are dicts and the key is read from the mode.

    Order is preserved for the rows already there, because a merge updates in place and
    a reader comparing two runs should not see a reordering reported as a change.
    """
    if target_mode.mode == OVERWRITE:
        return list(incoming)
    if target_mode.mode == APPEND:
        return list(held_rows) + list(incoming)
    if target_mode.mode != MERGE:
        raise ValueError(f"unknown mode {target_mode.mode!r}")

    key = target_mode.key
    if not key:
        raise ValueError(f"{target_mode.target} has no key, so it cannot be merged")
    by_key = {}
    order = []
    for row in held_rows:
        if key not in row:
            raise KeyError(f"a row in {target_mode.target} has no {key}")
        if row[key] not in by_key:
            order.append(row[key])
        by_key[row[key]] = row
    for row in incoming:
        if key not in row:
            raise KeyError(f"an incoming row for {target_mode.target} has no {key}")
        if row[key] not in by_key:
            order.append(row[key])
        by_key[row[key]] = row
    return [by_key[k] for k in order]


def replay_plan() -> list:
    """Every target with its mode, which is what the README and the bundle publish."""
    return [mode_for(target) for target in TARGETS]
