"""Download a GitHub repository at one exact commit, and read its files in memory.

The loaders for state-officeholders and Open States use it the same way: ask
GitHub for the newest commit on main, download the archive at that commit,
and record the commit, so each run says exactly which version it loaded.
"""

import io
import json
import re
import tarfile
import urllib.request
from collections.abc import Callable
from pathlib import PurePosixPath
from time import sleep

from ingest.fetch import read_url
from ingest.user_agent import USER_AGENT

COMMIT_URL = "https://api.github.com/repos/{repo}/commits/main"
ARCHIVE_URL = "https://codeload.github.com/{repo}/tar.gz/{sha}"
TIMEOUT_SECONDS = 60
# A pause after each download, the same courtesy as the other loaders.
PAUSE_SECONDS = 1.0

# A .tar.gz starts with the gzip signature.
GZIP_SIGNATURE = b"\x1f\x8b"
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")


class NotAnArchive(ValueError):
    """GitHub answered with something other than the archive asked for."""


def github_request(url: str) -> urllib.request.Request:
    """Return a request with our User-Agent, which GitHub's API requires."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    return urllib.request.Request(url, headers=headers)


def latest_commit(repo: str) -> str:
    """Return the full id of the newest commit on the repository's main branch."""
    url = COMMIT_URL.format(repo=repo)
    body = read_url(github_request(url), timeout=TIMEOUT_SECONDS).body
    sha = json.loads(body).get("sha", "")
    if not FULL_SHA.match(sha):
        raise ValueError(f"GitHub's answer is not a commit id: {sha!r}")
    return sha


def download(repo: str, sha: str, max_bytes: int) -> bytes:
    """Download the repository's .tar.gz archive at one commit."""
    url = ARCHIVE_URL.format(repo=repo, sha=sha)
    body = read_url(github_request(url), TIMEOUT_SECONDS, max_bytes).body
    sleep(PAUSE_SECONDS)
    if not body.startswith(GZIP_SIGNATURE):
        raise NotAnArchive(f"{url} did not send a .tar.gz archive")
    return body


def read_files(
    archive: bytes,
    wanted: Callable[[tuple[str, ...]], str | None],
    max_file_bytes: int,
) -> dict[str, bytes]:
    """Return the archive's files that `wanted` picks, by the name it gives them.

    `wanted` gets a file's path below the archive's top folder, as parts
    (("data", "il.yaml")), and returns the name to keep it under, or None to
    leave it out. The archive is read in memory and never unpacked to disk,
    so a strange path inside it cannot write anywhere. Only regular files
    are read, and none larger than max_file_bytes.
    """
    files = {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        for member in tar.getmembers():
            if not member.isfile() or member.size > max_file_bytes:
                continue
            name = wanted(PurePosixPath(member.name).parts[1:])
            extracted = tar.extractfile(member) if name else None
            if name and extracted is not None:
                files[name] = extracted.read()
    return files
