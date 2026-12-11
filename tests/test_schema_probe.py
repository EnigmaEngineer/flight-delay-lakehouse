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
