"""Grades the landing entry point, which is the thing that decides what counts as landed.

Every check in this repository is reachable from land_month. A check with no caller
would score well against its own tests forever and never run against a real file, so
these drive the entry point rather than the modules under it.

No network. The publisher probe is replaced and the archive is built on disk.
"""

import zipfile

import pytest

from flightdelay import fetch, verify
from flightdelay.bts_source import CSV_MEMBER_PREFIX, REQUIRED_COLUMNS, Month

HEADER = ",".join(["Year", "Quarter"] + list(REQUIRED_COLUMNS))


def build_archive(path, header=HEADER):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{CSV_MEMBER_PREFIX}_(1987_present)_2026_9.csv", header + "\n2026,3\n")
        zf.writestr("readme.html", "<html>readme</html>")
    return path


def plant(monkeypatch, tmp_path, month, status=200, header=HEADER, length=None):
    """Put an archive where land_month will look for it and fake the probe."""
    target = tmp_path / "raw" / "bts_ontime" / f"year={month.year}" / f"month={month.month:02d}"
    archive = build_archive(target / month.filename, header=header)
    size = archive.stat().st_size if length is None else length

    def fake_head(url):
        return fetch.HeadResult(
            url=url,
            status=status,
            content_length=size,
            content_type="application/x-zip-compressed",
            etag='"abc:0"',
            last_modified="Thu, 19 Nov 2026 14:28:38 GMT",
        )

    monkeypatch.setattr(fetch, "head", fake_head)
    return archive


def test_a_good_month_lands_and_carries_every_result(monkeypatch, tmp_path):
    month = Month(2026, 9)
    plant(monkeypatch, tmp_path, month)

    landed = fetch.land_month(month, tmp_path)

    assert landed.container == "raw"
    assert landed.report.route_results == {"shape": True, "size": True}
    assert landed.schema.missing_required == []
    assert landed.publisher_identity["etag"] == '"abc:0"'


def test_a_refused_month_lands_nothing(monkeypatch, tmp_path):
    """The status is the only thing that separates a month from a web page."""
    month = Month(2026, 10)

    def fake_head(url):
        return fetch.HeadResult(
            url=url, status=404, content_length=108449,
            content_type="text/html", etag=None, last_modified=None,
        )

    monkeypatch.setattr(fetch, "head", fake_head)

    with pytest.raises(verify.VerifyFailed) as exc:
        fetch.land_month(month, tmp_path)
    assert "404" in str(exc.value)
    assert not (tmp_path / "raw").exists()


def test_a_length_mismatch_refuses_the_month(monkeypatch, tmp_path):
    """The file on disk is intact and the publisher says it should be longer.

    This is the cut off download case, and the landing has to refuse rather than
    write a manifest entry for a file it could not confirm.
    """
    month = Month(2026, 9)
    plant(monkeypatch, tmp_path, month, length=999999)

    with pytest.raises(verify.VerifyFailed) as exc:
        fetch.land_month(month, tmp_path)
    assert "size" in str(exc.value)


def test_a_renamed_column_refuses_the_month(monkeypatch, tmp_path):
    """Integrity passing and the dataset being wrong are different failures.

    Without this the month lands clean and the missing column surfaces whenever
    something downstream first reads it.
    """
    month = Month(2026, 9)
    plant(monkeypatch, tmp_path, month, header=HEADER.replace("Tail_Number", "TailNum"))

    with pytest.raises(verify.VerifyFailed) as exc:
        fetch.land_month(month, tmp_path)
    assert "Tail_Number" in str(exc.value)


def test_an_already_landed_month_is_not_downloaded_again(monkeypatch, tmp_path):
    """The raw container is write once by convention. A re landing has to be asked for."""
    month = Month(2026, 9)
    archive = plant(monkeypatch, tmp_path, month)

    def explode(*args, **kwargs):
        raise AssertionError("download was called for a month already on disk")

    monkeypatch.setattr(fetch, "download", explode)
    landed = fetch.land_month(month, tmp_path)
    assert landed.bytes_written == archive.stat().st_size


def test_a_partial_file_is_never_left_at_the_final_path(monkeypatch, tmp_path):
    """download writes beside the target and renames.

    Without that a transfer cut halfway leaves a short file at the path the next run
    reads as already landed, and the size route never gets asked.
    """
    import urllib.request

    class Boom:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, n):
            raise OSError("connection reset")

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: Boom())
    dest = tmp_path / "raw" / "x.zip"

    with pytest.raises(OSError):
        fetch.download("https://example.invalid/x.zip", dest)

    assert not dest.exists()


def test_a_rebuilt_month_is_reported_and_still_lands(monkeypatch, tmp_path):
    """The tell reports and does not refuse.

    A changed etag says the publisher rebuilt the file. It says nothing about whether
    the new one is worse, so refusing would turn a correction into an outage.
    """
    month = Month(2026, 9)
    plant(monkeypatch, tmp_path, month)

    landed = fetch.land_month(
        month,
        tmp_path,
        recorded_identity={"etag": '"old:0"', "last_modified": "Mon, 01 Jun 2026 00:00:00 GMT"},
    )

    assert set(landed.republication) == {"etag", "last_modified"}
    assert landed.republication["etag"]["recorded"] == '"old:0"'
    assert landed.report.route_results == {"shape": True, "size": True}


def test_an_unchanged_month_reports_nothing(monkeypatch, tmp_path):
    month = Month(2026, 9)
    archive = plant(monkeypatch, tmp_path, month)

    landed = fetch.land_month(
        month,
        tmp_path,
        recorded_identity={
            "etag": '"abc:0"',
            "last_modified": "Thu, 19 Nov 2026 14:28:38 GMT",
            "content_length": archive.stat().st_size,
        },
    )
    assert landed.republication == {}


def test_a_first_landing_has_nothing_to_compare_against(monkeypatch, tmp_path):
    """Silence rather than a guess. There is no earlier record on a first landing."""
    month = Month(2026, 9)
    plant(monkeypatch, tmp_path, month)
    landed = fetch.land_month(month, tmp_path)
    assert landed.republication == {}
