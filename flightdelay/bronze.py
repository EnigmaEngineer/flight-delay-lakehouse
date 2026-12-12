"""The Auto Loader read, as configuration rather than as a running job.

Auto Loader is cloudFiles, which is a Databricks source. It does not exist in open
source Spark, so nothing in this module can be executed on this machine and no test
here claims to have run it. What is gradeable without a workspace is the thing that
actually goes wrong with Auto Loader, which is the options and the schema rather than
the read itself.

Two decisions, both of them the reason this file exists.

Every column is read as a string. Auto Loader will infer types when asked and the
inference is per file, so a column that is clean in one month and carries a stray
value in the next arrives typed in one and typed differently in the other. A numeric
cast that fails during inference lands null and the row looks complete. Reading
strings means nothing is lost at the boundary and every cast is an explicit step in
silver where it can be graded. The feed is 110 columns of mostly numbers and a
quarter of them are routinely empty, which is exactly the shape inference handles
worst.

Rescued data is on. With an explicit schema and rescue enabled, a column the schema
does not name arrives in one JSON string per row instead of being dropped. The failure
it exists for is a publisher adding a column, which this project is built to surface
rather than absorb. The rescued column's name must not collide with a real column and
there are 110 of those, so the collision is checked against the landed header rather
than assumed.

And the feed's 110th column has no name. Every line of every month ends with a comma,
header included, so the last field is always present and always empty. That is the
reason bronze_schema_columns renames it instead of passing it through. A schema that
leaves it out puts a value in the rescued column on all 570,266 rows of 2026-09, and a
rescue signal that fires on every row cannot report the thing it exists to report. A
schema that keeps the empty name produces a DDL fragment of two backticks around
nothing, which is not valid.
"""

from __future__ import annotations

from .bts_source import REQUIRED_COLUMNS

#: Every bronze row carries this. Named with a leading underscore because the feed's
#: own columns are all CamelCase and none of them starts with one.
RESCUED_COLUMN = "_rescued_data"

#: Where Auto Loader keeps the schema it inferred and the files it has already seen.
#: Two separate things and they must not share a directory. The schema location is
#: read at stream start and the checkpoint is written continuously, and pointing both
#: at one path makes a stream that will not restart cleanly.
SCHEMA_SUBPATH = "schema/bts_ontime"
CHECKPOINT_SUBPATH = "checkpoint/bts_ontime"

#: The name given to the feed's unnamed trailing field. See the module docstring.
TRAILING_COLUMN = "_trailing_empty"


def autoloader_options(schema_location: str, checkpoint_location: str) -> dict:
    """The reader options for the bronze stream.

    Returned as a dict rather than applied to a reader, so the test suite can read it
    without a Spark session and the notebook that runs it has one source for them.
    """
    if schema_location == checkpoint_location:
        raise ValueError("the schema location and the checkpoint must be different paths")
    return {
        "cloudFiles.format": "csv",
        "cloudFiles.schemaLocation": schema_location,
        # Every column a string. See the module docstring.
        "cloudFiles.inferColumnTypes": "false",
        # rescue keeps an unexpected column in the rescued column and lets the stream
        # carry on. addNewColumns would stop the stream and restart it with a wider
        # schema, which loses the signal this project wants.
        "cloudFiles.schemaEvolutionMode": "rescue",
        "rescuedDataColumn": RESCUED_COLUMN,
        "header": "true",
        # The feed quotes fields that contain commas and the header is quoted too.
        "quote": '"',
        "escape": '"',
        "multiLine": "false",
        # One expanded month is a single 280 MB file, so a trigger limit in files is
        # not a throughput control here. It bounds a backfill of many months.
        "cloudFiles.maxFilesPerTrigger": "4",
    }


def bronze_schema_columns(header: list) -> list:
    """The declared bronze schema, as column names in the feed's own order.

    Taken from a landed header rather than written out here. A hand written list of
    110 names is a second place for the schema to live and the first thing to drift.
    """
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise ValueError(f"the landed header is missing {missing}")
    for synthetic in (RESCUED_COLUMN, TRAILING_COLUMN):
        if synthetic in header:
            raise ValueError(f"{synthetic} collides with a real column in the feed")

    columns = list(header)
    # The feed's last field is unnamed and always empty. Anything else unnamed is a
    # shape this has not seen and refusing beats guessing at a name for it.
    blanks = [i for i, name in enumerate(columns) if not name.strip()]
    if blanks == [len(columns) - 1]:
        columns[len(columns) - 1] = TRAILING_COLUMN
    elif blanks:
        raise ValueError(f"unnamed columns at positions {blanks}, expected only the last")
    return columns


def bronze_schema_ddl(header: list) -> str:
    """The schema as a DDL string, which is what the reader takes.

    Strings throughout. The rescued column is appended because Auto Loader expects it
    in the schema it is given.
    """
    columns = bronze_schema_columns(header) + [RESCUED_COLUMN]
    return ", ".join(f"`{name}` string" for name in columns)
