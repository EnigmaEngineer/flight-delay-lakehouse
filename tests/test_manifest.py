"""Grades the manifest builder, including the arithmetic it summarises with.

A manifest is the only committed evidence of a landing, so a counter that is wrong
in the safe looking direction is the worst defect available here.
"""

from dataclasses import dataclass

from flightdelay import manifest, verify


@dataclass
class FakeSchema:
    member: str = "part.csv"
    column_count: int = 110
    missing_required: tuple = ()
    grading_column_present: bool = True
    first_columns: tuple = ("Year", "Quarter")

    @property
    def ok(self):
        return not self.missing_required and self.grading_column_present


@dataclass
class FakeLanding:
    month: str
    url: str = "https://example.invalid/x.zip"
    container: str = "raw"
    key: str = "bts_ontime/year=2026/month=09/2026_9.zip"
    bytes_written: int = 100
    publisher_identity: dict = None
    report: verify.Report = None
    schema: FakeSchema = None
    republication: dict = None


def make(month, routes, members, written=100, republication=None):
    report = verify.Report()
    report.route_results = dict(routes)
    report.members = list(members)
    return FakeLanding(
        month=month,
        bytes_written=written,
        publisher_identity={"etag": "e", "last_modified": "l", "content_length": written},
        report=report,
        schema=FakeSchema(),
        republication=dict(republication or {}),
    )


def member(name="part.csv", declared=1, recomputed=1, size=10, note=""):
    return verify.MemberCheck(
        name=name,
        declared_crc32=declared,
        declared_size=size,
        recomputed_crc32=recomputed,
        recomputed_size=size,
        note=note,
    )


def test_route_coverage_counts_passes_and_failures_separately():
    """A single pass or fail would hide a route that did not run on one month."""
    doc = manifest.build(
        [
            make("2026-08", {"shape": True, "size": True}, [member()]),
            make("2026-09", {"shape": True, "size": False}, [member()]),
        ],
        "bts_ontime",
        "2026-12-11",
    )
    assert doc["route_coverage"]["shape"] == {"passed": 2, "failed": 0}
    assert doc["route_coverage"]["size"] == {"passed": 1, "failed": 1}


def test_totals_are_summed_and_not_taken_from_the_first_month():
    doc = manifest.build(
        [
            make("2026-08", {"shape": True}, [member(), member("readme.html")], written=30),
            make("2026-09", {"shape": True}, [member()], written=70),
        ],
        "bts_ontime",
        "2026-12-11",
    )
    assert doc["totals"] == {"months": 2, "bytes": 100, "members": 3}


def test_a_disagreeing_member_is_written_down_as_disagreeing():
    doc = manifest.build(
        [make("2026-09", {"shape": True}, [member(declared=1, recomputed=2)])],
        "bts_ontime",
        "2026-12-11",
    )
    entry = doc["months"][0]["members"][0]
    assert entry["agrees"] is False
    assert entry["declared_crc32"] != entry["recomputed_crc32"]


def test_an_unread_member_carries_its_reason():
    """Without the note a reader cannot tell a mismatch from a member nobody read."""
    doc = manifest.build(
        [
            make(
                "2026-09",
                {"shape": True},
                [member(recomputed=verify.UNREAD, note="decompression failed, bad")],
            )
        ],
        "bts_ontime",
        "2026-12-11",
    )
    entry = doc["months"][0]["members"][0]
    assert entry["agrees"] is False
    assert entry["note"].startswith("decompression failed")


def test_checksums_are_written_as_eight_hex_digits():
    """A decimal checksum is a number a reader cannot compare against unzip output."""
    doc = manifest.build(
        [make("2026-09", {"shape": True}, [member(declared=255, recomputed=255)])],
        "bts_ontime",
        "2026-12-11",
    )
    entry = doc["months"][0]["members"][0]
    assert entry["declared_crc32"] == "000000ff"


def test_the_manifest_states_what_it_cannot_catch():
    """The limitation travels with the record rather than living in a document
    somebody has to find."""
    doc = manifest.build([make("2026-09", {"shape": True}, [member()])], "bts_ontime", "2026-12-11")
    assert len(doc["what_this_cannot_catch"]) >= 2
    assert any("republication" in x for x in doc["what_this_cannot_catch"])


def test_the_round_trip_keeps_every_field(tmp_path):
    doc = manifest.build([make("2026-09", {"shape": True}, [member()])], "bts_ontime", "2026-12-11")
    path = manifest.write(doc, tmp_path / "m.json")
    assert manifest.read(path) == doc


def test_recorded_identities_are_keyed_by_month():
    previous = {
        "months": [
            {"month": "2026-08", "publisher_identity": {"etag": "a"}},
            {"month": "2026-09", "publisher_identity": {"etag": "b"}},
        ]
    }
    assert manifest.recorded_identities(previous) == {
        "2026-08": {"etag": "a"},
        "2026-09": {"etag": "b"},
    }


def test_no_previous_manifest_gives_nothing_to_compare():
    assert manifest.recorded_identities(None) == {}
    assert manifest.recorded_identities({}) == {}


def test_the_manifest_lists_only_the_months_that_moved():
    """A republished block listing every month would bury the one that changed."""
    doc = manifest.build(
        [
            make("2026-08", {"shape": True}, [member()]),
            make(
                "2026-09",
                {"shape": True},
                [member()],
                republication={"etag": {"recorded": "a", "current": "b"}},
            ),
        ],
        "bts_ontime",
        "2026-12-11",
    )
    assert list(doc["republished"]) == ["2026-09"]
