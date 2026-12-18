"""Turning a batch of silver rows into the star schema's rows, and writing them out.

Column order comes from flightdelay.star and never from a literal in this file. A row
built here with its fields in a different order than the header would produce a CSV that
loads without complaint and means something else, which is the kind of defect no test
catches unless the two sides share one definition.

CSV rather than Delta. There is no Spark and no deltalake package on this host, and the
2026-12-12 note about the silver layer writing nothing is what this layer fixes. A
local CSV under the gold container has the same column names and the same grain as the
Delta table the DDL creates, so what is being deferred is the file format and not the
model. The README says that in those words.
"""

from __future__ import annotations

import csv
import datetime as dt
from pathlib import Path

from . import star
from .star import UNKNOWN_KEY


class DuplicateKey(Exception):
    """Two rows carried the same primary key, so the declared grain is wrong."""


def _date_key(date: dt.date) -> int:
    return date.year * 10000 + date.month * 100 + date.day


def dim_date_rows(dates) -> list:
    rows = []
    for date in sorted(set(dates)):
        rows.append(
            {
                "date_key": _date_key(date),
                "full_date": date.isoformat(),
                "year": date.year,
                "month": date.month,
                "day_of_week": date.isoweekday(),
                "is_weekend": date.isoweekday() >= 6,
            }
        )
    return rows


def dim_airport_rows(offsets: dict, anchor: str) -> list:
    """One row per airport, carrying the offset this project solved for it.

    `offset_source` separates the anchor from everything else because the anchor is the
    one offset in the project that nothing grades. Every other airport was reached from
    it through the route graph, so a reader can see which single number the other 352
    depend on.
    """
    rows = []
    for key, code in enumerate(sorted(offsets), start=1):
        rows.append(
            {
                "airport_key": key,
                "iata_code": code,
                "utc_offset_minutes": offsets[code],
                "offset_source": "anchor" if code == anchor else "solved",
            }
        )
    return rows


def dim_carrier_rows(carriers) -> list:
    return [
        {"carrier_key": key, "iata_code": code}
        for key, code in enumerate(sorted(set(carriers)), start=1)
    ]


def dim_aircraft_rows() -> list:
    """The unknown member and nothing else.

    When a registry source arrives this function grows real rows and the fact's
    aircraft_key starts resolving to them. Nothing else in the model changes, which is
    the reason the dimension is here at all rather than omitted.
    """
    return [
        {
            "aircraft_key": UNKNOWN_KEY,
            "tail_number": "",
            "manufacturer": "",
            "model": "",
            "year_built": "",
        }
    ]


class UnresolvedKey(Exception):
    """A fact row referenced a dimension member that is not in the dimension."""


def key_lookups(airport_rows, carrier_rows) -> tuple:
    airports = {row["iata_code"]: row["airport_key"] for row in airport_rows}
    carriers = {row["iata_code"]: row["carrier_key"] for row in carrier_rows}
    return airports, carriers


def _resolve(lookup: dict, code: str, dimension: str) -> int:
    """A dimension key or an exception, never a sentinel.

    Both of these dimensions are built from the same batch of silver rows the facts
    come from, and silver already quarantines a flight whose origin or destination has
    no solved offset. So a miss here cannot be a gap in the source. It can only be the
    dimensions and the facts having been built from two different batches, which is a
    wiring fault and the reason to stop.

    This used to be a .get with UNKNOWN_KEY as the default. That is a resolution step
    free to choose its own answer, and the 2026-12-12 note says such a step absorbs the
    error a later check was meant to catch. It would have turned that wiring fault into
    563,591 rows pointing at the unknown member with nothing counting how many.

    UNKNOWN_KEY stays where the gap is real, which today is the aircraft dimension.
    """
    try:
        return lookup[code]
    except KeyError:
        raise UnresolvedKey(
            f"{code!r} is not in {dimension}. The dimensions and the facts were built "
            f"from different batches."
        ) from None


def fact_rows(links, flights_by_leg_id: dict, airports: dict, carriers: dict) -> list:
    """One fact row per link, which is one row per leg.

    A link whose leg is not in `flights_by_leg_id` means the leg id function and the
    batch disagree, so it raises rather than writing a row with empty measures.
    """
    rows = []
    for link in links:
        flight = flights_by_leg_id.get(link.leg.leg_id)
        if flight is None:
            raise KeyError(f"no silver flight for leg {link.leg.leg_id}")
        rows.append(
            {
                "leg_id": link.leg.leg_id,
                "date_key": _date_key(flight.flight_date),
                "origin_airport_key": _resolve(airports, flight.origin, "dim_airport"),
                "dest_airport_key": _resolve(airports, flight.dest, "dim_airport"),
                "carrier_key": _resolve(carriers, flight.carrier, "dim_carrier"),
                # Every row, today. The registry has no route into this build. When it
                # gets one this is a lookup on the tail number and nothing else moves.
                "aircraft_key": UNKNOWN_KEY,
                "tail_number": flight.tail_number,
                "sched_dep_utc": flight.sched_dep_utc.isoformat(),
                "dep_utc": flight.dep_utc.isoformat(),
                "arr_utc": flight.arr_utc.isoformat(),
                "block_minutes": flight.block_minutes,
                "dep_delay_minutes": flight.dep_delay_minutes,
                "arr_delay_minutes": "" if flight.arr_delay_minutes is None else flight.arr_delay_minutes,
                "late_aircraft_minutes": "" if flight.late_aircraft_minutes is None else flight.late_aircraft_minutes,
                # Every inbound, not only the usable ones. gold.Link keeps an unusable
                # previous leg deliberately, because it is the only evidence the chain
                # has a hole, and blanking it here threw that away on 6,904 rows of the
                # September month. inbound_status is what says whether the
                # attribution may work through it.
                "inbound_leg_id": link.inbound.leg_id if link.inbound else "",
                "inbound_status": link.status,
                "ground_minutes": "" if link.ground_minutes is None else link.ground_minutes,
            }
        )
    return rows


def write_table(root: Path, table: star.Table, rows) -> Path:
    """Write one table and refuse a duplicate primary key.

    The duplicate check is here rather than in a test because a wrong grain is not a
    thing to discover later from a row count. It is the reason to stop the build.
    """
    seen = set()
    for row in rows:
        key = row[table.primary_key]
        if key in seen:
            raise DuplicateKey(
                f"{table.name} has two rows keyed {key!r}. "
                f"The declared grain is: {table.grain}"
            )
        seen.add(key)

    out = Path(root) / table.name / f"{table.name}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(table.column_names))
        writer.writeheader()
        for row in rows:
            writer.writerow(row)
    return out


#: The quarantine table's columns. Not part of the star schema, because a quarantined
#: row never reached silver and has no surrogate keys. It carries enough of the leg to
#: be joined back to the bronze file by hand.
QUARANTINE_COLUMNS = (
    "code",
    "reason",
    "flight_date",
    "carrier",
    "flight_number",
    "tail_number",
    "origin",
    "dest",
)


def write_quarantine(root: Path, held) -> Path:
    """Write the held rows under the quarantine container.

    config/containers.json has declared a quarantine container since the first commit and
    the Terraform creates an external location for it. Until 2026-12-18 nothing wrote to
    it. The pipeline counted the reasons and dropped the rows, so the measurement record
    carried a number with nothing behind it and the container was empty.

    That is the gap this fixes. A count of 6,675 held rows is a claim. The rows are the
    evidence for it and somebody reading the quarantine table can ask why a particular
    leg is in there, which is the whole reason a quarantine exists rather than a filter.

    No duplicate key check, unlike write_table. A quarantined row has no primary key by
    construction, and two legs of a through flight on one day genuinely share the
    carrier and the flight number and the date.
    """
    out = Path(root) / "flight_leg" / "flight_leg.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(QUARANTINE_COLUMNS))
        writer.writeheader()
        for row in held:
            writer.writerow({name: getattr(row, name) for name in QUARANTINE_COLUMNS})
    return out
