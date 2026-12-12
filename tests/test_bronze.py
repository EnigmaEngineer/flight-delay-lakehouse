import pytest

from flightdelay.bronze import (
    TRAILING_COLUMN,
    CHECKPOINT_SUBPATH,
    RESCUED_COLUMN,
    SCHEMA_SUBPATH,
    autoloader_options,
    bronze_schema_columns,
    bronze_schema_ddl,
)
from flightdelay.bts_source import REQUIRED_COLUMNS

HEADER = list(REQUIRED_COLUMNS) + ["Reporting_Airline", "TaxiIn", "TaxiOut", "AirTime"]


def test_rescue_is_on_and_named():
    opts = autoloader_options("abfss://checkpoints@x/schema", "abfss://checkpoints@x/checkpoint")
    assert opts["cloudFiles.schemaEvolutionMode"] == "rescue"
    assert opts["rescuedDataColumn"] == RESCUED_COLUMN


def test_every_column_is_read_as_a_string():
    # Inference is per file, so a column that is clean in one month and dirty in the
    # next arrives typed differently and the bad value lands null.
    opts = autoloader_options("a", "b")
    assert opts["cloudFiles.inferColumnTypes"] == "false"
    assert all(part.endswith("string") for part in bronze_schema_ddl(HEADER).split(", "))


def test_the_schema_location_and_the_checkpoint_must_differ():
    # One is read at stream start and the other is written continuously. Sharing a
    # path makes a stream that will not restart.
    with pytest.raises(ValueError):
        autoloader_options("abfss://checkpoints@x/same", "abfss://checkpoints@x/same")


def test_the_two_default_subpaths_are_not_the_same():
    assert SCHEMA_SUBPATH != CHECKPOINT_SUBPATH


def test_the_rescued_column_name_does_not_collide_with_a_real_column():
    # Checked against a header rather than asserted, because the feed has 110 columns
    # and a collision would silently overwrite one of them.
    with pytest.raises(ValueError) as err:
        bronze_schema_columns(HEADER + [RESCUED_COLUMN])
    assert RESCUED_COLUMN in str(err.value)


def test_a_header_missing_a_required_column_refuses():
    short = [c for c in HEADER if c != "LateAircraftDelay"]
    with pytest.raises(ValueError) as err:
        bronze_schema_columns(short)
    assert "LateAircraftDelay" in str(err.value)


def test_the_schema_keeps_the_feed_order_and_appends_the_rescued_column():
    ddl = bronze_schema_ddl(HEADER)
    assert ddl.startswith(f"`{HEADER[0]}` string")
    assert ddl.endswith(f"`{RESCUED_COLUMN}` string")
    assert ddl.count("string") == len(HEADER) + 1


def test_the_header_is_not_rewritten_by_the_schema_builder():
    before = list(HEADER)
    bronze_schema_columns(HEADER)
    assert HEADER == before


def test_the_committed_feed_header_passes_the_collision_and_required_checks():
    # The real 110 columns, committed because landing/ is gitignored. None of them
    # starts with an underscore, which is what makes the rescued column name safe.
    from conftest import feed_header

    header = feed_header()
    assert len(header) == 110
    assert len(bronze_schema_columns(header)) == 110
    assert not any(name.startswith("_") for name in header)


def test_the_committed_header_still_matches_the_landed_archive():
    # Not a gate. landing/ is gitignored so this skips in CI, and it is the only
    # place the committed fixture gets compared against the publisher.
    from conftest import LANDED_ARCHIVE, feed_header

    if not LANDED_ARCHIVE.is_file():
        pytest.skip("no landed archive on this machine")
    from flightdelay.schema_probe import read_header

    assert read_header(LANDED_ARCHIVE) == feed_header()


def test_the_trailing_rename_lands_on_the_blank_column_and_not_its_neighbour():
    # Renaming by the wrong position would drop a real column name and leave the blank
    # one in place, and the schema would still be 110 wide.
    from conftest import feed_header

    columns = bronze_schema_columns(feed_header())
    assert columns[-1] == TRAILING_COLUMN
    assert columns[-2] == feed_header()[-2]
    assert all(name.strip() for name in columns)


def test_a_blank_column_anywhere_but_the_end_refuses():
    header = list(HEADER)
    header.insert(3, "")
    with pytest.raises(ValueError) as err:
        bronze_schema_columns(header)
    assert "unnamed columns" in str(err.value)
