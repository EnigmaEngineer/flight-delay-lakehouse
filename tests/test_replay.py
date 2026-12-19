"""Grading the replay modes against a target that accumulates.

The thing worth saying about these checks is in the module they test. A replay cannot
be graded by running the real writer twice, because the real writer truncates. So the
target is modelled and the checks below are against the model.

Two of them are controls rather than assertions about the project. A check that the
merge settles is worth very little on its own, because almost any implementation of a
merge settles on a second identical delivery. The controls are the ones that would fail
if `apply_replay` quietly ignored its mode.
"""

from __future__ import annotations

import pytest

from flightdelay import replay, star
from flightdelay.replay import APPEND, MERGE, OVERWRITE


def fact(leg_id, delay=0):
    return {"leg_id": leg_id, "dep_delay_minutes": delay}


def held(code, flight_number):
    return {"code": code, "flight_number": flight_number}


def test_every_star_table_replays_as_a_merge_on_its_own_primary_key():
    for table in star.TABLES:
        mode = replay.mode_for(table.name)
        assert mode.mode == MERGE
        assert mode.key == table.primary_key
        assert mode.idempotent


def test_the_quarantine_target_is_an_append_and_is_not_idempotent():
    mode = replay.mode_for(replay.QUARANTINE_TARGET)
    assert mode.mode == APPEND
    assert mode.key == ""
    assert not mode.idempotent


def test_an_undeclared_target_is_refused_rather_than_given_a_mode():
    with pytest.raises(KeyError):
        replay.mode_for("gold.table_nobody_declared")


def test_replaying_the_fact_table_twice_leaves_the_row_count_alone():
    mode = replay.mode_for(star.FACT_FLIGHT_LEG.name)
    rows = [fact("a"), fact("b"), fact("c")]
    once = replay.apply_replay(rows, rows, mode)
    twice = replay.apply_replay(once, rows, mode)
    assert len(once) == 3
    assert len(twice) == 3


def test_a_replayed_fact_row_carries_the_new_value_and_not_the_old_one():
    """The half of idempotency a row count cannot see.

    A merge that kept the held row would also report three rows after a replay, so the
    count check above passes against a merge that discards every update. This is the
    check that separates them.
    """
    mode = replay.mode_for(star.FACT_FLIGHT_LEG.name)
    rows = replay.apply_replay([fact("a", 11)], [fact("a", 42)], mode)
    assert rows == [{"leg_id": "a", "dep_delay_minutes": 42}]


def test_the_quarantine_target_doubles_on_a_replay():
    """The defect this module exists to name, as a number.

    Not a claim that the append is wrong. It is the consequence of the held rows having
    no key, and the README carries it as a limitation.
    """
    mode = replay.mode_for(replay.QUARANTINE_TARGET)
    rows = [held("dep_after_arr", "1442"), held("no_offset", "77")]
    assert len(replay.apply_replay(rows, rows, mode)) == 4


def test_a_merge_control_shows_the_mode_is_read_rather_than_assumed():
    """A control, and the reason the other checks mean anything.

    The same rows under append and under merge must not come back the same. If they do,
    apply_replay is ignoring the mode it was handed and every idempotency check above is
    passing on an implementation that does one thing regardless.
    """
    rows = [fact("a"), fact("b")]
    merged = replay.apply_replay(
        rows, rows, replay.TargetMode("t", MERGE, "leg_id", "control")
    )
    appended = replay.apply_replay(
        rows, rows, replay.TargetMode("t", APPEND, "", "control")
    )
    assert len(merged) == 2
    assert len(appended) == 4


def test_overwrite_discards_what_the_target_held():
    rows = replay.apply_replay(
        [fact("a"), fact("b")],
        [fact("c")],
        replay.TargetMode("t", OVERWRITE, "leg_id", "control"),
    )
    assert rows == [fact("c")]


def test_a_merge_without_a_key_is_refused_rather_than_degrading_to_append():
    with pytest.raises(ValueError):
        replay.apply_replay([], [fact("a")], replay.TargetMode("t", MERGE, "", "control"))


def test_a_row_missing_the_merge_key_stops_the_replay():
    mode = replay.mode_for(star.FACT_FLIGHT_LEG.name)
    with pytest.raises(KeyError):
        replay.apply_replay([], [{"dep_delay_minutes": 3}], mode)


def test_a_replay_checkpoint_is_not_the_live_one():
    live = "checkpoint/bts_ontime"
    assert replay.checkpoint_for("fix-utc-2026-12-19", live) != live


def test_a_replay_checkpoint_under_the_live_path_is_refused():
    """The collision this guard is actually for.

    A replay pointed at the live checkpoint reads nothing, because Auto Loader has seen
    every file already, and reports success over zero rows.
    """
    with pytest.raises(replay.CheckpointCollision):
        replay.checkpoint_for("x", f"{replay.REPLAY_CHECKPOINT_PREFIX}/x/offsets")


def test_an_empty_replay_label_is_refused():
    with pytest.raises(ValueError):
        replay.checkpoint_for("   ", "checkpoint/bts_ontime")


def test_the_plan_covers_every_target_and_names_one_that_is_not_idempotent():
    plan = replay.replay_plan()
    assert len(plan) == len(replay.TARGETS)
    assert [m for m in plan if not m.idempotent]
    for mode in plan:
        assert mode.why


def test_a_target_mode_cannot_be_edited_after_it_is_made():
    """Kills `frozen=True` becoming `frozen=False` on TargetMode.

    The only survivor of the mutation pass over this module, 17 of 18. The mode is read
    once per target and then used to write, so a mode mutated between the read and the
    write is an append where a merge was decided.
    """
    import dataclasses

    mode = replay.mode_for(star.FACT_FLIGHT_LEG.name)
    with pytest.raises(dataclasses.FrozenInstanceError):
        mode.mode = APPEND
