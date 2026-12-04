"""Tests for finding a point's state legislators and statewide officials."""

from datetime import date

from helpers import (
    REP_13,
    SENATOR_A,
    SENATOR_B,
    add,
    add_illinois_state_officials,
    add_state_office,
    add_state_official,
    names,
)

from app.lookup import lookup
from app.state_officials import find_state_officials

CAPITOL_DISTRICTS = [
    {"chamber": "upper", "code": "048", "name": "State Senate District 48"},
    {"chamber": "lower", "code": "096", "name": "State House District 96"},
]


def loaded_officials(conn, districts=CAPITOL_DISTRICTS) -> dict:
    """Find Illinois's state officials, failing if the state counts as not loaded."""
    found = find_state_officials(conn, "17", districts)
    assert found is not None
    return found


def legislature_office(conn, chamber="upper"):
    """Store Illinois's state senate (upper) or state house (lower) office."""
    if chamber == "upper":
        return add_state_office(
            conn, "state-senate", "State Senator", "legislature", "upper"
        )
    return add_state_office(
        conn, "state-house", "State Representative", "legislature", "lower"
    )


def test_a_state_with_no_offices_loaded_gives_none(conn):
    assert find_state_officials(conn, "17", CAPITOL_DISTRICTS) is None


def test_the_legislators_for_the_points_districts_are_found(conn):
    add_illinois_state_officials(conn)

    found = loaded_officials(conn)

    assert found is not None
    assert names(found["legislature"]) == ["Frankie Senator", "Gale Rep"]
    assert found["legislature"][0] == {
        "category": "legislature",
        "title": "State Senator",
        "name": "Frankie Senator",
        "party": "Democrat",
        "seat_label": None,
    }


def test_legislators_for_other_districts_are_left_out(conn):
    senate = legislature_office(conn, "upper")
    add_state_official(conn, senate, "Frankie Senator", district_codes=["048"])
    add_state_official(conn, senate, "Ivy Senator", district_codes=["049"])

    found = loaded_officials(conn)

    assert names(found["legislature"]) == ["Frankie Senator"]


def test_a_code_is_matched_only_in_its_own_chamber(conn):
    # House District 48 is not Senate District 48.
    house = legislature_office(conn, "lower")
    add_state_official(conn, house, "Jo Rep", district_codes=["048"])

    found = loaded_officials(conn)

    assert found["legislature"] == []


def test_the_state_senate_comes_before_the_state_house(conn):
    house = legislature_office(conn, "lower")
    senate = legislature_office(conn, "upper")
    add_state_official(conn, house, "Gale Rep", district_codes=["096"])
    add_state_official(conn, senate, "Frankie Senator", district_codes=["048"])

    found = loaded_officials(conn)

    assert names(found["legislature"]) == ["Frankie Senator", "Gale Rep"]


def test_a_seat_over_several_districts_is_found_from_any_of_them(conn):
    # A New Hampshire floterial seat covers several districts.
    house = legislature_office(conn, "lower")
    add_state_official(conn, house, "Kai Rep", district_codes=["095", "096"])

    found = loaded_officials(conn)

    assert names(found["legislature"]) == ["Kai Rep"]


def test_two_seats_in_one_district_are_both_found_in_seat_order(conn):
    house = legislature_office(conn, "lower")
    add_state_official(
        conn, house, "Lee Rep", district_codes=["096"], seat_label="Subdistrict B"
    )
    add_state_official(
        conn, house, "Max Rep", district_codes=["096"], seat_label="Subdistrict A"
    )

    found = loaded_officials(conn)

    assert names(found["legislature"]) == ["Max Rep", "Lee Rep"]


def test_statewide_officials_are_found_for_anyone_in_the_state(conn):
    governor = add_state_office(conn, "governor", "Governor")
    add_state_official(conn, governor, "Harper Governor")

    found = loaded_officials(conn, [])

    assert names(found["statewide"]) == ["Harper Governor"]
    assert found["legislature"] == []


def test_the_governor_lg_ag_and_secretary_of_state_lead_then_by_title(conn):
    for slug, title, name in [
        ("treasurer", "Treasurer", "Quinn Treasurer"),
        ("secretary-of-state", "Secretary of State", "Pat Secretary"),
        ("comptroller", "Comptroller", "Rae Comptroller"),
        ("attorney-general", "Attorney General", "Oak Lawyer"),
        ("lieutenant-governor", "Lieutenant Governor", "Nico Lieutenant"),
        ("governor", "Governor", "Harper Governor"),
    ]:
        add_state_official(conn, add_state_office(conn, slug, title), name)

    found = loaded_officials(conn)

    assert names(found["statewide"]) == [
        "Harper Governor",
        "Nico Lieutenant",
        "Oak Lawyer",
        "Pat Secretary",
        "Rae Comptroller",
        "Quinn Treasurer",
    ]


def test_an_office_with_nobody_loaded_is_left_out(conn):
    # Before its holder is added, a curated office has no rows. That is a gap
    # in our data, not a vacancy, so nothing is shown for it.
    add_state_office(conn, "comptroller", "Comptroller")
    governor = add_state_office(conn, "governor", "Governor")
    add_state_official(conn, governor, "Harper Governor")

    found = loaded_officials(conn)

    assert [o["title"] for o in found["statewide"]] == ["Governor"]


def test_offices_loaded_but_none_held_still_count_as_loaded(conn):
    add_state_office(conn, "comptroller", "Comptroller")

    assert find_state_officials(conn, "17", CAPITOL_DISTRICTS) == {
        "legislature": [],
        "statewide": [],
    }


def test_commissions_and_courts_are_not_shown_yet(conn):
    court = add_state_office(
        conn, "supreme-court", "Justice of the Supreme Court", "court"
    )
    add_state_official(conn, court, "Sam Justice", party=None)

    found = loaded_officials(conn)

    assert found == {"legislature": [], "statewide": []}


def test_another_states_officials_are_left_out(conn):
    governor = add_state_office(conn, "governor", "Governor", state_fips="48")
    add_state_official(conn, governor, "Tex Governor")
    add_state_office(conn, "comptroller", "Comptroller")

    found = loaded_officials(conn)

    assert found["statewide"] == []


def test_lookup_adds_the_state_officials(conn):
    add(conn, SENATOR_A, SENATOR_B, REP_13)
    add_illinois_state_officials(conn)

    result = lookup(conn, -89.6548, 39.7984, on_date=date(2026, 6, 1))

    assert result is not None
    assert names(result["state_officials"]["legislature"]) == [
        "Frankie Senator",
        "Gale Rep",
    ]
    assert names(result["state_officials"]["statewide"]) == ["Harper Governor"]


def test_lookup_gives_none_for_a_state_not_loaded_yet(conn):
    add(conn, SENATOR_A, SENATOR_B, REP_13)

    result = lookup(conn, -89.6548, 39.7984, on_date=date(2026, 6, 1))

    assert result is not None
    assert result["state_officials"] is None
