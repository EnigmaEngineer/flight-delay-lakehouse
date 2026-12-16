"""The gold star schema, written once and read by both the DDL and the writer.

Two tools need these column lists. The Databricks DDL creates the Delta tables and the
local writer materialises the same tables as CSV under the gold container. On
2026-11-16 this program recorded that a namespace spread across two tools is joined by
nobody, and a hand written copy of a column list in a SQL file is exactly that shape. So
the schema is data here and both outputs are rendered from it.

Grain. One row per scheduled flight leg. That is not one row per carrier and
flight number and date, which is the natural key somebody would reach for. The gold
record carries the count of tuples where those two disagree.

The aircraft dimension is declared and almost empty. The FAA releasable aircraft
registry answers 403 to this build host and the older host answers 503, so there is no
input for it. See the README. Rather than leave the dimension out, it holds its unknown
member and every fact row points at that member, which is the standard way a star schema
carries a dimension whose source has not arrived. The gap is then visible in the data
instead of only in prose, and the attribution does not change shape when the registry
lands.
"""

from __future__ import annotations

from dataclasses import dataclass

#: Every dimension carries this key for a row whose natural key could not be resolved.
#: Negative so it cannot collide with a hash or a sequence, and the same value in every
#: dimension so a reader does not have to remember which table uses which sentinel.
UNKNOWN_KEY = -1


@dataclass(frozen=True)
class Column:
    name: str
    sql_type: str
    comment: str
    nullable: bool = True


@dataclass(frozen=True)
class Table:
    name: str
    grain: str
    columns: tuple
    primary_key: str

    @property
    def column_names(self) -> tuple:
        return tuple(col.name for col in self.columns)


DIM_DATE = Table(
    name="dim_date",
    grain="one row per calendar date present in the batch",
    primary_key="date_key",
    columns=(
        Column("date_key", "INT", "yyyymmdd as an integer, which sorts and joins", nullable=False),
        Column("full_date", "DATE", "the date itself, because date_key is not a date"),
        Column("year", "SMALLINT", "calendar year"),
        Column("month", "TINYINT", "calendar month"),
        Column("day_of_week", "TINYINT", "1 is Monday, matching isoweekday"),
        Column("is_weekend", "BOOLEAN", "Saturday or Sunday, for load profile questions"),
    ),
)

DIM_AIRPORT = Table(
    name="dim_airport",
    grain="one row per airport code appearing as an origin or a destination",
    primary_key="airport_key",
    columns=(
        Column("airport_key", "INT", "surrogate, assigned in code order", nullable=False),
        Column("iata_code", "STRING", "the code the feed uses"),
        Column(
            "utc_offset_minutes",
            "SMALLINT",
            "solved from the publisher's own schedule, not from a timezone table",
        ),
        Column(
            "offset_source",
            "STRING",
            "solved or anchor. The anchor is the one offset nothing grades",
        ),
    ),
)

DIM_CARRIER = Table(
    name="dim_carrier",
    grain="one row per reporting carrier in the batch",
    primary_key="carrier_key",
    columns=(
        Column("carrier_key", "INT", "surrogate, assigned in code order", nullable=False),
        Column("iata_code", "STRING", "Reporting_Airline as delivered"),
    ),
)

DIM_AIRCRAFT = Table(
    name="dim_aircraft",
    grain="one row per tail number, once a registry source exists",
    primary_key="aircraft_key",
    columns=(
        Column("aircraft_key", "INT", "surrogate. Only the unknown member today", nullable=False),
        Column("tail_number", "STRING", "registration as the feed reports it"),
        Column("manufacturer", "STRING", "from the FAA registry. No source, see the README"),
        Column("model", "STRING", "from the FAA registry. No source, see the README"),
        Column("year_built", "SMALLINT", "from the FAA registry. No source, see the README"),
    ),
)

FACT_FLIGHT_LEG = Table(
    name="fact_flight_leg",
    grain="one scheduled flight leg",
    primary_key="leg_id",
    columns=(
        Column(
            "leg_id",
            "STRING",
            "carrier, flight number, date and origin. See the grain note in this module",
            nullable=False,
        ),
        Column("date_key", "INT", "dim_date"),
        Column("origin_airport_key", "INT", "dim_airport"),
        Column("dest_airport_key", "INT", "dim_airport"),
        Column("carrier_key", "INT", "dim_carrier"),
        Column("aircraft_key", "INT", "dim_aircraft. Unknown on every row today"),
        Column("tail_number", "STRING", "kept on the fact as a degenerate dimension"),
        Column("sched_dep_utc", "TIMESTAMP", "scheduled departure as an instant"),
        Column("dep_utc", "TIMESTAMP", "actual departure as an instant"),
        Column("arr_utc", "TIMESTAMP", "actual arrival as an instant"),
        Column("block_minutes", "INT", "arrival instant minus departure instant"),
        Column("dep_delay_minutes", "INT", "the publisher's DepDelay"),
        Column("arr_delay_minutes", "INT", "the publisher's ArrDelay"),
        Column(
            "late_aircraft_minutes",
            "DOUBLE",
            "the carrier's own attribution. The grading reads this and the model never does",
        ),
        Column("inbound_leg_id", "STRING", "the previous leg of this aircraft. See inbound_status"),
        Column("inbound_status", "STRING", "why there is no inbound. See flightdelay.gold"),
        Column("ground_minutes", "INT", "inbound arrival to this departure. Negative when they overlap"),
    ),
)

DIMENSIONS = (DIM_DATE, DIM_AIRPORT, DIM_CARRIER, DIM_AIRCRAFT)
TABLES = DIMENSIONS + (FACT_FLIGHT_LEG,)
BY_NAME = {table.name: table for table in TABLES}


def leg_id(carrier: str, flight_number: str, flight_date, origin: str) -> str:
    """The fact's business key.

    Origin is in it because the three field tuple everybody reaches for is not unique in
    this feed. A carrier reuses a flight number across two legs of the same day, which is
    how a through flight is reported, and the count of tuples where that happens is in
    the gold record rather than asserted here.

    This is still not guaranteed unique and the writer refuses a collision rather than
    silently keeping the last row. A duplicate here means the grain is wrong and that is
    worth stopping for.
    """
    return f"{carrier}-{flight_number}-{flight_date.isoformat()}-{origin}"


def sql_string(text: str) -> str:
    """A SQL single quoted literal, with any apostrophe doubled.

    Four of these column comments contain an apostrophe and the first renderer dropped
    them into the DDL unescaped, which closes the literal early and leaves the rest of
    the sentence as bare tokens. Every test here asserted the comment text was present
    in the output and all of them passed, because the text was present. What was wrong
    was the quoting around it, and nothing was reading the output as SQL.
    """
    return "'" + text.replace("'", "''") + "'"


def create_table_sql(table: Table, catalog: str, schema: str) -> str:
    """Databricks SQL for one table.

    Delta without a partition clause. Liquid clustering comes later and choosing a
    partition column today would be a decision made before the thing that measures it.
    """
    lines = [f"CREATE TABLE IF NOT EXISTS {catalog}.{schema}.{table.name} ("]
    width = max(len(col.name) for col in table.columns)
    rendered = []
    for col in table.columns:
        null = "" if col.nullable else " NOT NULL"
        rendered.append(
            f"  {col.name:<{width}} {col.sql_type}{null} COMMENT {sql_string(col.comment)}"
        )
    lines.append(",\n".join(rendered))
    lines.append(")")
    lines.append("USING DELTA")
    lines.append(f"COMMENT {sql_string('Grain: ' + table.grain)}")
    return "\n".join(lines) + ";"


def schema_sql(catalog: str, schema: str) -> str:
    parts = [f"CREATE SCHEMA IF NOT EXISTS {catalog}.{schema};"]
    for table in TABLES:
        parts.append(create_table_sql(table, catalog, schema))
    return "\n\n".join(parts) + "\n"
