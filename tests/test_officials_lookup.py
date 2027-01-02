"""Tests for the officials lookup."""

from datetime import date

from helpers import (
    MISSOURI_SENATOR,
    REP_12,
    REP_13,
    SENATOR_A,
    SENATOR_B,
    add,
    add_roles,
    names,
)

from app.officials import find_official, find_officials, find_roles, find_updating_seats

ON_DATE = date(2026, 6, 1)


def test_senators_come_first_then_the_representative(conn):
    add(conn, REP_13, SENATOR_B, SENATOR_A)

    found = find_officials(conn, "17", "13", on_date=ON_DATE)

    assert names(found) == ["Alex Senator", "Blake Senator", "Casey Rep"]


def test_other_districts_and_states_are_left_out(conn):
    add(conn, SENATOR_A, REP_13, REP_12, MISSOURI_SENATOR)

    found = find_officials(conn, "17", "13", on_date=ON_DATE)

    assert names(found) == ["Alex Senator", "Casey Rep"]


def test_vacant_seat_returns_only_the_senators(conn):
    add(conn, SENATOR_A, SENATOR_B, REP_12)

    found = find_officials(conn, "17", "13", on_date=ON_DATE)

    assert names(found) == ["Alex Senator", "Blake Senator"]


def test_member_is_left_out_from_the_day_the_term_ends(conn):
    add(conn, REP_13)

    last_day = find_officials(conn, "17", "13", on_date=date(2027, 1, 2))
    end_day = find_officials(conn, "17", "13", on_date=date(2027, 1, 3))

    assert names(last_day) == ["Casey Rep"]
    assert names(end_day) == []


def test_one_official_is_found_by_bioguide_id(conn):
    add(conn, SENATOR_A, REP_13)

    found = find_official(conn, "T000012")

    assert found is not None
    assert (found["name"], found["chamber"], found["district_code"]) == (
        "Casey Rep",
        "house",
        "13",
    )


def test_a_members_leadership_roles_are_found_with_their_dates(conn):
    add(conn, REP_13, REP_12)
    add_roles(
        conn,
        "T000012",
        ("House Majority Leader", date(2023, 1, 3), date(2025, 1, 3)),
        ("Speaker of the House", date(2025, 1, 3), None),
    )

    assert find_roles(conn, "T000012") == [
        {
            "title": "House Majority Leader",
            "starts_on": date(2023, 1, 3),
            "ends_on": date(2025, 1, 3),
        },
        {
            "title": "Speaker of the House",
            "starts_on": date(2025, 1, 3),
            "ends_on": None,
        },
    ]
    assert find_roles(conn, "T000013") == []


def test_an_id_nobody_holds_a_seat_under_finds_nothing(conn):
    add(conn, SENATOR_A)

    assert find_official(conn, "T000012") is None


NEW_CONGRESS = date(2027, 1, 3)


def test_seats_are_being_updated_once_their_stored_terms_end(conn):
    later = {"term_end": date(2029, 1, 3)}
    add(conn, SENATOR_A, SENATOR_B | later, REP_13)

    def updating(day):
        return find_updating_seats(conn, "17", "13", on_date=day)

    assert updating(date(2027, 1, 2)) == {"senators": 0, "representative": False}
    assert updating(NEW_CONGRESS) == {"senators": 1, "representative": True}


def test_a_vacant_seat_during_a_congress_is_not_being_updated(conn):
    # Nobody is stored for the 13th, and the rest of the House is serving.
    add(conn, SENATOR_A, SENATOR_B, REP_12)

    found = find_updating_seats(conn, "17", "13", on_date=ON_DATE)

    assert found == {"senators": 0, "representative": False}


def test_a_seat_empty_in_the_old_congress_is_being_updated_in_the_new_one(conn):
    # Every stored House term has ended, so the new members are not loaded
    # yet, and nobody can say whether this seat is still vacant.
    add(conn, REP_12)

    found = find_updating_seats(conn, "17", "13", on_date=NEW_CONGRESS)

    assert found["representative"] is True


def test_a_seat_empty_once_the_new_congress_is_loaded_is_vacant(conn):
    add(conn, REP_12 | {"term_start": NEW_CONGRESS, "term_end": date(2029, 1, 3)})

    found = find_updating_seats(conn, "17", "13", on_date=NEW_CONGRESS)

    assert found["representative"] is False
