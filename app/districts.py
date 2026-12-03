"""Find the districts that contain a point: congressional, state senate and state house."""

from datetime import date

import psycopg
from psycopg.rows import dict_row

from ingest.congress import today_in_washington

FIND_DISTRICT_SQL = """
SELECT state_fips, code, name
FROM districts
WHERE ST_Contains(boundary, ST_Point(%(longitude)s, %(latitude)s, 4269))
  AND level = 'federal'
  AND chamber = 'house'
  AND effective_from <= %(on_date)s
  AND (effective_to IS NULL OR effective_to > %(on_date)s);
"""

FIND_STATE_DISTRICTS_SQL = """
SELECT chamber, code, name, geoid
FROM districts
WHERE ST_Contains(boundary, ST_Point(%(longitude)s, %(latitude)s, 4269))
  AND level = 'state'
  AND effective_from <= %(on_date)s
  AND (effective_to IS NULL OR effective_to > %(on_date)s)
ORDER BY
    CASE chamber WHEN 'upper' THEN 1 WHEN 'lower' THEN 2 ELSE 3 END,
    chamber,
    code;
"""


def find_district(
    conn: psycopg.Connection,
    longitude: float,
    latitude: float,
    on_date: date | None = None,
) -> tuple[str, str, str] | None:
    """Return the (state_fips, code, name) of the district containing the point, or None."""
    params = {
        "longitude": longitude,
        "latitude": latitude,
        "on_date": on_date or today_in_washington(),
    }
    return conn.execute(FIND_DISTRICT_SQL, params).fetchone()


def find_state_districts(
    conn: psycopg.Connection,
    longitude: float,
    latitude: float,
    on_date: date | None = None,
) -> list[dict]:
    """Return every state district containing the point, state senate first.

    Each is a dict of chamber, code, name and geoid. A state house can list
    two districts for one point (New Hampshire's floterial districts overlap
    its other districts), so this is a list, not one row per chamber.
    """
    params = {
        "longitude": longitude,
        "latitude": latitude,
        "on_date": on_date or today_in_washington(),
    }
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(FIND_STATE_DISTRICTS_SQL, params).fetchall()
