"""Build the maps of courts and commissions elected by districts made of other districts.

Usage:
    uv run --env-file .env python -m ingest.built_districts

state-officeholders lists what each district of such a map is made of
(district_parts, stored in state_district_parts by ingest/curated_offices.py):
whole counties, districts of the state house (Montana's Public Service
Commission), or districts of the state senate (Kansas's State Board of
Education). The Census publishes no map of these districts, so each one is
built here by joining its parts' shapes (ST_Union) and stored in districts
beside the legislative maps, with level 'state' and chamber the map's name,
such as 'supreme-court'. The address lookup then finds them like any state
district.

Each state is rebuilt in its own transaction and recorded as its own run:
the maps this job built for it are deleted and built again from today's
lists, so a list taken out of the file takes its map with it. A state whose
list names a county or legislative district that is not on the loaded maps fails
alone and keeps the maps it had. Maps loaded from a state's own shapefile
are never touched: only rows this job wrote, marked by their source, are
replaced.
"""

import sys
from dataclasses import dataclass
from datetime import date
from itertools import groupby

from psycopg.rows import dict_row

from ingest.db import connect
from ingest.logs import configure_logging
from ingest.runs import record_run
from ingest.state_legislative_districts import FIRST_DATE
from ingest.states import FIPS_BY_POSTAL

JOB = "built_districts"

# Every row this job writes has a source starting with this, followed by the
# state-officeholders commit its lists came from.
SOURCE_PREFIX = "state-officeholders@"

POSTAL_BY_FIPS = {fips: postal for postal, fips in FIPS_BY_POSTAL.items()}

STATES_SQL = """
SELECT state_fips FROM state_district_parts
UNION
SELECT state_fips FROM districts
WHERE level = 'state' AND source LIKE %(built)s
ORDER BY state_fips;
"""

PARTS_SQL = """
SELECT chamber, code, takes_effect_on, name, counties, house_districts,
       upper_districts, source
FROM state_district_parts
WHERE state_fips = %(state_fips)s
ORDER BY chamber, code, takes_effect_on;
"""

# The days a legislative map starts or ends: a district made of that
# chamber's districts must be built again when its map changes.
MAP_DAYS_SQL = """
SELECT DISTINCT day
FROM districts
CROSS JOIN unnest(ARRAY[effective_from, effective_to]) AS day
WHERE level = 'state'
  AND chamber = %(chamber)s
  AND state_fips = %(state_fips)s
  AND day IS NOT NULL;
"""

DELETE_BUILT_SQL = """
DELETE FROM districts
WHERE level = 'state'
  AND state_fips = %(state_fips)s
  AND source LIKE %(built)s;
"""

# The parts of one district in effect on its first day: counties by their
# 5-digit code, house and senate districts by their code on that chamber's
# map.
PARTS_WHERE = """
    part.state_fips = %(state_fips)s
    AND part.effective_from <= %(effective_from)s
    AND (part.effective_to IS NULL OR part.effective_to > %(effective_from)s)
    AND (
        (part.level = 'county' AND part.geoid = ANY (%(counties)s))
        OR (part.level = 'state' AND part.chamber = 'lower'
            AND part.code = ANY (%(house_districts)s))
        OR (part.level = 'state' AND part.chamber = 'upper'
            AND part.code = ANY (%(upper_districts)s))
    )
"""

# Joins the parts into one shape. HAVING makes it insert nothing unless
# every part was found, so a missing part can never leave a smaller map.
# ST_CollectionExtract keeps only the polygons of the union.
BUILD_SQL = f"""
INSERT INTO districts
    (level, chamber, state_fips, code, geoid, name, effective_from, effective_to,
     source, boundary)
SELECT 'state', %(chamber)s, %(state_fips)s, %(code)s, %(geoid)s, %(name)s,
       %(effective_from)s, %(effective_to)s, %(source)s,
       ST_Multi(ST_CollectionExtract(ST_Union(part.boundary), 3))
FROM districts AS part
WHERE {PARTS_WHERE}
HAVING count(*) = %(expected)s
RETURNING id;
"""

FOUND_PARTS_SQL = f"""
SELECT CASE part.level WHEN 'county' THEN part.geoid ELSE part.code END AS part
FROM districts AS part
WHERE {PARTS_WHERE};
"""


class MissingParts(ValueError):
    """A district's list names parts that are not on the loaded maps."""


@dataclass(frozen=True)
class Period:
    """One stretch of days a district keeps the same parts, up to but not including end."""

    start: date
    end: date | None
    entry: dict


def periods(entries: list[dict], map_days: set[date]) -> list[Period]:
    """Split one district's lists into stretches of days with the same parts.

    entries are the district's rows of state_district_parts, oldest first.
    A new stretch starts on each list's first day and on each day in
    map_days (the days its parts' own map changes). DoPolitics has no map
    before FIRST_DATE, so a list from earlier starts there instead.
    """
    first = max(entries[0]["takes_effect_on"], FIRST_DATE)
    starts = {max(entry["takes_effect_on"], FIRST_DATE) for entry in entries}
    starts |= {day for day in map_days if day > first}
    days = sorted(starts)
    result = []
    for index, start in enumerate(days):
        end = days[index + 1] if index + 1 < len(days) else None
        entry = [e for e in entries if e["takes_effect_on"] <= start][-1]
        result.append(Period(start, end, entry))
    return result


def build_state(conn, state_fips: str) -> int:
    """Rebuild one state's built maps as one recorded run. Returns the rows written."""
    postal = POSTAL_BY_FIPS[state_fips]
    with (
        record_run(conn, JOB, postal) as run,
        conn.cursor(row_factory=dict_row) as cur,
    ):
        parts = cur.execute(PARTS_SQL, {"state_fips": state_fips}).fetchall()
        map_days = {
            chamber: {
                row["day"]
                for row in cur.execute(
                    MAP_DAYS_SQL, {"state_fips": state_fips, "chamber": chamber}
                )
            }
            for chamber in ("lower", "upper")
        }
        cur.execute(
            DELETE_BUILT_SQL,
            {"state_fips": state_fips, "built": f"{SOURCE_PREFIX}%"},
        )
        for (chamber, code), group in groupby(
            parts, key=lambda row: (row["chamber"], row["code"])
        ):
            entries = list(group)
            days: set[date] = set()
            if any(entry["house_districts"] for entry in entries):
                days |= map_days["lower"]
            if any(entry["upper_districts"] for entry in entries):
                days |= map_days["upper"]
            for period in periods(entries, days):
                build_district(cur, state_fips, chamber, code, period)
                run.rows_loaded += 1
    return run.rows_loaded


def build_district(
    cur, state_fips: str, chamber: str, code: str, period: Period
) -> None:
    """Join one district's parts for one stretch of days into one districts row."""
    entry = period.entry
    wanted = (
        set(entry["counties"])
        | set(entry["house_districts"])
        | set(entry["upper_districts"])
    )
    params = {
        "state_fips": state_fips,
        "chamber": chamber,
        "code": code,
        "geoid": f"{state_fips}-{chamber}-{code}",
        "name": entry["name"] or f"District {code}",
        "effective_from": period.start,
        "effective_to": period.end,
        "source": f"{SOURCE_PREFIX}{entry['source'][:12]}",
        "counties": entry["counties"],
        "house_districts": entry["house_districts"],
        "upper_districts": entry["upper_districts"],
        "expected": len(wanted),
    }
    if cur.execute(BUILD_SQL, params).fetchone() is None:
        found = {row["part"] for row in cur.execute(FOUND_PARTS_SQL, params)}
        missing = ", ".join(sorted(wanted - found))
        raise MissingParts(
            f"{chamber} district {code} from {period.start}: not on the loaded maps: {missing}"
        )


def build_all(conn) -> list[str]:
    """Rebuild every state with lists or built maps. Returns the states that failed.

    One state failing should not stop the rest, so every kind of error is
    caught here, which the linter would otherwise flag. record_run rolls the
    failed state back, so it keeps the maps it had, and records the error.
    """
    states = [
        row[0] for row in conn.execute(STATES_SQL, {"built": f"{SOURCE_PREFIX}%"})
    ]
    failed = []
    for state_fips in states:
        postal = POSTAL_BY_FIPS[state_fips]
        try:
            count = build_state(conn, state_fips)
        except Exception as exc:  # noqa: BLE001
            failed.append(postal)
            print(f"FAILED {postal}: {exc}")
            continue
        print(f"{postal}: {count} districts built")
    return failed


def main() -> None:
    configure_logging()
    with connect() as conn:
        failed = build_all(conn)
    if failed:
        sys.exit(f"{len(failed)} states failed: {', '.join(failed)}")


if __name__ == "__main__":
    main()
