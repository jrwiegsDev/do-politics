"""Tests for finding a point's state officials, and one official for the office tile."""

from datetime import date
from unittest.mock import ANY
from uuid import uuid4

import psycopg
import pytest
from helpers import (
    REP_13,
    SENATOR_A,
    SENATOR_B,
    add,
    add_action_link,
    add_illinois_state_officials,
    add_state_contact,
    add_state_notice,
    add_state_office,
    add_state_official,
    names,
)

from app.lookup import lookup
from app.state_officials import (
    find_state_official,
    find_state_officials,
    members,
    other_member_sentence,
    source_links,
)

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
        "person_id": ANY,  # the Open States or curated id
        "category": "legislature",
        "title": "State Senator",
        "ballot": "party-nominated",
        "name": "Frankie Senator",
        "party": "Democrat",
        "seat_label": None,
        "photo_path": None,  # no photo stored for this made-up senator
        "photo_whole": False,
        "vacant": False,
        "updating": False,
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

    assert "Jo Rep" not in names(found["legislature"])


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
        "courts_and_commissions": [],
    }


def test_a_court_elected_statewide_is_one_body_with_its_justices(conn):
    court = add_state_office(
        conn,
        "supreme-court",
        "Justice of the Supreme Court",
        "court",
        ballot="nonpartisan",
    )
    add_state_official(conn, court, "Sam Justice", party=None, seat_label="Seat B")
    add_state_official(conn, court, "Ash Justice", party=None, seat_label="Seat A")

    found = loaded_officials(conn)

    assert found["statewide"] == []
    [body] = found["courts_and_commissions"]
    assert body["name"] == "Supreme Court"
    assert body["category"] == "court"
    assert [holder["name"] for holder in body["holders"]] == [
        "Ash Justice",
        "Sam Justice",
    ]
    # The same holder fields as the other sections, nothing internal.
    assert set(body["holders"][0]) == {
        "category",
        "title",
        "ballot",
        "person_id",
        "name",
        "party",
        "seat_label",
        "photo_path",
        "photo_whole",
        "vacant",
        "updating",
    }


def test_a_court_elected_by_district_waits_for_its_map(conn):
    # Joe, 2026-12-05: never every district's members as a stand-in.
    court = add_state_office(
        conn,
        "supreme-court",
        "Justice of the Supreme Court",
        "court",
        district_chamber="supreme-court",
    )
    add_state_official(conn, court, "Sam Justice", party=None, district_codes=["1"])
    # A seat the whole state votes on (Nebraska's Chief Justice) waits with
    # the rest of its court (Joe, 2026-12-06, B2).
    add_state_official(
        conn, court, "Casey Chief", party=None, seat_label="Chief Justice"
    )

    assert loaded_officials(conn)["courts_and_commissions"] == []


# The point's district on a court's own map (DP-12), beside its legislators'.
COURT_DISTRICT = {
    "chamber": "supreme-court",
    "code": "4",
    "name": "Fourth Judicial District",
}


def district_court(conn):
    """Store a supreme court elected by district, with justices in districts 4 and 5."""
    court = add_state_office(
        conn,
        "supreme-court",
        "Justice of the Supreme Court",
        "court",
        district_chamber="supreme-court",
    )
    add_state_official(conn, court, "Sam Justice", party=None, district_codes=["4"])
    add_state_official(conn, court, "Pat Justice", party=None, district_codes=["5"])
    return court


def test_a_court_elected_by_district_shows_the_points_district_once_mapped(conn):
    district_court(conn)

    found = loaded_officials(conn, [*CAPITOL_DISTRICTS, COURT_DISTRICT])

    [body] = found["courts_and_commissions"]
    assert body["name"] == "Supreme Court"
    assert body["district"] == "Fourth Judicial District"
    assert [holder["name"] for holder in body["holders"]] == ["Sam Justice"]
    assert set(body["holders"][0]) == {
        "category",
        "title",
        "ballot",
        "person_id",
        "name",
        "party",
        "seat_label",
        "photo_path",
        "photo_whole",
        "vacant",
        "updating",
    }


def test_a_seat_the_whole_state_elects_shows_with_its_mapped_court(conn):
    # Nebraska's Chief Justice, once its court's map exists (Joe, 2026-12-06).
    court = district_court(conn)
    add_state_official(
        conn, court, "Casey Chief", party=None, seat_label="Chief Justice"
    )

    found = loaded_officials(conn, [*CAPITOL_DISTRICTS, COURT_DISTRICT])

    [body] = found["courts_and_commissions"]
    assert sorted(holder["name"] for holder in body["holders"]) == [
        "Casey Chief",
        "Sam Justice",
    ]


def test_a_body_elected_statewide_names_no_district(conn):
    court = add_state_office(
        conn, "supreme-court", "Justice of the Supreme Court", "court"
    )
    add_state_official(conn, court, "Sam Justice", party=None)

    [body] = loaded_officials(conn)["courts_and_commissions"]

    assert body["district"] is None


def test_commissions_come_before_courts_and_the_highest_court_first(conn):
    for slug, title, category in [
        ("supreme-court", "Justice of the Supreme Court", "court"),
        (
            "court-of-criminal-appeals",
            "Judge of the Court of Criminal Appeals",
            "court",
        ),
        ("railroad-commission", "Railroad Commissioner", "commission"),
    ]:
        office = add_state_office(conn, slug, title, category)
        add_state_official(conn, office, f"{title} Holder")

    names = [body["name"] for body in loaded_officials(conn)["courts_and_commissions"]]

    assert names == [
        "Railroad Commission",
        "Supreme Court",
        "Court of Criminal Appeals",
    ]


@pytest.mark.parametrize(
    ("category", "title", "count", "said"),
    [
        ("court", "Justice of the Supreme Court", 7, "7 justices"),
        ("court", "Judge of the Court of Criminal Appeals", 9, "9 judges"),
        ("commission", "Railroad Commissioner", 1, "1 commissioner"),
        ("commission", "Public Service Commissioner", 5, "5 commissioners"),
    ],
)
def test_a_body_says_how_many_sit_on_it(category, title, count, said):
    body = {"category": category, "holders": [{"title": title}] * count}

    assert members(body) == said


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


def test_each_official_found_carries_their_person_id(conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor")

    found = loaded_officials(conn)

    assert str(found["statewide"][0]["person_id"]) == person_id


ON_DATE = date(2026, 12, 4)


def test_one_official_has_their_office_district_and_contacts(conn):
    senate = add_state_office(
        conn,
        "state-senate",
        "State Senator",
        "legislature",
        "upper",
        source_urls=["https://example.gov/constitution"],
    )
    person_id = add_state_official(
        conn,
        senate,
        "Frankie Senator",
        district_codes=["048"],
        took_office_on=date(2021, 2, 6),
        phone="217-555-0100",
        email="frankie@example.gov",
        website="https://example.gov/frankie",
        office_address="Capitol Building, Springfield IL",
        source_urls=["https://example.gov/frankie.yml"],
    )

    found = find_state_official(conn, person_id, on_date=ON_DATE)

    assert found is not None
    assert found["name"] == "Frankie Senator"
    assert found["title"] == "State Senator"
    assert found["category"] == "legislature"
    assert found["state_fips"] == "17"
    assert found["district_names"] == ["State Senate District 48"]
    assert found["took_office_on"] == date(2021, 2, 6)
    assert found["phone"] == "217-555-0100"
    assert found["email"] == "frankie@example.gov"
    assert found["office_sources"] == ["https://example.gov/constitution"]
    assert found["holder_sources"] == ["https://example.gov/frankie.yml"]
    assert (found["ballot"], found["selection"], found["term_years"]) == (
        "party-nominated",
        "contested",
        4,
    )


def test_a_seat_over_several_districts_names_each_of_them(conn):
    house = legislature_office(conn, "lower")
    person_id = add_state_official(
        conn, house, "Kai Rep", district_codes=["096", "095"]
    )

    found = find_state_official(conn, person_id, on_date=ON_DATE)

    assert found is not None
    assert found["district_names"] == [
        "State House District 95",
        "State House District 96",
    ]


def test_a_statewide_official_has_no_district(conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor")

    found = find_state_official(conn, person_id, on_date=ON_DATE)

    assert found is not None
    assert found["district_names"] == []


def test_an_unknown_person_is_not_found(conn):
    assert find_state_official(conn, str(uuid4()), on_date=ON_DATE) is None


def test_the_offices_action_links_come_in_their_order(conn):
    treasurer = add_state_office(conn, "treasurer", "Treasurer")
    person_id = add_state_official(conn, treasurer, "Quinn Treasurer")
    add_action_link(conn, treasurer, "Second", "https://example.gov/2", position=1)
    add_action_link(conn, treasurer, "First", "https://example.gov/1", position=0)

    found = find_state_official(conn, person_id, on_date=ON_DATE)

    assert found is not None
    assert found["actions"] == [
        {"label": "First", "url": "https://example.gov/1"},
        {"label": "Second", "url": "https://example.gov/2"},
    ]


def test_an_office_with_no_action_links_has_an_empty_list(conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor")

    found = find_state_official(conn, person_id, on_date=ON_DATE)

    assert found is not None
    assert found["actions"] == []


OPEN_STATES_FILE = (
    "https://github.com/openstates/people/blob/abc/data/il/executive/x.yml"
)


def test_an_open_states_holder_cites_only_its_person_file():
    # Open States lists the pages it read after the file; they are not ours.
    links = source_links(
        [
            OPEN_STATES_FILE,
            "https://ballotpedia.org/Kwame_Raoul",
            "https://www.naag.org/attorneys-general/",
        ],
        ["https://lrb.ilga.gov/Commission/lrb/con5.htm"],
    )

    assert links == [
        {"label": "Open States", "url": OPEN_STATES_FILE},
        {
            "label": "lrb.ilga.gov",
            "url": "https://lrb.ilga.gov/Commission/lrb/con5.htm",
        },
    ]


def test_a_curated_holder_keeps_every_source():
    links = source_links(
        ["https://www.ilsos.gov/about", "https://www.elections.il.gov/officers"],
        ["https://lrb.ilga.gov/Commission/lrb/con5.htm"],
    )

    assert [link["label"] for link in links] == [
        "ilsos.gov",
        "elections.il.gov",
        "lrb.ilga.gov",
    ]


def test_each_site_is_listed_once():
    links = source_links(
        ["https://www.illinoisattorneygeneral.gov/about"],
        [
            "https://lrb.ilga.gov/Commission/lrb/con4.htm",
            "https://lrb.ilga.gov/Commission/lrb/con5.htm",
            "https://www.illinoisattorneygeneral.gov/",
        ],
    )

    assert links == [
        {
            "label": "illinoisattorneygeneral.gov",
            "url": "https://www.illinoisattorneygeneral.gov/about",
        },
        {
            "label": "lrb.ilga.gov",
            "url": "https://lrb.ilga.gov/Commission/lrb/con4.htm",
        },
    ]


def test_a_source_that_is_not_a_web_address_is_left_out():
    assert source_links(["javascript:alert(1)"], ["http://example.gov/a"]) == []


def test_a_holder_elect_is_not_shown_before_their_term_begins(conn):
    governor = add_state_office(conn, "governor", "Governor")
    add_state_official(
        conn, governor, "Outgoing Governor", terms=[(None, date(2026, 12, 7))]
    )
    add_state_official(
        conn, governor, "Incoming Governor", terms=[(date(2026, 12, 7), None)]
    )

    before = find_state_officials(conn, "17", [], on_date=date(2026, 12, 6))
    on_the_day = find_state_officials(conn, "17", [], on_date=date(2026, 12, 7))

    assert before is not None and on_the_day is not None
    assert names(before["statewide"]) == ["Outgoing Governor"]
    assert names(on_the_day["statewide"]) == ["Incoming Governor"]


def test_a_re_elected_holder_is_shown_through_both_terms(conn):
    treasurer = add_state_office(conn, "treasurer", "Treasurer")
    add_state_official(
        conn,
        treasurer,
        "Quinn Treasurer",
        terms=[
            (date(2023, 1, 16), date(2027, 1, 18)),
            (date(2027, 1, 18), date(2031, 1, 20)),
        ],
    )

    for day in (date(2027, 1, 17), date(2027, 1, 18), date(2030, 6, 1)):
        found = find_state_officials(conn, "17", [], on_date=day)
        assert found is not None
        assert names(found["statewide"]) == ["Quinn Treasurer"], day


def test_the_office_tile_finds_the_office_a_person_holds_on_the_day(conn):
    attorney_general = add_state_office(conn, "attorney-general", "Attorney General")
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(
        conn, attorney_general, "Phil Lawyer", terms=[(None, date(2027, 1, 12))]
    )
    add_state_official(
        conn,
        governor,
        "Phil Lawyer",
        person_id=person_id,
        terms=[(date(2027, 1, 12), date(2031, 1, 14))],
    )

    as_attorney_general = find_state_official(conn, person_id, date(2027, 1, 11))
    as_governor = find_state_official(conn, person_id, date(2027, 1, 12))

    assert as_attorney_general is not None and as_governor is not None
    assert as_attorney_general["title"] == "Attorney General"
    assert as_attorney_general["term_ends_on"] == date(2027, 1, 12)
    assert as_governor["title"] == "Governor"
    assert as_governor["term_ends_on"] == date(2031, 1, 14)


def test_nobody_is_found_for_a_person_out_of_office_on_the_day(conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(
        conn, governor, "Former Governor", terms=[(None, date(2026, 12, 7))]
    )

    assert find_state_official(conn, person_id, date(2026, 12, 7)) is None


def test_a_persons_contact_comes_before_the_offices_and_open_states(conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(
        conn,
        governor,
        "Harper Governor",
        email="harper@gmail.example",
        phone="217-555-0000",
        contact_form="https://old.example.gov/form",
        website="https://example.gov/harper",
    )
    add_state_contact(
        conn, governor, contact_form="https://example.gov/contact", phone="217-555-1111"
    )
    add_state_contact(conn, governor, person_id, email="harper@example.gov")

    found = find_state_official(conn, person_id, ON_DATE)

    assert found is not None
    assert found["email"] == "harper@example.gov"  # the person's
    assert found["contact_form"] == "https://example.gov/contact"  # the office's
    assert found["phone"] == "217-555-1111"  # the office's
    assert found["website"] == "https://example.gov/harper"  # Open States'
    assert found["contact_sources"] == [
        "https://example.gov/contact-page",
        "https://example.gov/contact-page",
    ]


def test_another_persons_contact_is_never_used(conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor", email="h@x.gov")
    add_state_contact(conn, governor, str(uuid4()), email="someone@else.gov")

    found = find_state_official(conn, person_id, ON_DATE)

    assert found is not None
    assert found["email"] == "h@x.gov"
    assert found["contact_sources"] == []


# Contact details known to be out of date

CHECKED = date(2026, 12, 1)


def contacts_checked_on(conn, person_id) -> date | None:
    """The day a notice says the person's contacts were last checked, if one does."""
    found = find_state_official(conn, person_id, ON_DATE)
    assert found is not None
    return found["contacts_checked_on"]


def test_a_persons_notice_is_found_with_its_source_and_nobody_elses(conn):
    senate = add_state_office(
        conn, "state-senate", "State Senator", "legislature", "upper"
    )
    frankie = add_state_official(conn, senate, "Frankie", district_codes=["048"])
    sam = add_state_official(conn, senate, "Sam", district_codes=["047"])
    add_state_notice(conn, senate, CHECKED, person_id=frankie)

    assert contacts_checked_on(conn, frankie) == CHECKED
    assert contacts_checked_on(conn, sam) is None
    found = find_state_official(conn, frankie, ON_DATE)
    assert found is not None
    assert found["contact_sources"] == ["https://roster.example.gov/members"]


def test_a_persons_notice_is_for_one_office_only(conn):
    # A senator who becomes treasurer leaves the senate's notice behind.
    senate = add_state_office(
        conn, "state-senate", "State Senator", "legislature", "upper"
    )
    treasurer = add_state_office(conn, "treasurer", "Treasurer")
    frankie = add_state_official(conn, treasurer, "Frankie")
    add_state_notice(conn, senate, CHECKED, person_id=frankie)

    assert contacts_checked_on(conn, frankie) is None


def test_a_seats_notice_is_for_whoever_holds_that_seat(conn):
    house = add_state_office(
        conn, "state-house", "State Representative", "legislature", "lower"
    )
    seat_a = add_state_official(
        conn, house, "Ann", district_codes=["096"], seat_label="Seat A"
    )
    seat_b = add_state_official(
        conn, house, "Bo", district_codes=["096"], seat_label="Seat B"
    )
    next_door = add_state_official(
        conn, house, "Cy", district_codes=["095"], seat_label="Seat A"
    )
    add_state_notice(conn, house, CHECKED, district_codes=["096"], seat_label="Seat A")

    assert contacts_checked_on(conn, seat_a) == CHECKED
    assert contacts_checked_on(conn, seat_b) is None
    assert contacts_checked_on(conn, next_door) is None


def test_an_offices_notice_is_for_whoever_holds_it(conn):
    governor = add_state_office(conn, "governor", "Governor")
    harper = add_state_official(conn, governor, "Harper")
    add_state_notice(conn, governor, CHECKED)

    assert contacts_checked_on(conn, harper) == CHECKED


def test_an_overdue_notice_stays(conn):
    # The detail is still wrong; only the fix takes the notice away.
    governor = add_state_office(conn, "governor", "Governor")
    harper = add_state_official(conn, governor, "Harper")
    long_ago = date(2020, 1, 1)
    add_state_notice(conn, governor, long_ago, recheck_by=date(2020, 2, 1))

    assert contacts_checked_on(conn, harper) == long_ago


def test_a_notice_about_something_else_says_nothing_of_the_contacts(conn):
    governor = add_state_office(conn, "governor", "Governor")
    harper = add_state_official(conn, governor, "Harper")
    add_state_notice(conn, governor, CHECKED, about="term")

    found = find_state_official(conn, harper, ON_DATE)

    assert found is not None
    assert found["contacts_checked_on"] is None
    assert found["contact_sources"] == []


def test_a_notice_names_a_person_or_a_seat_never_both(conn):
    senate = add_state_office(
        conn, "state-senate", "State Senator", "legislature", "upper"
    )

    with pytest.raises(psycopg.errors.CheckViolation):
        add_state_notice(
            conn, senate, CHECKED, person_id=str(uuid4()), district_codes=["048"]
        )


# Seats with nobody listed: the page says they are being updated


def seat_rows(conn, day=date(2027, 1, 5), districts=CAPITOL_DISTRICTS) -> list[tuple]:
    """The legislature's rows for the Capitol on the day: title, name, updating."""
    found = find_state_officials(conn, "17", districts, day)
    assert found is not None
    return [
        (row["title"], row["name"], row["updating"]) for row in found["legislature"]
    ]


def test_a_legislature_seat_with_nobody_listed_is_being_updated(conn):
    senate = legislature_office(conn, "upper")
    house = legislature_office(conn, "lower")
    ended = [(date(2023, 1, 11), date(2027, 1, 5))]
    add_state_official(
        conn, senate, "Frankie Senator", district_codes=["048"], terms=ended
    )
    add_state_official(conn, house, "Gale Rep", district_codes=["096"])

    assert seat_rows(conn, date(2027, 1, 4)) == [
        ("State Senator", "Frankie Senator", False),
        ("State Representative", "Gale Rep", False),
    ]
    assert seat_rows(conn, date(2027, 1, 5)) == [
        ("State Senator", None, True),
        ("State Representative", "Gale Rep", False),
    ]


def test_a_seat_being_updated_has_the_same_fields_as_a_holder(conn):
    legislature_office(conn, "upper")

    [row] = loaded_officials(conn)["legislature"]

    assert row == {
        "category": "legislature",
        "title": "State Senator",
        "ballot": "party-nominated",
        "person_id": None,
        "name": None,
        "party": None,
        "seat_label": None,
        "photo_path": None,
        "photo_whole": False,
        "vacant": False,
        "updating": True,
    }


def test_each_empty_seat_of_a_two_seat_district_is_being_updated(conn):
    # Arizona, Idaho, New Jersey, Washington and West Virginia's Senate.
    house = legislature_office(conn, "lower")
    conn.execute("UPDATE state_offices SET seats = 2 WHERE id = %s", [house])
    empty = ("State Representative", None, True)

    assert seat_rows(conn) == [empty, empty]
    add_state_official(conn, house, "Gale Rep", district_codes=["096"])
    assert seat_rows(conn) == [("State Representative", "Gale Rep", False), empty]
    add_state_official(conn, house, "Kai Rep", district_codes=["096"])
    assert empty not in seat_rows(conn)


def test_a_chamber_with_uneven_districts_is_updated_only_when_nobody_is_listed(conn):
    # Its seat counts are kept by the name Open States writes, not by map
    # code, so one of several seats being empty can't be told here.
    house = legislature_office(conn, "lower")
    conn.execute(
        """UPDATE state_offices SET seats = 2, seats_by_district = '{"96": 3}'
           WHERE id = %s""",
        [house],
    )

    assert seat_rows(conn) == [("State Representative", None, True)]
    add_state_official(conn, house, "Gale Rep", district_codes=["096"])
    assert seat_rows(conn) == [("State Representative", "Gale Rep", False)]


def test_a_vacant_seat_is_not_also_being_updated(conn):
    senate = legislature_office(conn, "upper")
    add_vacant_seat(conn, senate, ["048"])

    [row] = loaded_officials(conn)["legislature"]

    assert (row["vacant"], row["updating"]) == (True, False)


# Vacant seats: state-officeholders shows a seat vacant where Open States lags


def add_vacant_seat(
    conn, office_id, codes, applies="[2026-12-01,)", seat_label=None, replaces=None
):
    """Store a vacant override for a seat, as ingest/curated_offices.py does."""
    conn.execute(
        """
        INSERT INTO state_openstates_overrides
            (office_id, district, district_codes, seat_label, kind, applies,
             replaces, source_urls, source)
        VALUES (%s, %s, %s, %s, 'vacant', %s, %s, '{https://example.gov/roster}', 'x')
        """,
        (office_id, codes[0].lstrip("0"), codes, seat_label, applies, replaces),
    )


def test_a_vacant_seat_in_the_points_district_is_shown_after_its_chamber(conn):
    house = legislature_office(conn, "lower")
    senate = legislature_office(conn, "upper")
    add_state_official(conn, house, "Gale Rep", district_codes=["096"])
    add_vacant_seat(conn, senate, ["048"])

    found = find_state_officials(conn, "17", CAPITOL_DISTRICTS, date(2026, 12, 7))

    assert found is not None
    assert [
        (row["title"], row["name"], row["vacant"]) for row in found["legislature"]
    ] == [
        ("State Senator", None, True),
        ("State Representative", "Gale Rep", False),
    ]
    assert found["legislature"][0] == {
        "category": "legislature",
        "title": "State Senator",
        "ballot": "party-nominated",
        "person_id": None,
        "name": None,
        "party": None,
        "seat_label": None,
        "photo_path": None,
        "photo_whole": False,
        "vacant": True,
        "updating": False,
    }


def test_a_vacant_seat_in_another_district_is_left_out(conn):
    senate = legislature_office(conn, "upper")
    add_vacant_seat(conn, senate, ["049"])

    found = find_state_officials(conn, "17", CAPITOL_DISTRICTS, date(2026, 12, 7))

    assert found is not None
    assert [row["vacant"] for row in found["legislature"]] == [False]


def test_a_vacant_seat_with_someone_serving_shows_only_them(conn):
    # The Open States loader fills a vacant seat when someone newer is listed,
    # while the override is still stored: the seat must not show both.
    senate = legislature_office(conn, "upper")
    add_vacant_seat(conn, senate, ["048"])
    add_state_official(conn, senate, "Frankie Senator", district_codes=["048"])

    found = find_state_officials(conn, "17", CAPITOL_DISTRICTS, date(2026, 12, 7))

    assert found is not None
    assert [(row["name"], row["vacant"]) for row in found["legislature"]] == [
        ("Frankie Senator", False)
    ]


def test_a_vacant_seat_shows_beside_the_districts_other_seat(conn):
    house = legislature_office(conn, "lower")
    add_vacant_seat(conn, house, ["096"], seat_label="Seat A")
    add_state_official(
        conn, house, "Lee Rep", district_codes=["096"], seat_label="Seat B"
    )

    found = find_state_officials(conn, "17", CAPITOL_DISTRICTS, date(2026, 12, 7))

    assert found is not None
    assert sorted(
        (row["seat_label"], row["name"], row["vacant"]) for row in found["legislature"]
    ) == [("Seat A", None, True), ("Seat B", "Lee Rep", False)]


def test_a_seat_one_member_left_shows_vacant_beside_the_others(conn):
    # A district with two seats: each vacant override names who left.
    house = legislature_office(conn, "lower")
    conn.execute(
        "UPDATE state_offices SET seats_by_district = '{\"96\": 2}' WHERE id = %s",
        (house,),
    )

    def shown():
        found = find_state_officials(conn, "17", CAPITOL_DISTRICTS, date(2026, 12, 7))
        assert found is not None
        return [(row["name"], row["vacant"]) for row in found["legislature"]]

    add_vacant_seat(conn, house, ["096"], replaces=uuid4())
    add_state_official(conn, house, "Lee Rep", district_codes=["096"])
    assert sorted(shown(), key=str) == [("Lee Rep", False), (None, True)]

    # The other member leaves too, then someone fills one of the two seats.
    conn.execute("DELETE FROM state_officials WHERE office_id = %s", (house,))
    add_vacant_seat(conn, house, ["096"], replaces=uuid4())
    assert shown() == [(None, True), (None, True)]
    add_state_official(conn, house, "Ola Other", district_codes=["096"])
    assert sorted(shown(), key=str) == [("Ola Other", False), (None, True)]

    # Both are filled while the overrides are still stored.
    add_state_official(conn, house, "Nia Newrep", district_codes=["096"])
    assert shown() == [("Nia Newrep", False), ("Ola Other", False)]


def test_a_vacant_seat_shows_only_on_the_days_it_applies(conn):
    senate = legislature_office(conn, "upper")
    add_vacant_seat(conn, senate, ["048"], applies="[2026-12-07,2027-01-13)")

    def vacant_on(day):
        found = find_state_officials(conn, "17", CAPITOL_DISTRICTS, day)
        assert found is not None
        return [row["vacant"] for row in found["legislature"]]

    assert vacant_on(date(2026, 12, 6)) == [False]
    assert vacant_on(date(2026, 12, 7)) == [True]
    assert vacant_on(date(2027, 1, 12)) == [True]
    assert vacant_on(date(2027, 1, 13)) == [False]


# Boards (DP-14)

IL_13 = {"code": "13", "name": "Congressional District 13"}


def board_office(conn, district_chamber="congressional"):
    """Store a made-up board elected by the state's U.S. House districts."""
    return add_state_office(
        conn,
        "state-board-of-education",
        "Member of the State Board of Education",
        "board",
        district_chamber,
    )


def test_a_board_member_is_found_by_the_points_congressional_district(conn):
    board = board_office(conn)
    add_state_official(conn, board, "Dana District", district_codes=["13"])
    add_state_official(conn, board, "Eli Elsewhere", district_codes=["12"])
    # A seat the whole state elects shows with the district's member.
    add_state_official(conn, board, "Avery Atlarge", party="Republican")

    found = find_state_officials(conn, "17", CAPITOL_DISTRICTS, congressional=IL_13)

    assert found is not None
    [body] = found["courts_and_commissions"]
    assert body["name"] == "State Board of Education"
    assert body["category"] == "board"
    assert body["district"] == "Congressional District 13"
    assert names(body["holders"]) == ["Avery Atlarge", "Dana District"]
    assert members(body) == "2 members"


def test_a_board_by_congressional_district_waits_without_one(conn):
    board = board_office(conn)
    add_state_official(conn, board, "Dana District", district_codes=["13"])
    add_state_official(conn, board, "Avery Atlarge", party="Republican")

    found = loaded_officials(conn)

    assert found["courts_and_commissions"] == []


def test_boards_come_after_commissions_and_courts(conn):
    # Titles chosen so a sort by title alone would put the board first.
    board = add_state_office(
        conn, "board-of-regents", "Board of Regents Member", "board"
    )
    court = add_state_office(
        conn, "court-of-appeals", "Judge of the Court of Appeals", "court"
    )
    commission = add_state_office(
        conn, "commerce-commission", "Commissioner", "commission"
    )
    add_state_official(conn, board, "Rae Regent", party=None)
    add_state_official(conn, court, "Sam Justice", party=None)
    add_state_official(conn, commission, "Cam Commissioner")

    found = loaded_officials(conn)

    assert [body["category"] for body in found["courts_and_commissions"]] == [
        "commission",
        "court",
        "board",
    ]


def test_lookup_finds_a_board_by_the_addresss_house_district(conn):
    add(conn, SENATOR_A, SENATOR_B, REP_13)
    board = board_office(conn)
    add_state_official(conn, board, "Dana District", district_codes=["13"])

    result = lookup(conn, -89.6548, 39.7984, on_date=date(2026, 6, 1))

    assert result is not None
    [body] = result["state_officials"]["courts_and_commissions"]
    assert names(body["holders"]) == ["Dana District"]
    assert body["district"] == result["district"]["name"]
    # The House district is not one of the state districts shown.
    assert "congressional" not in [d["chamber"] for d in result["state_districts"]]


def test_a_board_members_tile_names_their_congressional_district(conn):
    board = board_office(conn)
    person_id = add_state_official(conn, board, "Dana District", district_codes=["13"])

    official = find_state_official(conn, person_id)

    assert official is not None
    assert official["district_names"] == ["Congressional District 13"]


def test_a_board_members_tile_says_who_else_sits_on_the_board(conn):
    board = board_office(conn)
    person_id = add_state_official(conn, board, "Dana District", district_codes=["13"])
    conn.execute(
        """
        INSERT INTO state_other_members
            (office_id, position, count, how, chosen_by, title, voting, source_urls)
        VALUES (%(office)s, 0, 3, 'appointed', 'the Governor', NULL, true,
                '{https://example.gov/law}'),
               (%(office)s, 1, 1, 'ex_officio', NULL, 'the Lieutenant Governor',
                false, '{https://example.gov/law2}')
        """,
        {"office": board},
    )

    official = find_state_official(conn, person_id)

    assert official is not None
    assert official["other_members"] == [
        "The board also has 3 members appointed by the Governor.",
        "The Lieutenant Governor also sits on the board, without a vote.",
    ]
    assert official["other_member_sources"] == [
        "https://example.gov/law",
        "https://example.gov/law2",
    ]


@pytest.mark.parametrize(
    ("member", "category", "sentence"),
    [
        ({"count": 1, "how": "appointed", "chosen_by": "the Governor", "voting": True},
         "board", "The board also has 1 member appointed by the Governor."),
        ({"count": 2, "how": "student", "chosen_by": "the student body presidents",
          "voting": False},
         "board",
         ("The board also has 2 nonvoting student members chosen by the student"
          " body presidents.")),
        ({"count": 1, "how": "other", "chosen_by": "the tribal councils",
          "voting": True},
         "commission", "The commission also has 1 member chosen by the tribal councils."),
        ({"count": 2, "how": "ex_officio", "title": "the Governor and the Treasurer",
          "voting": True},
         "board", "The Governor and the Treasurer also sit on the board."),
    ],
)  # fmt: skip
def test_each_kind_of_other_seat_reads_as_one_sentence(member, category, sentence):
    assert other_member_sentence(member, category) == sentence


# Offices whose term has ended with nobody new stored yet: a gap in our data on
# the days after a term changes hands, shown as a message, not left out.


JANUARY_11 = date(2027, 1, 11)


def ended_on(day):
    """The terms of someone whose one term ends on this day."""
    return [(date(2023, 1, 9), day)]


def test_an_office_whose_term_ended_is_shown_as_being_updated(conn):
    governor = add_state_office(conn, "governor", "Governor")
    add_state_official(
        conn, governor, "Harper Governor", terms=ended_on(date(2027, 1, 11))
    )

    last_day = find_state_officials(conn, "17", [], on_date=date(2027, 1, 10))
    next_day = find_state_officials(conn, "17", [], on_date=JANUARY_11)

    assert last_day is not None and next_day is not None
    assert [(o["name"], o["updating"]) for o in last_day["statewide"]] == [
        ("Harper Governor", False)
    ]
    # The same columns as a holder, with nobody in them.
    assert next_day["statewide"] == [
        {
            "person_id": None,
            "category": "statewide",
            "title": "Governor",
            "ballot": "party-nominated",
            "name": None,
            "party": None,
            "seat_label": None,
            "photo_path": None,
            "photo_whole": False,
            "vacant": False,
            "updating": True,
        }
    ]


def test_an_office_with_its_next_holder_stored_is_not_being_updated(conn):
    governor = add_state_office(conn, "governor", "Governor")
    add_state_official(conn, governor, "Outgoing", terms=ended_on(JANUARY_11))
    add_state_official(conn, governor, "Incoming", terms=[(JANUARY_11, None)])

    found = find_state_officials(conn, "17", [], on_date=JANUARY_11)

    assert found is not None
    assert names(found["statewide"]) == ["Incoming"]


def test_an_office_that_has_not_begun_yet_is_left_out(conn):
    # Arizona's first lieutenant governor: elected, with nobody before them.
    office = add_state_office(conn, "lieutenant-governor", "Lieutenant Governor")
    add_state_official(conn, office, "First Ever", terms=[(JANUARY_11, None)])

    found = find_state_officials(conn, "17", [], on_date=date(2027, 1, 10))

    assert found is not None
    assert found["statewide"] == []


def test_an_office_being_updated_keeps_its_place_in_the_list(conn):
    for slug, title, terms in [
        ("treasurer", "Treasurer", None),
        ("governor", "Governor", ended_on(JANUARY_11)),
        ("attorney-general", "Attorney General", None),
    ]:
        office = add_state_office(conn, slug, title)
        add_state_official(conn, office, f"The {title}", terms=terms)

    found = find_state_officials(conn, "17", [], on_date=JANUARY_11)

    assert found is not None
    assert [(o["title"], o["updating"]) for o in found["statewide"]] == [
        ("Governor", True),
        ("Attorney General", False),
        ("Treasurer", False),
    ]


def test_a_court_with_every_term_ended_is_one_body_being_updated(conn):
    court = add_state_office(
        conn, "supreme-court", "Justice of the Supreme Court", "court"
    )
    for name in ("Ash Justice", "Sam Justice"):
        add_state_official(conn, court, name, terms=ended_on(JANUARY_11))

    found = find_state_officials(conn, "17", [], on_date=JANUARY_11)

    assert found is not None
    assert found["courts_and_commissions"] == [
        {
            "name": "Supreme Court",
            "category": "court",
            "holders": [],
            "district": None,
            "updating": True,
        }
    ]


def test_a_court_with_one_justice_still_serving_is_not_being_updated(conn):
    court = add_state_office(
        conn, "supreme-court", "Justice of the Supreme Court", "court"
    )
    add_state_official(conn, court, "Ash Justice", terms=ended_on(JANUARY_11))
    add_state_official(conn, court, "Sam Justice")

    found = find_state_officials(conn, "17", [], on_date=JANUARY_11)

    assert found is not None
    [body] = found["courts_and_commissions"]
    assert (names(body["holders"]), body["updating"]) == (["Sam Justice"], False)


def test_a_body_by_district_is_updated_only_for_the_district_that_ended(conn):
    court = add_state_office(
        conn,
        "supreme-court",
        "Justice of the Supreme Court",
        "court",
        district_chamber="supreme-court",
    )
    add_state_official(
        conn, court, "Sam", district_codes=["4"], terms=ended_on(JANUARY_11)
    )
    add_state_official(conn, court, "Pat", district_codes=["5"])

    def body_in(code):
        district = {
            "chamber": "supreme-court",
            "code": code,
            "name": f"District {code}",
        }
        found = find_state_officials(conn, "17", [district], on_date=JANUARY_11)
        assert found is not None
        [body] = found["courts_and_commissions"]
        return body["district"], names(body["holders"]), body["updating"]

    assert body_in("4") == ("District 4", [], True)
    assert body_in("5") == ("District 5", ["Pat"], False)


def test_a_body_by_district_whose_term_ended_still_waits_for_its_map(conn):
    court = add_state_office(
        conn,
        "supreme-court",
        "Justice of the Supreme Court",
        "court",
        district_chamber="supreme-court",
    )
    add_state_official(
        conn, court, "Sam", district_codes=["4"], terms=ended_on(JANUARY_11)
    )

    found = find_state_officials(conn, "17", CAPITOL_DISTRICTS, on_date=JANUARY_11)

    assert found is not None
    assert found["courts_and_commissions"] == []
