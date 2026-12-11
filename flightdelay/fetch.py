"""Lands one month of BTS on time performance into the raw container.

Standard library only. This step runs before any cluster exists and a dependency
here would have to be installed on whatever is doing the landing.

The landing is refused rather than recorded when a route fails. A landing step that
writes a manifest entry for a file it could not verify is worse than one that writes
nothing, because the next layer reads the manifest and not the file.
"""

from __future__ import annotations

import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from . import adls_layout, schema_probe, verify
from .bts_source import DATASET, Month

USER_AGENT = "flight-delay-lakehouse landing client"
TIMEOUT = 120


@dataclass
class HeadResult:
    url: str
    status: int
    content_length: int | None
    content_type: str | None
    etag: str | None
    last_modified: str | None

    def as_identity(self) -> dict:
        """The publisher's own view of this file, for the manifest."""
        return {
            "content_length": self.content_length,
            "etag": self.etag,
            "last_modified": self.last_modified,
        }


def _request(url: str, method: str) -> urllib.request.Request:
    return urllib.request.Request(url, method=method, headers={"User-Agent": USER_AGENT})


def head(url: str) -> HeadResult:
    """Ask the publisher about a file without taking the payload.

    A missing month answers in the 400s and urllib raises on that, so the error is
    turned back into a result. The status is what the caller has to read, because the
    body of a refusal is a web page of a believable size.
    """
    try:
        with urllib.request.urlopen(_request(url, "HEAD"), timeout=TIMEOUT) as resp:
            headers = resp.headers
            status = resp.status
    except urllib.error.HTTPError as exc:
        headers = exc.headers
        status = exc.code

    raw_length = headers.get("Content-Length") if headers else None
    return HeadResult(
        url=url,
        status=status,
        content_length=int(raw_length) if raw_length is not None else None,
        content_type=headers.get("Content-Type") if headers else None,
        etag=headers.get("ETag") if headers else None,
        last_modified=headers.get("Last-Modified") if headers else None,
    )


def download(url: str, dest: Path, chunk: int = 1 << 20) -> int:
    """Stream a URL to dest and return the bytes written.

    Writes beside the target and renames, so an interrupted transfer cannot leave a
    short file sitting at the path a later run reads as landed.
    """
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_suffix(dest.suffix + ".partial")
    written = 0
    with urllib.request.urlopen(_request(url, "GET"), timeout=TIMEOUT) as resp:
        with open(partial, "wb") as out:
            while True:
                buf = resp.read(chunk)
                if not buf:
                    break
                out.write(buf)
                written += len(buf)
    partial.replace(dest)
    return written


@dataclass
class Landing:
    month: str
    url: str
    container: str
    key: str
    bytes_written: int
    publisher_identity: dict
    report: verify.Report
    schema: schema_probe.SchemaReport
    # What the publisher's own view of this file did since a previous landing recorded
    # it. Empty when nothing moved and when there is nothing to compare against.
    republication: dict


def land_month(
    month: Month,
    root: Path,
    force: bool = False,
    recorded_identity: dict | None = None,
) -> Landing:
    """HEAD, download, then verify. Raises if any route fails.

    A returned Landing has passed everything, which is why it carries no overall
    verdict of its own. A field that cannot be false is a field a caller trusts for
    the wrong reason.

    recorded_identity is what a previous landing wrote down about this month. When it
    is given, the publisher's validators are compared against it and the difference
    travels on the result. It does not refuse the month. A changed etag means the
    publisher rebuilt the file and says nothing about whether the new one is worse,
    so this is reported for a person to read and not treated as a failure.

    force re landing matters because the raw container is write once by convention
    and a corrected month is a new fact rather than an overwrite. The caller has to
    say so out loud.
    """
    probe = head(month.url)
    if probe.status != 200:
        raise verify.VerifyFailed(
            f"{month} refused with status {probe.status}, nothing landed"
        )

    target = adls_layout.raw_archive(DATASET, month.year, month.month, month.filename)
    local = target.as_local(root)
    if local.exists() and not force:
        written = local.stat().st_size
    else:
        written = download(month.url, local)

    report = verify.verify_landed(local, probe.content_length)
    if not report.ok:
        raise verify.VerifyFailed(
            f"{month} landed at {local} and failed {report.failures()}"
        )

    # Integrity says the transfer was clean. It does not say what arrived, so the
    # header is read before the month counts as landed.
    schema = schema_probe.probe(local)
    if not schema.ok:
        raise verify.VerifyFailed(
            f"{month} is missing required columns {schema.missing_required} "
            f"and grading column present is {schema.grading_column_present}"
        )

    moved = verify.republished_since(recorded_identity or {}, probe.as_identity())

    return Landing(
        month=str(month),
        url=month.url,
        container=target.container,
        key=target.key,
        bytes_written=written,
        publisher_identity=probe.as_identity(),
        report=report,
        schema=schema,
        republication=moved,
    )
