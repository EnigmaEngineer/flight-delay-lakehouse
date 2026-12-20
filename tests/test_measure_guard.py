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


# The month probe and the commit it records. Both published a value that was wrong in
# a way no test could see, because the script that writes them could not run.


def test_git_head_reads_the_return_code_and_not_the_output(tmp_path, monkeypatch):
    """rev-parse exits 128 on a repository with no commits and prints the argument it
    could not resolve, so stdout holds the literal string HEAD. latest.json carried
    that as its commit from 2026-12-11 until 2026-12-20."""
    import subprocess

    def fake_run(*a, **kw):
        return subprocess.CompletedProcess(a[0], 128, stdout="HEAD\n", stderr="fatal: ...")

    monkeypatch.setattr(measure.subprocess, "run", fake_run)
    assert measure.git_head() == "unborn"


def test_git_head_refuses_anything_that_is_not_a_sha(monkeypatch):
    import subprocess

    def fake_run(*a, **kw):
        return subprocess.CompletedProcess(a[0], 0, stdout="not-a-sha\n", stderr="")

    monkeypatch.setattr(measure.subprocess, "run", fake_run)
    assert measure.git_head() == "unborn"


def test_git_head_returns_a_sha_when_there_is_one(monkeypatch):
    import subprocess

    sha = "69736b3f4dac0f9c502d2402db7c47bf2bdf122d"

    def fake_run(*a, **kw):
        return subprocess.CompletedProcess(a[0], 0, stdout=sha + "\n", stderr="")

    monkeypatch.setattr(measure.subprocess, "run", fake_run)
    assert measure.git_head() == sha


def test_next_month_crosses_the_year():
    from flightdelay.bts_source import Month

    assert measure.next_month(Month(2026, 11)) == Month(2026, 12)
    assert measure.next_month(Month(2026, 12)) == Month(2027, 1)


def test_the_probe_walks_past_a_released_month(monkeypatch):
    """A hard coded month is stale the week the publisher ships it. 2026-10 was named
    as the missing month and answered 200 with 31,951,907 bytes of zip on 2026-12-20."""
    calls = []

    class R:
        def __init__(self, status, length, ctype):
            self.status, self.content_length, self.content_type = status, length, ctype

    def fake_head(url):
        calls.append(url)
        if "2026_10" in url:
            return R(200, 31951907, "application/x-zip-compressed")
        return R(404, 108449, "text/html")

    monkeypatch.setattr(measure.fetch, "head", fake_head)
    out = measure.probe_missing_month()
    assert out["month"] == "2026-11"
    assert out["released_months_passed"] == 1
    assert out["newest_released"] == "2026-10"
    assert len(calls) == 2


def test_the_probe_refuses_to_walk_forever(monkeypatch):
    """If every month answers 200 the walk is wrong or the dataset moved, and
    returning the last month as missing would publish a 200 as a refusal."""

    class R:
        status, content_length, content_type = 200, 1, "application/zip"

    monkeypatch.setattr(measure.fetch, "head", lambda url: R())
    with pytest.raises(SystemExit):
        measure.probe_missing_month()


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


# The 2026-10-13 rule has two halves. A measurement day commits its manifest, and that
# manifest carries counts and never wall times. This repository had been publishing
# milliseconds in a gated block since 2026-12-11.

WALL_TIME_KEYS = {"ms", "seconds", "mb_per_second", "best_ms", "first_ms", "worst_ms",
                  "elapsed", "duration", "latency_ms", "wall_times"}


def _keys(node, path=""):
    if isinstance(node, dict):
        for k, v in node.items():
            yield f"{path}.{k}", k
            yield from _keys(v, f"{path}.{k}")
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from _keys(v, f"{path}[{i}]")


def test_the_committed_record_carries_no_wall_time():
    """The second door. A figure that cannot re-derive on another machine is not a
    figure this program commits, and a test over the file is what keeps it out."""
    path = measure.MEASUREMENTS / "latest.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    offenders = [p for p, k in _keys(record) if k in WALL_TIME_KEYS]
    assert offenders == [], f"wall times in the committed record: {offenders}"


def test_strip_wall_times_removes_them_and_keeps_the_counts():
    doc = {
        "header_probe": {"available": True, "columns": 110, "wall_times": {"best_ms": 4.0}},
        "member_verification": {"available": True, "members": 2, "wall_times": {"seconds": 0.5}},
    }
    out = measure.strip_wall_times(doc)
    assert "wall_times" not in out["header_probe"]
    assert "wall_times" not in out["member_verification"]
    assert out["header_probe"]["columns"] == 110
    assert out["member_verification"]["members"] == 2
    # the caller's document is not altered, because main() prints the timings after
    assert doc["header_probe"]["wall_times"]["best_ms"] == 4.0


def test_the_rendered_fence_quotes_no_wall_time():
    """render() feeds the README block and a timing in there is what fired the gate on
    noise. 5.3 ms was published on 2026-12-11 and six calls on 2026-12-20 put the same
    figure between 3.9 and 4.3, so the gate was right and the figure was never gradeable."""
    record = json.loads((measure.MEASUREMENTS / "latest.json").read_text(encoding="utf-8"))
    fence = measure.render(record)
    for banned in (" ms", " s over", "MB per second"):
        assert banned not in fence, f"{banned!r} is in the gated block"


# From the mutation pass on 2026-12-20. measure.py came in at 34 of 68 and these are the
# survivors that were worth killing rather than accepting.


def test_the_record_measures_the_newest_landed_month(tmp_path, monkeypatch):
    """[-1] could become [-2] and survive. The record names the month it measured and
    nothing compared that against the newest month in the manifest."""
    real_manifest = measure.landing_manifest_path()
    landing = measure.manifest.read(real_manifest)
    newest = landing["months"][-1]["month"]

    monkeypatch.setattr(measure, "MEASUREMENTS", tmp_path)
    monkeypatch.setattr(measure, "landing_manifest_path", lambda: real_manifest)
    monkeypatch.setattr(measure.sys, "argv", ["measure.py"])
    measure.main()

    written = json.loads((tmp_path / "latest.json").read_text(encoding="utf-8"))
    assert written["header_probe"]["month"] == newest
    assert written["member_verification"]["month"] == newest


def test_a_freshly_written_record_has_every_member_agreeing(tmp_path, monkeypatch):
    """members_agreeing could be doubled and survive, because the check that compares it
    against members reads the committed file rather than a record this run produced."""
    real_manifest = measure.landing_manifest_path()
    monkeypatch.setattr(measure, "MEASUREMENTS", tmp_path)
    monkeypatch.setattr(measure, "landing_manifest_path", lambda: real_manifest)
    monkeypatch.setattr(measure.sys, "argv", ["measure.py"])
    measure.main()

    land = json.loads((tmp_path / "latest.json").read_text(encoding="utf-8"))["landing"]
    assert land["members_agreeing"] == land["members"]
    assert land["members"] > 0


def test_an_absent_archive_is_reported_as_not_measured(tmp_path, monkeypatch):
    """Both timing functions guard on is_file and the guard could be dropped with nothing
    failing. Absence has to be its own answer, which is the 2026-12-18 rule."""
    landing = {"months": [{"month": "2026-09", "container": "bronze", "key": "gone.zip",
                           "members": [], "bytes_written": 1}]}
    for fn in (measure.time_header_probe, measure.time_member_verification):
        out = fn(landing)
        assert out["available"] is False
        assert "not on this disk" in out["reason"]
        assert "wall_times" not in out


def test_the_fence_says_not_measured_when_the_archive_is_absent():
    doc = {
        "landing": {"months": 0, "archive_bytes": 0, "csv_bytes": 0, "members": 0,
                    "members_agreeing": 0},
        "compression": {"per_month": []},
        "header_probe": {"available": False, "reason": "the landed archive is not on this disk"},
        "member_verification": {"available": False, "reason": "the landed archive is not on this disk"},
        "missing_month": None,
    }
    fence = measure.render(doc)
    assert "header probe                  not measured" in fence
    assert "crc recheck                   not measured" in fence


def test_git_head_refuses_a_forty_character_string_that_is_not_hex(monkeypatch):
    """The length test and the alphabet test are joined by or, and flipping that to and
    survived every other case because they all fail both halves at once."""
    import subprocess

    def fake_run(*a, **kw):
        return subprocess.CompletedProcess(a[0], 0, stdout="z" * 40 + "\n", stderr="")

    monkeypatch.setattr(measure.subprocess, "run", fake_run)
    assert measure.git_head() == "unborn"


def test_the_wall_time_arithmetic_is_self_consistent():
    """These figures are not committed and not gated, so nothing downstream grades the
    arithmetic behind them. Grading the relationships costs nothing and keeps a printed
    number from being wrong in a way a reader would believe."""
    landing = measure.manifest.read(measure.landing_manifest_path())

    h = measure.time_header_probe(landing)["wall_times"]
    assert 0 < h["best_ms"] <= h["worst_ms"]
    assert h["best_ms"] <= h["first_ms"] <= h["worst_ms"]

    c = measure.time_member_verification(landing)
    w = c["wall_times"]
    assert w["seconds"] > 0
    expected = round(c["expanded_bytes"] / w["seconds"] / 1_000_000, 1)
    assert abs(w["mb_per_second"] - expected) < expected * 0.05


def test_the_compression_ratio_is_expanded_over_archive(tmp_path, monkeypatch):
    """The ratio is published per month in the fence and the division could be a
    multiplication and survive, because every check over it read the committed file."""
    real_manifest = measure.landing_manifest_path()
    monkeypatch.setattr(measure, "MEASUREMENTS", tmp_path)
    monkeypatch.setattr(measure, "landing_manifest_path", lambda: real_manifest)
    monkeypatch.setattr(measure.sys, "argv", ["measure.py"])
    measure.main()

    rows = json.loads((tmp_path / "latest.json").read_text(encoding="utf-8"))["compression"]["per_month"]
    assert rows
    for row in rows:
        assert row["csv_bytes"] > row["archive_bytes"] > 0
        assert row["ratio"] == round(row["csv_bytes"] / row["archive_bytes"], 2)
        assert 1 < row["ratio"] < 100
