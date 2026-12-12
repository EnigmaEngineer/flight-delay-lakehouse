import pytest

from flightdelay import airport_offsets as ao


def test_route_shift_reads_the_zone_difference_off_one_scheduled_flight():
    # Chicago to Denver. 0800 to 0900 scheduled, 120 minutes in the air. The hour on
    # the clock face is the hour the aircraft gave back crossing into Mountain time.
    assert ao.route_shift(sched_dep=480, sched_arr=540, sched_elapsed=120) == -60


def test_route_shift_handles_a_scheduled_arrival_after_midnight():
    # 2300 to 0130 with a 150 minute flight and no zone change. The raw subtraction is
    # minus 1290 and the answer is zero.
    assert ao.route_shift(sched_dep=1380, sched_arr=90, sched_elapsed=150) == 0


@pytest.mark.parametrize("raw,folded", [(0, 0), (60, 60), (-60, -60), (1380, -60), (-1380, 60), (720, -720)])
def test_centred_folds_into_the_half_day_either_side(raw, folded):
    assert ao.centred(raw) == folded


def _graph(edges):
    graph = ao.OffsetGraph()
    for origin, dest, shift, times in edges:
        for _ in range(times):
            # Pick a scheduled pair that produces the wanted shift.
            graph.add(origin, dest, 480, 480 + 120 + shift, 120)
    return graph


def test_a_chain_of_routes_resolves_from_one_anchor():
    graph = _graph([("ATL", "ORD", -60, 3), ("ORD", "DEN", -60, 3), ("DEN", "LAX", -60, 3)])
    out = ao.solve(graph, "ATL", -240)
    assert out.offsets == {"ATL": -240, "ORD": -300, "DEN": -360, "LAX": -420}
    assert out.conflicts == []
    assert out.unreachable == []
    assert out.fractional == {}


def test_an_airport_in_no_route_with_the_anchor_is_reported_unreachable():
    graph = _graph([("ATL", "ORD", -60, 2), ("HNL", "OGG", 0, 2)])
    out = ao.solve(graph, "ATL", -240)
    assert out.unreachable == ["HNL", "OGG"]
    assert "HNL" not in out.offsets


def test_a_route_graph_that_disagrees_with_itself_reports_the_conflict():
    # Two paths to DEN implying different offsets. Reported rather than averaged,
    # because the edge that caused it is the thing worth looking at.
    graph = _graph([("ATL", "ORD", -60, 2), ("ORD", "DEN", -60, 2), ("ATL", "DEN", -180, 2)])
    out = ao.solve(graph, "ATL", -240)
    assert out.conflicts
    airport, already, implied = out.conflicts[0]
    assert airport == "DEN"
    assert already != implied


def test_the_modal_shift_wins_over_a_stray_reading():
    # Thirteen routes out of 5,786 in 2026-09 report a second value on one flight.
    # The common reading is the route and the stray is noise.
    graph = _graph([("ATL", "ORD", -60, 200), ("ATL", "ORD", -55, 1)])
    assert graph.modal_shifts()[("ATL", "ORD")] == -60
    assert graph.disagreeing_routes()[("ATL", "ORD")] == {-60: 200, -55: 1}


def test_a_route_that_agrees_with_itself_is_not_reported_as_disagreeing():
    graph = _graph([("ATL", "ORD", -60, 50)])
    assert graph.disagreeing_routes() == {}


@pytest.mark.parametrize("raw,lifted", [(-840, 600), (-720, 720), (-600, -600), (-240, -240), (0, 0), (600, 600)])
def test_canonicalise_lifts_a_dateline_wrap_and_leaves_the_rest(raw, lifted):
    assert ao.canonicalise(raw) == lifted


def test_a_dateline_airport_is_reported_as_wrapped_rather_than_silently_moved():
    # Guam resolves a day out because the graph only determines an offset modulo a
    # day. The lift is correct and it has to be visible, since it moves every flight
    # touching that airport by twenty four hours.
    graph = _graph([("HNL", "GUM", 1200, 4)])
    out = ao.solve(graph, "HNL", -600)
    assert out.wrapped["GUM"] == (-840, 600)
    assert out.offsets["GUM"] == 600
    assert out.offsets["HNL"] == -600


def test_an_offset_that_is_not_a_whole_hour_is_reported():
    # Every US offset is a whole hour. A fractional answer means a route shift was
    # wrong and the graph carried it, so it is surfaced rather than rounded.
    graph = _graph([("ATL", "XXX", -37, 4)])
    out = ao.solve(graph, "ATL", -240)
    assert out.fractional == {"XXX": -277}


def test_single_regime_check_flags_a_route_split_across_an_hour():
    # What a daylight saving transition inside one month looks like. Half the flights
    # on one reading and half on another sixty minutes away.
    graph = _graph([("ATL", "ORD", -60, 120), ("ATL", "ORD", 0, 110)])
    flagged = ao.check_single_regime(graph)
    assert flagged and flagged[0][0] == ("ATL", "ORD")


def test_single_regime_check_is_quiet_on_a_month_with_one_regime():
    graph = _graph([("ATL", "ORD", -60, 300), ("ORD", "DEN", -60, 300)])
    assert ao.check_single_regime(graph) == []


def test_the_default_tolerance_flags_a_one_minute_split():
    # Pins what the default means. A route reporting two values a minute apart is
    # reported, because the stub tolerance is zero and not a judgement about noise.
    graph = _graph([("ATL", "ORD", -60, 200), ("ATL", "ORD", -59, 1)])
    flagged = ao.check_single_regime(graph)
    assert flagged and flagged[0][0] == ("ATL", "ORD")
    # And a wider tolerance lets it through, which is the argument's only behaviour.
    assert ao.check_single_regime(graph, tolerance=1) == []


def test_a_solution_reports_the_anchor_it_was_given():
    # The anchor is the one number here that is not derived, so a test states it.
    graph = _graph([("ATL", "ORD", -60, 3)])
    assert ao.solve(graph, "ATL", -240).offsets["ATL"] == -240
    assert ao.solve(graph, "ATL", -300).offsets["ORD"] == -360
