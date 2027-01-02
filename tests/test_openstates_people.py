"""Tests for the loader of state officeholders from Open States.

No test touches the network. Offices come from a made-up Illinois file loaded
by the curated loader, as the nightly job does; districts are Illinois's real
senate and house maps in the test database; people are made-up Open States
files.
"""

import contextlib
import io
import tarfile
from datetime import date

import pytest
from helpers import last_run

from app.state_officials import find_state_official, find_state_officials
from ingest import curated_offices, openstates_people
from ingest.openstates_people import ContactOffice, Link, Party, Person, Role

SHA = "a" * 40
CURATED_SHA = "b" * 40
TODAY = date(2026, 12, 3)

GOVERNOR_ID = "db3adc7a-d2f8-4e61-a017-bf5d3804ba33"
SENATOR_ID = "a76e0c0e-81d3-4f3b-8cc8-b8360d3cecb4"
REP_ID = "65ee6848-68bd-430d-890c-a121fb6e8577"

ILLINOIS = """\
state: IL
offices:
  - slug: governor
    title: Governor
    category: statewide
    seats: 1
    ballot: party-nominated
    selection: contested
    term_years: 4
    holders_from: openstates
    sources: [https://example.gov/governor]
  - slug: state-senate
    title: State Senator
    category: legislature
    seats: 1
    districts: upper
    ballot: party-nominated
    selection: contested
    term_years: 4
    holders_from: openstates
    sources: [https://example.gov/senate]
  - slug: state-house
    title: State Representative
    category: legislature
    seats: 1
    districts: lower
    ballot: party-nominated
    selection: contested
    term_years: 2
    holders_from: openstates
    sources: [https://example.gov/house]
  - slug: comptroller
    title: Comptroller
    category: statewide
    seats: 1
    ballot: party-nominated
    selection: contested
    term_years: 4
    holders_from: curated
    sources: [https://example.gov/comptroller]
holders:
  - id: 1b4e28ba-2fa1-11d2-883f-0016d3cca427
    office: comptroller
    name: Alex Comptroller
    took_office_on: 2023-01-09
    sources: [https://example.gov/comptroller]
district_names:
  lower:
    - name: Two Districts
      codes: ["001", "002"]
      seat: Seat A
    - name: Tribal seat
      codes: []
      note: A nonvoting seat with no district on the map.
"""


def person(
    person_id: str,
    name: str,
    role_type: str,
    district: str | None = None,
    start: str | None = "2023-01-11",
    end: str | None = None,
    more: str = "",
) -> bytes:
    """Return a made-up Open States person file with one role."""
    role = f"  - type: {role_type}\n    jurisdiction: ocd-jurisdiction/x\n"
    if district is not None:
        role += f"    district: '{district}'\n"
    if start is not None:
        role += f"    start_date: {start}\n"
    if end is not None:
        role += f"    end_date: {end}\n"
    text = (
        f"id: ocd-person/{person_id}\nname: {name}\n"
        "party:\n  - name: Democratic\n"
        f"roles:\n{role}"
        "sources:\n  - url: https://example.gov/source\n"
    )
    return (text + more).encode()


GOVERNOR = person(GOVERNOR_ID, "Gale Governor", "governor", start="2019-01-14")
SENATOR = person(
    SENATOR_ID,
    "Sam Senator",
    "upper",
    "13",
    more=(
        "email: sam@example.gov\n"
        "offices:\n"
        "  - classification: district\n    voice: 555-0101\n    address: 1 Main St\n"
        "  - classification: capitol\n    voice: 555-0100\n"
        "    address: Capitol, Springfield\n"
        "links:\n"
        "  - url: https://sam.example.gov\n    note: homepage\n"
        "  - url: javascript:alert(1)\n    note: webform\n"
    ),
)
REP = person(REP_ID, "Riley Rep", "lower", "7")


def people(**files: bytes) -> dict[str, bytes]:
    """Person files by their path below data/; keyword names become file names."""
    paths = {
        "governor": "il/executive/governor.yml",
        "senator": "il/legislature/senator.yml",
        "rep": "il/legislature/rep.yml",
    }
    return {
        paths.get(key, f"il/legislature/{key}.yml"): body for key, body in files.items()
    }


ALL = people(governor=GOVERNOR, senator=SENATOR, rep=REP)


@pytest.fixture
def illinois_offices(committing_conn):
    """Illinois's offices and district names, loaded by the curated loader."""
    failed = curated_offices.load(
        committing_conn, {"il.yaml": ILLINOIS.encode()}, CURATED_SHA
    )
    assert failed == []
    return committing_conn


def holders(conn):
    return conn.execute(
        """
        SELECT o.slug, s.person_id::text, s.name, s.district_codes, s.seat_label,
               s.party, s.took_office_on, s.source
        FROM state_officials AS s JOIN state_offices AS o ON o.id = s.office_id
        ORDER BY o.slug, s.name
        """
    ).fetchall()


def archive(files: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            member = tarfile.TarInfo(f"openstates-people-aaaaaaa/{name}")
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return buffer.getvalue()


# Reading the archive


def test_only_people_in_office_are_read_and_kept_by_their_path():
    files = openstates_people.person_files(
        archive(
            {
                "data/il/legislature/a.yml": "a",
                "data/il/executive/b.yml": "b",
                "data/il/retired/c.yml": "c",
                "data/il/committees/d.yml": "d",
                "data/il/municipalities.yml": "e",
                "data/zz/legislature/f.yml": "f",
                "data/il/legislature/a.txt": "g",
                "scripts/x.yml": "h",
            }
        )
    )

    assert sorted(files) == ["il/executive/b.yml", "il/legislature/a.yml"]


def test_people_are_grouped_by_state():
    grouped = openstates_people.people_by_state(
        {"il/legislature/a.yml": b"a", "tx/executive/b.yml": b"b"}
    )

    assert grouped == {
        "IL": {"il/legislature/a.yml": b"a"},
        "TX": {"tx/executive/b.yml": b"b"},
    }


def test_fields_open_states_adds_later_are_ignored():
    parsed = openstates_people.parse_person(GOVERNOR + b"new_field: anything\n")

    assert parsed.name == "Gale Governor"


def test_a_broken_person_file_names_the_field():
    with pytest.raises(ValueError, match=r"^id: "):
        openstates_people.parse_person(b"id: not-an-id\nname: X\n")


# Rules for one person


def test_a_role_is_held_from_its_start_through_its_end():
    role = Role(type="upper", start_date=date(2023, 1, 11), end_date=date(2027, 1, 13))

    assert not openstates_people.holds_on(role, date(2023, 1, 10))
    assert openstates_people.holds_on(role, date(2023, 1, 11))
    assert openstates_people.holds_on(role, date(2027, 1, 13))
    assert not openstates_people.holds_on(role, date(2027, 1, 14))
    assert openstates_people.holds_on(Role(type="upper"), TODAY)


def test_a_year_or_month_alone_is_read_as_the_span_it_names():
    # Open States writes some past terms this way, quoted or not.
    sam = openstates_people.parse_person(
        f"id: ocd-person/{SENATOR_ID}\n"
        "name: Sam\n"
        "party:\n"
        "  - name: Republican\n    end_date: '2021'\n"
        "  - name: Democratic\n"
        "roles:\n"
        "  - type: upper\n    start_date: 2020-02\n    end_date: 2023\n"
        "  - type: lower\n    start_date: '2018'\n    end_date: 2020-02\n".encode()
    )

    assert [(role.start_date, role.end_date) for role in sam.roles] == [
        (date(2020, 2, 1), date(2023, 12, 31)),
        (date(2018, 1, 1), date(2020, 2, 29)),
    ]
    assert sam.party[0].end_date == date(2021, 12, 31)


def test_a_full_date_is_not_partial():
    role = Role(type="upper", start_date=date(2023, 1, 11), end_date=date(2027, 1, 13))

    assert not role.start_is_partial
    assert not role.end_is_partial


@pytest.mark.parametrize("wrong", ["2020-13", "20", "last year"])
def test_a_date_that_names_no_year_or_month_is_refused(wrong):
    file = person(SENATOR_ID, "Sam Senator", "upper", "13", end=f"'{wrong}'")

    with pytest.raises(ValueError, match=r"^roles\.0\.end_date: "):
        openstates_people.parse_person(file)


def test_a_district_number_is_padded_to_match_the_map():
    codes = openstates_people.place("7", "lower", {}, {"lower": {"007"}})

    assert codes == (["007"], None)


def test_a_listed_district_name_gives_its_codes_and_seat():
    names = {("lower", "Two Districts"): (["001", "002"], "Seat A")}

    codes = openstates_people.place(
        "Two Districts", "lower", names, {"lower": {"001", "002"}}
    )

    assert codes == (["001", "002"], "Seat A")


def test_a_district_not_on_todays_map_is_refused():
    with pytest.raises(ValueError, match=r"lower district '200' is not on the map"):
        openstates_people.place("200", "lower", {}, {"lower": {"001"}})


def test_the_party_is_the_current_one_in_the_sites_words():
    parties = [
        Party(name="Republican", end_date=date(2020, 1, 1)),
        Party(name="Democratic"),
    ]
    sam = Person(id=f"ocd-person/{SENATOR_ID}", name="Sam", party=parties)

    assert openstates_people.party_on(sam, TODAY, "17") == "Democrat"


def test_minnesota_calls_its_democratic_party_democratic_farmer_labor():
    # Open States writes some Minnesota executives as "Democratic" and its
    # legislators as "Democratic-Farmer-Labor"; the site uses the state's name.
    democratic = Person(
        id=f"ocd-person/{SENATOR_ID}", name="Sam", party=[Party(name="Democratic")]
    )
    dfl = Person(
        id=f"ocd-person/{REP_ID}",
        name="Riley",
        party=[Party(name="Democratic-Farmer-Labor")],
    )

    assert openstates_people.party_on(democratic, TODAY, "27") == (
        "Democratic-Farmer-Labor"
    )
    assert openstates_people.party_on(dfl, TODAY, "27") == "Democratic-Farmer-Labor"


def test_north_dakota_calls_its_democratic_party_democratic_npl():
    democratic = Person(
        id=f"ocd-person/{SENATOR_ID}", name="Sam", party=[Party(name="Democratic")]
    )

    assert openstates_people.party_on(democratic, TODAY, "38") == "Democratic-NPL"
    # Only North Dakota and Minnesota: elsewhere it is still "Democrat".
    assert openstates_people.party_on(democratic, TODAY, "17") == "Democrat"


def test_contacts_prefer_the_capitol_office_and_keep_only_web_links():
    sam = Person(
        id=f"ocd-person/{SENATOR_ID}",
        name="Sam",
        email="sam@example.gov",
        offices=[
            ContactOffice(classification="district", voice="555-0101"),
            ContactOffice(classification="capitol", voice="555-0100"),
        ],
        links=[
            Link(url="https://sam.example.gov", note="homepage"),
            Link(url="javascript:alert(1)", note="webform"),
        ],
    )

    assert openstates_people.contacts(sam, "upper") == {
        "phone": "555-0100",
        "office_address": None,
        "email": "sam@example.gov",
        "website": "https://sam.example.gov",
        "contact_form": None,
    }


SENATE_PAGE = "https://www.leg.state.nv.us/App/Legislator/A/Senate/Current/6"
ASSEMBLY_PAGE = "https://www.leg.state.nv.us/App/Legislator/A/Assembly/Current/37"


def with_links(*links):
    """A person whose Open States file has these (url, note) links."""
    return Person(
        id=f"ocd-person/{SENATOR_ID}",
        name="Sam",
        links=[Link(url=url, note=note) for url, note in links],
    )


def test_a_page_for_a_past_seat_gives_way_to_the_current_seats_homepage():
    # Open States keeps the pages of past seats, often listed first.
    sam = with_links((ASSEMBLY_PAGE, "homepage"), (SENATE_PAGE, "homepage"))

    assert openstates_people.website(sam, "upper") == SENATE_PAGE
    assert openstates_people.website(sam, "lower") == ASSEMBLY_PAGE


def test_an_unlabeled_official_page_for_the_current_seat_is_used():
    # Often only the past seat's page is labeled a homepage.
    sam = with_links((ASSEMBLY_PAGE, "homepage"), (SENATE_PAGE, None))

    assert openstates_people.website(sam, "upper") == SENATE_PAGE


@pytest.mark.parametrize(
    "url",
    [
        "https://alsenaterepublicans.org/representatives/005-sam/",
        "https://samforsenate.us/",
        "https://senate.gov.example.com/sam",
    ],
)
def test_a_party_or_campaign_page_never_stands_in_for_the_official_one(url):
    sam = with_links((ASSEMBLY_PAGE, "homepage"), (url, None))

    assert openstates_people.website(sam, "upper") is None


def test_an_unlabeled_page_is_not_used_without_a_past_seats_homepage():
    assert openstates_people.website(with_links((SENATE_PAGE, None)), "upper") is None


def test_the_word_statehouse_does_not_name_the_house():
    # South Carolina's legislature, both chambers, is at scstatehouse.gov.
    page = "https://scstatehouse.gov/member.php?code=1185227131"

    assert openstates_people.website(with_links((page, "homepage")), "upper") == page


def test_maines_district_pages_are_its_senators():
    # legislature.maine.gov/District17 is Senate District 17, and doesn't say so.
    senate = "https://legislature.maine.gov/District17"
    house = "https://legislature.maine.gov/house/house/MemberProfiles/Details/158"

    assert (
        openstates_people.website(
            with_links((senate, None), (house, "homepage")), "upper"
        )
        == senate
    )
    assert openstates_people.website(with_links((senate, "homepage")), "lower") is None


def test_illinois_uses_its_current_pages_over_the_old_ones():
    # Open States labels the site's old .asp pages, which no longer open (#175).
    old = "https://ilga.gov/senate/Senator.asp?GA=103&MemberID=3213"
    senate = "https://www.ilga.gov/Senate/Members/Details/3408"
    house = "https://www.ilga.gov/House/Members/Details/3394"

    sam = with_links((old, "homepage"), (house, None), (senate, None))
    assert openstates_people.website(sam, "upper") == senate
    assert openstates_people.website(sam, "lower") == house
    # Some Illinois records label no homepage at all.
    assert openstates_people.website(with_links((senate, None)), "upper") == senate


def test_a_statewide_official_is_not_linked_to_a_past_legislative_page():
    governor = with_links((ASSEMBLY_PAGE, "homepage"), (SENATE_PAGE, None))

    assert openstates_people.website(governor, None) is None


# Loading


def test_legislators_and_statewide_officials_load(illinois_offices):
    failed = openstates_people.load(illinois_offices, ALL, SHA, TODAY)

    assert failed == []
    assert holders(illinois_offices) == [
        ("comptroller", "1b4e28ba-2fa1-11d2-883f-0016d3cca427", "Alex Comptroller",
         None, None, None, date(2023, 1, 9), "curated"),
        ("governor", GOVERNOR_ID, "Gale Governor", None, None, "Democrat",
         date(2019, 1, 14), "openstates"),
        ("state-house", REP_ID, "Riley Rep", ["007"], None, "Democrat",
         date(2023, 1, 11), "openstates"),
        ("state-senate", SENATOR_ID, "Sam Senator", ["013"], None, "Democrat",
         date(2023, 1, 11), "openstates"),
    ]  # fmt: skip
    sam = illinois_offices.execute(
        """
        SELECT phone, office_address, email, website, contact_form, source_urls
        FROM state_officials WHERE name = 'Sam Senator'
        """
    ).fetchone()
    assert sam == (
        "555-0100",
        "Capitol, Springfield",
        "sam@example.gov",
        "https://sam.example.gov",
        None,
        [
            f"https://github.com/openstates/people/blob/{SHA}/data/il/legislature/senator.yml",
            "https://example.gov/source",
        ],
    )
    run = last_run(illinois_offices)
    assert run["status"] == "succeeded"
    assert run["source"] == f"{SHA[:12]}/il"
    assert run["rows_loaded"] == 3


def test_a_persons_image_is_kept_when_it_is_a_web_link(illinois_offices):
    files = people(
        governor=GOVERNOR,
        senator=SENATOR + b"image: https://www.example.gov/sam.jpg\n",
        rep=REP + b"image: data:image/png;base64,AAAA\n",
    )

    openstates_people.load(illinois_offices, files, SHA, TODAY)

    images = illinois_offices.execute(
        "SELECT name, image_url FROM state_officials ORDER BY name"
    ).fetchall()
    assert images == [
        ("Alex Comptroller", None),
        ("Gale Governor", None),
        ("Riley Rep", None),
        ("Sam Senator", "https://www.example.gov/sam.jpg"),
    ]


def test_a_listed_name_places_a_seat_over_several_districts(illinois_offices):
    files = ALL | people(two=person(REP_ID, "Riley Rep", "lower", "Two Districts"))
    del files["il/legislature/rep.yml"]

    openstates_people.load(illinois_offices, files, SHA, TODAY)

    house = [row for row in holders(illinois_offices) if row[0] == "state-house"]
    assert [(row[3], row[4]) for row in house] == [(["001", "002"], "Seat A")]


def test_a_one_chamber_legislature_loads_onto_the_upper_map(committing_conn):
    # Nebraska's shape: one office on the upper map, and Open States writes
    # its members' roles as type "legislature" rather than upper or lower.
    # The test database holds Illinois's maps, so the file says IL.
    one_chamber = """\
state: IL
offices:
  - slug: legislature
    title: State Senator
    category: legislature
    seats: 1
    districts: upper
    ballot: nonpartisan
    selection: contested
    term_years: 4
    holders_from: openstates
    sources: [https://example.gov/legislature]
"""
    assert (
        curated_offices.load(
            committing_conn, {"il.yaml": one_chamber.encode()}, CURATED_SHA
        )
        == []
    )
    unicameral = person(SENATOR_ID, "Sam Senator", "legislature", "13")

    failed = openstates_people.load(
        committing_conn, people(senator=unicameral), SHA, TODAY
    )

    assert failed == []
    assert holders(committing_conn) == [
        ("legislature", SENATOR_ID, "Sam Senator", ["013"], None, None,
         date(2023, 1, 11), "openstates"),
    ]  # fmt: skip


def test_a_seat_with_no_district_on_the_map_is_left_out(illinois_offices):
    tribal = person("6fa459ea-ee8a-3ca4-894e-db77e160355e", "Tay Tribal", "lower",
                    "Tribal seat")  # fmt: skip

    failed = openstates_people.load(
        illinois_offices, ALL | people(tribal=tribal), SHA, TODAY
    )

    assert failed == []
    assert "Tay Tribal" not in [row[2] for row in holders(illinois_offices)]


def test_a_role_with_no_office_here_is_skipped(illinois_offices, capsys):
    appointed = person(
        "6fa459ea-ee8a-3ca4-894e-db77e160355e", "Pat Appointed", "secretary of state"
    )
    files = ALL | {"il/executive/sos.yml": appointed}

    failed = openstates_people.load(illinois_offices, files, SHA, TODAY)

    assert failed == []
    assert "Pat Appointed" not in [row[2] for row in holders(illinois_offices)]
    assert "IL: skipped roles with no office here: 1" in capsys.readouterr().out


def test_roles_that_ended_or_have_not_started_are_not_loaded(illinois_offices):
    former = person(
        "6fa459ea-ee8a-3ca4-894e-db77e160355e", "Fran Former", "upper", "12",
        start="2019-01-09", end="2023-01-11",
    )  # fmt: skip
    elect = person(
        "1b4e28ba-2fa1-11d2-883f-0016d3cca428", "Eli Elect", "upper", "14",
        start="2027-01-13",
    )  # fmt: skip

    openstates_people.load(
        illinois_offices, ALL | people(former=former, elect=elect), SHA, TODAY
    )

    names = [row[2] for row in holders(illinois_offices)]
    assert "Fran Former" not in names
    assert "Eli Elect" not in names


def test_a_role_with_no_start_date_loads_without_one(illinois_offices):
    undated = person(REP_ID, "Riley Rep", "lower", "7", start=None)

    openstates_people.load(illinois_offices, ALL | people(rep=undated), SHA, TODAY)

    house = [row for row in holders(illinois_offices) if row[0] == "state-house"]
    assert house[0][6] is None


def test_a_past_role_with_only_a_year_does_not_hold_back_the_state(illinois_offices):
    # On 2026-12-29 six files like this one held back five whole states.
    past = "roles:\n  - type: lower\n    district: '9'\n    end_date: '2023'\n"
    senator = SENATOR.replace(b"roles:\n", past.encode())

    failed = openstates_people.load(
        illinois_offices, ALL | people(senator=senator), SHA, TODAY
    )

    assert failed == []
    rows = [row for row in holders(illinois_offices) if row[2] == "Sam Senator"]
    assert [row[0] for row in rows] == ["state-senate"]


def test_a_start_with_only_a_year_is_never_stored_as_an_exact_day(illinois_offices):
    rep = person(REP_ID, "Riley Rep", "lower", "7", start="'2023'")

    openstates_people.load(illinois_offices, ALL | people(rep=rep), SHA, TODAY)

    house = [row for row in holders(illinois_offices) if row[0] == "state-house"]
    assert house[0][2] == "Riley Rep"
    assert house[0][6] is None


def test_an_end_with_only_a_month_holds_until_its_last_day_and_is_not_stored(
    illinois_offices,
):
    # The tile prints the stored end ("This term ends ..."), so a month alone
    # is stored as no end; the load after the month's last day drops the person.
    neighbor = person(
        "6fa459ea-ee8a-3ca4-894e-db77e160355e", "Quinn Rep", "lower", "8",
        end="2026-12",
    )  # fmt: skip
    files = ALL | people(neighbor=neighbor)
    terms = """
        SELECT lower(terms), upper(terms) FROM state_officials
        WHERE name = 'Quinn Rep'
    """

    openstates_people.load(illinois_offices, files, SHA, date(2026, 12, 31))
    assert illinois_offices.execute(terms).fetchall() == [(date(2023, 1, 11), None)]

    openstates_people.load(illinois_offices, files, SHA, date(2027, 1, 1))
    assert illinois_offices.execute(terms).fetchall() == []


# The last day of a term

LAST_DAY = date(2027, 1, 3)
NEXT_DAY = date(2027, 1, 4)


def serving(conn, day: date) -> list[tuple[str, str]]:
    """Each legislator the site shows on the day, with their office."""
    return conn.execute(
        """
        SELECT o.slug, s.name
        FROM state_officials AS s JOIN state_offices AS o ON o.id = s.office_id
        WHERE o.category = 'legislature' AND s.terms @> %s::date
        ORDER BY o.slug, s.name
        """,
        (day,),
    ).fetchall()


def test_a_member_stays_through_their_last_day_and_the_tile_gives_that_date(
    illinois_offices,
):
    leaving = person(REP_ID, "Riley Rep", "lower", "7", end="2027-01-03")

    # The same whether the last load was weeks before or on the day itself.
    for load_day in (TODAY, LAST_DAY):
        openstates_people.load(
            illinois_offices, ALL | people(rep=leaving), SHA, load_day
        )
        assert ("state-house", "Riley Rep") in serving(illinois_offices, LAST_DAY)
        assert ("state-house", "Riley Rep") not in serving(illinois_offices, NEXT_DAY)
        tile = find_state_official(illinois_offices, REP_ID, LAST_DAY)
        assert tile is not None
        assert tile["term_ends_on"] == LAST_DAY


@pytest.mark.parametrize("seats", [1, 2])
def test_a_successor_who_starts_on_the_last_day_takes_the_seat_that_day(
    committing_conn, seats
):
    offices = ILLINOIS.replace(
        "    districts: lower\n",
        f"    districts: lower\n    seats_by_district:\n      '7': {seats}\n",
    )
    curated_offices.load(committing_conn, {"il.yaml": offices.encode()}, CURATED_SHA)
    leaving = person(REP_ID, "Riley Rep", "lower", "7", end="2027-01-03")
    successor = person(NEW_REP_ID, "Nia Newrep", "lower", "7", start="2027-01-03")
    files = ALL | people(rep=leaving, successor=successor)
    if seats == 2:
        files |= people(second=person(SECOND_REP_ID, "Robin Rep", "lower", "7"))

    assert openstates_people.load(committing_conn, files, SHA, LAST_DAY) == []

    house = [
        name for slug, name in serving(committing_conn, LAST_DAY) if "house" in slug
    ]
    assert house == ["Nia Newrep", "Robin Rep"][:seats]


def test_a_member_who_changes_chamber_is_never_in_both(illinois_offices):
    # As four Minnesota members do on January 4, 2027.
    moving = person(
        REP_ID, "Riley Rep", "lower", "7", end="2027-01-03"
    ).replace(
        b"sources:\n",
        b"  - type: upper\n    district: '14'\n    start_date: 2027-01-03\nsources:\n",
    )  # fmt: skip
    neighbor = person(SECOND_REP_ID, "Robin Rep", "lower", "8")
    files = ALL | people(rep=moving, neighbor=neighbor)

    assert openstates_people.load(illinois_offices, files, SHA, LAST_DAY) == []

    assert [
        seat for seat in serving(illinois_offices, LAST_DAY) if "Riley" in seat[1]
    ] == [("state-senate", "Riley Rep")]


def test_a_member_who_wins_again_keeps_the_seat_on_the_day_between(illinois_offices):
    again = person(REP_ID, "Riley Rep", "lower", "7", end="2027-01-03").replace(
        b"sources:\n",
        b"  - type: lower\n    district: '7'\n    start_date: 2027-01-03\nsources:\n",
    )

    openstates_people.load(illinois_offices, ALL | people(rep=again), SHA, LAST_DAY)

    assert ("state-house", "Riley Rep") in serving(illinois_offices, LAST_DAY)
    assert ("state-house", "Riley Rep") in serving(illinois_offices, date(2028, 1, 1))


def test_an_office_with_nobody_fails_the_state_and_keeps_its_rows(
    illinois_offices, capsys
):
    openstates_people.load(illinois_offices, ALL, SHA, TODAY)
    before = holders(illinois_offices)
    no_governor = people(senator=SENATOR, rep=REP)

    failed = openstates_people.load(illinois_offices, no_governor, "c" * 40, TODAY)

    assert failed == ["IL"]
    assert holders(illinois_offices) == before
    run = last_run(illinois_offices)
    assert run["status"] == "failed"
    assert "governor: Open States lists nobody in this office" in run["error"]
    assert "FAILED IL: " in capsys.readouterr().out


def test_a_district_off_the_map_fails_the_state_naming_the_person(illinois_offices):
    lost = person(SENATOR_ID, "Sam Senator", "upper", "60")

    failed = openstates_people.load(
        illinois_offices, ALL | people(senator=lost), SHA, TODAY
    )

    assert failed == ["IL"]
    error = last_run(illinois_offices)["error"]
    assert "Sam Senator: upper district '60' is not on the map" in error


def test_a_broken_person_file_fails_the_state_naming_the_file(illinois_offices):
    files = ALL | {"il/legislature/broken.yml": b"name: No Id\n"}

    failed = openstates_people.load(illinois_offices, files, SHA, TODAY)

    assert failed == ["IL"]
    assert "il/legislature/broken.yml: id: " in last_run(illinois_offices)["error"]


def test_a_person_who_left_is_removed_on_the_next_load(illinois_offices):
    second = person("6fa459ea-ee8a-3ca4-894e-db77e160355e", "Quinn Rep", "lower", "8")
    openstates_people.load(illinois_offices, ALL | people(second=second), SHA, TODAY)

    openstates_people.load(illinois_offices, ALL, SHA, TODAY)

    assert "Quinn Rep" not in [row[2] for row in holders(illinois_offices)]


def test_loading_twice_changes_nothing(illinois_offices):
    openstates_people.load(illinois_offices, ALL, SHA, TODAY)
    first = illinois_offices.execute(
        "SELECT id, name FROM state_officials ORDER BY id"
    ).fetchall()

    openstates_people.load(illinois_offices, ALL, SHA, TODAY)

    assert (
        illinois_offices.execute(
            "SELECT id, name FROM state_officials ORDER BY id"
        ).fetchall()
        == first
    )


def test_curated_holders_are_left_alone(illinois_offices):
    openstates_people.load(illinois_offices, ALL, SHA, TODAY)

    curated = [row for row in holders(illinois_offices) if row[7] == "curated"]
    assert [row[2] for row in curated] == ["Alex Comptroller"]


def test_a_state_with_no_open_states_offices_is_not_run(committing_conn):
    curated_only = """\
state: TX
offices:
  - slug: railroad-commission
    title: Railroad Commissioner
    category: commission
    seats: 3
    ballot: party-nominated
    selection: contested
    term_years: 6
    holders_from: curated
    sources: [https://example.gov/rrc]
"""
    curated_offices.load(committing_conn, {"tx.yaml": curated_only.encode()}, SHA)

    failed = openstates_people.load(committing_conn, {}, SHA, TODAY)

    assert failed == []
    # No Open States run was recorded after the curated one.
    assert last_run(committing_conn)["job"] == "curated_offices"


def test_a_holders_role_dates_become_their_term(illinois_offices):
    senator = person(
        SENATOR_ID,
        "Sam Senator",
        "upper",
        district="13",
        start="2023-01-11",
        end="2027-01-13",
    )

    openstates_people.load(
        illinois_offices,
        people(governor=GOVERNOR, senator=senator, rep=REP),
        SHA,
        TODAY,
    )

    terms = illinois_offices.execute(
        """
        SELECT name, took_office_on::text, terms::text FROM state_officials
        WHERE source = 'openstates' ORDER BY name
        """
    ).fetchall()
    # A range stops before its upper day: January 13 is the senator's last.
    assert terms == [
        ("Gale Governor", "2019-01-14", "{[2019-01-14,)}"),
        ("Riley Rep", "2023-01-11", "{[2023-01-11,)}"),
        ("Sam Senator", "2023-01-11", "{[2023-01-11,2027-01-14)}"),
    ]


# A senator elected to a curated statewide office. Open States keeps the
# senate role open; the curated file says when the new office begins.
SENATOR_ELECTED_TREASURER = ILLINOIS.replace(
    "holders:\n",
    f"""\
  - slug: treasurer
    title: Treasurer
    category: statewide
    seats: 1
    ballot: party-nominated
    selection: contested
    term_years: 4
    holders_from: curated
    sources: [https://example.gov/treasurer]
holders:
  - id: {SENATOR_ID}
    office: treasurer
    name: Sam Senator
    took_office_on: 2027-01-11
    terms:
      - began_on: 2027-01-11
        ends_on: 2031-01-13
    sources: [https://example.gov/canvass]
""",
)


def terms_by_office(conn) -> list[tuple[str, str, str]]:
    return conn.execute(
        """
        SELECT o.slug, s.source, s.terms::text
        FROM state_officials AS s JOIN state_offices AS o ON o.id = s.office_id
        WHERE s.person_id = %s
        ORDER BY lower(s.terms)
        """,
        [SENATOR_ID],
    ).fetchall()


def test_an_open_states_role_ends_where_a_curated_office_begins(
    committing_conn, capsys
):
    curated_offices.load(
        committing_conn, {"il.yaml": SENATOR_ELECTED_TREASURER.encode()}, CURATED_SHA
    )

    openstates_people.load(committing_conn, ALL, SHA, TODAY)

    # The senate role ends the day the treasurer's term begins, and does not
    # come back after it.
    assert terms_by_office(committing_conn) == [
        ("state-senate", "openstates", "{[2023-01-11,2027-01-11)}"),
        ("treasurer", "curated", "{[2027-01-11,2031-01-13)}"),
    ]
    assert (
        "IL: Open States roles ended where a curated office begins: Sam Senator"
        in capsys.readouterr().out
    )


def test_ending_at_a_curated_office_gives_the_same_result_every_night(
    committing_conn,
):
    curated_offices.load(
        committing_conn, {"il.yaml": SENATOR_ELECTED_TREASURER.encode()}, CURATED_SHA
    )
    openstates_people.load(committing_conn, ALL, SHA, TODAY)
    first = terms_by_office(committing_conn)

    openstates_people.load(committing_conn, ALL, SHA, TODAY)

    assert terms_by_office(committing_conn) == first


def test_a_curated_office_before_the_open_states_role_changes_nothing(
    committing_conn,
):
    # Treasurer until the senate role began: no overlap, nothing ends.
    earlier = SENATOR_ELECTED_TREASURER.replace(
        "took_office_on: 2027-01-11", "took_office_on: 2019-01-14"
    ).replace(
        "began_on: 2027-01-11\n        ends_on: 2031-01-13",
        "began_on: 2019-01-14\n        ends_on: 2023-01-09",
    )
    curated_offices.load(committing_conn, {"il.yaml": earlier.encode()}, CURATED_SHA)

    openstates_people.load(committing_conn, ALL, SHA, TODAY)

    assert ("state-senate", "openstates", "{[2023-01-11,)}") in terms_by_office(
        committing_conn
    )


# Seats: more holders than seats means Open States still lists someone who left.

SECOND_REP_ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
SECOND_GOVERNOR_ID = "7c9e6679-7425-40de-944b-e07fc1f90ae7"


def test_a_district_with_more_holders_than_seats_fails_the_state(illinois_offices):
    kept = holders(illinois_offices)
    openstates_people.load(illinois_offices, ALL, SHA, TODAY)
    before = holders(illinois_offices)
    second = person(SECOND_REP_ID, "Robin Rep", "lower", "7")

    failed = openstates_people.load(
        illinois_offices, ALL | people(second=second), SHA, TODAY
    )

    assert failed == ["IL"]
    error = last_run(illinois_offices)["error"]
    assert (
        "state-house district '7': 2 holders for 1 seats (Riley Rep, Robin Rep)"
        in error
    )
    # The state keeps last night's rows.
    assert holders(illinois_offices) == before != kept


def test_the_later_start_wins_a_one_person_seat_listed_twice(illinois_offices, capsys):
    # January: Open States adds the new member and leaves the old one open.
    second = person(SECOND_REP_ID, "Robin Rep", "lower", "7", start="2026-12-01")

    failed = openstates_people.load(
        illinois_offices, ALL | people(second=second), SHA, TODAY
    )

    assert failed == []
    house = [row[2] for row in holders(illinois_offices) if row[0] == "state-house"]
    assert house == ["Robin Rep"]
    assert (
        "IL: state-house district '7': Open States lists 2 people for one seat;"
        " showing Robin Rep, who started last (2026-12-01), not Riley Rep; check"
        " who holds it"
    ) in capsys.readouterr().out


def test_the_later_start_wins_a_statewide_office_listed_twice(illinois_offices):
    second = person(
        SECOND_GOVERNOR_ID, "Harper Governor", "governor", start="2026-12-01"
    )
    files = ALL | {"il/executive/second-governor.yml": second}

    failed = openstates_people.load(illinois_offices, files, SHA, TODAY)

    assert failed == []
    governors = [row[2] for row in holders(illinois_offices) if row[0] == "governor"]
    assert governors == ["Harper Governor"]


def test_an_unknown_start_settles_nothing(illinois_offices):
    # Nobody can say who came later, so the chamber keeps what it had.
    second = person(SECOND_REP_ID, "Robin Rep", "lower", "7", start=None)

    failed = openstates_people.load(
        illinois_offices, ALL | people(second=second), SHA, TODAY
    )

    assert failed == ["IL"]
    assert "2 holders for 1 seats" in last_run(illinois_offices)["error"]


def test_a_later_start_settles_nothing_in_a_district_with_two_seats(committing_conn):
    # Three people for two seats: the newest replaced one of the other two,
    # and nothing says which.
    two_seats = ILLINOIS.replace(
        "    districts: lower\n",
        "    districts: lower\n    seats_by_district:\n      '7': 2\n",
    )
    curated_offices.load(committing_conn, {"il.yaml": two_seats.encode()}, CURATED_SHA)
    second = person(SECOND_REP_ID, "Robin Rep", "lower", "7")
    third = person(NEW_REP_ID, "Nia Newrep", "lower", "7", start="2026-12-01")

    failed = openstates_people.load(
        committing_conn, ALL | people(second=second, third=third), SHA, TODAY
    )

    assert failed == ["IL"]
    assert "3 holders for 2 seats" in last_run(committing_conn)["error"]


def test_a_district_with_more_seats_holds_that_many(committing_conn):
    two_seats = ILLINOIS.replace(
        "    districts: lower\n",
        "    districts: lower\n    seats_by_district:\n      '7': 2\n",
    )
    curated_offices.load(committing_conn, {"il.yaml": two_seats.encode()}, CURATED_SHA)
    second = person(SECOND_REP_ID, "Robin Rep", "lower", "7")

    failed = openstates_people.load(
        committing_conn, ALL | people(second=second), SHA, TODAY
    )

    assert failed == []


def test_a_statewide_office_with_more_holders_than_seats_fails_the_state(
    illinois_offices,
):
    # Both started the same day, so the dates can't say who left.
    second = person(
        SECOND_GOVERNOR_ID, "Harper Governor", "governor", start="2019-01-14"
    )
    files = ALL | {"il/executive/second-governor.yml": second}

    failed = openstates_people.load(illinois_offices, files, SHA, TODAY)

    assert failed == ["IL"]
    assert (
        "governor: 2 holders for 1 seats (Gale Governor, Harper Governor)"
        in last_run(illinois_offices)["error"]
    )


def test_a_person_in_a_curated_office_today_holds_no_open_states_seat(
    committing_conn,
):
    # Riley Rep became treasurer before today, and Open States lists both
    # Riley and a successor in district 7: Riley's house role ends where the
    # treasurer's term began, so the district is not over its seat.
    rep_now_treasurer = (
        SENATOR_ELECTED_TREASURER.replace(f"id: {SENATOR_ID}", f"id: {REP_ID}")
        .replace("name: Sam Senator", "name: Riley Rep")
        .replace("took_office_on: 2027-01-11", "took_office_on: 2025-01-13")
        .replace(
            "began_on: 2027-01-11\n        ends_on: 2031-01-13",
            "began_on: 2025-01-13\n        ends_on: 2029-01-08",
        )
    )
    assert (
        curated_offices.load(
            committing_conn, {"il.yaml": rep_now_treasurer.encode()}, CURATED_SHA
        )
        == []
    )
    successor = person(SECOND_REP_ID, "Robin Rep", "lower", "7")

    failed = openstates_people.load(
        committing_conn, ALL | people(second=successor), SHA, TODAY
    )

    assert failed == []


# Overrides: state-officeholders fixes a seat where Open States lags

NEW_REP_ID = "3d813cbb-47fb-32ba-91df-831e1593ac29"
NEIGHBOR = person("9b2f1c3e-6a5d-4e7f-8a9b-0c1d2e3f4a5b", "Noel Neighbor", "lower", "8")


def holder_override(
    office="state-house",
    district="7",
    person_id=NEW_REP_ID,
    name="Nia Newrep",
    since="2026-12-01",
    until=None,
    replaces=None,
) -> str:
    """One holder override, as state-officeholders writes it."""
    text = (
        f"  - office: {office}\n    district: '{district}'\n    kind: holder\n"
        f"    since: {since}\n"
    )
    if until is not None:
        text += f"    until: {until}\n"
    if replaces is not None:
        text += f"    replaces: {replaces}\n"
    return text + (
        f"    person:\n      id: {person_id}\n      name: {name}\n"
        "      party: Democratic\n"
        "      contacts:\n        phone: 217-555-0107\n"
        "        office_address: Capitol, Springfield\n"
        "    sources:\n      - url: https://example.gov/roster\n"
        f"        quote: 'District {district}: {name}'\n        read_on: 2026-12-02\n"
    )


def vacant_override(
    office="state-house", district="7", since="2026-12-01", until=None, replaces=None
) -> str:
    """One vacant override, as state-officeholders writes it."""
    text = (
        f"  - office: {office}\n    district: '{district}'\n    kind: vacant\n"
        f"    since: {since}\n"
    )
    if until is not None:
        text += f"    until: {until}\n"
    if replaces is not None:
        text += f"    replaces: {replaces}\n"
    return text + (
        "    sources:\n      - url: https://example.gov/roster\n"
        f"        quote: 'District {district}: Vacant'\n        read_on: 2026-12-02\n"
    )


def with_overrides(conn, *overrides: str) -> None:
    """Load the Illinois offices with these overrides, as the nightly job does."""
    text = ILLINOIS + "openstates_overrides:\n" + "".join(overrides)
    assert curated_offices.load(conn, {"il.yaml": text.encode()}, CURATED_SHA) == []


def test_a_holder_override_replaces_who_open_states_lists_in_the_seat(
    committing_conn,
):
    with_overrides(committing_conn, holder_override())

    failed = openstates_people.load(committing_conn, ALL, SHA, TODAY)

    assert failed == []
    assert [row for row in holders(committing_conn) if row[0] == "state-house"] == [
        ("state-house", NEW_REP_ID, "Nia Newrep", ["007"], None, "Democrat",
         date(2026, 12, 1), "openstates"),
    ]  # fmt: skip
    nia = committing_conn.execute(
        """
        SELECT phone, office_address, email, website, image_url, source_urls,
               terms::text
        FROM state_officials WHERE name = 'Nia Newrep'
        """
    ).fetchone()
    assert nia == (
        "217-555-0107",
        "Capitol, Springfield",
        None,
        None,
        None,
        ["https://example.gov/roster"],
        "{[2026-12-01,)}",
    )
    assert last_run(committing_conn)["rows_loaded"] == 3


def test_a_vacant_override_leaves_the_seat_empty(committing_conn):
    with_overrides(committing_conn, vacant_override())

    failed = openstates_people.load(
        committing_conn, ALL | people(neighbor=NEIGHBOR), SHA, TODAY
    )

    assert failed == []
    house = [row[2] for row in holders(committing_conn) if row[0] == "state-house"]
    assert house == ["Noel Neighbor"]


def test_an_override_not_in_force_today_changes_nothing(committing_conn):
    with_overrides(
        committing_conn,
        holder_override(since="2026-12-10"),
        holder_override(
            office="state-senate",
            district="13",
            person_id="5e4d3c2b-1a09-4f8e-9d7c-6b5a49382716",
            name="Old Override",
            since="2026-11-01",
            until="2026-12-03",
        ),
    )

    failed = openstates_people.load(committing_conn, ALL, SHA, TODAY)

    assert failed == []
    names_now = [row[2] for row in holders(committing_conn)]
    assert "Riley Rep" in names_now
    assert "Sam Senator" in names_now
    assert "Nia Newrep" not in names_now
    assert "Old Override" not in names_now


def test_a_person_seated_elsewhere_still_listed_in_their_old_seat_fails_the_state(
    committing_conn,
):
    # Riley moved from House district 7 to Senate district 13, but nothing
    # says who holds district 7 now: dropping Riley there quietly would show
    # nobody in a seat no one checked.
    curated_offices.load(committing_conn, {"il.yaml": ILLINOIS.encode()}, CURATED_SHA)
    openstates_people.load(committing_conn, ALL, SHA, TODAY)
    before = holders(committing_conn)
    with_overrides(
        committing_conn,
        holder_override(
            office="state-senate", district="13", person_id=REP_ID, name="Riley Rep"
        ),
    )

    failed = openstates_people.load(committing_conn, ALL, SHA, TODAY)

    assert failed == ["IL"]
    assert (
        "Riley Rep: an override seats them in state-senate district '13', but Open"
        " States still lists them in state-house district '7', where no override"
        " replaces them"
    ) in last_run(committing_conn)["error"]
    assert holders(committing_conn) == before


def test_a_person_who_moved_seats_loads_once_both_seats_have_overrides(
    committing_conn,
):
    with_overrides(
        committing_conn,
        holder_override(
            office="state-senate", district="13", person_id=REP_ID, name="Riley Rep"
        ),
        vacant_override(district="7"),
    )

    failed = openstates_people.load(
        committing_conn, ALL | people(neighbor=NEIGHBOR), SHA, TODAY
    )

    assert failed == []
    seats = [(row[0], row[2], row[3]) for row in holders(committing_conn)]
    assert ("state-senate", "Riley Rep", ["013"]) in seats
    assert ("state-house", "Riley Rep", ["007"]) not in seats
    assert "Sam Senator" not in [row[1] for row in seats]


def test_an_override_open_states_has_caught_up_with_is_named(committing_conn, capsys):
    with_overrides(committing_conn, holder_override())
    caught_up = person(NEW_REP_ID, "Nia Newrep", "lower", "7", start="2026-12-01")
    riley_left = person(REP_ID, "Riley Rep", "lower", "7", end="2026-12-01")

    failed = openstates_people.load(
        committing_conn,
        ALL | people(rep=riley_left, nia=caught_up),
        SHA,
        TODAY,
    )

    assert failed == []
    assert (
        "IL: state-house district '7': Open States now lists Nia Newrep; the"
        " override may no longer be needed"
    ) in capsys.readouterr().out
    house = [row[2] for row in holders(committing_conn) if row[0] == "state-house"]
    assert house == ["Nia Newrep"]


def test_an_override_settles_a_seat_open_states_lists_twice(committing_conn):
    second = person(SECOND_REP_ID, "Robin Rep", "lower", "7")
    with_overrides(committing_conn, holder_override())

    failed = openstates_people.load(
        committing_conn, ALL | people(second=second), SHA, TODAY
    )

    assert failed == []
    house = [row[2] for row in holders(committing_conn) if row[0] == "state-house"]
    assert house == ["Nia Newrep"]


def test_an_override_for_a_listed_district_name_takes_its_codes_and_seat(
    committing_conn,
):
    two = person(SECOND_REP_ID, "Robin Rep", "lower", "Two Districts")
    with_overrides(committing_conn, holder_override(district="Two Districts"))

    failed = openstates_people.load(
        committing_conn, ALL | people(second=two), SHA, TODAY
    )

    assert failed == []
    assert ("state-house", NEW_REP_ID, "Nia Newrep", ["001", "002"], "Seat A",
            "Democrat", date(2026, 12, 1), "openstates") in holders(committing_conn)  # fmt: skip
    assert "Robin Rep" not in [row[2] for row in holders(committing_conn)]


def test_an_override_off_the_map_fails_the_state_naming_the_person(committing_conn):
    with_overrides(committing_conn, holder_override(district="999"))

    failed = openstates_people.load(committing_conn, ALL, SHA, TODAY)

    assert failed == ["IL"]
    assert (
        "Nia Newrep: lower district '999' is not on the map (999)"
        in last_run(committing_conn)["error"]
    )


# A chamber that suddenly loses most of its members is more likely a broken or
# cut-off source than an election, so the state keeps what it had.


def representatives(count, start=1):
    """Person files for made-up representatives in districts start, start + 1, ..."""
    return people(
        **{
            f"rep{n}": person(
                f"00000000-0000-4000-8000-{n:012d}", f"Rep Number{n}", "lower", str(n)
            )
            for n in range(start, start + count)
        }
    )


def test_a_chamber_that_loses_more_than_half_its_members_fails_the_state(
    illinois_offices,
):
    conn = illinois_offices
    assert openstates_people.load(conn, ALL | representatives(6, 20), SHA, TODAY) == []
    before = holders(conn)

    failed = openstates_people.load(conn, ALL | representatives(2, 20), SHA, TODAY)

    assert failed == ["IL"]
    assert (
        "state-house: Open States lists 3 holders, down from 7 stored"
        in last_run(conn)["error"]
    )
    assert holders(conn) == before


def test_a_chamber_that_loses_half_or_fewer_still_loads(illinois_offices):
    conn = illinois_offices
    assert openstates_people.load(conn, ALL | representatives(6, 20), SHA, TODAY) == []

    failed = openstates_people.load(conn, ALL | representatives(3, 20), SHA, TODAY)

    assert failed == []
    house = [row for row in holders(conn) if row[0] == "state-house"]
    assert len(house) == 4


def test_a_small_office_losing_most_of_its_members_is_not_held_back(
    illinois_offices,
):
    # With so few stored, a broken source can't be told from real turnover.
    conn = illinois_offices
    assert openstates_people.load(conn, ALL | representatives(2, 20), SHA, TODAY) == []

    failed = openstates_people.load(conn, ALL, SHA, TODAY)

    assert failed == []
    house = [row[2] for row in holders(conn) if row[0] == "state-house"]
    assert house == ["Riley Rep"]


# An override Open States may have moved past: someone is listed in its seat
# from a day on or after the override began.


def test_a_holder_override_with_someone_newer_listed_is_named(committing_conn, capsys):
    with_overrides(committing_conn, holder_override(since="2026-12-01"))
    someone_else = person(
        "7c6b5a49-3827-4161-8f9e-0d1c2b3a4958", "Ola Other", "lower", "7",
        start="2026-12-02",
    )  # fmt: skip
    riley_left = person(REP_ID, "Riley Rep", "lower", "7", end="2026-12-01")

    openstates_people.load(
        committing_conn, ALL | people(rep=riley_left, ola=someone_else), SHA, TODAY
    )

    assert "Open States lists Ola Other from 2026-12-02" in capsys.readouterr().out


# A vacant override with no last day ends by itself once Open States lists
# someone who took office after the seat became vacant.

OLA_ID = "7c6b5a49-3827-4161-8f9e-0d1c2b3a4958"


def house_after(conn, override: str, start: str, day: date = TODAY) -> list[str]:
    """Load a vacant House district 7 where Open States still lists Riley,
    who left, and now Ola, from start. Returns who the House has then."""
    with_overrides(conn, override)
    ola = person(OLA_ID, "Ola Other", "lower", "7", start=start)
    files = ALL | people(neighbor=NEIGHBOR, ola=ola)
    assert openstates_people.load(conn, files, SHA, day) == []
    return [row[2] for row in holders(conn) if row[0] == "state-house"]


def test_a_vacant_override_ends_when_open_states_lists_someone_newer(
    committing_conn, capsys
):
    house = house_after(committing_conn, vacant_override(), start="2026-12-02")

    # Ola is shown, and Riley, who left, does not come back with them.
    assert sorted(house) == ["Noel Neighbor", "Ola Other"]
    assert (
        "IL: state-house district '7': Open States lists Ola Other from 2026-12-02,"
        " after the override's 2026-12-01; the seat now shows them; check whether"
        " the override is out of date"
    ) in capsys.readouterr().out


def test_a_vacant_override_holds_against_a_start_on_its_own_first_day(
    committing_conn, capsys
):
    # California's Assembly district 32 in December 2026: Open States listed
    # someone from the day the vacancy began, and the roster still said vacant.
    house = house_after(committing_conn, vacant_override(), start="2026-12-01")

    assert house == ["Noel Neighbor"]
    assert "out of date" not in capsys.readouterr().out


def test_a_vacant_override_with_a_last_day_never_ends_early(committing_conn, capsys):
    override = vacant_override(until="2027-01-12")

    house = house_after(committing_conn, override, start="2026-12-02")

    assert house == ["Noel Neighbor"]
    out = capsys.readouterr().out
    assert "Open States lists Ola Other from 2026-12-02" in out
    assert "the seat now shows them" not in out


def test_a_vacant_seat_is_not_refilled_by_someone_an_override_seats_elsewhere(
    committing_conn, capsys
):
    # Ola moved to the Senate; Open States still lists Ola in the House seat
    # they left, with a start after that seat's vacancy began.
    override = vacant_override() + holder_override(
        office="state-senate", district="13", person_id=OLA_ID, name="Ola Other"
    )

    house = house_after(committing_conn, override, start="2026-12-02")

    assert house == ["Noel Neighbor"]
    assert "the seat now shows them" not in capsys.readouterr().out


def test_an_override_for_a_seat_open_states_still_lags_on_is_not_named(
    committing_conn, capsys
):
    # Open States still lists Riley, who began long before the override: the
    # lag the override was written for.
    with_overrides(committing_conn, vacant_override(since="2026-12-01"))

    openstates_people.load(committing_conn, ALL | people(neighbor=NEIGHBOR), SHA, TODAY)

    assert "out of date" not in capsys.readouterr().out


# replaces: in a district with several seats, an override can name the one
# person whose role is over, and the district's other members stay.

TWO_SEATS = ILLINOIS.replace(
    "    districts: lower\n",
    "    districts: lower\n    seats_by_district:\n      '7': 2\n",
)
ROBIN = person(SECOND_REP_ID, "Robin Rep", "lower", "7")


def two_seat_house(conn, *overrides: str, **listed: bytes) -> list[str]:
    """Load a House district 7 with two seats, where Open States lists Riley,
    Robin and anyone in listed. Returns who the House has then."""
    text = TWO_SEATS + "openstates_overrides:\n" + "".join(overrides)
    assert curated_offices.load(conn, {"il.yaml": text.encode()}, CURATED_SHA) == []
    files = ALL | people(**({"robin": ROBIN} | listed))
    assert openstates_people.load(conn, files, SHA, TODAY) == []
    return sorted(row[2] for row in holders(conn) if row[0] == "state-house")


def test_an_override_can_replace_one_member_of_a_district(committing_conn):
    house = two_seat_house(committing_conn, holder_override(replaces=REP_ID))

    assert house == ["Nia Newrep", "Robin Rep"]


def test_two_overrides_can_each_replace_a_member_of_one_district(committing_conn):
    house = two_seat_house(
        committing_conn,
        holder_override(replaces=REP_ID),
        holder_override(person_id=OLA_ID, name="Ola Other", replaces=SECOND_REP_ID),
    )

    assert house == ["Nia Newrep", "Ola Other"]


def test_an_override_can_replace_someone_open_states_already_ended(committing_conn):
    # Vermont: nine of the members who left on 2027-01-05 have an end date.
    riley_left = person(REP_ID, "Riley Rep", "lower", "7", end="2026-11-30")

    house = two_seat_house(
        committing_conn, holder_override(replaces=REP_ID), rep=riley_left
    )

    assert house == ["Nia Newrep", "Robin Rep"]


def test_an_override_that_replaces_the_wrong_person_fails_the_office(committing_conn):
    # Nobody by that id is in the district, so all three would show.
    text = TWO_SEATS + "openstates_overrides:\n" + holder_override(replaces=OLA_ID)
    curated_offices.load(committing_conn, {"il.yaml": text.encode()}, CURATED_SHA)

    failed = openstates_people.load(
        committing_conn, ALL | people(robin=ROBIN), SHA, TODAY
    )

    assert failed == ["IL"]
    assert (
        "state-house district '7': 3 holders for 2 seats (Nia Newrep, Riley Rep,"
        " Robin Rep)"
    ) in last_run(committing_conn)["error"]


def test_an_override_that_replaces_one_member_is_named_once_open_states_catches_up(
    committing_conn, capsys
):
    nia = person(NEW_REP_ID, "Nia Newrep", "lower", "7", start="2026-12-01")

    house = two_seat_house(committing_conn, holder_override(replaces=REP_ID), nia=nia)

    assert house == ["Nia Newrep", "Robin Rep"]
    assert (
        "IL: state-house district '7': Open States now lists Nia Newrep; the"
        " override may no longer be needed"
    ) in capsys.readouterr().out


def test_a_vacant_override_can_replace_one_member_of_a_district(
    committing_conn, capsys
):
    house = two_seat_house(committing_conn, vacant_override(replaces=REP_ID))

    assert house == ["Robin Rep"]
    assert "out of date" not in capsys.readouterr().out


@pytest.mark.parametrize("until", [None, "2027-01-12"])
def test_someone_newer_fills_a_seat_one_member_left(committing_conn, capsys, until):
    # With a last day too: the newcomer may hold the district's other seat,
    # so they are never left out.
    ola = person(OLA_ID, "Ola Other", "lower", "7", start="2026-12-02")

    house = two_seat_house(
        committing_conn, vacant_override(replaces=REP_ID, until=until), ola=ola
    )

    assert house == ["Ola Other", "Robin Rep"]
    assert (
        "IL: state-house district '7': Open States lists Ola Other from 2026-12-02,"
        " after the override's 2026-12-01; the seat now shows them; check whether"
        " the override is out of date"
    ) in capsys.readouterr().out


def test_a_person_seated_elsewhere_needs_an_override_that_replaces_them(
    committing_conn,
):
    # Riley moved to the Senate; district 7's only override replaces Robin.
    overrides = holder_override(replaces=SECOND_REP_ID) + holder_override(
        office="state-senate", district="13", person_id=REP_ID, name="Riley Rep"
    )
    text = TWO_SEATS + "openstates_overrides:\n" + overrides
    curated_offices.load(committing_conn, {"il.yaml": text.encode()}, CURATED_SHA)

    failed = openstates_people.load(
        committing_conn, ALL | people(robin=ROBIN), SHA, TODAY
    )

    assert failed == ["IL"]
    assert (
        "Riley Rep: an override seats them in state-senate district '13', but Open"
        " States still lists them in state-house district '7', where no override"
        " replaces them"
    ) in last_run(committing_conn)["error"]


def test_a_member_is_replaced_at_midnight_and_the_others_stay(committing_conn):
    override = holder_override(replaces=REP_ID, since="2027-01-01")
    text = TWO_SEATS + "openstates_overrides:\n" + override
    curated_offices.load(committing_conn, {"il.yaml": text.encode()}, CURATED_SHA)
    files = ALL | people(robin=ROBIN)
    last_day = date(2026, 12, 31)

    assert openstates_people.load(committing_conn, files, SHA, last_day) == []

    def house_on(day):
        rows = serving(committing_conn, day)
        return [name for office, name in rows if office == "state-house"]

    assert house_on(last_day) == ["Riley Rep", "Robin Rep"]
    assert house_on(date(2027, 1, 1)) == ["Nia Newrep", "Robin Rep"]


# One office with a problem keeps what it had; the rest of the state loads,
# and the run is still recorded as failed so the nightly job reports it.

NEW_SENATOR = person(
    "2b3c4d5e-6f70-4182-9394-a5b6c7d8e9f0", "Sky Newsenator", "upper", "13",
    start="2026-12-01",
)  # fmt: skip


def test_an_office_with_a_problem_keeps_its_holders_and_the_rest_loads(
    illinois_offices,
):
    conn = illinois_offices
    assert openstates_people.load(conn, ALL, SHA, TODAY) == []
    senator_left = person(SENATOR_ID, "Sam Senator", "upper", "13", end="2026-12-01")

    # No governor listed any more, and a new senator in district 13.
    failed = openstates_people.load(
        conn,
        people(senator=senator_left, rep=REP, newsenator=NEW_SENATOR),
        SHA,
        TODAY,
    )

    assert failed == ["IL"]
    by_office = {row[0]: row[2] for row in holders(conn)}
    assert by_office["governor"] == "Gale Governor"
    assert by_office["state-senate"] == "Sky Newsenator"
    run = last_run(conn)
    assert run["status"] == "failed"
    assert run["error"] == (
        "ValueError: kept the stored holders of governor and loaded the rest:"
        " governor: Open States lists nobody in this office"
    )
    assert run["rows_loaded"] == 2


def test_a_file_that_cant_be_read_leaves_the_whole_state_alone(illinois_offices):
    conn = illinois_offices
    assert openstates_people.load(conn, ALL, SHA, TODAY) == []
    before = holders(conn)
    broken = people(broken=b"id: [not, a, person")

    failed = openstates_people.load(
        conn, people(senator=NEW_SENATOR, rep=REP, governor=GOVERNOR) | broken, SHA,
        TODAY,
    )  # fmt: skip

    assert failed == ["IL"]
    assert holders(conn) == before
    assert last_run(conn)["rows_loaded"] == 0


def test_a_sharp_drop_holds_back_only_that_chamber(illinois_offices):
    conn = illinois_offices
    assert openstates_people.load(conn, ALL | representatives(6, 20), SHA, TODAY) == []
    senator_left = person(SENATOR_ID, "Sam Senator", "upper", "13", end="2026-12-01")

    failed = openstates_people.load(
        conn,
        people(governor=GOVERNOR, senator=senator_left, rep=REP, sky=NEW_SENATOR),
        SHA,
        TODAY,
    )

    assert failed == ["IL"]
    house = [row[2] for row in holders(conn) if row[0] == "state-house"]
    senate = [row[2] for row in holders(conn) if row[0] == "state-senate"]
    assert len(house) == 7
    assert senate == ["Sky Newsenator"]


# Changes that take effect tomorrow: the load stores them a day ahead, so the
# site shows them from midnight in Washington, before the next load runs (#147).

EVE = date(2026, 12, 31)
NEW_YEAR = date(2027, 1, 1)
JAN_2 = date(2027, 1, 2)


def house(conn, day: date) -> list[str]:
    """Who the site shows in the state House on the day."""
    return [name for slug, name in serving(conn, day) if slug == "state-house"]


def load_on(conn, day: date, **files: bytes) -> None:
    """Run the nightly load on the day, with these files beside the usual ones."""
    assert openstates_people.load(conn, ALL | people(**files), SHA, day) == []


def test_an_override_that_starts_tomorrow_takes_the_seat_at_midnight(
    committing_conn, capsys
):
    with_overrides(committing_conn, holder_override(since="2027-01-01"))

    load_on(committing_conn, EVE)

    assert house(committing_conn, EVE) == ["Riley Rep"]
    assert house(committing_conn, NEW_YEAR) == ["Nia Newrep"]
    assert find_state_official(committing_conn, NEW_REP_ID, EVE) is None
    tile = find_state_official(committing_conn, NEW_REP_ID, NEW_YEAR)
    assert tile is not None
    assert tile["took_office_on"] == NEW_YEAR
    # The run counts who serves on its own day, and names the change apart.
    assert last_run(committing_conn)["rows_loaded"] == 3
    out = capsys.readouterr().out
    assert "IL: new holders starting tomorrow (2027-01-01): 1" in out


def test_the_next_nights_load_leaves_a_seat_stored_early_as_it_would_have_been(
    committing_conn,
):
    with_overrides(committing_conn, holder_override(since="2027-01-01"))
    load_on(committing_conn, NEW_YEAR)
    without = holders(committing_conn), terms_by_office(committing_conn)
    committing_conn.execute("DELETE FROM state_officials WHERE source = 'openstates'")

    load_on(committing_conn, EVE)
    load_on(committing_conn, NEW_YEAR)

    assert (holders(committing_conn), terms_by_office(committing_conn)) == without


def test_a_vacancy_that_starts_tomorrow_empties_the_seat_at_midnight(committing_conn):
    with_overrides(committing_conn, vacant_override(since="2027-01-01"))

    load_on(committing_conn, EVE, neighbor=NEIGHBOR)

    assert house(committing_conn, EVE) == ["Noel Neighbor", "Riley Rep"]
    assert house(committing_conn, NEW_YEAR) == ["Noel Neighbor"]
    found = find_state_officials(
        committing_conn, "17", [{"chamber": "lower", "code": "007", "name": "7"}], NEW_YEAR
    )  # fmt: skip
    assert found is not None
    assert [(seat["name"], seat["vacant"]) for seat in found["legislature"]] == [
        (None, True)
    ]


def test_an_override_that_ends_tomorrow_gives_the_seat_back_at_midnight(
    committing_conn,
):
    override = holder_override(since="2026-12-01", until="2027-01-01")
    with_overrides(committing_conn, override)

    load_on(committing_conn, EVE)

    # Riley has held the seat in Open States since 2023, but shows only once
    # the override is over.
    assert house(committing_conn, EVE) == ["Nia Newrep"]
    assert house(committing_conn, NEW_YEAR) == ["Riley Rep"]


@pytest.mark.parametrize("end", [None, "2027-01-02"])
def test_a_successor_open_states_starts_tomorrow_takes_the_seat_at_midnight(
    illinois_offices, end
):
    # Nine Michigan senators on January 2, 2027.
    leaving = person(REP_ID, "Riley Rep", "lower", "7", end=end)
    successor = person(NEW_REP_ID, "Nia Newrep", "lower", "7", start="2027-01-02")

    load_on(illinois_offices, NEW_YEAR, rep=leaving, successor=successor)

    assert house(illinois_offices, NEW_YEAR) == ["Riley Rep"]
    assert house(illinois_offices, JAN_2) == ["Nia Newrep"]


def test_a_month_alone_ends_a_term_only_when_a_successor_confirms_the_day(
    illinois_offices,
):
    leaving = person(REP_ID, "Riley Rep", "lower", "7", end="2026-12")
    successor = person(NEW_REP_ID, "Nia Newrep", "lower", "7", start="2027-01-01")

    load_on(illinois_offices, EVE, rep=leaving, successor=successor)

    assert house(illinois_offices, EVE) == ["Riley Rep"]
    assert house(illinois_offices, NEW_YEAR) == ["Nia Newrep"]


def test_a_member_who_changes_chamber_tomorrow_is_in_one_of_them_each_day(
    committing_conn,
):
    with_overrides(
        committing_conn,
        holder_override(
            office="state-senate", district="13", person_id=REP_ID,
            name="Riley Rep", since="2027-01-01",
        ),
        holder_override(since="2027-01-01"),
    )  # fmt: skip

    load_on(committing_conn, EVE)

    assert serving(committing_conn, EVE) == [
        ("state-house", "Riley Rep"), ("state-senate", "Sam Senator"),
    ]  # fmt: skip
    assert serving(committing_conn, NEW_YEAR) == [
        ("state-house", "Nia Newrep"), ("state-senate", "Riley Rep"),
    ]  # fmt: skip


def test_a_member_whose_new_term_is_an_override_keeps_the_seat_overnight(
    committing_conn,
):
    # Open States ends the old term and doesn't list the new one yet.
    again = holder_override(person_id=REP_ID, name="Riley Rep", since="2027-01-01")
    with_overrides(committing_conn, again)
    ending = person(REP_ID, "Riley Rep", "lower", "7", end="2026-12-31")

    load_on(committing_conn, EVE, rep=ending)

    assert house(committing_conn, EVE) == ["Riley Rep"]
    assert house(committing_conn, NEW_YEAR) == ["Riley Rep"]


def test_a_member_who_changes_district_tomorrow_waits_for_the_next_load(
    committing_conn, capsys
):
    # One row holds one seat, so the new district can't be stored beside the
    # old. The old one still ends on time, and the next load fills the new one.
    moves = holder_override(
        person_id=REP_ID, name="Riley Rep", district="8", since="2027-01-01"
    )
    with_overrides(committing_conn, moves, holder_override(since="2027-01-01"))

    load_on(committing_conn, EVE)

    assert house(committing_conn, EVE) == ["Riley Rep"]
    assert house(committing_conn, NEW_YEAR) == ["Nia Newrep"]
    assert (
        "IL: Riley Rep changes seats in state-house tomorrow (2027-01-01); the new"
        " seat shows them after the next load"
    ) in capsys.readouterr().out
    load_on(committing_conn, NEW_YEAR)
    assert house(committing_conn, NEW_YEAR) == ["Nia Newrep", "Riley Rep"]


def test_a_problem_that_starts_tomorrow_is_named_and_changes_nothing_today(
    illinois_offices, capsys
):
    # Two people start in one seat tomorrow, and nothing says which is right.
    # Tomorrow's load will fail on it; today's says so and stores today.
    files = {
        "nia": person(NEW_REP_ID, "Nia Newrep", "lower", "7", start="2027-01-01"),
        "robin": person(SECOND_REP_ID, "Robin Rep", "lower", "7", start="2027-01-01"),
    }

    load_on(illinois_offices, EVE, **files)

    assert house(illinois_offices, NEW_YEAR) == ["Riley Rep"]
    assert (
        "IL: starting tomorrow (2027-01-01), state-house district '7': 3 holders for"
        " 1 seats (Nia Newrep, Riley Rep, Robin Rep)"
    ) in capsys.readouterr().out


def test_an_office_held_back_today_keeps_its_holders_tomorrow_too(illinois_offices):
    load_on(illinois_offices, date(2026, 12, 30))
    before = terms_by_office(illinois_offices)
    files = {
        "second": person(SECOND_REP_ID, "Robin Rep", "lower", "7"),
        "nia": person(NEW_REP_ID, "Nia Newrep", "lower", "7", start="2027-01-01"),
    }

    failed = openstates_people.load(illinois_offices, ALL | people(**files), SHA, EVE)

    assert failed == ["IL"]
    assert terms_by_office(illinois_offices) == before


def test_a_hand_run_in_the_evening_loads_washingtons_day(monkeypatch):
    # Render's clock is on UTC, already tomorrow from 6 p.m. Central.
    days = []
    monkeypatch.setattr(openstates_people, "latest_commit", lambda repo: SHA)
    monkeypatch.setattr(openstates_people, "download", lambda *args: b"")
    monkeypatch.setattr(openstates_people, "person_files", lambda archive: {})
    monkeypatch.setattr(openstates_people, "connect", contextlib.nullcontext)
    monkeypatch.setattr(openstates_people, "today_in_washington", lambda: EVE)
    monkeypatch.setattr(
        openstates_people, "load", lambda conn, files, sha, today: days.append(today)
    )

    openstates_people.main()

    assert days == [EVE]
