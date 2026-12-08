"""Tests for building court, commission and board maps from their parts.

Counties here are made-up squares in southern Illinois; house and senate
districts are the real Illinois maps the test database holds.
"""

from datetime import date

import psycopg
import pytest
from helpers import last_run

from app.districts import find_state_districts
from ingest import built_districts
from ingest.built_districts import Period, periods
from ingest.state_legislative_districts import FIRST_DATE

SHA = "b47a7857ffb4763a1aa929868641f0e03fd36f98"
CAPITOL = (-89.6548, 39.7984)  # in Illinois State House District 96

# Two squares side by side, and a point inside each.
WEST_COUNTY = ("17001", (-89.0, 38.0, -88.5, 38.5))
EAST_COUNTY = ("17003", (-88.5, 38.0, -88.0, 38.5))
IN_WEST = (-88.75, 38.25)
IN_EAST = (-88.25, 38.25)


def add_county(conn, geoid, box):
    conn.execute(
        """
        INSERT INTO districts
            (level, chamber, state_fips, code, geoid, name, effective_from, source,
             boundary)
        VALUES ('county', 'county', %s, %s, %s, %s, %s, 'test',
                ST_Multi(ST_MakeEnvelope(%s, %s, %s, %s, 4269)))
        """,
        (geoid[:2], geoid[2:], geoid, f"County {geoid}", FIRST_DATE, *box),
    )


def add_part(
    conn,
    chamber,
    code,
    counties=(),
    house_districts=(),
    takes_effect_on=FIRST_DATE,
    name=None,
    upper_districts=(),
):
    conn.execute(
        """
        INSERT INTO state_district_parts
            (state_fips, chamber, code, takes_effect_on, name, counties,
             house_districts, upper_districts, source_urls, source)
        VALUES ('17', %s, %s, %s, %s, %s, %s, %s, '{https://example.gov/parts}', %s)
        """,
        (
            chamber,
            code,
            takes_effect_on,
            name,
            list(counties),
            list(house_districts),
            list(upper_districts),
            SHA,
        ),
    )


@pytest.fixture
def two_counties(committing_conn):
    add_county(committing_conn, *WEST_COUNTY)
    add_county(committing_conn, *EAST_COUNTY)
    return committing_conn


def court_districts_at(conn, point, on_date):
    """Return (chamber, code, name) of the court and commission districts holding a point."""
    return [
        (district["chamber"], district["code"], district["name"])
        for district in find_state_districts(conn, *point, on_date)
        if district["chamber"] not in ("upper", "lower")
    ]


def built_rows(conn):
    return conn.execute(
        """
        SELECT chamber, code, geoid, effective_from, effective_to, source
        FROM districts
        WHERE level = 'state' AND chamber NOT IN ('upper', 'lower')
        ORDER BY chamber, code, effective_from
        """
    ).fetchall()


TODAY = date(2026, 12, 6)


def test_a_district_of_two_counties_covers_both(two_counties):
    add_part(
        two_counties,
        "supreme-court",
        "1",
        counties=("17001", "17003"),
        name="First Judicial District",
    )

    assert built_districts.build_all(two_counties) == []

    expected = [("supreme-court", "1", "First Judicial District")]
    assert court_districts_at(two_counties, IN_WEST, TODAY) == expected
    assert court_districts_at(two_counties, IN_EAST, TODAY) == expected
    assert built_rows(two_counties) == [
        (
            "supreme-court",
            "1",
            "17-supreme-court-1",
            FIRST_DATE,
            None,
            "state-officeholders@b47a7857ffb4",
        )
    ]
    run = last_run(two_counties)
    assert (run["job"], run["source"], run["status"], run["rows_loaded"]) == (
        "built_districts",
        "IL",
        "succeeded",
        1,
    )


def test_a_district_with_no_name_is_called_by_its_number(two_counties):
    add_part(two_counties, "supreme-court", "2", counties=("17001",))

    built_districts.build_all(two_counties)

    assert court_districts_at(two_counties, IN_WEST, TODAY) == [
        ("supreme-court", "2", "District 2")
    ]


def test_a_redrawn_district_switches_on_its_new_lists_first_day(two_counties):
    redrawn = date(2027, 12, 1)
    add_part(two_counties, "supreme-court", "1", counties=("17001", "17003"))
    add_part(
        two_counties, "supreme-court", "1", counties=("17001",), takes_effect_on=redrawn
    )
    add_part(
        two_counties, "supreme-court", "2", counties=("17003",), takes_effect_on=redrawn
    )

    built_districts.build_all(two_counties)

    assert court_districts_at(two_counties, IN_EAST, TODAY) == [
        ("supreme-court", "1", "District 1")
    ]
    assert court_districts_at(two_counties, IN_EAST, redrawn) == [
        ("supreme-court", "2", "District 2")
    ]
    assert court_districts_at(two_counties, IN_WEST, redrawn) == [
        ("supreme-court", "1", "District 1")
    ]


def test_a_district_made_of_house_districts_follows_the_house_map(committing_conn):
    # Montana's Public Service Commission is built from state house districts.
    add_part(
        committing_conn,
        "public-service-commission",
        "1",
        house_districts=("095", "096"),
    )

    assert built_districts.build_all(committing_conn) == []

    assert court_districts_at(committing_conn, CAPITOL, TODAY) == [
        ("public-service-commission", "1", "District 1")
    ]


def test_a_district_made_of_senate_districts_follows_the_senate_map(
    committing_conn,
):
    # Kansas's State Board of Education is built from state senate districts.
    add_part(
        committing_conn,
        "state-board-of-education",
        "1",
        upper_districts=("047", "048"),
    )

    assert built_districts.build_all(committing_conn) == []

    assert court_districts_at(committing_conn, CAPITOL, TODAY) == [
        ("state-board-of-education", "1", "District 1")
    ]


def test_a_senate_district_not_on_the_map_fails_its_state(committing_conn):
    add_part(
        committing_conn,
        "state-board-of-education",
        "1",
        upper_districts=("048", "999"),
    )

    assert built_districts.build_all(committing_conn) == ["IL"]

    error = last_run(committing_conn)["error"]
    assert "not on the loaded maps: 999" in error


def test_a_change_of_the_senate_map_rebuilds_a_district_made_of_it(
    committing_conn,
):
    # A senate map starting on a later day (a redistricting) must start a
    # new stretch for every district made of senate districts.
    redrawn = date(2027, 1, 1)
    committing_conn.execute(
        """
        INSERT INTO districts
            (level, chamber, state_fips, code, geoid, name, effective_from, source,
             boundary)
        VALUES ('state', 'upper', '17', 'Z99', '17Z99', 'Test district', %s,
                'test-redraw', ST_Multi(ST_MakeEnvelope(0, 0, 1, 1, 4269)))
        """,
        (redrawn,),
    )
    add_part(committing_conn, "state-board-of-education", "1", upper_districts=("048",))
    try:
        assert built_districts.build_all(committing_conn) == []
        assert [(row[3], row[4]) for row in built_rows(committing_conn)] == [
            (FIRST_DATE, redrawn),
            (redrawn, None),
        ]
    finally:
        committing_conn.rollback()
        committing_conn.execute("DELETE FROM districts WHERE source = 'test-redraw'")
        committing_conn.commit()


def test_a_district_lists_one_kind_of_part(conn):
    # The database refuses a list of both house and senate districts.
    with pytest.raises(psycopg.errors.CheckViolation):
        add_part(
            conn,
            "state-board-of-education",
            "1",
            house_districts=("096",),
            upper_districts=("048",),
        )


def test_a_missing_county_fails_its_state_and_keeps_the_maps_it_had(two_counties):
    add_part(two_counties, "supreme-court", "1", counties=("17001",))
    built_districts.build_all(two_counties)
    before = built_rows(two_counties)
    two_counties.execute("UPDATE state_district_parts SET counties = '{17001,17999}'")
    two_counties.commit()

    failed = built_districts.build_all(two_counties)

    assert failed == ["IL"]
    assert built_rows(two_counties) == before
    run = last_run(two_counties)
    assert run["status"] == "failed"
    assert "17999" in run["error"]
    assert "17001" not in run["error"]


def test_building_again_changes_nothing(two_counties):
    add_part(two_counties, "supreme-court", "1", counties=("17001",))
    built_districts.build_all(two_counties)
    first = built_rows(two_counties)

    built_districts.build_all(two_counties)

    assert built_rows(two_counties) == first


def test_a_list_taken_out_of_the_file_takes_its_map_with_it(two_counties):
    add_part(two_counties, "supreme-court", "1", counties=("17001",))
    built_districts.build_all(two_counties)
    two_counties.execute("DELETE FROM state_district_parts")
    two_counties.commit()

    assert built_districts.build_all(two_counties) == []

    assert built_rows(two_counties) == []


def test_a_map_from_a_states_own_shapefile_is_left_alone(two_counties):
    # DP-13 loads some court maps from state shapefiles, not from parts.
    two_counties.execute(
        """
        INSERT INTO districts
            (level, chamber, state_fips, code, geoid, name, effective_from, source,
             boundary)
        SELECT 'state', 'appellate-court', '17', '1', 'shapefile-1', 'District 1',
               effective_from, 'state-shapefile', boundary
        FROM districts WHERE level = 'county' AND geoid = '17001'
        """
    )
    add_part(two_counties, "supreme-court", "1", counties=("17001",))

    built_districts.build_all(two_counties)

    assert [row[0] for row in built_rows(two_counties)] == [
        "appellate-court",
        "supreme-court",
    ]


# Splitting a district's lists into stretches of days


def entry(takes_effect_on, label):
    return {"takes_effect_on": takes_effect_on, "label": label}


def test_one_list_is_one_stretch_with_no_end():
    only = entry(FIRST_DATE, "only")

    assert periods([only], set()) == [Period(FIRST_DATE, None, only)]


def test_a_list_from_before_the_first_map_day_starts_on_it():
    old = entry(date(2022, 1, 1), "old")

    assert periods([old], set()) == [Period(FIRST_DATE, None, old)]


def test_a_change_of_the_parts_map_starts_a_new_stretch():
    only = entry(FIRST_DATE, "only")
    house_map_change = date(2027, 1, 4)

    assert periods([only], {FIRST_DATE, house_map_change}) == [
        Period(FIRST_DATE, house_map_change, only),
        Period(house_map_change, None, only),
    ]


def test_each_stretch_uses_the_newest_list_in_effect():
    old = entry(date(2022, 1, 1), "old")
    newer = entry(date(2024, 1, 1), "newer")
    redrawn = entry(date(2027, 12, 1), "redrawn")

    assert periods([old, newer, redrawn], set()) == [
        Period(FIRST_DATE, date(2027, 12, 1), newer),
        Period(date(2027, 12, 1), None, redrawn),
    ]
