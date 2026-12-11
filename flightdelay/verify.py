"""Checks a landed archive against something other than itself.

The obvious landing check hashes the file on disk and writes the hash down as the
truth. That records a truncated download as correct and every later verification
against that record agrees with it. So every route here compares the bytes on disk
against a number that came from somewhere else.

Three routes, and each one names what it cannot catch.

  size        the byte count the publisher advertised in its own response header
              against the bytes that reached disk. Catches a cut off transfer.
              Cannot catch a flipped byte, because the length does not move.

  member_crc  the CRC32 the publisher's zipper wrote into the archive directory
              against a CRC32 recomputed by decompressing the member here. The
              stored value is the publisher's arithmetic over the original bytes,
              so this catches corruption anywhere in the compressed payload.
              Cannot catch a publisher who rebuilt the archive from other content,
              because then both numbers move together.

  shape       the response was a zip at all. A missing month answers with a status
              in the 400s and a body of roughly 100 KB, which is a plausible file
              size, so a landing that reads the status as advisory lands an error
              page under a month prefix and nothing downstream notices until a
              parse fails three layers later.

What none of them catch is a corrected republication carrying a fresh checksum. The
only tell for that is the identity recorded alongside, and it is a tell rather than a
check. See republished_since.
"""

from __future__ import annotations

import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path

READ_CHUNK = 1 << 20


class VerifyFailed(Exception):
    """Raised when a landed file cannot be trusted. Never caught inside this module."""


#: recomputed value used when the member could not be read at all.
UNREAD = -1


@dataclass(frozen=True)
class MemberCheck:
    name: str
    declared_crc32: int
    declared_size: int
    recomputed_crc32: int
    recomputed_size: int
    # Empty when the two numbers were actually compared. Otherwise says why not, and
    # the manifest carries it, because a member nobody could read is not a member
    # that agreed.
    note: str = ""

    @property
    def crc_agrees(self) -> bool:
        return self.declared_crc32 == self.recomputed_crc32

    @property
    def size_agrees(self) -> bool:
        return self.declared_size == self.recomputed_size

    @property
    def ok(self) -> bool:
        return self.crc_agrees and self.size_agrees


@dataclass
class Report:
    route_results: dict = field(default_factory=dict)
    members: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(self.route_results.values()) and all(m.ok for m in self.members)

    def failures(self) -> list:
        out = [name for name, passed in self.route_results.items() if not passed]
        out += [f"member_crc:{m.name}" for m in self.members if not m.ok]
        return out


def check_size(path: Path, remote_content_length: int | None) -> bool:
    """Bytes on disk against the length the publisher advertised.

    A publisher that sends no length gets None and this route reports False rather
    than True, because a route that cannot run is not a route that passed.
    """
    if remote_content_length is None:
        return False
    return Path(path).stat().st_size == int(remote_content_length)


def check_shape(path: Path) -> bool:
    """Is this a zip, and does its directory read."""
    p = Path(path)
    if not p.is_file() or p.stat().st_size == 0:
        return False
    if not zipfile.is_zipfile(p):
        return False
    try:
        with zipfile.ZipFile(p) as zf:
            return len(zf.infolist()) > 0
    except zipfile.BadZipFile:
        return False


STORED = 0
DEFLATED = 8


def _member_data_offset(fh, info) -> int:
    """Where this member's compressed bytes start.

    The local header carries its own name and extra field lengths and they are not
    always the ones in the central directory, so they are read rather than taken
    from the ZipInfo.
    """
    fh.seek(info.header_offset)
    local = fh.read(30)
    # A read that comes back short is a file cut off inside this member's own header.
    # Without this the slices below clamp to empty, int.from_bytes of nothing is zero,
    # and the function returns a confident offset that is wrong by the name length.
    # Found by chasing a mutation survivor on the slice bound, 2026-12-11.
    if len(local) < 30:
        raise VerifyFailed(
            f"{info.filename} local header is truncated, {len(local)} bytes of 30"
        )
    if local[:4] != b"PK\x03\x04":
        raise VerifyFailed(f"{info.filename} has no local header at its recorded offset")
    name_len = int.from_bytes(local[26:28], "little")
    extra_len = int.from_bytes(local[28:30], "little")
    return info.header_offset + 30 + name_len + extra_len


def check_members(path: Path) -> list:
    """Recompute each member's CRC32 from the compressed bytes and compare.

    The member is decompressed here rather than through zipfile.open, and the reason
    is the whole point of this route. zipfile.open checks the CRC itself and raises
    BadZipFile when it disagrees, so a comparison written on top of it can never see
    two different numbers. It would report the stored value back as though it had
    been recomputed, which is a manifest field that cannot disagree with the one
    beside it.

    A compression method this cannot read is reported as a member that failed rather
    than skipped, because a route that silently passes on what it did not read is
    the thing this module exists to avoid.
    """
    checks = []
    with zipfile.ZipFile(Path(path)) as zf:
        infos = [i for i in zf.infolist() if not i.is_dir()]

    with open(Path(path), "rb") as fh:
        for info in infos:
            start = _member_data_offset(fh, info)
            fh.seek(start)
            remaining = info.compress_size
            crc = 0
            size = 0

            if info.compress_type == DEFLATED:
                engine = zlib.decompressobj(-zlib.MAX_WBITS)
            elif info.compress_type == STORED:
                engine = None
            else:
                checks.append(
                    MemberCheck(
                        name=info.filename,
                        declared_crc32=info.CRC,
                        declared_size=info.file_size,
                        recomputed_crc32=UNREAD,
                        recomputed_size=UNREAD,
                        note=f"unsupported compression method {info.compress_type}",
                    )
                )
                continue

            # Corruption inside a deflate stream usually breaks the stream rather
            # than producing different bytes, so the common failure arrives here as
            # an exception. It is a member that failed its check and not an error
            # for the caller to handle.
            try:
                while remaining > 0:
                    chunk = fh.read(min(READ_CHUNK, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    out = engine.decompress(chunk) if engine is not None else chunk
                    crc = zlib.crc32(out, crc)
                    size += len(out)

                if engine is not None:
                    tail = engine.flush()
                    crc = zlib.crc32(tail, crc)
                    size += len(tail)
            except zlib.error as exc:
                checks.append(
                    MemberCheck(
                        name=info.filename,
                        declared_crc32=info.CRC,
                        declared_size=info.file_size,
                        recomputed_crc32=UNREAD,
                        recomputed_size=UNREAD,
                        note=f"decompression failed, {exc}",
                    )
                )
                continue

            checks.append(
                MemberCheck(
                    name=info.filename,
                    declared_crc32=info.CRC,
                    declared_size=info.file_size,
                    recomputed_crc32=crc & 0xFFFFFFFF,
                    recomputed_size=size,
                )
            )
    return checks


def verify_landed(path: Path, remote_content_length: int | None) -> Report:
    """Run every route over one landed archive.

    Order matters. The shape route runs first because the member route cannot read a
    directory that is not there, and a 400s error page landed under a month prefix
    would otherwise raise instead of reporting.
    """
    report = Report()
    report.route_results["shape"] = check_shape(path)
    report.route_results["size"] = check_size(path, remote_content_length)
    if report.route_results["shape"]:
        report.members = check_members(path)
    return report


def republished_since(recorded: dict, current: dict) -> dict:
    """Compare a recorded publisher identity against a fresh HEAD.

    This is a tell and not a check. It says the publisher's own view of the file
    moved, which is the only cheap signal that a month was corrected after we landed
    it. It cannot say what changed, and a republication carrying the same validators
    is invisible to it.

    Returns the fields that moved. An empty dict means nothing visible changed.
    """
    moved = {}
    for field_name in ("etag", "last_modified", "content_length"):
        was = recorded.get(field_name)
        now = current.get(field_name)
        if was is None or now is None:
            continue
        if str(was) != str(now):
            moved[field_name] = {"recorded": was, "current": now}
    return moved
