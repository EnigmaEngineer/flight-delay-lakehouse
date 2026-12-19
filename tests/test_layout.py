"""Grading the file skipping model.

The measurement this supports found that the gold fact is one file at the real target
size, so every clustered arm reported identical numbers to an unpartitioned table. That
result is only worth anything if the model can show skipping when skipping is there, so
several of these checks exist to prove the model is not simply reporting no skip
everywhere.
"""

from __future__ import annotations

import random

import pytest

from flightdelay import layout
from flightdelay.layout import Predicate


def rows_over(days, per_day=10, carriers=("AA", "DL")):
    """Fixture rows, deliberately not in date order.

    They used to be built day by day and so arrived sorted. Every clustering check
    below passed against a `clustered` that did not sort at all, because the sort had
    nothing to do on already sorted input. Found by removing the sort and watching
    fourteen checks stay green. The shuffle is seeded so a failure is reproducible.
    """
    rows = []
    for day in days:
        for n in range(per_day):
            rows.append(
                {
                    "date_key": day,
                    "carrier": carriers[n % len(carriers)],
                    "block_minutes": 60 + n,
                }
            )
    random.Random(20261219).shuffle(rows)
    return rows


def test_a_predicate_outside_a_span_skips_the_file():
    stats = layout.FileStats()
    for row in rows_over([20260901]):
        stats.observe(row)
    assert not layout.opens(stats, Predicate("date_key", 20260902, 20260902))
    assert layout.opens(stats, Predicate("date_key", 20260901, 20260901))


def test_a_file_with_no_span_for_the_column_is_read_rather_than_skipped():
    """An absent statistic is not evidence of absence.

    Treating a missing span as a skip is the only way this model can produce a wrong
    answer rather than a slow one, so it is checked directly.
    """
    stats = layout.FileStats()
    stats.observe({"date_key": 20260901})
    assert layout.opens(stats, Predicate("carrier", "AA", "AA"))


def test_a_null_does_not_widen_a_span():
    stats = layout.FileStats()
    stats.observe({"arr_delay_minutes": 5})
    stats.observe({"arr_delay_minutes": ""})
    stats.observe({"arr_delay_minutes": None})
    assert stats.spans["arr_delay_minutes"] == [5, 5]


def test_partitioning_puts_every_distinct_value_in_its_own_file_at_least():
    """The small file floor, which is the cost of partitioning on a wide column."""
    rows = rows_over([20260901, 20260902, 20260903], per_day=1)
    files = layout.partitioned(rows, "date_key", rows_per_file=1000)
    assert len(files) == 3
    assert all(f.rows == 1 for f in files)


def test_a_partition_predicate_is_answered_without_opening_a_file():
    rows = rows_over(range(20260901, 20260931))
    files = layout.partitioned(rows, "date_key", rows_per_file=1000)
    assert layout.files_read(files, Predicate("date_key", 20260915, 20260915)) == 1


def test_a_partition_is_decided_from_the_path_and_not_from_a_statistic():
    """What the partition branch in `opens` is actually for.

    The check above passes with that branch deleted, because a partitioned file also
    carries a span for its partition column and the span gives the same answer. So the
    branch is not graded by it. This one hands it a file with a partition and no
    statistics at all, which is how a real engine sees a directory: the value is in the
    path and the footer is never opened.
    """
    named = layout.FileStats(rows=10, partition=("date_key", 20260915))
    assert not named.spans
    assert layout.opens(named, Predicate("date_key", 20260915, 20260915))
    assert not layout.opens(named, Predicate("date_key", 20260916, 20260916))


def test_partitioning_does_not_help_a_predicate_on_another_column():
    """The control that makes the date partition result mean something.

    A layout reported as skipping on a column it does not partition on would mean the
    model is skipping on row order rather than on the key, and every figure in the
    record would be wrong.
    """
    rows = rows_over(range(20260901, 20260931))
    files = layout.partitioned(rows, "date_key", rows_per_file=1000)
    assert layout.files_read(files, Predicate("carrier", "AA", "AA")) == len(files)


def test_clustering_skips_once_there_is_more_than_one_file():
    """The check the one file finding rests on.

    If this fails the measurement's claim that clustering skipped nothing is a bug in
    the model rather than a fact about the data.
    """
    rows = rows_over(range(20260901, 20260931), per_day=10)
    files = layout.clustered(rows, ("date_key",), rows_per_file=10)
    assert len(files) > 1
    assert layout.files_read(files, Predicate("date_key", 20260915, 20260915)) < len(files)


def test_clustering_into_one_file_can_skip_nothing():
    """Stated as a check because it is the measurement's whole finding."""
    rows = rows_over(range(20260901, 20260931))
    files = layout.clustered(rows, ("date_key",), rows_per_file=10_000)
    assert len(files) == 1
    assert layout.files_read(files, Predicate("date_key", 20260915, 20260915)) == 1


def test_clustering_on_the_second_key_is_weaker_than_on_the_first():
    """The property that makes the key order a decision rather than a list.

    A sort gives the first column contiguous runs and leaves the second scattered
    inside them. Liquid clustering trades some of the first for the second, so a real
    table sits between these two numbers and not at either end.
    """
    rows = rows_over(range(20260901, 20260931), per_day=20)
    files = layout.clustered(rows, ("date_key", "carrier"), rows_per_file=20)
    on_first = layout.files_read(files, Predicate("date_key", 20260915, 20260915))
    on_second = layout.files_read(files, Predicate("carrier", "AA", "AA"))
    assert on_first < on_second


def test_rows_read_per_row_wanted_counts_rows_and_not_files():
    """Two files of very different size are not two units of work.

    Under partitioning the files are always different sizes, so a skip rate over files
    overstates what was saved. This is why the record publishes both.
    """
    comparison = layout.Comparison(
        predicate="x", files_total=10, files_opened=1, rows_matched=10, rows_scanned=100
    )
    assert comparison.skip_rate == 0.9
    assert comparison.wasted_row_ratio == 10.0


def test_a_predicate_matching_nothing_reports_an_infinite_ratio_rather_than_dividing_by_zero():
    comparison = layout.Comparison(
        predicate="x", files_total=1, files_opened=1, rows_matched=0, rows_scanned=100
    )
    assert comparison.wasted_row_ratio == float("inf")


def test_an_open_ended_predicate_skips_on_one_side_only():
    stats = layout.FileStats()
    for row in rows_over([20260901]):
        stats.observe(row)
    assert layout.opens(stats, Predicate("date_key", low=20260801))
    assert not layout.opens(stats, Predicate("date_key", low=20260902))
    assert layout.opens(stats, Predicate("date_key", high=20260902))


def test_a_zero_row_file_target_is_refused():
    with pytest.raises(ValueError):
        layout.partitioned(rows_over([20260901]), "date_key", rows_per_file=0)
    with pytest.raises(ValueError):
        layout.clustered(rows_over([20260901]), ("date_key",), rows_per_file=0)


def test_clustering_with_no_columns_is_refused():
    with pytest.raises(ValueError):
        layout.clustered(rows_over([20260901]), (), rows_per_file=10)


# Everything below was written after a mutation pass over flightdelay/layout.py came
# back 44 of 56. Twelve survivors, and three of them sat on the arithmetic every figure
# in measurements/layout-2026-12-19.json passes through. Each check names the mutation
# it exists to kill, because a check written to kill a specific mutant is easier to
# keep honest than one written to improve a score.


def test_a_span_is_the_minimum_and_the_maximum_and_not_two_copies_of_one():
    """Kills `span[0]` becoming `span[1]` in the comparison, and both comparisons
    loosening.

    The span is the whole skip decision. Every figure in the layout record is downstream
    of it and nothing was asserting its contents directly, only the file counts it
    produces, which are insensitive to a min that is really a max. Rows arrive out of
    order on purpose, because in order the two indices agree and the mutation hides.
    """
    stats = layout.FileStats()
    for value in (50, 10, 90, 30):
        stats.observe({"block_minutes": value})
    assert stats.spans["block_minutes"] == [10, 90]


def test_a_repeated_value_does_not_move_a_span():
    """Written to kill the two span comparisons loosening to `<=` and `>=`. It does not,
    and it cannot, which is worth stating rather than quietly deleting.

    Those two mutants are equivalent. `if value < span[0]: span[0] = value` and the same
    line with `<=` differ only when `value` equals `span[0]`, and in that case the
    loosened form assigns the value it already holds. The output is identical for every
    input, so no check can separate them and the 54 of 56 on this module is 54 of 54
    gradeable sites.

    Kept because it pins the span contents against a reordering, which is a different
    defect and one a test can see.
    """
    stats = layout.FileStats()
    for value in (7, 7, 7):
        stats.observe({"x": value})
    assert stats.spans["x"] == [7, 7]


def test_a_predicate_bounded_only_above_skips_a_file_that_starts_past_it():
    """Kills the `return False` in the upper branch of `overlaps` becoming `return True`.

    The lower branch was covered and the upper one was not. A predicate with only a
    high bound is how a backfill asks for everything before a date, so this is not a
    shape nobody runs.
    """
    stats = layout.FileStats()
    stats.observe({"date_key": 20260920})
    stats.observe({"date_key": 20260925})
    assert not layout.opens(stats, Predicate("date_key", high=20260910))
    assert layout.opens(stats, Predicate("date_key", high=20260922))


def test_every_row_lands_in_exactly_one_file_under_both_layouts():
    """Kills `range(0, ...)` becoming `range(1, ...)` in both layout functions.

    That mutation drops the first row of every file and survived the whole suite. The
    record publishes rows_scanned, so a layout quietly losing rows changes a published
    number rather than failing anything.
    """
    rows = rows_over(range(20260901, 20260911), per_day=7)
    for files in (
        layout.partitioned(rows, "date_key", rows_per_file=3),
        layout.clustered(rows, ("date_key", "carrier"), rows_per_file=3),
    ):
        assert sum(f.rows for f in files) == len(rows)


def test_rows_matching_counts_each_matching_row_once():
    """Kills `sum(1 for ...)` becoming `sum(2 for ...)`.

    rows_matching is the denominator of rows_read_per_row_wanted, which is the figure
    the layout record leads with, and nothing exercised it. The Comparison check above
    builds the dataclass by hand and so never reaches this function.
    """
    rows = rows_over([20260901, 20260902], per_day=5)
    assert layout.rows_matching(rows, Predicate("date_key", 20260901, 20260901)) == 5
    assert layout.rows_matching(rows, Predicate("date_key", 20260901, 20260902)) == 10
    assert layout.rows_matching(rows, Predicate("date_key", 20260903, 20260903)) == 0


def test_one_row_per_file_is_allowed_and_one_is_the_boundary():
    """Kills `rows_per_file < 1` becoming `< 2` or `<= 1` in both layout functions.

    The guard was only ever handed 0. A guard that also refuses 1 would refuse the
    smallest file size the sweep could ask for, and the sweep is what the clustering
    finding rests on.
    """
    rows = rows_over([20260901], per_day=4)
    assert len(layout.clustered(rows, ("date_key",), rows_per_file=1)) == 4
    assert len(layout.partitioned(rows, "date_key", rows_per_file=1)) == 4


def test_a_predicate_and_a_comparison_cannot_be_edited_after_they_are_made():
    """Kills `frozen=True` becoming `frozen=False` on both dataclasses.

    The same survivor class as the three found on 2026-12-18. Frozen is deliberate on
    both: a Predicate is reused across five layout arms in one run and a Comparison is
    the record's own row, so either one mutated in place would change arms already
    measured.
    """
    import dataclasses

    with pytest.raises(dataclasses.FrozenInstanceError):
        Predicate("date_key", 1, 2).column = "other"
    comparison = layout.Comparison("x", 1, 1, 1, 1)
    with pytest.raises(dataclasses.FrozenInstanceError):
        comparison.files_opened = 99
