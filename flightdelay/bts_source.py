"""What the BTS on time performance source is, and the parts of it that bite.

One monthly archive per release, named by year and month, served over plain HTTPS with
no key. Everything here is a declared fact about the publisher rather than a guess, and
anything not checked today says so in its own comment.
"""

from __future__ import annotations

from dataclasses import dataclass

DATASET = "bts_ontime"

BASE = (
    "https://transtats.bts.gov/PREZIP/"
    "On_Time_Reporting_Carrier_On_Time_Performance_1987_present"
)

# The archive holds one CSV and a readme. The CSV name carries the month, the readme
# does not, so a reader keyed on the readme name collides across months.
CSV_MEMBER_PREFIX = "On_Time_Reporting_Carrier_On_Time_Performance"

# Columns the later layers depend on existing. Checked against the landed header rather
# than assumed, because a renamed field upstream is the failure this project is built to
# make visible.
REQUIRED_COLUMNS = (
    "FlightDate",
    "Tail_Number",
    "Origin",
    "Dest",
    "CRSDepTime",
    "DepTime",
    "CRSArrTime",
    "ArrTime",
    "DepDelay",
    "ArrDelay",
    "LateAircraftDelay",
    "Cancelled",
    "Diverted",
)

# The column that carries part of the answer key. The carrier reports how many minutes
# of a delay it attributes to a late inbound aircraft, so the propagation logic later
# gets graded against a figure this project did not compute.
GRADING_COLUMN = "LateAircraftDelay"


@dataclass(frozen=True)
class Month:
    year: int
    month: int

    @property
    def url(self) -> str:
        return f"{BASE}_{self.year}_{self.month}.zip"

    @property
    def filename(self) -> str:
        return f"{self.year}_{self.month}.zip"

    def __str__(self) -> str:
        return f"{self.year}-{self.month:02d}"


def months_back(year: int, month: int, count: int) -> list[Month]:
    """The count months ending at the given one, oldest first."""
    if count < 1:
        raise ValueError("count must be at least 1")
    out = []
    y, m = year, month
    for _ in range(count):
        out.append(Month(y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(out))
