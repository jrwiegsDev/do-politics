"""Load state senate and state house district boundaries from Census TIGER/Line.

Usage:
    uv run --env-file .env python -m ingest.state_legislative_districts --state 17
    uv run --env-file .env python -m ingest.state_legislative_districts --state all
    uv run --env-file .env python -m ingest.state_legislative_districts --state all --compare 2025 2026
"""

import argparse
import json
import sys
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import psycopg
import shapefile

from ingest.db import connect
from ingest.logs import configure_logging
from ingest.runs import record_run
from ingest.states import FIPS_BY_POSTAL, NON_VOTING
from ingest.tiger import CLOSE_OLDER_MAPS_SQL, UPSERT_SQL, fetch

JOB = "state_legislative_districts"
LEVEL = "state"

# For each chamber: the folder of a TIGER release that holds its maps, the
# letter in the file name, and the field that holds a district's code.
CHAMBERS = {
    "upper": ("SLDU", "u", "SLDUST"),
    "lower": ("SLDL", "l", "SLDLST"),
}

# The 50 states. DC and the territories are left out for now.
STATES = tuple(
    fips for postal, fips in FIPS_BY_POSTAL.items() if postal not in NON_VOTING
)

# Nebraska's legislature has one chamber, stored as upper, so the Census
# publishes no state house file for it.
NO_LOWER_CHAMBER = {"31": "Nebraska's legislature has one chamber"}

# The Census marks water and other areas outside any district with this code.
NOT_A_DISTRICT = "ZZZ"

NEWEST_VINTAGE = 2026

# The site answers state districts from this date on. Older maps were never
# loaded, so a lookup for an earlier date finds no state district. A map
# that has not changed since then is in effect from this date.
FIRST_DATE = date(2025, 1, 1)

# Chambers whose newest map differs from the one before it, keyed by (state
# FIPS, chamber), with the day the first legislature elected under the newest
# map takes office. Until then the older map stays in effect, so both are
# loaded: the older one from FIRST_DATE, the newest from this date.
#
# The Census lists the states with new plans in its 2026 files: "Three states
# (Michigan, Minnesota, and Mississippi) delineated new state legislative
# district-upper (SLDU) chamber plans for the 2026 election cycle" and "Two
# states (Minnesota and Mississippi) delineated new state legislative
# district-lower (SLDL) chamber plans". Every other state's differences
# between the 2025 and 2026 files are the Census's own geography updates
# within the same plan.
# https://www.census.gov/programs-surveys/decennial-census/about/rdo/state-legislative-district.html
SEATING_DATES: dict[tuple[str, str], date] = {
    # Michigan senate, elected 2026-11-03: "The term of office of state senator
    # and representative shall commence at 12 noon on January 1 next following
    # his election." MCL 168.173.
    ("26", "upper"): date(2027, 1, 1),
    # Minnesota, both chambers, elected 2026-11-03: terms "begin on the first
    # Monday in January of the odd-numbered year following their election."
    # Minn. Stat. 204D.02, subd. 2. (The session convenes later, on January 12.)
    ("27", "upper"): date(2027, 1, 4),
    ("27", "lower"): date(2027, 1, 4),
    # Mississippi, both chambers: a federal court ordered new districts, and
    # the winners of the November 2025 special elections were sworn in when
    # the 2026 session opened on January 6, 2026 (Mississippi Free Press).
    ("28", "upper"): date(2026, 1, 6),
    ("28", "lower"): date(2026, 1, 6),
}

# A district counts as changed when the area that moved in or out is more
# than this share of it. The Census redraws lines a hair differently from
# one release to the next even when nothing changed.
CHANGED_SHARE = 0.001

COMPARE_SQL = """
WITH old AS (
    SELECT geoid, name, ST_SetSRID(ST_GeomFromGeoJSON(boundary), 4269) AS boundary
    FROM json_to_recordset(%(old)s::json) AS t(geoid text, name text, boundary text)
),
new AS (
    SELECT geoid, name, ST_SetSRID(ST_GeomFromGeoJSON(boundary), 4269) AS boundary
    FROM json_to_recordset(%(new)s::json) AS t(geoid text, name text, boundary text)
)
SELECT
    coalesce(new.geoid, old.geoid) AS geoid,
    coalesce(new.name, old.name) AS name,
    old.geoid IS NOT NULL AS in_old,
    new.geoid IS NOT NULL AS in_new,
    ST_Area(ST_SymDifference(old.boundary, new.boundary)::geography)
        / GREATEST(
            ST_Area(old.boundary::geography),
            ST_Area(new.boundary::geography)
        ) AS share
FROM old
FULL JOIN new ON new.geoid = old.geoid
ORDER BY geoid;
"""


@dataclass(frozen=True)
class Change:
    """How one district differs between two maps of the same chamber."""

    geoid: str
    name: str
    status: str  # same, changed, new or gone
    share: float | None  # area that moved, as a share; None for new or gone


def file_name(state: str, chamber: str, vintage: int) -> str:
    """Return the Census file name for a state's chamber, such as tl_2026_17_sldu."""
    _, letter, _ = CHAMBERS[chamber]
    return f"tl_{vintage}_{state}_sld{letter}"


def read_districts(shp_path: Path, chamber: str, effective_from: date):
    """Yield one dict per district, with keys matching the districts table columns."""
    _, _, code_field = CHAMBERS[chamber]
    # Named before the `with`, because pyshp's type hints lose the Reader type
    # when it is written as `with ... as reader`.
    reader = shapefile.Reader(str(shp_path))
    with reader:
        for item in reader.iterShapeRecords():
            fields, shape = item.record, item.shape
            if fields is None or shape is None:
                raise ValueError(f"{shp_path.name} has a row with no record or shape")

            record = fields.as_dict()
            code = record[code_field]
            if code == NOT_A_DISTRICT:
                continue

            yield {
                "level": LEVEL,
                "chamber": chamber,
                "state_fips": record["STATEFP"],
                "code": code,
                "geoid": record["GEOID"],
                "name": record["NAMELSAD"],
                "effective_from": effective_from,
                "source": shp_path.stem,
                "boundary": json.dumps(shape.__geo_interface__),
            }


def read_file(state: str, chamber: str, vintage: int, effective_from: date) -> list:
    """Download a state's chamber file if needed and return its district rows."""
    name = file_name(state, chamber, vintage)
    folder, _, _ = CHAMBERS[chamber]
    return list(read_districts(fetch(folder, name, vintage), chamber, effective_from))


def load_state(
    conn, state: str, chamber: str, vintage: int, effective_from: date
) -> int:
    """Upsert one state's chamber map as one recorded run, closing the older map."""
    with record_run(conn, JOB, file_name(state, chamber, vintage)) as run:
        rows = read_file(state, chamber, vintage, effective_from)
        with conn.cursor() as cur:
            cur.executemany(UPSERT_SQL, rows)
            cur.execute(
                CLOSE_OLDER_MAPS_SQL,
                {
                    "level": LEVEL,
                    "chamber": chamber,
                    "state_fips": state,
                    "effective_from": effective_from,
                },
            )
        run.rows_loaded = len(rows)

    return len(rows)


def compare(conn: psycopg.Connection, old_rows: list, new_rows: list) -> list[Change]:
    """Return how each district differs between two maps. Writes nothing."""
    # The rows go to Postgres as JSON text. default=str writes the
    # effective_from date as text; the query reads only geoid, name and boundary.
    params = {
        "old": json.dumps(old_rows, default=str),
        "new": json.dumps(new_rows, default=str),
    }
    changes = []
    for geoid, name, in_old, in_new, share in conn.execute(COMPARE_SQL, params):
        if not in_old:
            status = "new"
        elif not in_new:
            status = "gone"
        elif share > CHANGED_SHARE:
            status = "changed"
        else:
            status = "same"
        changes.append(Change(geoid, name, status, share))
    return changes


def compare_state(conn, state: str, chamber: str, old: int, new: int) -> list[Change]:
    """Compare two releases of a state's chamber map, downloading them if needed."""
    old_rows = read_file(state, chamber, old, FIRST_DATE)
    new_rows = read_file(state, chamber, new, FIRST_DATE)
    return compare(conn, old_rows, new_rows)


def effective_from_for(state: str, chamber: str, vintage: int) -> date:
    """Return the day a map takes effect: its seating date if redrawn, else FIRST_DATE."""
    if vintage == NEWEST_VINTAGE:
        return SEATING_DATES.get((state, chamber), FIRST_DATE)
    return FIRST_DATE


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--state",
        required=True,
        help="two-digit state FIPS code, e.g. 17 for Illinois, or 'all'",
    )
    parser.add_argument(
        "--chamber",
        choices=("upper", "lower", "both"),
        default="both",
        help="state senate (upper), state house (lower), or both",
    )
    parser.add_argument(
        "--vintage",
        type=int,
        default=NEWEST_VINTAGE,
        help="TIGER/Line release year",
    )
    parser.add_argument(
        "--effective-from",
        type=date.fromisoformat,
        help="date the map takes effect (YYYY-MM-DD); worked out by default",
    )
    parser.add_argument(
        "--compare",
        nargs=2,
        type=int,
        metavar=("OLD", "NEW"),
        help="report which districts differ between two releases; writes nothing",
    )
    args = parser.parse_args()

    if args.state != "all" and args.state not in STATES:
        parser.error(f"unknown state FIPS code: {args.state}")
    states = STATES if args.state == "all" else (args.state,)
    chambers = ("upper", "lower") if args.chamber == "both" else (args.chamber,)

    work = []
    for state in states:
        for chamber in chambers:
            if chamber == "lower" and state in NO_LOWER_CHAMBER:
                print(f"SKIPPED {state} lower: {NO_LOWER_CHAMBER[state]}")
                continue
            work.append((state, chamber))

    # One state failing (a refused download, say) should not stop the rest.
    # That is why every kind of error is caught below, which the linter would
    # otherwise flag. Failures are listed, and the run exits with an error.
    failed = []

    if args.compare:
        old, new = args.compare
        with connect() as conn:
            conn.read_only = True
            for state, chamber in work:
                try:
                    changes = compare_state(conn, state, chamber, old, new)
                except Exception as exc:  # noqa: BLE001
                    # A failed query leaves the transaction unusable until
                    # it is rolled back; nothing was written either way.
                    conn.rollback()
                    failed.append(f"{state} {chamber}")
                    print(f"FAILED {state} {chamber}: {exc}")
                    continue
                different = [change for change in changes if change.status != "same"]
                print(
                    f"{state} {chamber}: {len(different)} of {len(changes)} districts differ"
                )
                for change in different:
                    share = "" if change.share is None else f" ({change.share:.1%})"
                    print(f"    {change.status} {change.geoid} {change.name}{share}")
        if failed:
            sys.exit(f"{len(failed)} of {len(work)} failed: {', '.join(failed)}")
        return

    # Each state's chamber is its own run and its own transaction.
    with connect() as conn:
        for state, chamber in work:
            effective_from = args.effective_from or effective_from_for(
                state, chamber, args.vintage
            )
            name = file_name(state, chamber, args.vintage)
            try:
                count = load_state(conn, state, chamber, args.vintage, effective_from)
            except Exception as exc:  # noqa: BLE001
                failed.append(name)
                print(f"FAILED {name}: {exc}")
                continue
            print(
                f"{count} districts loaded from {name}, in effect from {effective_from}"
            )

    if failed:
        sys.exit(f"{len(failed)} of {len(work)} failed: {', '.join(failed)}")


if __name__ == "__main__":
    main()
