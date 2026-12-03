"""Tests for the state legislative district loader and the map comparison.

The test database holds Illinois's 2026 state senate and house maps, loaded
in conftest.py the same way the loader loads every state.
"""

import json
from datetime import date, timedelta

from ingest.state_legislative_districts import (
    FIRST_DATE,
    compare,
    file_name,
    read_districts,
)
from ingest.tiger import DATA_DIR

CAPITOL = (-89.6548, 39.7984)


def state_districts_at(conn, longitude, latitude, on_date):
    """Return (chamber, code, name) of every state district holding the point."""
    return conn.execute(
        """
        SELECT chamber, code, name
        FROM districts
        WHERE level = 'state'
          AND ST_Contains(boundary, ST_Point(%s, %s, 4269))
          AND effective_from <= %s
          AND (effective_to IS NULL OR effective_to > %s)
        ORDER BY chamber;
        """,
        (longitude, latitude, on_date, on_date),
    ).fetchall()


def test_the_capitol_is_in_state_senate_48_and_state_house_96(conn):
    assert state_districts_at(conn, *CAPITOL, date(2026, 12, 3)) == [
        ("lower", "096", "State House District 96"),
        ("upper", "048", "State Senate District 48"),
    ]


def test_every_illinois_district_is_loaded_but_not_lake_michigan(conn):
    counts = conn.execute(
        """
        SELECT chamber, count(*)
        FROM districts
        WHERE level = 'state'
        GROUP BY chamber
        ORDER BY chamber;
        """
    ).fetchall()

    assert counts == [("lower", 118), ("upper", 59)]


def test_state_maps_answer_from_the_first_date_on(conn):
    day_before = FIRST_DATE - timedelta(days=1)

    assert state_districts_at(conn, *CAPITOL, day_before) == []
    assert len(state_districts_at(conn, *CAPITOL, FIRST_DATE)) == 2


def test_file_names_follow_the_census_pattern():
    assert file_name("17", "upper", 2026) == "tl_2026_17_sldu"
    assert file_name("17", "lower", 2025) == "tl_2025_17_sldl"


def test_a_district_row_matches_the_districts_table():
    shp_path = DATA_DIR / "tl_2026_17_sldu" / "tl_2026_17_sldu.shp"

    rows = list(read_districts(shp_path, "upper", FIRST_DATE))
    first = next(row for row in rows if row["code"] == "048")

    assert len(rows) == 59
    assert {key: value for key, value in first.items() if key != "boundary"} == {
        "level": "state",
        "chamber": "upper",
        "state_fips": "17",
        "code": "048",
        "geoid": "17048",
        "name": "State Senate District 48",
        "effective_from": FIRST_DATE,
        "source": "tl_2026_17_sldu",
    }


# The comparison works on rows shaped like read_districts gives them, so
# these tests use made-up squares instead of Census files.


def square(west, south, east, north):
    """Return a GeoJSON polygon for a box, as read_districts would give it."""
    ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
    return json.dumps({"type": "Polygon", "coordinates": [ring]})


def district(geoid, boundary):
    return {"geoid": geoid, "name": f"District {geoid}", "boundary": boundary}


TWO_DISTRICTS = [
    district("17001", square(-90.0, 39.0, -89.0, 40.0)),
    district("17002", square(-89.0, 39.0, -88.0, 40.0)),
]


def statuses(changes):
    return {change.geoid: change.status for change in changes}


def test_the_same_map_twice_has_no_changes(conn):
    changes = compare(conn, TWO_DISTRICTS, TWO_DISTRICTS)

    assert statuses(changes) == {"17001": "same", "17002": "same"}


def test_a_moved_line_changes_both_districts_beside_it(conn):
    moved = [
        district("17001", square(-90.0, 39.0, -89.5, 40.0)),
        district("17002", square(-89.5, 39.0, -88.0, 40.0)),
    ]

    changes = compare(conn, TWO_DISTRICTS, moved)

    assert statuses(changes) == {"17001": "changed", "17002": "changed"}
    # District 1 lost half its area; District 2 grew by half.
    shares = {
        change.geoid: round(change.share, 2)
        for change in changes
        if change.share is not None
    }
    assert shares == {"17001": 0.5, "17002": 0.33}


def test_a_hairline_shift_is_not_a_change(conn):
    nudged = [
        district("17001", square(-90.0, 39.0, -88.9999999, 40.0)),
        district("17002", square(-88.9999999, 39.0, -88.0, 40.0)),
    ]

    changes = compare(conn, TWO_DISTRICTS, nudged)

    assert statuses(changes) == {"17001": "same", "17002": "same"}


def test_added_and_removed_districts_are_named(conn):
    renumbered = [
        TWO_DISTRICTS[0],
        district("17003", square(-89.0, 39.0, -88.0, 40.0)),
    ]

    changes = compare(conn, TWO_DISTRICTS, renumbered)

    assert statuses(changes) == {"17001": "same", "17002": "gone", "17003": "new"}


def test_comparing_writes_nothing(conn):
    before = conn.execute("SELECT count(*) FROM districts").fetchone()

    compare(conn, TWO_DISTRICTS, TWO_DISTRICTS)

    assert conn.execute("SELECT count(*) FROM districts").fetchone() == before
