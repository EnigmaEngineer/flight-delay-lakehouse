"""Expands a landed archive's CSV member into bronze.

Auto Loader lists files and opens them. It cannot open a zip, so the raw container's
archives are unreadable to every downstream reader as they stand. This is the step
between them.

Raw keeps the publisher's bytes exactly as delivered and is never written to twice.
Bronze holds the expanded CSV under a name that carries its month, because the archive
also holds a readme whose name carries nothing and collides across months.

One member of one archive expands to roughly 280 MB against 30 MB compressed, so the
copy is streamed in chunks and nothing here holds a whole member in memory.

On the CRC. zipfile.open verifies each member's CRC itself and raises BadZipFile
before handing back the last chunk, so a comparison written on top of it would be
reporting zipfile's verdict under its own name. verify.py owns that route and does it
against the archive directory's own arithmetic. What this adds instead is the member's
declared uncompressed size out of the central directory against the bytes that reached
bronze, which is a number from a different place in the file.
"""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import Path

from .adls_layout import LandedPath
from .bts_source import DATASET
from .schema_probe import csv_member_name

COPY_CHUNK = 1 << 20


class ExpandFailed(Exception):
    """The member did not reach bronze intact."""


def bronze_csv(dataset: str, year: int, month: int) -> LandedPath:
    """Where the expanded CSV for one month lives.

    Same Hive style prefix as raw so a reader can hold one path convention, and a
    flat name underneath carrying the month. Auto Loader reads the container and the
    directory name is not load bearing for it, but a human reading the container is
    the reason the month is in the file name.
    """
    return LandedPath(
        "bronze", f"{dataset}/year={year}/month={month:02d}/{year}_{month:02d}_ontime.csv"
    )


@dataclass(frozen=True)
class ExpandResult:
    member: str
    destination: str
    declared_size: int
    written_size: int

    @property
    def ok(self) -> bool:
        return self.declared_size == self.written_size


def expand_month(archive: Path, destination: Path) -> ExpandResult:
    """Stream the on time performance CSV out of one archive into one file.

    The destination's parent is created and an existing destination is overwritten.
    Bronze is derived rather than delivered, so rebuilding it is always allowed and a
    half written file from a killed run would otherwise be read as input.
    """
    archive = Path(archive)
    destination = Path(destination)
    member = csv_member_name(archive)

    with zipfile.ZipFile(archive) as zf:
        info = zf.getinfo(member)
        destination.parent.mkdir(parents=True, exist_ok=True)
        written = 0
        # The temporary name means a killed run leaves no file that looks finished.
        staging = destination.with_suffix(destination.suffix + ".partial")
        with zf.open(member, "r") as src, open(staging, "wb") as out:
            while True:
                chunk = src.read(COPY_CHUNK)
                if not chunk:
                    break
                out.write(chunk)
                written += len(chunk)

    if written != info.file_size:
        staging.unlink(missing_ok=True)
        raise ExpandFailed(
            f"{member} declared {info.file_size} bytes and {written} reached bronze"
        )
    staging.replace(destination)
    return ExpandResult(
        member=member,
        destination=str(destination),
        declared_size=info.file_size,
        written_size=written,
    )


def expand_landed_month(landing_root: Path, year: int, month: int, filename: str) -> ExpandResult:
    """Expand one month that is already in the raw container."""
    from .adls_layout import raw_archive

    archive = raw_archive(DATASET, year, month, filename).as_local(Path(landing_root))
    target = bronze_csv(DATASET, year, month).as_local(Path(landing_root))
    return expand_month(archive, target)
