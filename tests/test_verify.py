"""Grades the landing checks by breaking a file in each way they claim to catch.

A check that only ever runs against a good file is not a gate. So each route here
gets a payload built to defeat it and the test asserts the route refuses.
"""

import dataclasses
import zipfile
import zlib
from pathlib import Path

import pytest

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


def with_local_extra(path, n):
    """Rewrite a one member archive so its local extra field is n bytes.

    The central directory keeps an extra length of zero, so the two headers disagree
    about where the member's bytes start. Python's zipfile writes the same extra field
    into both headers, so there is no way to build this through the library.

    One member only. Inserting the field shifts everything after it, and this patches
    the end record's pointer to the central directory and nothing else. A second member
    would need its own header_offset moved too.
    """
    raw = bytearray(Path(path).read_bytes())
    name_len = int.from_bytes(raw[26:28], "little")
    assert int.from_bytes(raw[28:30], "little") == 0, "fixture expects no local extra"
    raw[28:30] = n.to_bytes(2, "little")
    at = 30 + name_len
    raw[at:at] = b"\xff" * n
    end = raw.rfind(b"PK\x05\x06")
    offset = int.from_bytes(raw[end + 16:end + 20], "little")
    raw[end + 16:end + 20] = (offset + n).to_bytes(4, "little")
    return bytes(raw)


def test_the_member_route_reads_the_local_header_and_not_the_central_one(tmp_path):
    """The one property the route's design rests on, with a control that has to fail.

    The module reads each member's name and extra lengths out of the local header
    rather than taking them from the ZipInfo, and the reason is that a real BTS
    archive disagrees with itself: the local extra field is 28 bytes and the central
    one is 24. Read from the central directory the member's bytes start four bytes
    late and the stream will not decompress.

    Every other fixture in this file is written by Python's zipfile, which puts the
    same extra field in both headers, so all of them agree for a reason that has
    nothing to do with the module being right. This one disagrees on purpose.
    """
    src = write_zip(tmp_path / "src.zip")
    p = tmp_path / "localextra.zip"
    p.write_bytes(with_local_extra(src, 28))

    with zipfile.ZipFile(p) as zf:
        info = zf.infolist()[0]

    # The disagreement the fixture exists to create.
    assert len(info.extra) == 0
    with open(p, "rb") as fh:
        fh.seek(info.header_offset)
        assert int.from_bytes(fh.read(30)[28:30], "little") == 28

    check = verify.check_members(p)[0]
    assert check.ok is True
    assert check.note == ""

    # The control. Trusting the central directory lands 28 bytes early, which is what
    # the obvious version of this function does.
    from_central = info.header_offset + 30 + len(info.filename) + len(info.extra or b"")
    with open(p, "rb") as fh:
        from_local = verify._member_data_offset(fh, info)
    assert from_local - from_central == 28

    with open(p, "rb") as fh:
        fh.seek(from_central)
        blob = fh.read(info.compress_size)
    with pytest.raises(zlib.error):
        zlib.decompressobj(-zlib.MAX_WBITS).decompress(blob)


def test_a_member_offset_with_no_local_header_is_refused(tmp_path):
    p = write_zip(tmp_path / "nolocal.zip")
    raw = bytearray(p.read_bytes())
    raw[1] = 0x58  # break the local signature, leave the central directory alone
    p.write_bytes(bytes(raw))

    with pytest.raises(verify.VerifyFailed):
        verify.check_members(p)


@pytest.mark.parametrize("chunk", [1, 7, 512, 1 << 20])
def test_the_recomputed_checksum_does_not_depend_on_the_chunk_size(tmp_path, chunk, monkeypatch):
    """The read loop is the part a one chunk fixture never exercises.

    Every other member in this suite is a few hundred bytes against a read chunk of a
    megabyte, so the loop body runs once and the accumulation across chunks is graded
    by nothing. Sweeping the constant is what makes the loop observable, and the
    smallest setting is the arm that matters because it is the one that removes the
    single pass entirely.
    """
    payload = ROWS * 400
    p = write_zip(tmp_path / "chunked.zip", payload=payload)
    with zipfile.ZipFile(p) as zf:
        compressed = zf.infolist()[0].compress_size

    monkeypatch.setattr(verify, "READ_CHUNK", chunk)
    check = verify.check_members(p)[0]

    assert check.ok is True
    assert check.recomputed_size == len(payload)
    if chunk < compressed:
        # The arm really did read in more than one pass, which is the precondition
        # this test rests on rather than assumes.
        assert compressed // chunk > 1


def test_check_shape_refuses_a_path_that_was_never_written(tmp_path):
    """A landing step that failed silently hands this function a path with no file.

    The short circuit on is_file is what keeps that a refusal rather than a traceback.
    Written as a test because the obvious spelling of the guard reaches stat first and
    raises, and a route that raises is not a route that reported.
    """
    assert verify.check_shape(tmp_path / "never-written.zip") is False


def test_check_shape_refuses_a_valid_archive_holding_no_members(tmp_path):
    """An empty archive is a well formed zip and it is not a month of flights."""
    p = tmp_path / "zeromembers.zip"
    with zipfile.ZipFile(p, "w"):
        pass

    assert zipfile.is_zipfile(p) is True
    assert verify.check_shape(p) is False

    report = verify.verify_landed(p, p.stat().st_size)
    assert report.ok is False
    assert "shape" in report.failures()


def test_check_shape_refuses_an_archive_whose_directory_will_not_read(tmp_path):
    """is_zipfile looks for the end record and does not parse the directory.

    So a file can pass that test and still raise when it is opened, which is the one
    path through check_shape that depends on catching BadZipFile.
    """
    p = write_zip(tmp_path / "badcd.zip")
    raw = bytearray(p.read_bytes())
    at = raw.find(b"PK\x01\x02")
    assert at != -1
    raw[at + 1] = 0x58
    p.write_bytes(bytes(raw))

    assert zipfile.is_zipfile(p) is True
    with pytest.raises(zipfile.BadZipFile):
        with zipfile.ZipFile(p):
            pass
    assert verify.check_shape(p) is False


def test_no_file_small_enough_to_fail_the_size_guard_can_be_a_zip(tmp_path):
    """Why the size guard in check_shape is a fast path and not a check.

    A mutation pass survives widening that guard, and the reason is that it cannot
    discriminate: the shortest possible zip is a 22 byte end record, so every file the
    guard would catch is already refused by is_zipfile. Recorded as a count rather
    than as the word unreachable.
    """
    smallest = tmp_path / "smallest.zip"
    with zipfile.ZipFile(smallest, "w"):
        pass
    assert smallest.stat().st_size == 22

    for n in range(0, 22):
        p = tmp_path / f"short-{n}.bin"
        p.write_bytes(b"P" * n)
        assert zipfile.is_zipfile(p) is False
        assert verify.check_shape(p) is False


def test_the_unread_sentinel_cannot_collide_with_a_real_checksum(tmp_path):
    """Grades the property rather than the constant.

    The existing broken stream test compares the recorded value against UNREAD, so it
    agrees with itself whatever UNREAD is set to. What matters is that the sentinel is
    outside the range a CRC32 can take, and that a member carrying it also carries a
    reason.
    """
    assert verify.UNREAD < 0
    assert not 0 <= verify.UNREAD <= 0xFFFFFFFF

    p = write_zip(tmp_path / "unread.zip")
    raw = bytearray(p.read_bytes())
    with zipfile.ZipFile(p) as zf:
        info = zf.infolist()[0]
    with open(p, "rb") as fh:
        start = verify._member_data_offset(fh, info)
    raw[start + 5] ^= 0x40
    p.write_bytes(bytes(raw))

    check = verify.check_members(p)[0]
    assert check.recomputed_crc32 < 0
    assert check.recomputed_size < 0
    assert check.note != ""
    assert check.crc_agrees is False


def test_a_member_check_cannot_be_edited_after_it_is_built(tmp_path):
    """Every check in this file reads these objects, so one that could be mutated in
    place would change what the others see. The guard changes no answer, which is why
    it has to be graded directly rather than through one.
    """
    p = write_zip(tmp_path / "frozen.zip")
    check = verify.check_members(p)[0]

    with pytest.raises(dataclasses.FrozenInstanceError):
        check.recomputed_crc32 = check.declared_crc32


def test_a_local_header_cut_in_half_is_refused_rather_than_guessed(tmp_path):
    """The truncation shape the member route used to answer confidently.

    A file cut off inside a member's local header gives a short read. The name and
    extra length slices then clamp to empty, int.from_bytes of nothing is zero, and
    the offset comes back wrong by the length of the member name with nothing saying
    so. A module whose whole job is refusing a transfer it cannot confirm has to
    refuse this one.
    """
    src = write_zip(tmp_path / "whole.zip")
    with zipfile.ZipFile(src) as zf:
        info = zf.infolist()[0]
    raw = src.read_bytes()

    stub = tmp_path / "stub.zip"
    stub.write_bytes(raw[: info.header_offset + 25])

    with open(stub, "rb") as fh:
        assert len(fh.read(30)) == 25  # the precondition, stated rather than assumed
        fh.seek(0)
        with pytest.raises(verify.VerifyFailed) as caught:
            verify._member_data_offset(fh, info)

    assert "truncated" in str(caught.value)
