"""Run the pipeline, grant and dashboard declarations against real rows.

    python3 scripts/validate_declarations.py --year 2026 --month 9

Three things get validated and none of them touches a cloud.

The expectation predicates. Every expressible rule is evaluated as SQL over the bronze
month in SQLite, and the set of rows it holds back is compared against the set the
Python transform in flightdelay.silver holds back. Those two are meant to be the same
pipeline written twice, so the number that matters is how many rows they disagree on.
One disagreement is expected and is named below.

The grants. The reach matrix is resolved for every principal against every table and
view in the inventory, and the exposure a row filter leaves behind is reported beside
it.

The dashboard. Every tile is executed against the gold CSVs. A tile naming a column no
table has fails here rather than in front of whoever opened the page.

SQLite and not Databricks. The gold tables are CSV on this host, which is the 2026-12-12
limitation, and the tiles stay inside the SQL subset both engines read so that running
them locally means something. A tile that passes here can still fail on Databricks for a
dialect reason and the README says so.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from flightdelay import airport_offsets as ao  # noqa: E402
from flightdelay import dashboard, star, unity_catalog as uc  # noqa: E402
from flightdelay import expectations as ex  # noqa: E402
from flightdelay.bts_source import DATASET  # noqa: E402
from flightdelay.expand import bronze_csv  # noqa: E402
from flightdelay.records import write_record  # noqa: E402
from flightdelay.silver import Quarantined, transform  # noqa: E402

LANDING = ROOT / "landing"
GOLD_ROOT = LANDING / "gold"
QUARANTINE_ROOT = LANDING / "quarantine"

#: Bronze columns the predicates read. Loading six of a hundred and ten keeps the
#: SQLite table small enough to build in a few seconds.
PREDICATE_COLUMNS = (
    "Cancelled",
    "Diverted",
    "Origin",
    "Dest",
    "CRSDepTime",
    "ArrTime",
    "DepDelay",
)


def connect():
    """An in memory database that keeps its scratch space in memory too.

    An in memory database still spills a sort to a temp file, and on 2026-12-18 that
    answered "database or disk is full" because /sessions was at 100 percent with zero
    bytes free. The pragma is the fix rather than
    pointing SQLITE_TMPDIR at /tmp, because nothing here sorts enough rows to need a
    disk and a temp file on a host with no space is a failure waiting for a bigger month.
    """
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA temp_store = MEMORY")
    return conn


def load_bronze(conn, source: Path, offsets) -> int:
    """The predicate columns of one bronze month, plus the airport dimension.

    dim_airport is loaded because two of the predicates read it. They read it rather
    than an inline list of 353 codes because that is what the Databricks version has to
    do, and a predicate that differs between the two engines is not being graded.
    """
    conn.execute(
        "CREATE TABLE bronze_ontime (" + ", ".join(f"{c} TEXT" for c in PREDICATE_COLUMNS) + ")"
    )
    conn.execute("CREATE TABLE dim_airport (iata_code TEXT)")
    conn.executemany(
        "INSERT INTO dim_airport VALUES (?)", [(code,) for code in sorted(offsets)]
    )
    placeholders = ", ".join("?" for _ in PREDICATE_COLUMNS)
    rows = 0
    with open(source, newline="", encoding="utf-8-sig") as fh:
        batch = []
        for row in csv.DictReader(fh):
            rows += 1
            batch.append(tuple(row.get(c, "") for c in PREDICATE_COLUMNS))
            if len(batch) >= 50_000:
                conn.executemany(f"INSERT INTO bronze_ontime VALUES ({placeholders})", batch)
                batch = []
        if batch:
            conn.executemany(f"INSERT INTO bronze_ontime VALUES ({placeholders})", batch)
    return rows


def sql_verdicts(conn) -> list:
    """Which rule refuses each bronze row first, in file order. Empty for a good row.

    rowid order is insertion order here because nothing has been deleted from the
    table, which is what makes a positional comparison against the Python pass valid.

    The code and not a boolean. A boolean from the conjunction cannot tell a correct
    rule set from one with a loosened clause that another clause happens to cover, which
    was measured on 2026-12-18 and is written up in expectations.first_failure_expression.
    """
    cur = conn.execute(
        f"SELECT {ex.first_failure_expression()} FROM bronze_ontime ORDER BY rowid"
    )
    return [r[0] for r in cur]


def python_verdicts(source: Path, offsets) -> list:
    """Which rule the transform refused each row under. Empty for a row that passed."""
    codes = []
    with open(source, newline="", encoding="utf-8-sig") as fh:
        for row in csv.DictReader(fh):
            result = transform(row, offsets)
            codes.append(result.code if isinstance(result, Quarantined) else "")
    return codes


def compare(sql_codes, python_codes) -> dict:
    """Row by row, which rule each side says refused the row.

    A disagreement is reported as the pair, SQL's answer against Python's, because
    which rule each side blamed is the useful part. A predicate that is too loose shows
    up as the empty string on the SQL side against a code on the Python side, and one
    that is too tight shows up the other way round.

    The only disagreement this project expects is the rule with no predicate, which the
    SQL cannot evaluate and so never blames. Anything else is a real defect.
    """
    if len(sql_codes) != len(python_codes):
        raise SystemExit(f"{len(sql_codes)} sql verdicts against {len(python_codes)} python ones")
    pairs = {}
    for left, right in zip(sql_codes, python_codes):
        if left == right:
            continue
        pairs[f"sql={left or 'kept'} python={right or 'kept'}"] = (
            pairs.get(f"sql={left or 'kept'} python={right or 'kept'}", 0) + 1
        )
    inexpressible = {rule.code for rule in ex.EXPECTATIONS if not rule.expressible}
    expected_pairs = {f"sql=kept python={code}" for code in inexpressible}

    # Which rules this month actually put to the test. A rule that refuses nothing is
    # not graded by a comparison, however many rows the comparison read, and on 2026-09
    # six of the seven expressible rules refuse nothing at all. Without this a reader
    # sees zero disagreements over 570,266 rows and reasonably concludes that all seven
    # predicates were checked. Two of them were. Measured on 2026-12-18 by perturbing
    # a rule that never fires and watching the comparison stay clean.
    exercised = sorted({c for c in python_codes if c} | {c for c in sql_codes if c})
    return {
        "rows": len(sql_codes),
        "sql_held": sum(1 for c in sql_codes if c),
        "python_held": sum(1 for c in python_codes if c),
        "disagreements": sum(pairs.values()),
        "disagreements_by_pair": dict(sorted(pairs.items())),
        "unexpected_disagreements": dict(
            sorted((k, n) for k, n in pairs.items() if k not in expected_pairs)
        ),
        "rules_this_month_exercised": exercised,
        "rules_this_month_did_not_exercise": [c for c in ex.CODES if c not in exercised],
    }


#: Databricks types to SQLite ones. Narrow on purpose. A type this does not know about
#: raises rather than falling back to TEXT, because falling back to TEXT is the defect
#: described below and a silent fallback would bring it straight back.
SQLITE_TYPES = {
    "INT": "INTEGER",
    "SMALLINT": "INTEGER",
    "TINYINT": "INTEGER",
    "BOOLEAN": "INTEGER",
    "DOUBLE": "REAL",
    "STRING": "TEXT",
    "DATE": "TEXT",
    "TIMESTAMP": "TEXT",
}

NUMERIC_SQLITE_TYPES = ("INTEGER", "REAL")


def column_types(table_name: str, columns) -> tuple:
    """SQLite types for one table's columns, from the star schema's own declarations.

    The first version of this loader declared every column TEXT, and the tiles ran, and
    one of them was wrong in every row. SQLite coerces for SUM and AVG, so the
    aggregating tiles were right, but a comparison against a numeric literal inside a
    CASE stays lexicographic when the column has TEXT affinity. So '100' sorted below
    '30' and the ground time bands came out 245,817 and 216,176 and 88,992 against real
    counts of 174,884 and 146,167 and 9,837. The query returned rows, the rows looked
    plausible, and the only thing being checked was that it ran.

    The quarantine table is all text and is not in the star schema, so it is named here.
    """
    if table_name == "quarantine_flight_leg":
        return tuple("TEXT" for _ in columns)
    table = star.BY_NAME[table_name]
    out = []
    for column in table.columns:
        if column.sql_type not in SQLITE_TYPES:
            raise SystemExit(f"{table_name}.{column.name} is {column.sql_type}, unmapped")
        out.append(SQLITE_TYPES[column.sql_type])
    return tuple(out)


def load_gold(conn) -> dict:
    """The gold CSVs and the quarantine CSV, as tables the tiles can read.

    An empty field becomes NULL in a numeric column. CSV has no null and the writer
    spells one as an empty string, and an empty string left in an INTEGER column keeps
    text affinity for that one value, which is the same comparison defect one row at a
    time.
    """
    loaded = {}
    sources = [(t.name, GOLD_ROOT / t.name / f"{t.name}.csv", t.column_names) for t in star.TABLES]
    from flightdelay import warehouse

    sources.append(
        ("quarantine_flight_leg", QUARANTINE_ROOT / "flight_leg" / "flight_leg.csv",
         warehouse.QUARANTINE_COLUMNS)
    )
    for name, path, columns in sources:
        if not path.is_file():
            raise SystemExit(f"{path} is not there. Run scripts/build_gold.py first.")
        types = column_types(name, columns)
        conn.execute(
            f"CREATE TABLE {name} ("
            + ", ".join(f"{c} {t}" for c, t in zip(columns, types))
            + ")"
        )
        numeric = [t in NUMERIC_SQLITE_TYPES for t in types]
        placeholders = ", ".join("?" for _ in columns)
        with open(path, newline="", encoding="utf-8") as fh:
            reader = csv.DictReader(fh)
            if tuple(reader.fieldnames) != tuple(columns):
                raise SystemExit(f"{path} header is {reader.fieldnames}, expected {columns}")
            batch = [
                tuple(
                    None if (is_num and row[c] == "") else row[c]
                    for c, is_num in zip(columns, numeric)
                )
                for row in reader
            ]
        conn.executemany(f"INSERT INTO {name} VALUES ({placeholders})", batch)
        loaded[name] = len(batch)
    return loaded


def text_column_control(conn) -> dict:
    """Run the banding tile again with the compared column as text, and keep the answer.

    This is a control and not a check. The typed loader is the fix, and a fix whose
    before state is only described is a fix nobody can audit. So the wrong answer is
    measured rather than remembered, and the README publishes both columns.

    A copy of the fact table with ground_minutes as TEXT, which is what the loader did
    before 2026-12-18. SQLite coerces for SUM and AVG and does not for a comparison
    against a numeric literal, so the aggregating tiles were right and this one was
    wrong in every row.
    """
    # Both halves of the before state, because the tile had two defects and they have to
    # be separable. The column is text and an absent ground time is the empty string
    # rather than NULL, which is what a CSV loader that declares everything TEXT produces.
    # Declared TEXT and then filled, which is what the old loader did. Not CREATE TABLE
    # AS SELECT, which was tried first and does not reproduce it. A column that comes out
    # of an expression has no declared affinity, so every comparison there is decided by
    # storage class and the whole table lands in one band. A column declared TEXT keeps
    # text affinity and the comparisons come out scattered, which is the real before
    # state and is harder to notice than one band would have been.
    conn.execute(
        "CREATE TABLE text_typed (leg_id TEXT, ground_minutes TEXT, "
        "inbound_leg_id TEXT, inbound_status TEXT)"
    )
    conn.execute(
        "INSERT INTO text_typed SELECT leg_id, "
        "COALESCE(CAST(ground_minutes AS TEXT), ''), inbound_leg_id, inbound_status "
        "FROM fact_flight_leg"
    )
    # The tile as it was. No null filter, so a leg with an inbound id and no ground time
    # reaches the CASE and falls through every branch to the last one.
    was = (
        dashboard.GROUND_TIME_BANDS.sql
        .replace("fact_flight_leg", "text_typed")
        .replace("\n  AND f.ground_minutes IS NOT NULL", "")
    )
    assert "IS NOT NULL" not in was
    before = dict(conn.execute(was).fetchall())
    # Today's null filter was run against this too and answered the same four bands, so
    # it is not recorded twice. The filter only bites once the loader produces a real
    # null, and a text loader spells an absent value as the empty string, which is not
    # null and passes IS NOT NULL. The two fixes are one fix.
    with_filter = dict(
        conn.execute(
            dashboard.GROUND_TIME_BANDS.sql.replace("fact_flight_leg", "text_typed")
        ).fetchall()
    )
    return {
        "bands": dict(sorted(before.items(), key=lambda kv: -kv[1])),
        "rows_banded": sum(before.values()),
        "the_null_filter_alone_changes_nothing_here": with_filter == before,
        "note": "Every figure here is wrong. The before state of the typed loader, "
        "measured rather than remembered. An absent ground time is the empty string "
        "here and the empty string sorts below every band bound, so the 6,899 "
        "discontinuous legs were reported as aircraft that departed before they landed.",
    }


def run_tiles(conn) -> dict:
    """Execute every tile and keep the first few rows of each.

    The rows are kept because a tile that runs and returns nothing is its own kind of
    broken and a row count alone would not show it.
    """
    out = {}
    for tile in dashboard.TILES:
        cur = conn.execute(tile.sql)
        columns = [d[0] for d in cur.description]
        rows = cur.fetchall()
        out[tile.name] = {
            "columns": columns,
            "row_count": len(rows),
            "first_rows": [dict(zip(columns, r)) for r in rows[:5]],
        }
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", type=int, required=True)
    ap.add_argument("--month", type=int, required=True)
    ap.add_argument("--anchor", default=ao.DEFAULT_ANCHOR)
    ap.add_argument("--anchor-offset", type=int, default=ao.DEFAULT_ANCHOR_OFFSET)
    ap.add_argument(
        "--equivalence-only",
        action="store_true",
        help="Run the predicate comparison and write no record. For running a month "
        "whose gold tables are not the ones on disk, which is how the comparison was "
        "shown able to report a disagreement at all.",
    )
    args = ap.parse_args()

    source = bronze_csv(DATASET, args.year, args.month).as_local(LANDING)
    if not source.is_file():
        print(f"{source} is not there. Run scripts/expand_months.py first.")
        return 2

    offsets = dict(ao.solve(ao.graph_from_month(source), args.anchor, args.anchor_offset).offsets)

    bronze = connect()
    rows = load_bronze(bronze, source, offsets)
    sql = sql_verdicts(bronze)
    bronze.close()

    python_codes = python_verdicts(source, offsets)
    equivalence = compare(sql, python_codes)

    if args.equivalence_only:
        print(json.dumps({"month": f"{args.year}-{args.month:02d}", **equivalence}, indent=2))
        return 0

    gold = connect()
    loaded = load_gold(gold)
    tiles = run_tiles(gold)
    text_control = text_column_control(gold)
    gold.close()

    report = {
        "measured_on": dt.date.today().isoformat(),
        "month": f"{args.year}-{args.month:02d}",
        "bronze_rows": rows,
        "expectations": {
            "declared": list(ex.CODES),
            "expressible": [rule.code for rule in ex.expressible()],
            "not_expressible": [r.code for r in ex.EXPECTATIONS if not r.expressible],
            "equivalence": equivalence,
        },
        "unity_catalog": {
            "inventory": list(uc.INVENTORY),
            "reach": uc.reach_matrix(),
            "unfiltered_exposure": uc.unfiltered_exposure(),
        },
        "dashboard": {
            "tables_loaded": loaded,
            "unreachable_for_dashboard": [list(x) for x in dashboard.unreachable_for_dashboard()],
            "tiles": tiles,
            "text_column_control": text_control,
        },
    }

    out = ROOT / "measurements" / f"declarations-{report['measured_on']}.json"
    write_record(out, report)
    print(json.dumps({k: v for k, v in report.items() if k != "dashboard"}, indent=2))
    print(f"wrote {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
