"""Load county boundaries from Census TIGER/Line, for districts built from counties.

Usage:
    uv run --env-file .env python -m ingest.counties

Some courts and commissions are elected by districts made of whole counties,
such as Illinois's five Judicial Districts. The Census publishes no map of
those districts, so ingest/built_districts.py builds each one from these
county shapes and the county lists in state-officeholders (district_parts).
One national file holds every county; the 50 states' are kept, the same
states as the county codes state-officeholders accepts.
"""

import argparse
import json
from collections.abc import Iterator
from datetime import date
from itertools import batched
from pathlib import Path

import shapefile

from ingest.db import connect
from ingest.logs import configure_logging
from ingest.runs import record_run
from ingest.state_legislative_districts import FIRST_DATE, STATES
from ingest.tiger import CLOSE_OLDER_MAPS_SQL, UPSERT_SQL, fetch

JOB = "counties"
LEVEL = "county"
# Every districts row names a chamber; a county map has only the one kind.
CHAMBER = "county"
FOLDER = "COUNTY"

# The release state-officeholders checks its county codes against
# (TIGER2026 COUNTY), so every code it accepts has a shape here.
NEWEST_VINTAGE = 2026

# The national file is about 3,200 counties at full detail, a few hundred
# megabytes as GeoJSON text, so rows go to the database a few hundred at a
# time instead of all being held at once.
BATCH_SIZE = 200


def file_name(vintage: int) -> str:
    """Return the Census file name of the national county file, such as tl_2026_us_county."""
    return f"tl_{vintage}_us_county"


def read_counties(shp_path: Path, effective_from: date) -> Iterator[dict]:
    """Yield one dict per county in the 50 states, with keys matching the districts table."""
    states = set(STATES)
    # Named before the `with`, because pyshp's type hints lose the Reader type
    # when it is written as `with ... as reader`.
    reader = shapefile.Reader(str(shp_path))
    with reader:
        for item in reader.iterShapeRecords():
            fields, shape = item.record, item.shape
            if fields is None or shape is None:
                raise ValueError(f"{shp_path.name} has a row with no record or shape")

            record = fields.as_dict()
            if record["STATEFP"] not in states:
                continue

            yield {
                "level": LEVEL,
                "chamber": CHAMBER,
                "state_fips": record["STATEFP"],
                "code": record["COUNTYFP"],
                "geoid": record["GEOID"],
                "name": record["NAMELSAD"],
                "effective_from": effective_from,
                "source": shp_path.stem,
                "boundary": json.dumps(shape.__geo_interface__),
            }


def load(conn, vintage: int, effective_from: date) -> int:
    """Upsert every county as one recorded run, closing any older county map."""
    name = file_name(vintage)
    with record_run(conn, JOB, name) as run:
        shp_path = fetch(FOLDER, name, vintage)
        count = 0
        with conn.cursor() as cur:
            for batch in batched(read_counties(shp_path, effective_from), BATCH_SIZE):
                cur.executemany(UPSERT_SQL, batch)
                count += len(batch)
            for state in STATES:
                cur.execute(
                    CLOSE_OLDER_MAPS_SQL,
                    {
                        "level": LEVEL,
                        "chamber": CHAMBER,
                        "state_fips": state,
                        "effective_from": effective_from,
                    },
                )
        run.rows_loaded = count

    return count


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--vintage",
        type=int,
        default=NEWEST_VINTAGE,
        help="TIGER/Line release year",
    )
    parser.add_argument(
        "--effective-from",
        type=date.fromisoformat,
        default=FIRST_DATE,
        help=f"date the map takes effect (YYYY-MM-DD); default {FIRST_DATE}",
    )
    args = parser.parse_args()

    with connect() as conn:
        count = load(conn, args.vintage, args.effective_from)
    print(
        f"{count} counties loaded from {file_name(args.vintage)},"
        f" in effect from {args.effective_from}"
    )


if __name__ == "__main__":
    main()
