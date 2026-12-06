"""Load the court and commission maps a state publishes as its own shapefiles.

Usage:
    uv run --env-file .env python -m ingest.state_maps
    uv run --env-file .env python -m ingest.state_maps --map LA/supreme-court

Most court and commission districts are whole counties, built by
ingest/built_districts.py. A few split counties or parishes by precinct,
so they cannot be built from counties; their official maps come from the
state instead, listed in MAPS with the law that makes each one the map.
Each is stored in districts beside the legislative maps, with level
'state' and chamber the map's name, so the address lookup finds it like
any state district.

Each file is downloaded and read in memory, never unpacked to disk. Its
projection must be NAD83 longitude and latitude, the same as the Census
maps, or it is refused rather than stored in the wrong place. Each map is
replaced whole as one recorded run, and a map state-officeholders lists
county parts for is refused, since the builder owns it.
"""

import argparse
import io
import json
import sys
import urllib.request
import zipfile
from dataclasses import dataclass

import shapefile

from ingest.db import connect
from ingest.fetch import read_url
from ingest.logs import configure_logging
from ingest.runs import record_run
from ingest.state_legislative_districts import FIRST_DATE
from ingest.states import FIPS_BY_POSTAL
from ingest.tiger import UPSERT_SQL, ZIP_SIGNATURE
from ingest.user_agent import USER_AGENT

JOB = "state_maps"

# Every row this job writes has a source starting with this, followed by the
# file's name, so ingest/built_districts.py never touches it.
SOURCE_PREFIX = "state-shapefile:"

# The files are a few megabytes at most.
MAX_BYTES = 20_000_000
TIMEOUT_SECONDS = 60


@dataclass(frozen=True)
class StateMap:
    """One map a state publishes, and the field that holds each district's number."""

    postal: str
    chamber: str  # the map's name, as offices' districts give it
    url: str
    code_field: str
    law: str  # what makes this file the map, for the README and the run


MAPS = (
    StateMap(
        "LA",
        "public-service-commission",
        "https://redist.legis.la.gov/2023_07/Adopted%20Plans%20From%20the%202022%201st%20Extraordinary%20Session/Public%20Service%20Commssion/Shapefiles%20and%20KML%20Files/HB2_PSC_221ES.zip",
        "DISTRICT_I",
        "Act 2 of the 2022 First Extraordinary Session (HB2), R.S. 45:1161.4",
    ),
    StateMap(
        "LA",
        "supreme-court",
        "https://redist.legis.la.gov/2024_Files/2024_RS/2024LASSCAct7/Shapefile/Act_7_-__RS_(2024)_-_LASC.zip",
        "DISTRICT_I",
        "Act 7 of the 2024 Regular Session (SB255), R.S. 13:101.2",
    ),
    StateMap(
        "NE",
        "public-service-commission",
        "https://sos.nebraska.gov/sites/default/files/doc/PSC21-39001.zip",
        "DISTRICT",
        "Neb. Rev. Stat. 75-101.01: districts established by maps PSC21-39001",
    ),
    StateMap(
        "NE",
        "supreme-court",
        "https://sos.nebraska.gov/sites/default/files/doc/SUP21-39001.zip",
        "DISTRICT",
        "Neb. Rev. Stat. 24-201.02: districts established by maps SUP21-39001",
    ),
)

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

INVALID_SQL = """
SELECT code FROM districts
WHERE level = 'state'
  AND state_fips = %(state_fips)s
  AND chamber = %(chamber)s
  AND source LIKE %(prefix)s
  AND NOT ST_IsValid(boundary)
ORDER BY code;
"""


class NotTheMap(ValueError):
    """The file is not a state map this job can store as it is."""


def download(url: str) -> bytes:
    """Download a state's zip file whole, refusing anything that is not a zip."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    body = read_url(request, timeout=TIMEOUT_SECONDS, max_bytes=MAX_BYTES).body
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


def read_map(state_map: StateMap, archive: bytes) -> list[dict]:
    """Return one districts row per district in the zip, read in memory."""
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        parts = {}
        for name in zf.namelist():
            stem, _, extension = name.rpartition(".")
            if extension.lower() in ("shp", "shx", "dbf", "prj"):
                parts[extension.lower()] = (stem.rsplit("/", 1)[-1], zf.read(name))
    missing = {"shp", "shx", "dbf", "prj"} - set(parts)
    if missing:
        raise NotTheMap(f"the zip has no {', '.join(sorted(missing))} file")

    # The Census maps are NAD83 longitude and latitude (SRID 4269). A file in
    # a projected system (feet or meters on a state plane) would land in the
    # wrong place, so it is refused instead.
    projection = parts["prj"][1].decode("utf-8", "replace")
    if not projection.startswith("GEOGCS[") or "North_American_1983" not in projection:
        raise NotTheMap(
            f"the map is not in NAD83 longitude and latitude: {projection[:60]}"
        )

    stem = parts["shp"][0]
    state_fips = FIPS_BY_POSTAL[state_map.postal]
    reader = shapefile.Reader(
        shp=io.BytesIO(parts["shp"][1]),
        shx=io.BytesIO(parts["shx"][1]),
        dbf=io.BytesIO(parts["dbf"][1]),
    )
    rows = []
    codes: list[str] = []
    with reader:
        for item in reader.iterShapeRecords():
            fields, shape = item.record, item.shape
            if fields is None or shape is None:
                raise NotTheMap(f"{stem} has a row with no record or shape")
            code = district_code(fields.as_dict()[state_map.code_field])
            codes.append(code)
            rows.append(
                {
                    "level": "state",
                    "chamber": state_map.chamber,
                    "state_fips": state_fips,
                    "code": code,
                    "geoid": f"{state_fips}-{state_map.chamber}-{code}",
                    "name": f"District {code}",
                    "effective_from": FIRST_DATE,
                    "source": f"{SOURCE_PREFIX}{stem}",
                    "boundary": json.dumps(shape.__geo_interface__),
                }
            )
    repeated = sorted({code for code in codes if codes.count(code) > 1})
    if repeated:
        raise NotTheMap(f"{stem} lists district {', '.join(repeated)} more than once")
    return sorted(rows, key=lambda row: int(row["code"]))


def load_map(conn, state_map: StateMap, archive: bytes) -> int:
    """Replace one state map as one recorded run. Returns the districts stored."""
    state_fips = FIPS_BY_POSTAL[state_map.postal]
    params = {
        "state_fips": state_fips,
        "chamber": state_map.chamber,
        "prefix": f"{SOURCE_PREFIX}%",
    }
    with record_run(conn, JOB, f"{state_map.postal}/{state_map.chamber}") as run:
        has_parts = conn.execute(HAS_PARTS_SQL, params).fetchone()
        if has_parts and has_parts[0]:
            raise NotTheMap(
                f"state-officeholders lists county parts for {state_map.postal}"
                f" {state_map.chamber}, so its map is built from them"
            )
        rows = read_map(state_map, archive)
        with conn.cursor() as cur:
            cur.execute(DELETE_MAP_SQL, params)
            cur.executemany(UPSERT_SQL, rows)
            invalid = [row[0] for row in cur.execute(INVALID_SQL, params)]
        if invalid:
            raise NotTheMap(f"district {', '.join(invalid)} has an invalid shape")
        run.rows_loaded = len(rows)
    return len(rows)


def main() -> None:
    configure_logging()
    names = [f"{m.postal}/{m.chamber}" for m in MAPS]
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--map", choices=names, help="load one map; all by default")
    args = parser.parse_args()
    chosen = [m for m in MAPS if args.map in (None, f"{m.postal}/{m.chamber}")]

    # One map failing (a refused download, say) should not stop the rest, so
    # every kind of error is caught here, which the linter would otherwise
    # flag. record_run rolls the failed map back, so it keeps the rows it had.
    failed = []
    with connect() as conn:
        for state_map in chosen:
            name = f"{state_map.postal}/{state_map.chamber}"
            try:
                count = load_map(conn, state_map, download(state_map.url))
            except Exception as exc:  # noqa: BLE001
                failed.append(name)
                print(f"FAILED {name}: {exc}")
                continue
            print(f"{name}: {count} districts loaded ({state_map.law})")
    if failed:
        sys.exit(f"{len(failed)} of {len(chosen)} failed: {', '.join(failed)}")


if __name__ == "__main__":
    main()
