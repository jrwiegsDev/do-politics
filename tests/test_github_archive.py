"""Tests for downloading a GitHub repository at one commit and reading it in memory.

No test here touches the network: read_url is replaced, and archives are
built in memory.
"""

import io
import tarfile
import urllib.request

import pytest

from ingest import github_archive
from ingest.fetch import Download
from ingest.user_agent import USER_AGENT

REPO = "jrwiegsDev/state-officeholders"
SHA = "9fcb0d4c08fb3ee5c58947345bcab441b08dda70"


def archive(files: dict[str, str], top: str = "repo-9fcb0d4") -> bytes:
    """Return a .tar.gz shaped like GitHub's: everything inside one top folder."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            member = tarfile.TarInfo(f"{top}/{name}")
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
        folder = tarfile.TarInfo(f"{top}/data/old")
        folder.type = tarfile.DIRTYPE
        tar.addfile(folder)
    return buffer.getvalue()


def test_the_latest_commit_comes_from_githubs_api(monkeypatch):
    asked = []

    def fake_read_url(request, timeout, max_bytes=None):
        asked.append(request)
        return Download(request.full_url, f'{{"sha": "{SHA}"}}'.encode())

    monkeypatch.setattr(github_archive, "read_url", fake_read_url)

    assert github_archive.latest_commit(REPO) == SHA
    assert asked[0].full_url == f"https://api.github.com/repos/{REPO}/commits/main"
    assert asked[0].get_header("User-agent") == USER_AGENT


def test_the_archive_is_downloaded_for_that_exact_commit(monkeypatch):
    asked = []
    body = archive({"data/il.yaml": "state: IL"})

    def fake_read_url(request, timeout, max_bytes=None):
        asked.append((request, max_bytes))
        return Download(request.full_url, body)

    monkeypatch.setattr(github_archive, "read_url", fake_read_url)
    monkeypatch.setattr(github_archive, "sleep", lambda seconds: None)

    assert github_archive.download(REPO, SHA, 1_000) == body
    request, max_bytes = asked[0]
    assert request.full_url == f"https://codeload.github.com/{REPO}/tar.gz/{SHA}"
    assert max_bytes == 1_000


def test_a_web_page_instead_of_an_archive_is_refused(monkeypatch):
    def refused(request, timeout, max_bytes=None):
        return Download(request.full_url, b"<html>Request Rejected</html>")

    monkeypatch.setattr(github_archive, "read_url", refused)
    monkeypatch.setattr(github_archive, "sleep", lambda seconds: None)

    with pytest.raises(github_archive.NotAnArchive):
        github_archive.download(REPO, SHA, 1_000)


def test_a_commit_that_is_not_a_full_sha_is_refused(monkeypatch):
    def odd_answer(request, timeout, max_bytes=None):
        return Download(request.full_url, b'{"sha": "main"}')

    monkeypatch.setattr(github_archive, "read_url", odd_answer)

    with pytest.raises(ValueError, match="not a commit"):
        github_archive.latest_commit(REPO)


def test_github_requests_carry_our_user_agent_and_ask_for_json():
    request = github_archive.github_request("https://api.github.com/")

    assert isinstance(request, urllib.request.Request)
    assert request.get_header("User-agent") == USER_AGENT
    assert request.get_header("Accept") == "application/vnd.github+json"


def test_only_the_files_picked_are_read_by_the_names_given():
    seen = []

    def wanted(parts):
        seen.append(parts)
        return parts[-1].upper() if parts[0] == "data" else None

    files = github_archive.read_files(
        archive({"data/il.yaml": "state: IL", "README.md": "# repo"}), wanted, 1_000
    )

    assert files == {"IL.YAML": b"state: IL"}
    # The top folder is taken off, and folders are never offered.
    assert sorted(seen) == [("README.md",), ("data", "il.yaml")]


def test_a_file_larger_than_the_limit_is_left_out():
    files = github_archive.read_files(
        archive({"data/big.yaml": "x" * 50}), lambda parts: parts[-1], 10
    )

    assert files == {}
