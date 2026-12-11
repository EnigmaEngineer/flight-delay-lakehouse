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
