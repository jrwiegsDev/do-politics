"""Tests for finding the state districts that contain a point, and for lookup()."""

from datetime import date, timedelta

from helpers import REP_13, SENATOR_A, SENATOR_B, add

from app.districts import find_state_districts
from app.lookup import lookup
from ingest.state_legislative_districts import FIRST_DATE

CAPITOL = (-89.6548, 39.7984)
ON_DATE = date(2026, 12, 3)

CAPITOL_STATE_DISTRICTS = [
    {
        "chamber": "upper",
        "code": "048",
        "name": "State Senate District 48",
        "geoid": "17048",
    },
    {
        "chamber": "lower",
        "code": "096",
        "name": "State House District 96",
        "geoid": "17096",
    },
]


def test_the_capitol_is_in_state_senate_48_then_state_house_96(conn):
    found = find_state_districts(conn, *CAPITOL, on_date=ON_DATE)

    assert found == CAPITOL_STATE_DISTRICTS


def test_the_congressional_district_is_not_a_state_district(conn):
    found = find_state_districts(conn, *CAPITOL, on_date=ON_DATE)

    assert all(district["chamber"] in ("upper", "lower") for district in found)


def test_a_point_in_the_ocean_has_no_state_district(conn):
    assert find_state_districts(conn, -40.0, 35.0, on_date=ON_DATE) == []


def test_no_state_district_before_the_first_date(conn):
    day_before = FIRST_DATE - timedelta(days=1)

    assert find_state_districts(conn, *CAPITOL, on_date=day_before) == []


def test_a_closed_state_map_is_not_found(conn):
    conn.execute(
        """
        UPDATE districts
        SET effective_to = '2026-06-01'
        WHERE level = 'state' AND chamber = 'lower';
        """
    )

    found = find_state_districts(conn, *CAPITOL, on_date=ON_DATE)

    assert [district["chamber"] for district in found] == ["upper"]


def test_lookup_adds_the_state_districts(conn):
    add(conn, SENATOR_A, SENATOR_B, REP_13)

    result = lookup(conn, *CAPITOL, on_date=date(2026, 6, 1))

    assert result is not None
    assert result["district"]["code"] == "13"
    assert result["state_districts"] == CAPITOL_STATE_DISTRICTS
