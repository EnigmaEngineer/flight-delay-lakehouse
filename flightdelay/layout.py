"""Choosing between Hive partitioning and liquid clustering, as a file skipping model.

Both layouts do the same job by different means. They decide which rows share a file,
and a query reads a file or skips it. Partitioning puts every row with the same
partition value in its own directory, so a predicate on that column reads only the
directories it names and skips the rest without opening anything. Liquid clustering
leaves one directory and orders rows so that rows with nearby key values land in the
same file, so a predicate is answered by comparing it against each file's recorded
minimum and maximum.

WHAT THIS MODULE IS NOT. There is no Databricks here and no Delta either, so nothing
below ran on a real table and no figure it produces is a Databricks measurement. It is
a model over the real gold rows, and the thing it models is which files a predicate
touches. That part is arithmetic on real data and does not need an engine. What it
cannot tell you is wall time, because that depends on cluster size, cache state and
the cost of opening a file, none of which exist here.

TWO WAYS THE MODEL FAVOURS CLUSTERING AND BOTH ARE WORTH KNOWING BEFORE READING A
NUMBER OUT OF IT.

First, clustering is modelled as a sort on the key tuple. Liquid clustering does not
sort. It uses a space filling curve over the key columns, which gives up some locality
on the first key to get locality on the second. So a sort is the best case for the
first key and this model reports a skip rate for it that a real table will not reach.
On the second key the model is pessimistic for the same reason.

Second, the model assumes every file carries usable minimum and maximum statistics.
Delta collects them for the first 32 columns of a table by default, which the gold fact
satisfies at 17 columns, so for this table the assumption holds. On a wider table it
would not.

The honest use of this module is comparing the two layouts against each other on the
same rows and the same predicates. Reading an absolute skip rate out of it and
publishing that as the speedup is the thing it should not be used for.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Predicate:
    """A filter on one column, as the range of values it accepts.

    Range form rather than an operator, because every operator a skip can use reduces
    to one. Equality is a range of width zero and an open ended comparison is a range
    with one side missing. A predicate no file can satisfy is a caller error and not
    something to model.
    """

    column: str
    low: object = None
    high: object = None

    def accepts(self, value) -> bool:
        if self.low is not None and value < self.low:
            return False
        if self.high is not None and value > self.high:
            return False
        return True

    def overlaps(self, lo, hi) -> bool:
        """Whether a file spanning lo to hi could hold a row this predicate accepts.

        This is the skip decision and it is deliberately one sided. A file can overlap
        the range and still hold no matching row, and that file is read and discarded.
        A file that does not overlap cannot hold one and is skipped. Statistics never
        produce a false skip, only a false read.
        """
        if self.low is not None and hi < self.low:
            return False
        if self.high is not None and lo > self.high:
            return False
        return True


@dataclass
class FileStats:
    """One data file: how many rows it holds and the span of each column in it."""

    rows: int = 0
    spans: dict = field(default_factory=dict)
    partition: tuple = ()

    def observe(self, row: dict) -> None:
        self.rows += 1
        for column, value in row.items():
            if value is None or value == "":
                # A null carries no information for a range skip and Delta records it
                # as a null count rather than widening the span. Skipping it here keeps
                # an empty arr_delay_minutes from making every file span everything.
                continue
            span = self.spans.get(column)
            if span is None:
                self.spans[column] = [value, value]
            else:
                if value < span[0]:
                    span[0] = value
                if value > span[1]:
                    span[1] = value


def partitioned(rows, partition_column: str, rows_per_file: int) -> list:
    """Files under Hive partitioning on one column.

    Rows are grouped by the partition value and each group is cut into files. This is
    the shape that produces the small file problem: a partition holding fewer rows than
    a file still gets a file, so the file count has a floor equal to the number of
    distinct values whatever the row count is.
    """
    if rows_per_file < 1:
        raise ValueError("rows_per_file must be at least 1")
    groups = {}
    for row in rows:
        groups.setdefault(row[partition_column], []).append(row)

    files = []
    for value in sorted(groups):
        group = groups[value]
        for start in range(0, len(group), rows_per_file):
            stats = FileStats(partition=(partition_column, value))
            for row in group[start : start + rows_per_file]:
                stats.observe(row)
            files.append(stats)
    return files


def clustered(rows, cluster_columns, rows_per_file: int) -> list:
    """Files under liquid clustering, modelled as a sort on the key tuple.

    See the module docstring on why a sort is not a space filling curve. The sort is
    stable on the tuple in the order given, so the first column gets the strongest
    locality, which is the direction the model is wrong in.
    """
    if rows_per_file < 1:
        raise ValueError("rows_per_file must be at least 1")
    if not cluster_columns:
        raise ValueError("clustering needs at least one column")
    ordered = sorted(rows, key=lambda row: tuple(row[c] for c in cluster_columns))
    files = []
    for start in range(0, len(ordered), rows_per_file):
        stats = FileStats()
        for row in ordered[start : start + rows_per_file]:
            stats.observe(row)
        files.append(stats)
    return files


def opens(stats: FileStats, predicate: Predicate) -> bool:
    """Whether a predicate has to open one file.

    A partitioned file whose partition column is the predicate's column is decided by
    the directory name and never opened. Everything else is decided by the span. A file
    carrying no span for the column is read, because an absent statistic is not
    evidence of absence and treating it as one is a false skip.
    """
    if stats.partition and stats.partition[0] == predicate.column:
        return predicate.accepts(stats.partition[1])
    span = stats.spans.get(predicate.column)
    return span is None or predicate.overlaps(span[0], span[1])


def files_read(files, predicate: Predicate) -> int:
    return sum(1 for stats in files if opens(stats, predicate))


def rows_matching(rows, predicate: Predicate) -> int:
    return sum(1 for row in rows if predicate.accepts(row[predicate.column]))


@dataclass(frozen=True)
class Comparison:
    """One predicate measured against one layout."""

    predicate: str
    files_total: int
    files_opened: int
    rows_matched: int
    rows_scanned: int

    @property
    def skip_rate(self) -> float:
        if not self.files_total:
            return 0.0
        return 1.0 - (self.files_opened / self.files_total)

    @property
    def wasted_row_ratio(self) -> float:
        """Rows opened for every row the predicate wanted.

        The number that says whether a layout is actually helping. A skip rate counts
        files and a file is not a unit of work when the files are different sizes,
        which under partitioning they always are.
        """
        if not self.rows_matched:
            return float("inf")
        return self.rows_scanned / self.rows_matched


def compare(rows, files, predicate: Predicate, label: str) -> Comparison:
    opened = [stats for stats in files if opens(stats, predicate)]
    return Comparison(
        predicate=label,
        files_total=len(files),
        files_opened=len(opened),
        rows_matched=rows_matching(rows, predicate),
        rows_scanned=sum(stats.rows for stats in opened),
    )
