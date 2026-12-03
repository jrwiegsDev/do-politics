"""Tests for the shared Census TIGER/Line download.

No test here touches the network: read_url is replaced with a stand-in that
records each request and answers with a tiny zip file.
"""

import io
import urllib.error
import zipfile

import pytest

from ingest import tiger
from ingest.fetch import Download
from ingest.user_agent import USER_AGENT


def zip_holding(name: str) -> bytes:
    """Return the bytes of a zip file holding one small file named <name>.shp."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{name}.shp", b"not a real shapefile")
    return buffer.getvalue()


@pytest.fixture
def downloads(monkeypatch, tmp_path):
    """Save files to a temporary folder, and return the requests made."""
    requests = []

    def fake_read_url(request, timeout, max_bytes=None):
        requests.append(request)
        name = request.full_url.rsplit("/", 1)[-1].removesuffix(".zip")
        return Download(request.full_url, zip_holding(name))

    monkeypatch.setattr(tiger, "DATA_DIR", tmp_path)
    monkeypatch.setattr(tiger, "read_url", fake_read_url)
    return requests


def test_a_file_comes_from_its_folder_in_its_release(downloads):
    tiger.fetch("SLDU", "tl_2026_17_sldu", 2026)

    assert [request.full_url for request in downloads] == [
        "https://www2.census.gov/geo/tiger/TIGER2026/SLDU/tl_2026_17_sldu.zip"
    ]


def test_the_download_says_who_is_asking(downloads):
    tiger.fetch("CD", "tl_2026_17_cd120", 2026)

    # urllib stores header names with only the first letter capitalized.
    assert downloads[0].get_header("User-agent") == USER_AGENT


def test_the_unzipped_shapefile_is_returned(downloads, tmp_path):
    path = tiger.fetch("CD", "tl_2026_17_cd120", 2026)

    assert path == tmp_path / "tl_2026_17_cd120" / "tl_2026_17_cd120.shp"
    assert path.exists()


def test_a_file_already_on_disk_is_not_downloaded_again(downloads):
    tiger.fetch("CD", "tl_2026_17_cd120", 2026)
    tiger.fetch("CD", "tl_2026_17_cd120", 2026)

    assert len(downloads) == 1


def test_only_the_zip_and_its_folder_are_left(downloads, tmp_path):
    tiger.fetch("CD", "tl_2026_17_cd120", 2026)

    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "tl_2026_17_cd120",
        "tl_2026_17_cd120.zip",
    ]


def test_a_failed_download_leaves_nothing_behind(monkeypatch, tmp_path):
    def unreachable(request, timeout, max_bytes=None):
        raise urllib.error.URLError("no route to host")

    monkeypatch.setattr(tiger, "DATA_DIR", tmp_path)
    monkeypatch.setattr(tiger, "read_url", unreachable)

    with pytest.raises(urllib.error.URLError):
        tiger.fetch("CD", "tl_2026_17_cd120", 2026)

    assert list(tmp_path.iterdir()) == []
