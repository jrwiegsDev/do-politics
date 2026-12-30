"""Bring the local development database up to date with the live one.

The nightly jobs on Render write only to the live database, so the local one
falls behind a little every day. From the project folder, with the Render CLI
logged in:

    uv run --env-file .env python -m scripts.refresh_local            # compare only
    uv run --env-file .env python -m scripts.refresh_local --apply    # copy

With --apply:

1. Stops if the two databases are not at the same migration.
2. Downloads every table except the ones in NOT_COPIED, over render ssh. It
   only reads the live database, and stops if the download passes MAX_BYTES.
3. Replaces those tables in the Docker database, in one transaction: if
   anything fails, the local data is left as it was.
4. Compares the row counts again.

It writes only inside the Docker container, never to an address, so it can't
change the live database. Local-only rows in the copied tables are lost.
"""

import argparse
import shlex
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from ingest.db import connect
from scripts.backup import PRODUCTION_COUNTS, in_container, run, start_docker

# Left alone, for their size or because each database keeps its own.
NOT_COPIED = (
    "districts",  # the maps, two thirds of the database; loaded once per map
    "state_photos",
    "member_photos",
    "states",
    "spatial_ref_sys",  # PostGIS's own
    "alembic_version",
    "ingestion_runs",  # each database's own history
    "lookup_counts",  # visitors to the live site
    "search_counts",
)

# member_photos stays and refers to members, so members can't be truncated.
BEFORE_SQL = """
SET LOCAL lock_timeout = '10s';
SET LOCAL session_replication_role = replica;  -- foreign keys wait for the end
DELETE FROM public.members;
TRUNCATE {tables};
"""
AFTER_SQL = """
DELETE FROM public.member_photos AS photo
WHERE NOT EXISTS (
    SELECT FROM public.members WHERE members.bioguide_id = photo.bioguide_id
);
ANALYZE;
"""

MAX_BYTES = 100_000_000
CONTAINER_FOLDER = "/tmp/refresh_local"

LOCAL_COUNTS = (
    "uv",
    "run",
    "--env-file",
    ".env",
    "python",
    "-m",
    "scripts.table_counts",
)


def parse_counts(text: str) -> dict[str, str]:
    """Read scripts.table_counts' lines, leaving out PostGIS, which may differ."""
    lines = (line.split(" ", 1) for line in text.splitlines() if " " in line)
    return {name: value for name, value in lines if name != "postgis"}


def behind(local: dict[str, str], live: dict[str, str]) -> list[str]:
    """Return a line for each count that differs, saying which ones a refresh leaves."""
    lines = []
    for name in sorted(local.keys() | live.keys()):
        ours, theirs = local.get(name, "none"), live.get(name, "none")
        if ours != theirs:
            note = "  (not copied)" if name in NOT_COPIED else ""
            lines.append(f"{name:36}{theirs:>28}{ours:>28}{note}")
    return lines


def dump_command(postgres_major: int) -> str:
    """Return the shell line that dumps the live tables, run on Render.

    pg_dump is the local server's version, since an older pg_restore can't
    read a newer one's file, and Render's default is the newest. nice keeps
    it behind the site's own work.
    """
    skipped = " ".join(f"--exclude-table=public.{table}" for table in NOT_COPIED)
    return (
        f"exec nice -n 19 /usr/lib/postgresql/{postgres_major}/bin/pg_dump"
        " --format=custom --compress=zstd:1 --data-only --no-owner --no-acl"
        f' --schema=public {skipped} "$DATABASE_URL"'
    )


def download(command: tuple[str, ...], destination: Path, limit: int) -> int:
    """Save a command's output to a file and return its size, stopping past the limit."""
    size = 0
    with (
        tempfile.TemporaryFile() as errors,
        destination.open("wb") as out,
        subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors) as process,
    ):
        assert process.stdout is not None
        while chunk := process.stdout.read(1 << 16):
            size += len(chunk)
            if size > limit:
                process.kill()
                raise RuntimeError(
                    f"stopped: the download passed {limit / 1e6:.0f} MB;"
                    " see MAX_BYTES in scripts/refresh_local.py"
                )
            out.write(chunk)
        if process.wait() != 0:
            errors.seek(0)
            raise RuntimeError(
                f"{command[0]} failed: {errors.read().decode(errors='replace').strip()}"
            )
    return size


def dumped_tables(listing: str) -> list[str]:
    """Return the tables a dump holds, from pg_restore --list."""
    return [
        line.split(" TABLE DATA public ")[1].split()[0]
        for line in listing.splitlines()
        if " TABLE DATA public " in line
    ]


def before_sql(tables: list[str]) -> str:
    """Return the SQL that empties the tables a dump is about to fill."""
    if "members" not in tables or set(tables) & set(NOT_COPIED):
        raise RuntimeError(f"the download holds the wrong tables: {', '.join(tables)}")
    others = ", ".join(f"public.{table}" for table in tables if table != "members")
    return BEFORE_SQL.format(tables=others)


def replace_tables(dump: Path, database: str) -> None:
    """Swap the dump's tables into the Docker database, all of them or none."""
    folder = dump.parent
    try:
        in_container(f"rm -rf {CONTAINER_FOLDER}")
        run("docker", "compose", "cp", str(folder), f"db:{CONTAINER_FOLDER}")
        listing = in_container(f"pg_restore --list {CONTAINER_FOLDER}/{dump.name}")
        (folder / "before.sql").write_text(before_sql(dumped_tables(listing)))
        (folder / "after.sql").write_text(AFTER_SQL)
        for name in ("before.sql", "after.sql"):
            run(
                "docker",
                "compose",
                "cp",
                str(folder / name),
                f"db:{CONTAINER_FOLDER}/{name}",
            )
        in_container(
            f"cd {CONTAINER_FOLDER}"
            f" && pg_restore --data-only --no-owner --file=data.sql {dump.name}"
            f' && psql -U "$POSTGRES_USER" -d {shlex.quote(database)} --no-psqlrc'
            " --quiet --output=/dev/null --set=ON_ERROR_STOP=1 --single-transaction"
            " --file=before.sql --file=data.sql --file=after.sql"
        )
    finally:
        in_container(f"rm -rf {CONTAINER_FOLDER}")


def compare() -> tuple[dict[str, str], dict[str, str]]:
    """Return the local and the live counts, after printing where they differ."""
    with ThreadPoolExecutor() as pool:
        ours = pool.submit(run, *LOCAL_COUNTS)
        theirs = pool.submit(run, *PRODUCTION_COUNTS)
        local, live = parse_counts(ours.result()), parse_counts(theirs.result())
    lines = behind(local, live)
    if lines:
        print(f"{'':36}{'live':>28}{'local':>28}")
        print("\n".join(lines), flush=True)
    else:
        print("Every count matches the live database", flush=True)
    return local, live


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--apply", action="store_true", help="copy the live tables; default: compare"
    )
    args = parser.parse_args()

    start_docker()
    local, live = compare()
    if not args.apply:
        return
    if local["migration"] != live["migration"]:
        raise SystemExit(
            f"Local is at migration {local['migration']} and live at"
            f" {live['migration']}, so their tables may not match. Nothing changed."
        )

    with connect() as conn:
        database = conn.info.dbname
        major = conn.info.server_version // 10000
    with tempfile.TemporaryDirectory() as folder:
        dump = Path(folder) / "live.dump"
        command = ("render", "ssh", "dopolitics", "--output", "text", "--")
        size = download((*command, dump_command(major)), dump, MAX_BYTES)
        print(f"Downloaded {size / 1e6:.1f} MB; replacing the local tables", flush=True)
        replace_tables(dump, database)

    print("Done. Comparing again:", flush=True)
    compare()


if __name__ == "__main__":
    main()
