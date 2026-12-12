"""Grades the month arithmetic, which decides what gets landed at all.

Nothing covered this module until the bronze layer started importing it, and a
mutation pass over it survived at seven sites out of nine. The year rollover in
months_back is the part worth getting right, because the feed runs about three months
behind the calendar and a backfill in January asks for December of the year before.
"""

import pytest

from flightdelay.bts_source import (
    CSV_MEMBER_PREFIX,
    GRADING_COLUMN,
    REQUIRED_COLUMNS,
    Month,
    months_back,
)


def test_one_month_back_is_the_month_itself():
    assert months_back(2026, 9, 1) == [Month(2026, 9)]


def test_three_months_come_back_oldest_first():
    # The order is load bearing. A backfill that lands newest first leaves the oldest
    # month missing if it stops partway, and the oldest is the one a reader checks.
    assert months_back(2026, 9, 3) == [Month(2026, 7), Month(2026, 8), Month(2026, 9)]


def test_the_year_rolls_over_backwards():
    assert months_back(2026, 2, 3) == [Month(2025, 12), Month(2026, 1), Month(2026, 2)]


def test_january_steps_into_the_previous_december():
    assert months_back(2026, 1, 2) == [Month(2025, 12), Month(2026, 1)]


def test_twelve_months_back_from_january_reaches_the_february_before():
    got = months_back(2026, 1, 12)
    assert got[0] == Month(2025, 2)
    assert got[-1] == Month(2026, 1)
    assert len(got) == 12


def test_thirteen_months_back_crosses_a_whole_year():
    got = months_back(2026, 1, 13)
    assert got[0] == Month(2025, 1)
    assert len(got) == 13
    assert len({(m.year, m.month) for m in got}) == 13


def test_every_month_in_a_run_is_distinct_and_consecutive():
    got = months_back(2026, 3, 18)
    ordinals = [m.year * 12 + m.month for m in got]
    assert ordinals == list(range(ordinals[0], ordinals[0] + 18))


@pytest.mark.parametrize("count", [0, -1, -12])
def test_a_count_below_one_refuses(count):
    with pytest.raises(ValueError):
        months_back(2026, 9, count)


def test_the_url_carries_the_month_unpadded_the_way_the_publisher_does():
    # The archive name is 2026_9 and not 2026_09. A zero padded month answers 404.
    assert Month(2026, 9).url.endswith("_2026_9.zip")
    assert Month(2026, 12).url.endswith("_2026_12.zip")


def test_the_filename_matches_the_tail_of_the_url():
    month = Month(2026, 9)
    assert month.url.endswith(month.filename)


def test_the_printed_form_is_zero_padded_even_though_the_url_is_not():
    # Two spellings of one month, on purpose. The padded one sorts and the unpadded one
    # is what the publisher answers to.
    assert str(Month(2026, 9)) == "2026-09"
    assert "2026_9" in Month(2026, 9).filename


def test_a_month_is_hashable_and_comparable_by_value():
    assert Month(2026, 9) == Month(2026, 9)
    assert len({Month(2026, 9), Month(2026, 9), Month(2026, 8)}) == 2


def test_the_grading_column_is_in_the_required_set():
    # Losing it would quietly remove the only independent answer key this project has,
    # so it has to be a column the landing refuses to be without.
    assert GRADING_COLUMN in REQUIRED_COLUMNS


def test_the_csv_member_prefix_matches_the_real_member_name():
    from conftest import feed_header  # noqa: F401

    assert CSV_MEMBER_PREFIX.startswith("On_Time_Reporting_Carrier")
    assert not CSV_MEMBER_PREFIX.endswith(".csv")
