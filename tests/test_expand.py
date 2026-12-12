import zipfile

import pytest

from flightdelay.expand import ExpandFailed, bronze_csv, expand_month
from flightdelay.schema_probe import NoCsvMember

MEMBER = "On_Time_Reporting_Carrier_On_Time_Performance_(1987_present)_2026_9.csv"
BODY = b"FlightDate,Origin,Dest\n2026-09-01,ATL,ORD\n2026-09-01,ORD,DEN\n"


def _archive(tmp_path, body=BODY, extra_readme=True):
    path = tmp_path / "2026_9.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(MEMBER, body)
        if extra_readme:
            zf.writestr("readme.html", b"<html>not the data</html>")
    return path


def test_the_csv_member_reaches_bronze_byte_for_byte(tmp_path):
    out = tmp_path / "bronze" / "2026_09_ontime.csv"
    result = expand_month(_archive(tmp_path), out)
    assert out.read_bytes() == BODY
    assert result.ok
    assert result.declared_size == len(BODY) == result.written_size
    assert result.member == MEMBER


def test_the_readme_is_left_behind(tmp_path):
    # The readme is byte identical across every month and its name carries no month,
    # so expanding it would collide. Only the CSV crosses into bronze.
    out = tmp_path / "bronze" / "2026_09_ontime.csv"
    expand_month(_archive(tmp_path), out)
    assert sorted(p.name for p in out.parent.iterdir()) == ["2026_09_ontime.csv"]


def test_an_archive_with_no_csv_refuses(tmp_path):
    path = tmp_path / "empty.zip"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("readme.html", b"nothing here")
    with pytest.raises(NoCsvMember):
        expand_month(path, tmp_path / "out.csv")


def test_a_corrupted_member_does_not_leave_a_finished_looking_file(tmp_path):
    # zipfile verifies the member CRC and raises before the last chunk, so the failure
    # arrives as an exception. What matters is that nothing at the destination name
    # looks like a complete expansion afterwards.
    path = _archive(tmp_path)
    raw = bytearray(path.read_bytes())
    # Flip a byte inside the deflate stream, past the local header.
    raw[45] ^= 0xFF
    path.write_bytes(bytes(raw))
    out = tmp_path / "bronze" / "2026_09_ontime.csv"
    with pytest.raises(Exception):
        expand_month(path, out)
    assert not out.exists()


def test_a_truncated_write_is_caught_by_the_declared_size(tmp_path, monkeypatch):
    # The independent number is the uncompressed size in the central directory. Patch
    # the copy to stop early and the comparison has to refuse.
    import flightdelay.expand as ex

    out = tmp_path / "bronze" / "2026_09_ontime.csv"
    # Built before the patch goes on. writestr opens a write handle through the same
    # method, so patching first breaks the fixture rather than the copy.
    archive = _archive(tmp_path)
    monkeypatch.setattr(ex, "COPY_CHUNK", 8)
    real_open = zipfile.ZipFile.open

    class ShortReader:
        def __init__(self, inner):
            self.inner = inner
            self.calls = 0

        def read(self, n):
            self.calls += 1
            return b"" if self.calls > 2 else self.inner.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def patched(self, name, mode="r", *a, **kw):
        return ShortReader(real_open(self, name, mode, *a, **kw))

    monkeypatch.setattr(zipfile.ZipFile, "open", patched)
    with pytest.raises(ExpandFailed) as err:
        expand_month(archive, out)
    assert "reached bronze" in str(err.value)
    assert not out.exists()


def test_a_rerun_overwrites_rather_than_appending(tmp_path):
    # Bronze is derived, so rebuilding it is always allowed. A half written file from
    # a killed run would otherwise be read as input.
    out = tmp_path / "bronze" / "2026_09_ontime.csv"
    archive = _archive(tmp_path)
    expand_month(archive, out)
    expand_month(archive, out)
    assert out.read_bytes() == BODY


def test_no_partial_file_survives_a_success(tmp_path):
    out = tmp_path / "bronze" / "2026_09_ontime.csv"
    expand_month(_archive(tmp_path), out)
    assert not list(out.parent.glob("*.partial"))


def test_the_bronze_key_carries_the_month_and_the_container():
    landed = bronze_csv("bts_ontime", 2026, 9)
    assert landed.container == "bronze"
    assert landed.key == "bts_ontime/year=2026/month=09/2026_09_ontime.csv"
    assert "2026_09" in landed.key


def test_a_destination_several_directories_deep_is_created(tmp_path):
    # Bronze keeps a Hive style prefix, so the destination is three levels below the
    # container and none of them exists on a first run.
    out = tmp_path / "bronze" / "bts_ontime" / "year=2026" / "month=09" / "2026_09_ontime.csv"
    expand_month(_archive(tmp_path), out)
    assert out.read_bytes() == BODY


def test_an_expand_result_cannot_be_edited_after_the_fact():
    from flightdelay.expand import ExpandResult

    result = ExpandResult(member="m", destination="d", declared_size=1, written_size=1)
    with pytest.raises(Exception):
        result.written_size = 2
