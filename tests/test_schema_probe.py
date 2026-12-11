"""Grades the header probe by renaming the columns it depends on.

The probe is the only thing standing between a clean transfer and a file that is not
the dataset. So the tests rename a required column, drop the grading column, and hand
it an archive with no CSV at all.
"""

import zipfile

import pytest

from flightdelay import schema_probe
from flightdelay.bts_source import CSV_MEMBER_PREFIX, GRADING_COLUMN, REQUIRED_COLUMNS

FULL_HEADER = ",".join(
    ["Year", "Quarter", "Month", "DayofMonth", "DayOfWeek"] + list(REQUIRED_COLUMNS)
)


def write_csv_zip(path, header, member=None):
    member = member or f"{CSV_MEMBER_PREFIX}_(1987_present)_2026_9.csv"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(member, header + "\n2026,3,9,1,2\n")
        zf.writestr("readme.html", "<html>readme</html>")
    return path


def test_a_full_header_passes(tmp_path):
    p = write_csv_zip(tmp_path / "ok.zip", FULL_HEADER)
    report = schema_probe.probe(p)

    assert report.ok
    assert report.missing_required == []
    assert report.grading_column_present
    assert report.column_count == len(FULL_HEADER.split(","))


def test_a_renamed_required_column_is_named(tmp_path):
    header = FULL_HEADER.replace("Tail_Number", "TailNumber")
    p = write_csv_zip(tmp_path / "renamed.zip", header)
    report = schema_probe.probe(p)

    assert report.ok is False
    assert report.missing_required == ["Tail_Number"]


def test_losing_the_grading_column_fails_on_its_own(tmp_path):
    """The carrier reported figure is what the propagation logic gets graded against.

    Without it this dataset stops being able to check the thing the project exists
    to compute, so it is called out separately rather than counted as one missing
    column among several.
    """
    header = FULL_HEADER.replace("," + GRADING_COLUMN, "")
    p = write_csv_zip(tmp_path / "nograde.zip", header)
    report = schema_probe.probe(p)

    assert report.grading_column_present is False
    assert report.ok is False


def test_a_quoted_header_is_not_split_on_a_comma_inside_a_field(tmp_path):
    """A header read by splitting on commas reports nonsense here.

    BTS quotes its city name columns and those values carry a comma. The header
    itself is the thing being parsed, so a reader that is not a CSV reader counts
    one column as two and then reports a required column missing.
    """
    header = FULL_HEADER + ',"OriginCityName, state"'
    p = write_csv_zip(tmp_path / "quoted.zip", header)
    report = schema_probe.probe(p)

    assert report.column_count == len(FULL_HEADER.split(",")) + 1
    assert report.missing_required == []
    assert header.split(",")[-1] != '"OriginCityName, state"'


def test_an_archive_with_no_csv_member_raises(tmp_path):
    p = tmp_path / "nocsv.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr("readme.html", "<html></html>")

    with pytest.raises(schema_probe.NoCsvMember):
        schema_probe.probe(p)


def test_two_csv_members_raise_rather_than_picking_one(tmp_path):
    """Picking the first of two would be a silent choice about which month this is."""
    p = tmp_path / "two.zip"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr(f"{CSV_MEMBER_PREFIX}_a.csv", FULL_HEADER)
        zf.writestr(f"{CSV_MEMBER_PREFIX}_b.csv", FULL_HEADER)

    with pytest.raises(schema_probe.NoCsvMember):
        schema_probe.probe(p)


def test_a_byte_order_mark_does_not_become_part_of_the_first_column(tmp_path):
    p = tmp_path / "bom.zip"
    member = f"{CSV_MEMBER_PREFIX}_(1987_present)_2026_9.csv"
    with zipfile.ZipFile(p, "w") as zf:
        zf.writestr(member, "﻿" + FULL_HEADER + "\n")

    report = schema_probe.probe(p)
    assert report.first_columns[0] == "Year"
    assert report.missing_required == []


def test_the_member_selector_needs_both_halves_of_its_condition(tmp_path):
    """The two halves are never separated by any other fixture in this file.

    Every archive here holds one CSV carrying the prefix beside a readme that matches
    neither half. Both halves of the condition therefore give the same answer on every
    member, which leaves the boolean joining them graded by nothing. These two extra
    members disagree on purpose. A selector joining the halves with or would take all
    three and refuse the archive for holding too many CSV members.
    """
    p = tmp_path / "selector.zip"
    wanted = f"{CSV_MEMBER_PREFIX}_(1987_present)_2026_9.csv"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(wanted, FULL_HEADER + "\n2026,3,9,1,2\n")
        zf.writestr(f"{CSV_MEMBER_PREFIX}_readme.html", "<html></html>")
        zf.writestr("other_export.csv", "x\n1\n")

    assert len(zipfile.ZipFile(p).namelist()) == 3
    assert schema_probe.csv_member_name(p) == wanted


def test_the_header_read_stops_at_the_limit_rather_than_expanding_the_member(tmp_path):
    """The runaway guard, with an input that actually reaches it.

    The real CSV member is about 280 MB and its first line is a few hundred bytes, so
    every ordinary fixture leaves this loop after one read and the limit never binds.
    A publisher that ships a file with no newline in it is the case the guard exists
    for, and without an input that reaches the limit the condition is ungraded.

    The limit is an exact multiple of the read size, so the comparison lands on its
    own boundary rather than near it.
    """
    limit = schema_probe.HEADER_READ_LIMIT
    assert limit % 4096 == 0

    p = tmp_path / "runaway.zip"
    member = f"{CSV_MEMBER_PREFIX}_(1987_present)_2026_9.csv"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(member, "x" * (limit + 20_000) + "\n" + FULL_HEADER + "\n")

    columns = schema_probe.read_header(p)
    assert len(columns) == 1
    # Stopped on the limit, not on the newline and not at the end of the member.
    assert len(columns[0]) == limit


def test_a_header_shorter_than_the_limit_is_read_whole(tmp_path):
    """The other side of the guard. Without this the test above is satisfied by a
    read that always stops early, which would be a worse bug than the one it covers.
    """
    p = write_csv_zip(tmp_path / "short.zip", FULL_HEADER)
    columns = schema_probe.read_header(p)

    assert columns == FULL_HEADER.split(",")
    assert len(",".join(columns)) < schema_probe.HEADER_READ_LIMIT


def test_the_reported_first_columns_are_the_leading_six(tmp_path):
    """first_columns goes into a committed manifest, so its width is a published
    figure and gets derived rather than left to whatever the slice happens to say.
    """
    p = write_csv_zip(tmp_path / "six.zip", FULL_HEADER)
    report = schema_probe.probe(p)

    assert len(report.first_columns) == 6
    assert report.first_columns == FULL_HEADER.split(",")[:6]


def test_the_header_read_limit_is_the_value_the_measurement_was_taken_at():
    """Pins the constant by value, which catches an edit and proves nothing else.

    The test above asserts the guard binds at whatever the limit says, so it holds
    under any limit and cannot see the number itself move. That is the right shape for
    the behaviour and it leaves the published figure ungraded, because the cost of the
    probe is quoted against this number. So the number is pinned here, separately, and
    this check is a tripwire rather than evidence that 64 KB is the right choice. It
    is a cost choice. Any limit above the longest real header is correct.
    """
    assert schema_probe.HEADER_READ_LIMIT == 65536
