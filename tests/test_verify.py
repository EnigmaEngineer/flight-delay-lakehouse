"""Grades the landing checks by breaking a file in each way they claim to catch.

A check that only ever runs against a good file is not a gate. So each route here
gets a payload built to defeat it and the test asserts the route refuses.
"""

import zipfile

from flightdelay import verify

HEADER = "Year,Quarter,FlightDate,Tail_Number\n"
ROWS = HEADER + "".join(f"2026,3,2026-09-0{d},N1{d}AA\n" for d in range(1, 9))


def write_zip(path, payload=ROWS, member="part.csv"):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(member, payload)
    return path


def test_good_archive_passes_every_route(tmp_path):
    p = write_zip(tmp_path / "good.zip")
    report = verify.verify_landed(p, p.stat().st_size)

    assert report.ok
    assert report.route_results == {"shape": True, "size": True}
    assert len(report.members) == 1
    assert report.failures() == []


def test_size_route_catches_a_cut_off_transfer(tmp_path):
    p = write_zip(tmp_path / "short.zip")
    full = p.stat().st_size
    p.write_bytes(p.read_bytes()[: full - 40])

    # The publisher still advertises the full length, which is the whole point.
    assert verify.check_size(p, full) is False


def test_size_route_reports_false_when_the_publisher_sent_no_length(tmp_path):
    p = write_zip(tmp_path / "nolength.zip")

    # A route that could not run has not passed. This is deliberately not True.
    assert verify.check_size(p, None) is False


def test_member_route_catches_a_flipped_byte_in_the_payload(tmp_path):
    """The stored CRC is the publisher's arithmetic over the original bytes.

    Flipping a byte inside the compressed member moves the recomputed value and
    leaves the stored one alone, so the two disagree. The length does not move,
    which is why the size route cannot see this.
    """
    p = write_zip(tmp_path / "flipped.zip")
    raw = bytearray(p.read_bytes())

    with zipfile.ZipFile(p) as zf:
        info = zf.infolist()[0]
    start = info.header_offset + 30 + len(info.filename) + len(info.extra or b"")
    raw[start + 5] ^= 0x40
    p.write_bytes(bytes(raw))

    assert verify.check_size(p, len(raw)) is True

    checks = verify.check_members(p)
    assert checks[0].ok is False
    assert checks[0].crc_agrees is False


def test_member_route_catches_a_wrong_stored_checksum(tmp_path):
    """The stored CRC patched to a value the content does not produce.

    This is the case that reaches the comparison rather than failing to decompress,
    and it is the one zipfile.open cannot be used for. zipfile checks the CRC itself
    and raises, so a comparison layered on top of it never sees two numbers.
    """
    p = write_zip(tmp_path / "swapped.zip")

    with zipfile.ZipFile(p) as zf:
        info = zf.infolist()[0]

    raw = bytearray(p.read_bytes())
    wrong = (info.CRC ^ 0x0000FFFF) & 0xFFFFFFFF
    patched = wrong.to_bytes(4, "little")
    old = info.CRC.to_bytes(4, "little")
    assert raw.count(old) >= 1
    raw = bytearray(bytes(raw).replace(old, patched))
    p.write_bytes(bytes(raw))

    checks = verify.check_members(p)
    assert len(checks) == 1
    assert checks[0].crc_agrees is False
    assert checks[0].size_agrees is True
    assert checks[0].ok is False


def test_shape_route_refuses_an_error_page(tmp_path):
    """A missing month answers with a web page, not with a zip.

    The real refusal is roughly 100 KB of HTML, which is a believable file size, so
    nothing about the length says anything is wrong.
    """
    p = tmp_path / "2026_10.zip"
    p.write_bytes(b"<html><body>Not found</body></html>" * 3000)

    assert verify.check_shape(p) is False
    report = verify.verify_landed(p, p.stat().st_size)
    assert report.ok is False
    assert "shape" in report.failures()
    # The member route is skipped rather than raising on a directory that is absent.
    assert report.members == []


def test_shape_route_refuses_an_empty_file(tmp_path):
    p = tmp_path / "empty.zip"
    p.write_bytes(b"")
    assert verify.check_shape(p) is False


def test_report_lists_every_failing_route(tmp_path):
    p = tmp_path / "bad.zip"
    p.write_bytes(b"not a zip at all")
    report = verify.verify_landed(p, 9999)
    assert sorted(report.failures()) == ["shape", "size"]


def test_republication_tell_reports_only_what_moved():
    recorded = {"etag": "a1", "last_modified": "Thu, 19 Nov 2026 14:28:38 GMT", "content_length": 10}
    same = dict(recorded)
    assert verify.republished_since(recorded, same) == {}

    fresh = dict(recorded, etag="b2", content_length=11)
    moved = verify.republished_since(recorded, fresh)
    assert set(moved) == {"etag", "content_length"}
    assert moved["etag"]["recorded"] == "a1"


def test_republication_tell_is_silent_when_a_validator_is_absent():
    """A publisher that stops sending an etag is not a republication.

    Treating a missing field as a change would make the tell fire on a header the
    publisher simply left out, which is the opposite of useful.
    """
    assert verify.republished_since({"etag": "a1"}, {}) == {}
    assert verify.republished_since({}, {"etag": "a1"}) == {}


def test_a_broken_stream_is_reported_with_a_reason(tmp_path):
    """The note is what tells a manifest reader the numbers were never compared."""
    p = write_zip(tmp_path / "broken.zip")
    raw = bytearray(p.read_bytes())
    with zipfile.ZipFile(p) as zf:
        info = zf.infolist()[0]
    start = info.header_offset + 30 + len(info.filename) + len(info.extra or b"")
    raw[start + 5] ^= 0x40
    p.write_bytes(bytes(raw))

    check = verify.check_members(p)[0]
    assert check.recomputed_crc32 == verify.UNREAD
    assert check.note.startswith("decompression failed")
    assert check.ok is False


def test_an_unsupported_method_is_a_failure_and_not_a_skip(tmp_path):
    p = tmp_path / "bzip.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_BZIP2) as zf:
        zf.writestr("part.csv", ROWS)

    check = verify.check_members(p)[0]
    assert check.ok is False
    assert "unsupported compression method" in check.note


def test_a_stored_member_is_compared_rather_than_passed(tmp_path):
    p = tmp_path / "stored.zip"
    with zipfile.ZipFile(p, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("part.csv", ROWS)

    check = verify.check_members(p)[0]
    assert check.ok is True
    assert check.recomputed_size == len(ROWS)
    assert check.note == ""
