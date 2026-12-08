"""Load the court and commission maps a state publishes as its own shapefiles.

Usage:
    uv run --env-file .env python -m ingest.state_maps
    uv run --env-file .env python -m ingest.state_maps --map LA/supreme-court
    uv run --env-file .env python -m ingest.state_maps --force

Most court and commission districts are whole counties, built by
ingest/built_districts.py. A few split counties or parishes by precinct, so
they cannot be built from counties. For those, state-officeholders lists the
state's official map file (district_maps), and ingest/curated_offices.py
stores the list in state_district_maps. This job reads that table, downloads
each file, and stores each district in districts beside the legislative
maps, with level 'state' and chamber the map's name, so the address lookup
finds it like any state district.

A map can list several files, each from the day it takes effect; a file's
districts apply until the next file's day. A map already stored from the
same files and days is not downloaded again unless --force is given; only
its district names are brought up to date. A map no longer listed loses the
districts this job stored for it.

Each file is downloaded only where robots.txt allows, at the pace it asks,
and read in memory, never unpacked to disk. Its projection must be NAD83
longitude and latitude, the same as the Census maps, or it is refused rather
than stored in the wrong place. Each map is replaced whole as one recorded
run, and a map state-officeholders lists county parts for is refused, since
the builder owns it.
"""

import argparse
import io
import json
import sys
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import date
from functools import partial

import shapefile
from psycopg.types.json import Jsonb

from ingest.db import connect
from ingest.fetch import read_url
from ingest.logs import configure_logging
from ingest.office_sources import Robots
from ingest.runs import record_run
from ingest.states import FIPS_BY_POSTAL
from ingest.tiger import ZIP_SIGNATURE
from ingest.user_agent import USER_AGENT

JOB = "state_maps"

# Every row this job writes has a source starting with this, followed by the
# file's address, so ingest/built_districts.py never touches it. Rows from
# before the maps came from state-officeholders (2026-12-08) end with the
# file's name instead; they are replaced when their map is next loaded.
SOURCE_PREFIX = "state-shapefile:"
LISTED_PREFIX = f"{SOURCE_PREFIX}https://"

# The files are a few megabytes at most.
MAX_BYTES = 20_000_000
TIMEOUT_SECONDS = 60

POSTAL_BY_FIPS = {fips: postal for postal, fips in FIPS_BY_POSTAL.items()}


@dataclass(frozen=True)
class MapFile:
    """One official file of a map, and the days its districts apply."""

    url: str
    layer: str | None  # the .shp to read when the zip holds several
    code_field: str  # the attribute holding each district's number
    names: dict[str, str]  # the state's own name for a district, by number
    effective_from: date
    effective_to: date | None  # the next file's first day; None for the newest

    @property
    def source(self) -> str:
        return f"{SOURCE_PREFIX}{self.url}"


@dataclass(frozen=True)
class StateMap:
    """A body's own map in one state, with its files oldest first."""

    state_fips: str
    chamber: str  # the map's name, as offices' districts give it
    files: tuple[MapFile, ...]

    @property
    def name(self) -> str:
        return f"{POSTAL_BY_FIPS[self.state_fips]}/{self.chamber}"


LISTED_SQL = """
SELECT state_fips, chamber, takes_effect_on, url, layer, code_field, names
FROM state_district_maps
ORDER BY state_fips, chamber, takes_effect_on;
"""

STORED_FILES_SQL = """
SELECT DISTINCT source, effective_from, effective_to
FROM districts
WHERE level = 'state'
  AND state_fips = %(state_fips)s
  AND chamber = %(chamber)s
  AND source LIKE %(prefix)s;
"""

HAS_PARTS_SQL = """
SELECT EXISTS (
    SELECT 1 FROM state_district_parts
    WHERE state_fips = %(state_fips)s AND chamber = %(chamber)s
);
"""

DELETE_MAP_SQL = """
DELETE FROM districts
WHERE level = 'state'
  AND state_fips = %(state_fips)s
  AND chamber = %(chamber)s
  AND source LIKE %(prefix)s;
"""

INSERT_SQL = """
INSERT INTO districts
    (level, chamber, state_fips, code, geoid, name, effective_from, effective_to,
     source, boundary)
VALUES
    (%(level)s, %(chamber)s, %(state_fips)s, %(code)s, %(geoid)s, %(name)s,
     %(effective_from)s, %(effective_to)s, %(source)s,
     ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%(boundary)s), 4269)));
"""

INVALID_SQL = """
SELECT DISTINCT code FROM districts
WHERE level = 'state'
  AND state_fips = %(state_fips)s
  AND chamber = %(chamber)s
  AND source LIKE %(prefix)s
  AND NOT ST_IsValid(boundary)
ORDER BY code;
"""

# The same rule as district_name(), for a file that is not downloaded again.
RENAME_SQL = """
UPDATE districts
SET name = COALESCE(%(names)s ->> code, 'District ' || code)
WHERE level = 'state'
  AND state_fips = %(state_fips)s
  AND chamber = %(chamber)s
  AND source = %(source)s
  AND name IS DISTINCT FROM COALESCE(%(names)s ->> code, 'District ' || code);
"""

# Only rows from a listed file: rows stored before the maps came from
# state-officeholders stay until their map is listed and loaded again.
DELETE_UNLISTED_SQL = """
DELETE FROM districts AS d
WHERE d.level = 'state'
  AND d.source LIKE %(prefix)s
  AND NOT EXISTS (
      SELECT 1 FROM state_district_maps AS m
      WHERE m.state_fips = d.state_fips AND m.chamber = d.chamber
  )
RETURNING d.state_fips, d.chamber;
"""


class NotTheMap(ValueError):
    """The file is not a state map this job can store as it is."""


class Refused(Exception):
    """robots.txt keeps this job from a map's file."""


def listed_maps(conn) -> list[StateMap]:
    """Return every map state_district_maps lists, each file dated until the next."""
    grouped: dict[tuple[str, str], list[tuple]] = {}
    for row in conn.execute(LISTED_SQL):
        grouped.setdefault((row[0], row[1]), []).append(row[2:])
    maps = []
    for (state_fips, chamber), entries in grouped.items():
        starts = [entry[0] for entry in entries]
        ends = [*starts[1:], None]
        files = tuple(
            MapFile(url, layer, code_field, names, start, end)
            for (start, url, layer, code_field, names), end in zip(
                entries, ends, strict=True
            )
        )
        maps.append(StateMap(state_fips, chamber, files))
    return maps


def map_params(state_map: StateMap) -> dict:
    return {
        "state_fips": state_map.state_fips,
        "chamber": state_map.chamber,
        "prefix": f"{SOURCE_PREFIX}%",
    }


def is_current(conn, state_map: StateMap) -> bool:
    """Say whether the map's rows came from exactly its listed files and days."""
    stored = set(conn.execute(STORED_FILES_SQL, map_params(state_map)))
    wanted = {(f.source, f.effective_from, f.effective_to) for f in state_map.files}
    return stored == wanted


def download(url: str, robots: Robots) -> bytes:
    """Download a state's zip file whole, refusing anything that is not a zip.

    robots.txt must allow the file and any address it redirects to, and each
    attempt waits for the site's turn.
    """
    robots.prime([url])
    if why := robots.refused(url):
        raise Refused(f"{url}: {why}")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    body = read_url(
        request,
        timeout=TIMEOUT_SECONDS,
        max_bytes=MAX_BYTES,
        before_attempt=partial(robots.wait, url),
        before_redirect=robots.follow,
    ).body
    if not body.startswith(ZIP_SIGNATURE):
        raise NotTheMap(f"{url} did not send a zip file")
    return body


def district_code(value) -> str:
    """Write a district number as holders do: 2, 2.0 and "02" are all "2"."""
    text = str(value).strip()
    number = float(text)
    if not number.is_integer() or number < 1:
        raise NotTheMap(f"district {text!r} is not a whole number")
    return str(int(number))


def district_name(code: str, names: dict[str, str]) -> str:
    """The state's own name for a district where the law gives one, else "District 2"."""
    return names.get(code, f"District {code}")


def shapefile_parts(map_file: MapFile, archive: bytes) -> dict[str, bytes]:
    """Return the .shp, .shx, .dbf and .prj of the zip's map, read in memory.

    A zip holding more than one map must name the one to read (layer).
    """
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        layers: dict[str, dict[str, bytes]] = {}
        for name in zf.namelist():
            stem, _, extension = name.rpartition(".")
            if extension.lower() in ("shp", "shx", "dbf", "prj"):
                layer = stem.rsplit("/", 1)[-1]
                layers.setdefault(layer, {})[extension.lower()] = zf.read(name)
    if map_file.layer is not None:
        if map_file.layer not in layers:
            raise NotTheMap(f"the zip has no layer {map_file.layer}")
        parts = layers[map_file.layer]
    elif len(layers) > 1:
        raise NotTheMap(
            f"the zip holds {len(layers)} maps ({', '.join(sorted(layers))});"
            " state-officeholders must name the layer"
        )
    else:
        parts = next(iter(layers.values()), {})
    missing = {"shp", "shx", "dbf", "prj"} - set(parts)
    if missing:
        raise NotTheMap(f"the zip has no {', '.join(sorted(missing))} file")
    return parts


def read_map(state_map: StateMap, map_file: MapFile, archive: bytes) -> list[dict]:
    """Return one districts row per district in one of the map's files."""
    parts = shapefile_parts(map_file, archive)

    # The Census maps are NAD83 longitude and latitude (SRID 4269). A file in
    # a projected system (feet or meters on a state plane) would land in the
    # wrong place, so it is refused instead.
    projection = parts["prj"].decode("utf-8", "replace")
    if not projection.startswith("GEOGCS[") or "North_American_1983" not in projection:
        raise NotTheMap(
            f"the map is not in NAD83 longitude and latitude: {projection[:60]}"
        )

    state_fips, chamber = state_map.state_fips, state_map.chamber
    reader = shapefile.Reader(
        shp=io.BytesIO(parts["shp"]),
        shx=io.BytesIO(parts["shx"]),
        dbf=io.BytesIO(parts["dbf"]),
    )
    rows = []
    codes: list[str] = []
    with reader:
        for item in reader.iterShapeRecords():
            fields, shape = item.record, item.shape
            if fields is None or shape is None:
                raise NotTheMap(f"{map_file.url} has a row with no record or shape")
            values = fields.as_dict()
            if map_file.code_field not in values:
                raise NotTheMap(f"the map has no field {map_file.code_field}")
            code = district_code(values[map_file.code_field])
            codes.append(code)
            rows.append(
                {
                    "level": "state",
                    "chamber": chamber,
                    "state_fips": state_fips,
                    "code": code,
                    "geoid": f"{state_fips}-{chamber}-{code}",
                    "name": district_name(code, map_file.names),
                    "effective_from": map_file.effective_from,
                    "effective_to": map_file.effective_to,
                    "source": map_file.source,
                    "boundary": json.dumps(shape.__geo_interface__),
                }
            )
    repeated = sorted({code for code in codes if codes.count(code) > 1})
    if repeated:
        raise NotTheMap(
            f"{map_file.url} lists district {', '.join(repeated)} more than once"
        )
    return sorted(rows, key=lambda row: int(row["code"]))


def load_map(conn, state_map: StateMap, archives: list[bytes]) -> int:
    """Replace one map, every file of it, as one recorded run.

    archives holds each file's download, in the order of state_map.files.
    Returns the districts stored.
    """
    params = map_params(state_map)
    with record_run(conn, JOB, state_map.name) as run:
        has_parts = conn.execute(HAS_PARTS_SQL, params).fetchone()
        if has_parts and has_parts[0]:
            raise NotTheMap(
                f"state-officeholders lists county parts for {state_map.name},"
                " so its map is built from them"
            )
        rows = [
            row
            for map_file, archive in zip(state_map.files, archives, strict=True)
            for row in read_map(state_map, map_file, archive)
        ]
        with conn.cursor() as cur:
            cur.execute(DELETE_MAP_SQL, params)
            cur.executemany(INSERT_SQL, rows)
            invalid = [row[0] for row in cur.execute(INVALID_SQL, params)]
        if invalid:
            raise NotTheMap(f"district {', '.join(invalid)} has an invalid shape")
        run.rows_loaded = len(rows)
    return len(rows)


def rename_districts(conn, state_map: StateMap) -> int:
    """Bring a stored map's district names up to date, as one recorded run.

    Returns the districts renamed.
    """
    with record_run(conn, JOB, state_map.name) as run:
        for map_file in state_map.files:
            cursor = conn.execute(
                RENAME_SQL,
                {
                    **map_params(state_map),
                    "source": map_file.source,
                    "names": Jsonb(map_file.names),
                },
            )
            run.rows_loaded += cursor.rowcount
    return run.rows_loaded


def delete_unlisted(conn) -> list[str]:
    """Delete the districts of every map no longer listed, as one recorded run.

    Returns the maps removed.
    """
    with record_run(conn, JOB, "maps no longer listed"):
        removed = conn.execute(DELETE_UNLISTED_SQL, {"prefix": f"{LISTED_PREFIX}%"})
        names = {f"{POSTAL_BY_FIPS[row[0]]}/{row[1]}" for row in removed}
    return sorted(names)


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--map", help="load one map, such as LA/supreme-court")
    parser.add_argument(
        "--force", action="store_true", help="download maps already stored"
    )
    args = parser.parse_args()

    # One map failing (a refused download, say) should not stop the rest, so
    # every kind of error is caught here, which the linter would otherwise
    # flag. record_run rolls the failed map back, so it keeps the rows it had.
    failed = []
    with connect() as conn:
        listed = listed_maps(conn)
        chosen = [m for m in listed if args.map in (None, m.name)]
        if args.map and not chosen:
            sys.exit(f"{args.map} is not listed in state_district_maps")
        if not listed:
            print("No maps are listed in state_district_maps.")
        if args.map is None:
            for name in delete_unlisted(conn):
                print(f"{name}: removed, no longer listed")
        robots = Robots()
        for state_map in chosen:
            try:
                if not args.force and is_current(conn, state_map):
                    renamed = rename_districts(conn, state_map)
                    print(f"{state_map.name}: unchanged, {renamed} renamed")
                    continue
                # Nothing is held open while the files download.
                conn.rollback()
                archives = [download(f.url, robots) for f in state_map.files]
                count = load_map(conn, state_map, archives)
            except Exception as exc:  # noqa: BLE001
                conn.rollback()
                failed.append(state_map.name)
                print(f"FAILED {state_map.name}: {exc}")
                continue
            print(f"{state_map.name}: {count} districts loaded")
    if failed:
        sys.exit(f"{len(failed)} of {len(chosen)} failed: {', '.join(failed)}")


if __name__ == "__main__":
    main()
