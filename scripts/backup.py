"""Make the monthly backup: export production, keep a copy on this Mac, and prove it restores.

Run by launchd on the 4th of each month (ops/launchd/org.dopolitics.backup.plist),
or by hand from the project folder, with Docker installed:

    uv run --env-file .env python -m scripts.backup

1. Asks Render to export dopolitics-db (a pg_dump in directory format, gzipped).
2. Downloads it into ~/Backups/dopolitics, outside iCloud.
3. Restores it into a scratch database in the local Docker Postgres and
   compares every table's row count with production (scripts.table_counts).
4. Drops the scratch database and shows a macOS notification with the result.

The Render API key comes from the login Keychain, under the service name
"dopolitics-render-api", and is never printed or written to disk. The key
needs Postgres read access and Postgres export create access.

See "Monthly backup" in docs/operations.md.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ingest.fetch import read_url
from ingest.user_agent import USER_AGENT

API = "https://api.render.com/v1"
DATABASE_NAME = "dopolitics-db"
KEYCHAIN_SERVICE = "dopolitics-render-api"
BACKUP_FOLDER = Path.home() / "Backups" / "dopolitics"
SCRATCH_DATABASE = "dopolitics_restore_check"
CONTAINER_FOLDER = "/tmp/restore_check"

# An export of about 130 MB took a few minutes in November 2026.
EXPORT_TIMEOUT = timedelta(minutes=30)
POLL_SECONDS = 20
DOCKER_START_SECONDS = 120

PRODUCTION_COUNTS = (
    "render",
    "ssh",
    "dopolitics",
    "--output",
    "text",
    "--",
    "cd /opt/render/project/src && uv run --no-sync python -m scripts.table_counts",
)


def api_key() -> str:
    """Read the Render API key from the login Keychain."""
    found = subprocess.run(
        ("security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-w"),
        check=False,
        capture_output=True,
        text=True,
    )
    if found.returncode != 0:
        raise RuntimeError(
            f'no Keychain item named "{KEYCHAIN_SERVICE}"; see docs/operations.md'
        )
    return found.stdout.strip()


def render_api(key: str, method: str, path: str):
    """Call the Render API and return its JSON answer, or None when it sends no body."""
    request = urllib.request.Request(
        f"{API}{path}",
        method=method,
        headers={
            "Authorization": f"Bearer {key}",
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    body = read_url(request, timeout=60).body
    return json.loads(body) if body.strip() else None


def database_id(key: str) -> str:
    """Return the ID of the production database, found by its name."""
    query = urllib.parse.urlencode({"name": DATABASE_NAME})
    found = render_api(key, "GET", f"/postgres?{query}")
    ids = [item["postgres"]["id"] for item in found]
    if len(ids) != 1:
        raise RuntimeError(f"expected one database named {DATABASE_NAME}, found {ids}")
    return ids[0]


def newest_export_since(exports: list[dict], since: datetime) -> dict | None:
    """Return the newest export created at or after since that has a download URL."""
    ready = [
        export
        for export in exports
        if export.get("url") and datetime.fromisoformat(export["createdAt"]) >= since
    ]
    return max(ready, key=lambda export: export["createdAt"], default=None)


def export_file_name(created_at: str) -> str:
    """Name an export the way Render's dashboard does, such as 2026-11-16T21_10Z.dir.tar.gz."""
    created = datetime.fromisoformat(created_at).astimezone(UTC)
    return created.strftime("%Y-%m-%dT%H_%MZ.dir.tar.gz")


def make_export(key: str, postgres_id: str) -> dict:
    """Start an export and wait until Render lists it with a download URL."""
    # Render's clock and this Mac's can disagree a little, so an export
    # created a minute before asking still counts as this one.
    since = datetime.now(UTC) - timedelta(minutes=1)
    try:
        render_api(key, "POST", f"/postgres/{postgres_id}/export")
    except urllib.error.HTTPError as error:
        # One export runs at a time. A retried request can find the first
        # one already running, and that export is the one to wait for.
        if error.code != 409:
            raise
        print("An export is already running; waiting for it", flush=True)
    print("Waiting for Render to finish the export", flush=True)

    deadline = datetime.now(UTC) + EXPORT_TIMEOUT
    while datetime.now(UTC) < deadline:
        time.sleep(POLL_SECONDS)
        exports = render_api(key, "GET", f"/postgres/{postgres_id}/export")
        export = newest_export_since(exports, since)
        if export is not None:
            return export
    raise RuntimeError(f"the export was not ready within {EXPORT_TIMEOUT}")


def download(url: str, destination: Path) -> None:
    """Save the export, writing to a .part file first so a cut-off download never looks whole."""
    partial = destination.with_name(destination.name + ".part")
    # The URL is already signed, so it gets no Render key.
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with (
        urllib.request.urlopen(request, timeout=300) as response,
        partial.open("wb") as out,
    ):
        shutil.copyfileobj(response, out)
    partial.rename(destination)


def run(*command: str, env: dict | None = None) -> str:
    """Run a command, return what it printed, and raise if it fails."""
    result = subprocess.run(
        command, check=False, capture_output=True, text=True, env=env
    )
    if result.returncode != 0:
        raise RuntimeError(f"{command[0]} {command[1]} failed: {result.stderr.strip()}")
    return result.stdout


def docker_ready() -> bool:
    return (
        subprocess.run(("docker", "info"), check=False, capture_output=True).returncode
        == 0
    )


def start_docker() -> None:
    """Start Docker Desktop if it isn't running, and the database container."""
    if not docker_ready():
        print("Starting Docker Desktop", flush=True)
        subprocess.run(("open", "-a", "Docker"), check=True)
        waited = 0
        while not docker_ready():
            if waited >= DOCKER_START_SECONDS:
                raise RuntimeError(
                    f"Docker did not start within {DOCKER_START_SECONDS} s"
                )
            time.sleep(5)
            waited += 5
    run("docker", "compose", "up", "-d", "--wait", "db")


def in_container(script: str) -> str:
    """Run a shell line in the database container, where $POSTGRES_USER is set."""
    return run("docker", "compose", "exec", "-T", "db", "sh", "-c", script)


def differences(restored: str, production: str) -> list[str]:
    """Return the count lines that differ, leaving out PostGIS, which a restore installs fresh."""

    def counts(text: str) -> dict[str, str]:
        lines = (line.split(" ", 1) for line in text.splitlines() if " " in line)
        return {name: value for name, value in lines if name != "postgis"}

    ours, theirs = counts(restored), counts(production)
    return [
        f"{name}: restored {ours.get(name)}, production {theirs.get(name)}"
        for name in sorted(ours.keys() | theirs.keys())
        if ours.get(name) != theirs.get(name)
    ]


def restore_check(archive: Path) -> list[str]:
    """Restore the export into a scratch database and compare its counts with production."""
    start_docker()
    with tempfile.TemporaryDirectory() as unpacked:
        run("tar", "-xzf", str(archive), "-C", unpacked)
        # The archive holds one folder named for the export's time, with the
        # dump in a "dopolitics" folder inside it.
        (dump,) = Path(unpacked).glob("*/dopolitics")
        in_container(
            f'rm -rf {CONTAINER_FOLDER}; dropdb -U "$POSTGRES_USER" --if-exists {SCRATCH_DATABASE}'
        )
        run("docker", "compose", "cp", str(dump), f"db:{CONTAINER_FOLDER}")

    try:
        in_container(f'createdb -U "$POSTGRES_USER" {SCRATCH_DATABASE}')
        in_container(
            f'pg_restore -U "$POSTGRES_USER" --no-owner --no-acl --exit-on-error'
            f" -d {SCRATCH_DATABASE} {CONTAINER_FOLDER}"
        )
        restored = run(
            "uv",
            "run",
            "--env-file",
            ".env",
            "python",
            "-m",
            "scripts.table_counts",
            env=dict(os.environ) | {"POSTGRES_DB": SCRATCH_DATABASE},
        )
        production = run(*PRODUCTION_COUNTS)
    finally:
        in_container(
            f'dropdb -U "$POSTGRES_USER" --if-exists {SCRATCH_DATABASE}; rm -rf {CONTAINER_FOLDER}'
        )
    return differences(restored, production)


def notify(message: str) -> None:
    """Show a macOS notification, and print the same line for the log."""
    print(message, flush=True)
    script = (
        f'display notification {json.dumps(message)} with title "DoPolitics backup"'
    )
    subprocess.run(("osascript", "-e", script), check=False)


def main() -> None:
    print(f"Backup started {datetime.now(UTC):%Y-%m-%d %H:%M} UTC", flush=True)
    archive = None
    try:
        key = api_key()
        export = make_export(key, database_id(key))
        BACKUP_FOLDER.mkdir(parents=True, exist_ok=True)
        archive = BACKUP_FOLDER / export_file_name(export["createdAt"])
        download(export["url"], archive)
        size = archive.stat().st_size / 1_000_000
        print(f"Saved {archive} ({size:.0f} MB)", flush=True)

        differ = restore_check(archive)
    except Exception as error:
        kept = (
            f" The export is saved as {archive.name}."
            if archive and archive.exists()
            else ""
        )
        notify(
            f"Backup failed: {error}.{kept} See ~/Library/Logs/dopolitics-backup.log"
        )
        raise

    if differ:
        print("Counts that differ (rows written after the export, or a problem):")
        for line in differ:
            print(f"  {line}")
        notify(
            f"Backup saved and restored, but {len(differ)} counts differ from production. See the log."
        )
        sys.exit(1)
    notify(
        f"Backup saved ({size:.0f} MB) and restored; every table matches production."
    )


if __name__ == "__main__":
    main()
