"""Tests for the county loader.

The tests write a small county shapefile of their own, so they never
download the Census's national file (about 83 MB).
"""

from datetime import date
from pathlib import Path

import pytest
import shapefile
from helpers import last_run

from app.districts import find_state_districts
from ingest import counties
from ingest.state_legislative_districts import FIRST_DATE

CAPITOL = (-89.6548, 39.7984)

# (state FIPS, county FIPS, name, (west, south, east, north)). Sangamon's
# square holds the Illinois Capitol; DC and Puerto Rico are outside the 50
# states and must be left out.
COUNTIES = [
    ("17", "031", "Cook County", (-88.3, 41.4, -87.5, 42.2)),
    ("17", "167", "Sangamon County", (-89.9, 39.5, -89.2, 40.0)),
    ("11", "001", "District of Columbia", (-77.12, 38.79, -76.9, 39.0)),
    ("72", "001", "Adjuntas Municipio", (-66.8, 18.1, -66.7, 18.2)),
]


def write_counties(folder: Path, rows=COUNTIES) -> Path:
    """Write a county shapefile shaped like the Census's and return its .shp path."""
    path = folder / counties.file_name(2026)
    writer = shapefile.Writer(str(path), shapeType=shapefile.POLYGON)
    with writer:
        for field in ("STATEFP", "COUNTYFP", "GEOID", "NAMELSAD"):
            writer.field(field, "C", size=100)
        for state, county, name, (west, south, east, north) in rows:
            # Clockwise, as a shapefile's outer ring is written.
            ring = [(west, south), (west, north), (east, north), (east, south)]
            writer.poly([[*ring, ring[0]]])
            writer.record(state, county, state + county, name)
    return path.with_suffix(".shp")


@pytest.fixture
def county_file(tmp_path, monkeypatch):
    """Point the loader at a small county file instead of the Census; return its calls."""
    shp_path = write_counties(tmp_path)
    calls = []

    def fake_fetch(folder, name, vintage):
        calls.append((folder, name, vintage))
        return shp_path

    monkeypatch.setattr(counties, "fetch", fake_fetch)
    return calls


def stored_counties(conn) -> list[tuple]:
    # A county loaded from two maps has a row for each with the same geoid,
    # so effective_from fixes their order; Postgres guarantees no order the
    # query does not ask for.
    return conn.execute(
        """
        SELECT state_fips, code, geoid, name, effective_from, effective_to
        FROM districts
        WHERE level = 'county'
        ORDER BY geoid, effective_from
        """
    ).fetchall()


def test_the_file_name_follows_the_census_pattern():
    assert counties.file_name(2026) == "tl_2026_us_county"


def test_a_county_row_matches_the_districts_table(tmp_path):
    rows = list(counties.read_counties(write_counties(tmp_path), FIRST_DATE))

    assert [row["geoid"] for row in rows] == ["17031", "17167"]
    assert {key: value for key, value in rows[0].items() if key != "boundary"} == {
        "level": "county",
        "chamber": "county",
        "state_fips": "17",
        "code": "031",
        "geoid": "17031",
        "name": "Cook County",
        "effective_from": FIRST_DATE,
        "source": "tl_2026_us_county",
    }


def test_the_50_states_counties_load_as_one_run(
    committing_conn, county_file, monkeypatch
):
    # One row a batch, so more than one batch is sent.
    monkeypatch.setattr(counties, "BATCH_SIZE", 1)

    count = counties.load(committing_conn, 2026, FIRST_DATE)

    assert county_file == [("COUNTY", "tl_2026_us_county", 2026)]
    assert count == 2
    assert stored_counties(committing_conn) == [
        ("17", "031", "17031", "Cook County", FIRST_DATE, None),
        ("17", "167", "17167", "Sangamon County", FIRST_DATE, None),
    ]
    run = last_run(committing_conn)
    assert (run["job"], run["source"], run["status"], run["rows_loaded"]) == (
        "counties",
        "tl_2026_us_county",
        "succeeded",
        2,
    )


def test_loading_twice_changes_nothing(committing_conn, county_file):
    counties.load(committing_conn, 2026, FIRST_DATE)
    first = stored_counties(committing_conn)

    counties.load(committing_conn, 2026, FIRST_DATE)

    assert stored_counties(committing_conn) == first


def test_a_newer_county_map_ends_the_one_before_it(committing_conn, county_file):
    counties.load(committing_conn, 2026, FIRST_DATE)

    counties.load(committing_conn, 2027, date(2027, 1, 1))

    assert stored_counties(committing_conn) == [
        ("17", "031", "17031", "Cook County", FIRST_DATE, date(2027, 1, 1)),
        ("17", "031", "17031", "Cook County", date(2027, 1, 1), None),
        ("17", "167", "17167", "Sangamon County", FIRST_DATE, date(2027, 1, 1)),
        ("17", "167", "17167", "Sangamon County", date(2027, 1, 1), None),
    ]


def test_counties_are_not_offered_as_state_districts(committing_conn, county_file):
    # The lookup finds a point's state legislators by its state districts;
    # a county is a building block, never a district anyone is elected from.
    counties.load(committing_conn, 2026, FIRST_DATE)

    found = find_state_districts(committing_conn, *CAPITOL, date(2026, 12, 6))

    assert [district["chamber"] for district in found] == ["upper", "lower"]
