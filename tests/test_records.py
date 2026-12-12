"""Grades the record overwrite guard, which four writers now share.

The guard this replaces refused any record git did not already track, which refuses
the same run's earlier output and costs a staging step every time. The rule here is
narrower. A record carrying today's date belongs to today's run and one carrying an
older date does not.
"""

import json

import pytest

from flightdelay.records import DATE_KEY, RefusedOverwrite, guard_overwrite, write_record


def test_a_record_from_an_earlier_day_is_refused(tmp_path):
    path = tmp_path / "silver-2026-12-11.json"
    write_record(path, {DATE_KEY: "2026-12-11", "rows": 1})
    with pytest.raises(RefusedOverwrite) as err:
        write_record(path, {DATE_KEY: "2026-12-12", "rows": 2})
    assert "2026-12-11" in str(err.value)
    # And the record on disk is untouched.
    assert json.loads(path.read_text(encoding="utf-8"))["rows"] == 1


def test_the_same_run_can_replace_its_own_output(tmp_path):
    # Four replacements in one run is normal here, because a control configuration is
    # a separate pass over the same month.
    path = tmp_path / "silver-2026-12-12.json"
    write_record(path, {DATE_KEY: "2026-12-12", "rows": 1})
    write_record(path, {DATE_KEY: "2026-12-12", "rows": 2})
    assert json.loads(path.read_text(encoding="utf-8"))["rows"] == 2


def test_a_record_with_no_date_is_refused_rather_than_given_one(tmp_path):
    # A date this function supplied would pass the guard on every later day.
    with pytest.raises(ValueError):
        write_record(tmp_path / "x.json", {"rows": 1})


def test_a_record_with_an_empty_date_is_refused_too(tmp_path):
    with pytest.raises(ValueError):
        write_record(tmp_path / "x.json", {DATE_KEY: "", "rows": 1})


def test_a_missing_file_is_not_an_overwrite(tmp_path):
    guard_overwrite(tmp_path / "nothing.json", "2026-12-12")


def test_the_parent_directory_is_created(tmp_path):
    path = tmp_path / "measurements" / "deep" / "silver.json"
    write_record(path, {DATE_KEY: "2026-12-12"})
    assert path.is_file()


def test_the_record_is_written_sorted_so_a_diff_is_readable():
    # Two runs of the same configuration should produce the same bytes, otherwise every
    # re-measure shows as a change.
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        one = Path(tmp) / "a.json"
        two = Path(tmp) / "b.json"
        write_record(one, {DATE_KEY: "2026-12-12", "b": 1, "a": 2})
        write_record(two, {DATE_KEY: "2026-12-12", "a": 2, "b": 1})
        assert one.read_bytes() == two.read_bytes()


def test_measure_uses_the_shared_guard_and_not_a_copy_of_it():
    # The guard lived in scripts/measure.py and a second copy there would drift from
    # this one silently, since both would pass their own tests.
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import measure

    import flightdelay.records as records

    assert measure.guard_overwrite is records.guard_overwrite
    assert measure.RefusedOverwrite is records.RefusedOverwrite
