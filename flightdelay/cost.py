"""What one load costs, and what a backfill multiplies it by.

This was asked for as "Databricks units per load and backfill". Writing it honestly
turned out to be mostly about what cannot be said.

Every compute surface this bundle declares is serverless. There is no node type and no
worker count anywhere in databricks.yml, by a decision recorded in the file itself: a
node type chosen before anything has measured a load is a cost decision made on nothing.
Serverless is billed on DBUs consumed, and DBUs consumed is a rate times a duration.
Nothing in this project has ever run on Databricks, so the duration is unknown and no
amount of arithmetic here will produce it.

So this module does three things and refuses to do a fourth.

1. It enumerates the billable surfaces from the bundle itself, so the list is derived
   rather than remembered.
2. It measures the work one load carries, from the files on this disk. Rows and bytes
   per layer are real and they are the only part of a cost estimate that is.
3. It turns a rate and a duration into units, and multiplies a load into a backfill.
   The backfill multiple is exact arithmetic over the months the feed has published.
4. It refuses to quote anything when the rate or the duration is missing, and the
   repository commits neither. A DBU rate is a published vendor figure that nobody has
   checked from here, and inventing one would put a number in a README that reads as
   measured and is not.

The honest output of this file is a bill with its arithmetic finished and two inputs
left blank, plus the exact statement of what a reader has to supply to fill them.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

#: The feed publishes monthly and this project has landed three. A backfill is counted
#: in months because a load is one month, which is what the gold job's schedule says.
LANDED_MONTHS = 3


class CannotQuote(Exception):
    """A unit figure was asked for without a rate or without a duration."""


@dataclass(frozen=True)
class Surface:
    """One thing in the bundle that consumes DBUs when it runs."""

    key: str
    kind: str
    billing: str
    runs_per_load: int
    #: Why this surface runs as often as it does. A count with no reason behind it is
    #: the part of a cost model that goes wrong first.
    because: str


@dataclass(frozen=True)
class LayerWork:
    layer: str
    rows: int
    bytes_on_disk: int


@dataclass(frozen=True)
class Quote:
    """Units for one load, and for a backfill of several.

    measured is False on every instance this repository can produce. It is a field
    rather than a docstring note because a caller writing a README ought to have to
    read it.
    """

    dbu_per_hour: float
    hours_per_load: float
    months: int
    measured: bool = False
    basis: tuple[str, ...] = field(default_factory=tuple)

    @property
    def units_per_load(self) -> float:
        return round(self.dbu_per_hour * self.hours_per_load, 3)

    @property
    def units_for_backfill(self) -> float:
        return round(self.units_per_load * self.months, 3)


def surfaces_from_bundle(bundle: dict) -> list[Surface]:
    """Read the billable surfaces out of the parsed bundle.

    Derived rather than listed, so a task added to the bundle shows up here without
    anybody remembering to add it. The counts are per load, where a load is one month.
    """
    out: list[Surface] = []
    resources = bundle.get("resources", {}) or {}

    for name, pipeline in (resources.get("pipelines", {}) or {}).items():
        serverless = bool(pipeline.get("serverless"))
        continuous = bool(pipeline.get("continuous"))
        out.append(
            Surface(
                key=name,
                kind="pipeline",
                billing="serverless pipeline DBU" if serverless else "classic pipeline DBU",
                runs_per_load=1,
                because=(
                    "triggered once per load, because continuous is false"
                    if not continuous
                    else "runs without stopping, so a load is not the billing unit"
                ),
            )
        )

    for name, job in (resources.get("jobs", {}) or {}).items():
        scheduled = "schedule" in job
        for task in job.get("tasks", []) or []:
            if "pipeline_task" in task:
                # Already counted as the pipeline above. Counting the task as well
                # would bill the same compute twice, which is the easiest mistake to
                # make here and the hardest to see in a total.
                continue
            out.append(
                Surface(
                    key=f"{name}.{task['task_key']}",
                    kind="job task",
                    billing="serverless job DBU"
                    if "environment_key" in task
                    else "classic job compute DBU",
                    runs_per_load=1 if scheduled else 0,
                    because=(
                        "runs on the monthly schedule"
                        if scheduled
                        else "no schedule, so it costs nothing until a person runs it"
                    ),
                )
            )
    return out


@lru_cache(maxsize=64)
def _count_rows(path_str: str, size: int, mtime_ns: int) -> int:
    """Rows in a CSV, counted with the csv module and memoised on the file's identity.

    csv.reader rather than counting newlines, because a quoted field is allowed to
    contain one and a newline count would then be wrong in the direction that inflates
    a published row count.

    The size and mtime are in the cache key and not decoration. The newest bronze month
    is 258 MB and the gold fact is 88 MB, and counting all four layers took about 12
    seconds of a test run that was otherwise 2. If either file changes, the key changes
    with it and the count is taken again, so this cannot serve a stale answer.
    """
    with Path(path_str).open(newline="", encoding="utf-8") as fh:
        return sum(1 for _ in csv.reader(fh))


def _rows_and_bytes(path: Path) -> tuple[int, int]:
    """Row count without the header, and bytes on disk."""
    stat = path.stat()
    rows = _count_rows(str(path), stat.st_size, stat.st_mtime_ns)
    return max(rows - 1, 0), stat.st_size


def work_per_load(root: Path | None = None) -> list[LayerWork]:
    """What one month actually carries, from the files on this disk.

    This is the only part of the estimate that is measured. It says nothing about
    duration, because bytes do not imply seconds on a platform nobody has run.
    """
    root = root or (REPO / "landing")
    out: list[LayerWork] = []

    bronze = sorted(root.glob("bronze/bts_ontime/year=*/month=*/*.csv"))
    if bronze:
        newest = bronze[-1]
        rows, size = _rows_and_bytes(newest)
        out.append(LayerWork("bronze, newest month", rows, size))

    fact = root / "gold" / "fact_flight_leg" / "fact_flight_leg.csv"
    if fact.is_file():
        rows, size = _rows_and_bytes(fact)
        out.append(LayerWork("gold fact", rows, size))

    quarantine = root / "quarantine" / "flight_leg" / "flight_leg.csv"
    if quarantine.is_file():
        rows, size = _rows_and_bytes(quarantine)
        out.append(LayerWork("quarantine", rows, size))

    dims = sorted((root / "gold").glob("dim_*/*.csv"))
    if dims:
        rows = 0
        size = 0
        for d in dims:
            r, s = _rows_and_bytes(d)
            rows += r
            size += s
        out.append(LayerWork(f"gold dimensions, {len(dims)} tables", rows, size))

    return out


def quote(dbu_per_hour: float | None, hours_per_load: float | None,
          months: int = LANDED_MONTHS, basis: tuple[str, ...] = ()) -> Quote:
    """Units per load and for a backfill, from a rate and a duration.

    Both inputs are required and neither is committed anywhere in this repository.
    Passing None raises rather than defaulting, because a default here becomes a
    figure in a document and a figure in a document reads as a measurement.
    """
    if dbu_per_hour is None:
        raise CannotQuote(
            "no DBU rate. It is a published vendor figure per compute type and nothing "
            "here has checked one. Supply it from the Databricks pricing page for the "
            "workspace's region and tier."
        )
    if hours_per_load is None:
        raise CannotQuote(
            "no duration. Serverless bills on time consumed and this project has never "
            "run on Databricks, so there is no duration to use. Run one load and read it "
            "off the job run."
        )
    if dbu_per_hour <= 0 or hours_per_load <= 0:
        raise CannotQuote(f"a rate and a duration are both positive, got {dbu_per_hour} and {hours_per_load}")
    if months < 1:
        raise CannotQuote(f"a backfill covers at least one month, got {months}")
    # measured is left at its default on purpose. Passing it here as well put the
    # claim in two places, and the one in the dataclass was then ungraded: a control
    # that flipped the default to True on 2026-12-20 broke nothing.
    return Quote(
        dbu_per_hour=dbu_per_hour,
        hours_per_load=hours_per_load,
        months=months,
        basis=basis,
    )


def backfill_multiple(months: int = LANDED_MONTHS) -> int:
    """How many loads a backfill of this many months is.

    The one exact figure in the file. The gold job builds one month per run and the
    feed publishes one month at a time, so a backfill of n months is n loads. It is a
    function rather than a constant because the month count is the thing that changes.
    """
    if months < 1:
        raise CannotQuote(f"a backfill covers at least one month, got {months}")
    return months
