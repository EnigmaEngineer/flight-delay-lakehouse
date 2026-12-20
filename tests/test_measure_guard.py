"""Grades the overwrite guard on the measurement record.

The guard this replaces refused to overwrite any record that git did not already
track, which refuses the same run's earlier output and costs a staging step every
time. The rule here is narrower. A record carrying today's date belongs to today's
run and a record carrying an older date does not.
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import measure  # noqa: E402


def write_record(path, measured_on):
    path.write_text(json.dumps({"measured_on": measured_on}), encoding="utf-8")
    return path


def test_a_missing_record_is_not_an_overwrite(tmp_path):
    measure.guard_overwrite(tmp_path / "absent.json", "2026-12-11")


def test_todays_record_can_be_replaced(tmp_path):
    """A second measurement pass in one run is normal and must not need a git add."""
    p = write_record(tmp_path / "r.json", "2026-12-11")
    measure.guard_overwrite(p, "2026-12-11")


def test_an_earlier_days_record_is_refused(tmp_path):
    p = write_record(tmp_path / "r.json", "2026-12-05")
    with pytest.raises(measure.RefusedOverwrite) as exc:
        measure.guard_overwrite(p, "2026-12-11")
    assert "2026-12-05" in str(exc.value)


def test_a_record_with_no_date_is_refused(tmp_path):
    """A record this code did not write has no date field and is not ours to replace."""
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"something": "else"}), encoding="utf-8")
    with pytest.raises(measure.RefusedOverwrite):
        measure.guard_overwrite(p, "2026-12-11")


def test_a_future_dated_record_is_refused(tmp_path):
    """Not a case that should happen. Refusing is the safe direction if it does."""
    p = write_record(tmp_path / "r.json", "2027-01-01")
    with pytest.raises(measure.RefusedOverwrite):
        measure.guard_overwrite(p, "2026-12-11")


# The guard above is graded as a function and the four cases pass. That is not the
# same as grading the thing the script does with it, and on 2026-12-20 the script
# could not run at all while every one of those cases was green.


def test_the_pointer_moves_to_a_later_day(tmp_path):
    """The failure this exists for. latest.json is a pointer at the newest record and
    the dated rule froze it on the day it was first written, so every re-measure after
    2026-12-11 died on the guard."""
    p = write_record(tmp_path / "latest.json", "2026-12-11")
    measure.guard_forward(p, "2026-12-20")


def test_the_pointer_can_be_rewritten_within_one_run(tmp_path):
    p = write_record(tmp_path / "latest.json", "2026-12-20")
    measure.guard_forward(p, "2026-12-20")


def test_the_pointer_does_not_move_backwards(tmp_path):
    """An older run reaching the pointer would make it name a record that is not the
    newest, and nothing reading the pointer could tell."""
    p = write_record(tmp_path / "latest.json", "2026-12-20")
    with pytest.raises(measure.RefusedOverwrite) as exc:
        measure.guard_forward(p, "2026-12-11")
    assert "backwards" in str(exc.value)


def test_a_pointer_with_no_date_is_refused(tmp_path):
    p = tmp_path / "latest.json"
    p.write_text(json.dumps({"something": "else"}), encoding="utf-8")
    with pytest.raises(measure.RefusedOverwrite):
        measure.guard_forward(p, "2026-12-20")


def test_a_dated_record_still_refuses_an_earlier_day(tmp_path):
    """The pointer rule loosened and the dated rule must not have. A day's record is
    still not another day's to replace."""
    p = write_record(tmp_path / "2026-12-11.json", "2026-12-11")
    with pytest.raises(measure.RefusedOverwrite):
        measure.guard_overwrite(p, "2026-12-20")


def test_main_writes_the_pointer_on_a_later_day(tmp_path, monkeypatch, capsys):
    """Grades the call site and not the guard.

    Every guard_forward case above passed while main() still called guard_overwrite on
    latest.json, so reverting that one line broke nothing. The function was graded and
    the line that uses it was not. This drives main() against a pointer carrying an
    older date, which is the exact state the repository was in on 2026-12-20.
    """
    real_manifest = measure.landing_manifest_path()
    monkeypatch.setattr(measure, "MEASUREMENTS", tmp_path)
    monkeypatch.setattr(measure, "landing_manifest_path", lambda: real_manifest)
    write_record(tmp_path / "latest.json", "2026-12-11")
    monkeypatch.setattr(measure.sys, "argv", ["measure.py"])

    assert measure.main() == 0

    moved = json.loads((tmp_path / "latest.json").read_text(encoding="utf-8"))
    assert moved["measured_on"] != "2026-12-11"
    assert moved["landing"]["months"] >= 1
