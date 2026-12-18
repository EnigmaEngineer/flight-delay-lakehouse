"""The SQL dashboard's tiles, declared as data so they can be run before they ship.

A dashboard definition is usually a JSON blob holding SQL that nothing executes until
somebody opens the page. Two things go wrong there and both are quiet. A query names a
column the table does not have, and a query reads a table the dashboard's own service
principal cannot reach. Neither shows up until a tile renders an error to whoever opened
it.

So the tiles are here, the column references are checked against flightdelay.star, and
every table a tile names is checked against the reach the grants actually give the
dashboard principal. See tests/test_dashboard.py and scripts/validate_declarations.py.

On the SQL dialect. These run against the gold CSVs in SQLite during validation and
against Databricks SQL in the workspace that does not exist yet. That is only possible
because the tiles stay inside the subset both engines read, which is a real constraint
on what a tile may do and is the price of being able to run them at all. A tile needing
a Databricks only construct would have to be validated some other way and there is no
such tile today. Nothing here has run on Databricks.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import star, unity_catalog as uc


@dataclass(frozen=True)
class Tile:
    name: str
    title: str
    question: str
    sql: str

    @property
    def tables(self) -> tuple:
        """Table names this tile reads, unqualified.

        Read out of the FROM and JOIN clauses rather than declared beside the SQL,
        because a declared list is a second copy of something the query already says.
        """
        found = re.findall(r"\b(?:FROM|JOIN)\s+([a-z_][a-z0-9_]*)", self.sql)
        return tuple(dict.fromkeys(found))


DAILY_LATE_AIRCRAFT = Tile(
    name="daily_late_aircraft",
    title="Late aircraft minutes by day",
    question="Which days did knock on delay actually land on?",
    sql="""
SELECT d.full_date,
       COUNT(*)                            AS legs,
       SUM(f.late_aircraft_minutes)        AS late_aircraft_minutes
FROM fact_flight_leg f
JOIN dim_date d ON d.date_key = f.date_key
GROUP BY d.full_date
ORDER BY d.full_date
""".strip(),
)

CARRIER_LATE_AIRCRAFT = Tile(
    name="carrier_late_aircraft",
    title="Late aircraft minutes by carrier",
    question="Which carriers report the most of their delay as knock on?",
    sql="""
SELECT c.iata_code                                  AS carrier,
       COUNT(*)                                     AS legs,
       SUM(f.late_aircraft_minutes)                 AS late_aircraft_minutes,
       ROUND(AVG(f.arr_delay_minutes), 2)           AS mean_arrival_delay
FROM fact_flight_leg f
JOIN dim_carrier c ON c.carrier_key = f.carrier_key
GROUP BY c.iata_code
ORDER BY late_aircraft_minutes DESC
""".strip(),
)

INBOUND_COVERAGE = Tile(
    name="inbound_coverage",
    title="Legs by inbound status",
    question="How much of the month can the attribution speak to at all?",
    sql="""
SELECT f.inbound_status,
       COUNT(*) AS legs
FROM fact_flight_leg f
GROUP BY f.inbound_status
ORDER BY legs DESC
""".strip(),
)

# Two defects were found in this tile on 2026-12-18 and both are worth the comment.
#
# It filtered on inbound_leg_id being non empty, which is not the same as having a
# ground time. A discontinuous link carries an inbound leg id and no ground minutes,
# because the previous arrival was at another airport, and those 6,899 rows fell to the
# ELSE and were counted as three hours or more of slack.
#
# And the band comparisons were lexicographic rather than numeric, which is the loader's
# fault rather than this query's and is written up in validate_declarations.column_types.
GROUND_TIME_BANDS = Tile(
    name="ground_time_bands",
    title="Ground time where there is one",
    question="How much slack is there between an arrival and the next departure?",
    sql="""
SELECT CASE
         WHEN f.ground_minutes <  0  THEN 'negative, the legs overlap'
         WHEN f.ground_minutes < 30  THEN 'under 30'
         WHEN f.ground_minutes < 60  THEN '30 to 59'
         WHEN f.ground_minutes < 180 THEN '60 to 179'
         ELSE '180 or more'
       END      AS band,
       COUNT(*) AS legs
FROM fact_flight_leg f
WHERE f.inbound_leg_id <> ''
  AND f.ground_minutes IS NOT NULL
GROUP BY band
ORDER BY legs DESC
""".strip(),
)

WORST_ORIGINS = Tile(
    name="worst_origins",
    title="Departure delay by origin",
    question="Where do the legs leave latest?",
    sql="""
SELECT a.iata_code                            AS origin,
       COUNT(*)                               AS legs,
       ROUND(AVG(f.dep_delay_minutes), 2)     AS mean_departure_delay
FROM fact_flight_leg f
JOIN dim_airport a ON a.airport_key = f.origin_airport_key
GROUP BY a.iata_code
HAVING COUNT(*) >= 500
ORDER BY mean_departure_delay DESC
LIMIT 20
""".strip(),
)

# This tile is why the dashboard principal's grants were wrong. It reads the quarantine
# table, which lives in another schema, and the service principal held SELECT on gold
# only. tests/test_dashboard.py caught it rather than a reader seeing a broken tile.
QUARANTINE_BY_CODE = Tile(
    name="quarantine_by_code",
    title="Held rows by expectation",
    question="Which expectation is holding rows back, and is any of them silent?",
    sql="""
SELECT q.code,
       COUNT(*) AS held_rows
FROM quarantine_flight_leg q
GROUP BY q.code
ORDER BY held_rows DESC
""".strip(),
)

TILES = (
    DAILY_LATE_AIRCRAFT,
    CARRIER_LATE_AIRCRAFT,
    INBOUND_COVERAGE,
    GROUND_TIME_BANDS,
    WORST_ORIGINS,
    QUARANTINE_BY_CODE,
)

BY_NAME = {tile.name: tile for tile in TILES}

#: Tables a tile may read, mapped to the catalog name they resolve to. The quarantine
#: table sits in its own schema and the dashboard reads it through a view in gold, which
#: is how a dashboard reads across a schema boundary without the service principal
#: holding SELECT on that schema.
TABLE_SOURCES = {
    star.DIM_DATE.name: f"{uc.CATALOG}.{uc.GOLD}.{star.DIM_DATE.name}",
    star.DIM_AIRPORT.name: f"{uc.CATALOG}.{uc.GOLD}.{star.DIM_AIRPORT.name}",
    star.DIM_CARRIER.name: f"{uc.CATALOG}.{uc.GOLD}.{star.DIM_CARRIER.name}",
    star.DIM_AIRCRAFT.name: f"{uc.CATALOG}.{uc.GOLD}.{star.DIM_AIRCRAFT.name}",
    star.FACT_FLIGHT_LEG.name: f"{uc.CATALOG}.{uc.GOLD}.{star.FACT_FLIGHT_LEG.name}",
    "quarantine_flight_leg": f"{uc.CATALOG}.{uc.GOLD}.quarantine_flight_leg",
}


def view_sql() -> str:
    """The gold view the quarantine tile reads.

    This exists because the tile needs the quarantine table and the dashboard's service
    principal holds SELECT on gold only. A view in gold over a table in another schema
    is how Unity Catalog crosses that boundary, since the view's owner supplies the
    read and the caller needs nothing on the underlying schema.

    Rendered rather than hand written, and it is rendered at all because on 2026-12-18
    this view was referenced by TABLE_SOURCES and created by nothing. The reach probe
    said the dashboard could read it, because a schema level grant covers every name
    under the schema whether or not anything of that name is there.
    """
    columns = ",\n".join(f"  {name}" for name in warehouse_quarantine_columns())
    return (
        f"CREATE VIEW IF NOT EXISTS {TABLE_SOURCES['quarantine_flight_leg']} AS\n"
        f"SELECT\n{columns}\n"
        f"FROM {uc.CATALOG}.{uc.QUARANTINE}.flight_leg;\n"
    )


def warehouse_quarantine_columns() -> tuple:
    """Imported here rather than at module scope to keep flightdelay.warehouse, which
    opens files, out of the import path of anything that only wants the tile list."""
    from . import warehouse

    return warehouse.QUARANTINE_COLUMNS


def tables_read() -> tuple:
    """Every table any tile reads, deduplicated."""
    seen = {}
    for tile in TILES:
        for table in tile.tables:
            seen[table] = None
    return tuple(seen)


def unreachable_for_dashboard() -> tuple:
    """Tables a tile reads that the dashboard principal cannot select from.

    Returns the catalog name and the verdict, so a failure says which grant is missing
    rather than only that one is.
    """
    out = []
    for table in tables_read():
        qualified = TABLE_SOURCES.get(table)
        if qualified is None:
            out.append((table, "not in TABLE_SOURCES"))
            continue
        verdict = uc.reach(uc.DASHBOARD, qualified)
        # ABSENT counts as a failure and that is the whole point of separating it from
        # REFUSED. A tile reading something nothing declares is worse than a tile the
        # grants turn down, because the grants at least knew what was being asked for.
        if verdict in (uc.REFUSED, uc.ABSENT):
            out.append((table, verdict))
    return tuple(out)
