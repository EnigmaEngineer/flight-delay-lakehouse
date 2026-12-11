"""Reads the header out of a landed archive without expanding it.

An archive can pass every integrity route and still be the wrong file. The routes in
verify.py compare the bytes against the publisher's own arithmetic over those same
bytes, which says the transfer was clean and says nothing about what arrived.

So this reads the first line of the CSV member and reports which of the columns the
later layers depend on are actually there. A renamed field upstream is the failure
this project is built to make visible rather than absorb, and the cheapest place to
see it is the header.

The member is streamed and the read stops at the first newline, so the cost is a few
kilobytes against an expanded size of roughly 280 MB.
"""

from __future__ import annotations

import csv
import io
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .bts_source import CSV_MEMBER_PREFIX, GRADING_COLUMN, REQUIRED_COLUMNS

HEADER_READ_LIMIT = 1 << 16


class NoCsvMember(Exception):
    """The archive holds no member that looks like the on time performance CSV."""


def csv_member_name(path: Path) -> str:
    with zipfile.ZipFile(Path(path)) as zf:
        names = [
            n
            for n in zf.namelist()
            if n.startswith(CSV_MEMBER_PREFIX) and n.lower().endswith(".csv")
        ]
    if not names:
        raise NoCsvMember(f"{path} holds no {CSV_MEMBER_PREFIX} csv member")
    if len(names) > 1:
        raise NoCsvMember(f"{path} holds {len(names)} csv members, expected one")
    return names[0]


def read_header(path: Path) -> list:
    """The CSV header as a list of column names.

    The header is quoted and the reader is given the real dialect rather than a split
    on commas, because a quoted field holding a comma would otherwise come back as
    two columns and the missing column report would be nonsense.
    """
    member = csv_member_name(path)
    with zipfile.ZipFile(Path(path)) as zf:
        with zf.open(member, "r") as fh:
            buf = b""
            while b"\n" not in buf and len(buf) < HEADER_READ_LIMIT:
                chunk = fh.read(4096)
                if not chunk:
                    break
                buf += chunk
    line = buf.split(b"\n", 1)[0].decode("utf-8-sig").rstrip("\r")
    return next(csv.reader(io.StringIO(line)))


@dataclass
class SchemaReport:
    member: str
    column_count: int
    missing_required: list
    grading_column_present: bool
    first_columns: list

    @property
    def ok(self) -> bool:
        return not self.missing_required and self.grading_column_present


def probe(path: Path) -> SchemaReport:
    columns = read_header(path)
    present = set(columns)
    return SchemaReport(
        member=csv_member_name(path),
        column_count=len(columns),
        missing_required=[c for c in REQUIRED_COLUMNS if c not in present],
        grading_column_present=GRADING_COLUMN in present,
        first_columns=columns[:6],
    )
