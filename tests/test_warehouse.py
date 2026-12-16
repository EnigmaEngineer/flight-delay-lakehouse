"""Grades the writer that turns links and silver rows into the star schema's rows.

Two things here are worth more than the rest. A fact row whose fields are in a
different order than the header writes a CSV that loads without complaint and means
something else, so the column order comes from flightdelay.star on both sides and the
first test reads it back. And the key resolution refuses rather than defaulting, which
is the 2026-12-12 note about a resolution step absorbing the error a later check was
meant to catch.
"""

import csv
import datetime as dt

import pytest

from flightdelay import star, warehouse
from flightdelay.gold import Leg, links
from flightdelay.silver import SilverFlight
from flightdelay.star import UNKNOWN_KEY
from flightdelay.warehouse import DuplicateKey, UnresolvedKey

BASE = dt.datetime(2026, 9, 1)


def flight(carrier="AA", number="100", origin="ATL", dest="ORD", tail="N1", late=None):
    return SilverFlight(
        flight_date=dt.date(2026, 9, 1),
        carrier=carrier,
        flight_number=number,
        tail_number=tail,
        origin=origin,
        dest=dest,
        sched_dep_utc=BASE,
        dep_utc=BASE,
        arr_utc=BASE + dt.timedelta(minutes=120),
        block_minutes=120,
        arrival_day_offset=0,
        dep_delay_minutes=5,
        arr_delay_minutes=7,
        late_aircraft_minutes=late,
    )


def leg(leg_id, tail, origin, dest, dep, arr):
    return Leg(
        leg_id=leg_id,
        tail_number=tail,
        origin=origin,
        dest=dest,
        dep_utc=BASE + dt.timedelta(minutes=dep),
        arr_utc=BASE + dt.timedelta(minutes=arr),
    )


def one_batch():
    """Two legs of one aircraft that land and depart at the same airport."""
    legs = [
        leg("a", "N1", "ATL", "ORD", 0, 120),
        leg("b", "N1", "ORD", "DFW", 180, 300),
    ]
    by_id = {
        "a": flight(number="100", origin="ATL", dest="ORD"),
        "b": flight(number="200", origin="ORD", dest="DFW"),
    }
    offsets = {"ATL": -240, "ORD": -300, "DFW": -300}
    airport_rows = warehouse.dim_airport_rows(offsets, "ATL")
    carrier_rows = warehouse.dim_carrier_rows(["AA"])
    airports, carriers = warehouse.key_lookups(airport_rows, carrier_rows)
    return links(legs), by_id, airports, carriers


def test_a_fact_row_carries_exactly_the_declared_columns():
    # A field the writer invents or forgets is a CSV that loads and means something
    # else, because DictWriter fills a missing column with a blank.
    rows, by_id, airports, carriers = one_batch()
    for row in warehouse.fact_rows(rows, by_id, airports, carriers):
        assert tuple(row) == star.FACT_FLIGHT_LEG.column_names


def test_an_airport_missing_from_the_dimension_raises():
    # Silver quarantines a flight whose airport has no offset, so a miss here is the
    # dimensions and the facts having been built from different batches.
    rows, by_id, airports, carriers = one_batch()
    del airports["DFW"]
    with pytest.raises(UnresolvedKey) as err:
        warehouse.fact_rows(rows, by_id, airports, carriers)
    assert "DFW" in str(err.value)
    assert "dim_airport" in str(err.value)


def test_a_carrier_missing_from_the_dimension_raises():
    rows, by_id, airports, carriers = one_batch()
    carriers.pop("AA")
    with pytest.raises(UnresolvedKey):
        warehouse.fact_rows(rows, by_id, airports, carriers)


def test_the_sentinel_appears_in_the_aircraft_column_and_nowhere_else():
    # The first draft of this check caught the raise in a try and returned, so it
    # passed whatever the writer did. This one states the invariant instead. A key
    # defaulted to the unknown member anywhere but the aircraft column is the
    # absorbing behaviour coming back.
    rows, by_id, airports, carriers = one_batch()
    for row in warehouse.fact_rows(rows, by_id, airports, carriers):
        assert {k for k, v in row.items() if v == UNKNOWN_KEY} == {"aircraft_key"}


def test_the_aircraft_key_is_the_unknown_member_on_every_row():
    # The registry has no route into this build. This is the gap that is real, and it
    # is the one place the sentinel belongs.
    rows, by_id, airports, carriers = one_batch()
    out = warehouse.fact_rows(rows, by_id, airports, carriers)
    assert {row["aircraft_key"] for row in out} == {UNKNOWN_KEY}


def test_a_leg_with_no_silver_flight_raises():
    rows, by_id, airports, carriers = one_batch()
    del by_id["b"]
    with pytest.raises(KeyError):
        warehouse.fact_rows(rows, by_id, airports, carriers)


def test_an_unusable_inbound_is_still_written_to_the_fact():
    # The defect found on 2026-12-15. gold keeps the previous leg of a discontinuous
    # link because it is the only evidence the chain has a hole, and the writer blanked
    # it, so the fact could not answer where the aircraft actually came from.
    legs = [
        leg("a", "N1", "ATL", "ORD", 0, 120),
        leg("b", "N1", "DFW", "LAX", 180, 300),
    ]
    by_id = {
        "a": flight(number="100", origin="ATL", dest="ORD"),
        "b": flight(number="200", origin="DFW", dest="LAX"),
    }
    offsets = {"ATL": -240, "ORD": -300, "DFW": -300, "LAX": -420}
    airport_rows = warehouse.dim_airport_rows(offsets, "ATL")
    carrier_rows = warehouse.dim_carrier_rows(["AA"])
    airports, carriers = warehouse.key_lookups(airport_rows, carrier_rows)
    out = warehouse.fact_rows(links(legs), by_id, airports, carriers)
    second = next(row for row in out if row["leg_id"] == "b")
    assert second["inbound_status"] == "discontinuous"
    assert second["inbound_leg_id"] == "a"
    assert second["ground_minutes"] == ""


def test_a_first_leg_has_no_inbound_leg_id():
    rows, by_id, airports, carriers = one_batch()
    out = warehouse.fact_rows(rows, by_id, airports, carriers)
    first = next(row for row in out if row["leg_id"] == "a")
    assert first["inbound_status"] == "first_in_window"
    assert first["inbound_leg_id"] == ""


def test_a_missing_measure_is_blank_rather_than_zero():
    # A zero late-aircraft figure is a carrier saying no delay. A blank is the carrier
    # saying nothing, and the grading reads this column.
    rows, by_id, airports, carriers = one_batch()
    by_id["a"] = flight(number="100", origin="ATL", dest="ORD", late=None)
    out = warehouse.fact_rows(rows, by_id, airports, carriers)
    assert next(r for r in out if r["leg_id"] == "a")["late_aircraft_minutes"] == ""


def test_the_date_dimension_is_one_row_per_date_in_the_batch():
    rows = warehouse.dim_date_rows(
        [dt.date(2026, 9, 1), dt.date(2026, 9, 1), dt.date(2026, 9, 5)]
    )
    assert [row["date_key"] for row in rows] == [20260901, 20260905]


def test_the_date_key_is_sortable_as_an_integer():
    rows = warehouse.dim_date_rows([dt.date(2026, 9, 9), dt.date(2026, 9, 10)])
    assert rows[0]["date_key"] < rows[1]["date_key"]


def test_the_weekend_flag_matches_isoweekday():
    # 2026-09-05 is a Saturday and 2026-09-07 is a Monday.
    rows = warehouse.dim_date_rows([dt.date(2026, 9, 5), dt.date(2026, 9, 7)])
    assert [row["is_weekend"] for row in rows] == [True, False]


def test_the_anchor_airport_is_marked_as_the_anchor():
    # The one offset in the project that nothing grades. A reader should be able to see
    # which single number the others were reached from.
    rows = warehouse.dim_airport_rows({"ATL": -240, "ORD": -300}, "ATL")
    sources = {row["iata_code"]: row["offset_source"] for row in rows}
    assert sources == {"ATL": "anchor", "ORD": "solved"}


def test_the_aircraft_dimension_holds_only_its_unknown_member():
    rows = warehouse.dim_aircraft_rows()
    assert len(rows) == 1
    assert rows[0]["aircraft_key"] == UNKNOWN_KEY


def test_writing_two_rows_under_one_key_refuses():
    # A wrong grain is the reason to stop the build rather than a row count to read
    # later.
    with pytest.raises(DuplicateKey):
        warehouse.write_table(
            "/tmp/does-not-matter",
            star.DIM_CARRIER,
            [{"carrier_key": 1, "iata_code": "AA"}, {"carrier_key": 1, "iata_code": "DL"}],
        )


def test_the_duplicate_message_names_the_grain(tmp_path):
    with pytest.raises(DuplicateKey) as err:
        warehouse.write_table(
            tmp_path,
            star.DIM_CARRIER,
            [{"carrier_key": 1, "iata_code": "AA"}, {"carrier_key": 1, "iata_code": "DL"}],
        )
    assert star.DIM_CARRIER.grain in str(err.value)


def test_the_written_header_is_the_declared_column_order(tmp_path):
    out = warehouse.write_table(
        tmp_path, star.DIM_CARRIER, [{"carrier_key": 1, "iata_code": "AA"}]
    )
    with open(out, newline="", encoding="utf-8") as fh:
        assert next(csv.reader(fh)) == list(star.DIM_CARRIER.column_names)


def test_the_table_is_written_under_its_own_name(tmp_path):
    out = warehouse.write_table(tmp_path, star.DIM_CARRIER, [])
    assert out == tmp_path / "dim_carrier" / "dim_carrier.csv"


# The five checks below exist because a mutation pass over this module on 2026-12-15 left
# five sites alive. Surrogate keys that start anywhere, an arrival delay nothing read back,
# and the two flags on the directory creation.


def test_surrogate_keys_start_at_one():
    # UNKNOWN_KEY is negative so it cannot collide with a surrogate, and that argument
    # only holds while the sequence really does start above zero.
    airports = warehouse.dim_airport_rows({"ATL": -240, "ORD": -300}, "ATL")
    carriers = warehouse.dim_carrier_rows(["AA", "DL"])
    assert [row["airport_key"] for row in airports] == [1, 2]
    assert [row["carrier_key"] for row in carriers] == [1, 2]


def test_the_arrival_delay_is_carried_through_rather_than_blanked():
    rows, by_id, airports, carriers = one_batch()
    out = warehouse.fact_rows(rows, by_id, airports, carriers)
    assert {row["arr_delay_minutes"] for row in out} == {7}


def test_an_absent_arrival_delay_is_blank_and_not_zero():
    # A cancelled leg has no arrival. Zero would read as landing on time.
    rows, by_id, airports, carriers = one_batch()
    import dataclasses

    by_id["a"] = dataclasses.replace(by_id["a"], arr_delay_minutes=None)
    out = warehouse.fact_rows(rows, by_id, airports, carriers)
    assert next(r for r in out if r["leg_id"] == "a")["arr_delay_minutes"] == ""


def test_a_second_table_writes_into_a_root_that_already_exists(tmp_path):
    # The gold build writes five tables under one root, so every call after the first
    # one finds the parent already there.
    warehouse.write_table(tmp_path, star.DIM_CARRIER, [{"carrier_key": 1, "iata_code": "AA"}])
    out = warehouse.write_table(tmp_path, star.DIM_DATE, [])
    assert out.is_file()


def test_a_table_root_several_levels_deep_is_created(tmp_path):
    out = warehouse.write_table(
        tmp_path / "landing" / "gold", star.DIM_CARRIER, [{"carrier_key": 1, "iata_code": "AA"}]
    )
    assert out.is_file()


def test_rewriting_the_same_table_replaces_it(tmp_path):
    # A re-measure runs the whole build again over the same gold root, so every table
    # directory is already there the second time. This ran three times on 2026-12-15.
    warehouse.write_table(tmp_path, star.DIM_CARRIER, [{"carrier_key": 1, "iata_code": "AA"}])
    out = warehouse.write_table(tmp_path, star.DIM_CARRIER, [{"carrier_key": 9, "iata_code": "DL"}])
    with open(out, newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    assert [row["iata_code"] for row in rows] == ["DL"]
