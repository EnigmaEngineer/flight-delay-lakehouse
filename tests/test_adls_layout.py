"""The landing root and the storage account have to agree on every relative path.

If they drift, work verified locally lands somewhere the external locations do not
cover and the failure appears as a permission error on a cluster.
"""

from pathlib import PurePosixPath

from flightdelay import adls_layout
from flightdelay.bts_source import DATASET


def test_the_abfss_and_local_forms_share_the_same_key():
    p = adls_layout.raw_archive(DATASET, 2026, 9, "2026_9.zip")
    remote = p.as_abfss("stflightdelaydev01234")
    local = PurePosixPath(p.as_local("/landing").as_posix())

    assert remote.endswith(p.key)
    assert str(local).endswith(p.key)
    assert remote.startswith(f"abfss://{p.container}@")


def test_the_month_is_zero_padded_so_prefixes_sort():
    """month=9 and month=10 sort the wrong way as strings and a reader listing a
    prefix range gets them out of order."""
    assert "month=09" in adls_layout.raw_archive(DATASET, 2026, 9, "x.zip").key
    assert "month=10" in adls_layout.raw_archive(DATASET, 2026, 10, "x.zip").key


def test_raw_is_the_container_the_publisher_archive_lands_in():
    assert adls_layout.raw_archive(DATASET, 2026, 9, "x.zip").container == "raw"
    assert "raw" in adls_layout.CONTAINERS


def test_the_container_list_has_no_duplicates():
    assert len(set(adls_layout.CONTAINERS)) == len(adls_layout.CONTAINERS)


def test_a_landed_path_is_immutable():
    """The raw container is write once by convention and a path object that can be
    edited in place invites a caller to retarget one after it was verified."""
    p = adls_layout.raw_archive(DATASET, 2026, 9, "x.zip")
    try:
        p.container = "bronze"
    except Exception as exc:
        assert "cannot assign" in str(exc) or "frozen" in str(exc).lower()
    else:
        raise AssertionError("LandedPath allowed a field to be reassigned")
