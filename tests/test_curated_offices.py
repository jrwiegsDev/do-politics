"""Tests for the loader of state offices from the state-officeholders repository.

No test here touches the network: archives are built in memory. The download
functions are shared with the Open States loader and tested in
test_github_archive.py.
"""

import io
import sys
import tarfile
from contextlib import nullcontext
from datetime import date
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from helpers import last_run

from app.state_officials import find_state_official
from ingest import curated_offices

SHA = "9fcb0d4c08fb3ee5c58947345bcab441b08dda70"
TOP = "jrwiegsDev-state-officeholders-9fcb0d4"
COMPTROLLER_ID = "1b4e28ba-2fa1-11d2-883f-0016d3cca427"
JUSTICE_ID = "6fa459ea-ee8a-3ca4-894e-db77e160355e"

# A made-up Illinois file, in pieces, so a test can leave one out.
COMPTROLLER = """\
  - slug: comptroller
    title: Comptroller
    category: statewide
    seats: 1
    ballot: party-nominated
    selection: contested
    term_years: 4
    holders_from: curated
    sources:
      - https://example.gov/comptroller
    actions:
      - label: Check for uncashed state checks
        url: https://example.gov/cash
      - label: Read the state's spending
        url: https://example.gov/spending
"""
COURT = """\
  - slug: supreme-court
    title: Justice of the Supreme Court
    category: court
    seats: 1
    districts: supreme-court
    seats_by_district:
      "1": 3
    ballot: party-nominated
    selection: contested
    term_years: 10
    holders_from: curated
    sources:
      - https://example.gov/court
"""
GOVERNOR = """\
  - slug: governor
    title: Governor
    category: statewide
    seats: 1
    ballot: party-nominated
    selection: contested
    term_years: 4
    holders_from: openstates
    sources:
      - https://example.gov/governor
"""
COMPTROLLER_HOLDER = """\
  - id: 1b4e28ba-2fa1-11d2-883f-0016d3cca427
    office: comptroller
    name: Alex Comptroller
    party: Democratic
    took_office_on: 2023-01-09
    terms:
      - began_on: 2023-01-09
        ends_on: 2027-01-11
    sources:
      - https://example.gov/comptroller
"""
JUSTICE_HOLDER = """\
  - id: 6fa459ea-ee8a-3ca4-894e-db77e160355e
    office: supreme-court
    district: "2"
    name: Blake Justice
    party: Republican
    took_office_on: 2020-12-07
    next_election: 2030-11-05
    next_election_kind: retention
    sources:
      - https://example.gov/court
"""


def illinois(
    offices=(COMPTROLLER, COURT, GOVERNOR),
    holders=(COMPTROLLER_HOLDER, JUSTICE_HOLDER),
) -> str:
    """Return the made-up Illinois file with the given offices and holders."""
    text = "state: IL\noffices:\n" + "".join(offices)
    if holders:
        text += "holders:\n" + "".join(holders)
    return text


ILLINOIS = illinois()

TEXAS = """\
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
    sources:
      - https://example.gov/rrc
"""


def archive(files: dict[str, str]) -> bytes:
    """Return a .tar.gz shaped like GitHub's, holding the given files."""
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            member = tarfile.TarInfo(f"{TOP}/{name}")
            member.size = len(data)
            tar.addfile(member, io.BytesIO(data))
    return buffer.getvalue()


def rows(conn, sql):
    return conn.execute(sql).fetchall()


# Reading the archive


def test_only_the_state_files_are_read_from_the_archive():
    files = curated_offices.state_files(
        archive(
            {
                "data/il.yaml": ILLINOIS,
                "data/tx.yaml": TEXAS,
                "data/notes.txt": "not a state",
                "data/old/il.yaml": "state: IL",
                "README.md": "# state-officeholders",
            }
        )
    )

    assert sorted(files) == ["il.yaml", "tx.yaml"]
    assert files["il.yaml"].startswith(b"state: IL")


def test_a_state_file_is_checked_with_the_repositorys_rules():
    state_file = curated_offices.parse("il.yaml", ILLINOIS.encode())

    assert state_file.state == "IL"
    assert [office.slug for office in state_file.offices] == [
        "comptroller",
        "supreme-court",
        "governor",
    ]


def test_a_broken_state_file_names_the_field_and_the_reason():
    broken = ILLINOIS.replace("seats: 1\n", "seats: 0\n", 1)

    with pytest.raises(ValueError, match=r"^offices\.0\.seats: .*greater than"):
        curated_offices.parse("il.yaml", broken.encode())


def test_a_file_named_for_another_state_is_refused():
    with pytest.raises(ValueError, match="must be named il.yaml"):
        curated_offices.parse("tx.yaml", ILLINOIS.encode())


# Loading


def test_a_state_loads_its_offices_links_and_holders(committing_conn):
    curated_offices.load(committing_conn, {"il.yaml": ILLINOIS.encode()}, SHA)

    offices = rows(
        committing_conn,
        """
        SELECT state_fips, slug, district_chamber, seats_by_district, holders_from,
               source
        FROM state_offices ORDER BY slug
        """,
    )
    assert offices == [
        ("17", "comptroller", None, {}, "curated", SHA),
        ("17", "governor", None, {}, "openstates", SHA),
        ("17", "supreme-court", "supreme-court", {"1": 3}, "curated", SHA),
    ]
    links = rows(
        committing_conn,
        "SELECT position, label FROM state_action_links ORDER BY position",
    )
    assert links == [
        (0, "Check for uncashed state checks"),
        (1, "Read the state's spending"),
    ]
    holders = rows(
        committing_conn,
        """
        SELECT person_id::text, district_codes, name, next_election_kind, source
        FROM state_officials ORDER BY name
        """,
    )
    assert holders == [
        (COMPTROLLER_ID, None, "Alex Comptroller", None, "curated"),
        (JUSTICE_ID, ["2"], "Blake Justice", "retention", "curated"),
    ]


HOUSE = """\
  - slug: state-house
    title: State Representative
    category: legislature
    seats: 1
    districts: lower
    ballot: party-nominated
    selection: contested
    term_years: 2
    holders_from: openstates
    sources:
      - https://example.gov/house
"""
DISTRICT_NAMES = """\
district_names:
  lower:
    - name: First Cook
      codes: ["001", "002"]
    - name: 10A
      codes: ["010"]
      seat: Seat A
    - name: Tribal seat
      codes: []
      note: A nonvoting seat with no district on the map.
"""


def test_a_states_district_names_are_saved_for_the_open_states_loader(
    committing_conn,
):
    with_names = illinois(offices=(GOVERNOR, HOUSE), holders=()) + DISTRICT_NAMES

    curated_offices.load(committing_conn, {"il.yaml": with_names.encode()}, SHA)

    names = rows(
        committing_conn,
        """
        SELECT state_fips, chamber, name, codes, seat_label, note, source
        FROM state_district_names ORDER BY name
        """,
    )
    assert names == [
        ("17", "lower", "10A", ["010"], "Seat A", None, SHA),
        ("17", "lower", "First Cook", ["001", "002"], None, None, SHA),
        (
            "17",
            "lower",
            "Tribal seat",
            [],
            None,
            "A nonvoting seat with no district on the map.",
            SHA,
        ),
    ]


def test_district_names_are_replaced_on_each_load(committing_conn):
    with_names = illinois(offices=(GOVERNOR, HOUSE), holders=()) + DISTRICT_NAMES
    curated_offices.load(committing_conn, {"il.yaml": with_names.encode()}, SHA)
    without = illinois(offices=(GOVERNOR, HOUSE), holders=())

    curated_offices.load(committing_conn, {"il.yaml": without.encode()}, SHA)

    assert rows(committing_conn, "SELECT count(*) FROM state_district_names") == [(0,)]


COMMISSION = """\
  - slug: public-service-commission
    title: Public Service Commissioner
    category: commission
    seats: 1
    districts: public-service-commission
    ballot: party-nominated
    selection: contested
    term_years: 4
    holders_from: curated
    sources:
      - https://example.gov/psc
"""
# District 2 is redrawn on 2027-12-01; the older list stays beside the new.
DISTRICT_PARTS = """\
district_parts:
  supreme-court:
    - district: "1"
      name: First Judicial District
      counties: ["17031"]
      sources:
        - https://example.gov/districts
    - district: "2"
      counties: ["17043", "17089"]
      sources:
        - https://example.gov/districts
    - district: "2"
      takes_effect_on: 2027-12-01
      counties: ["17043"]
      sources:
        - https://example.gov/redistricting
  public-service-commission:
    - district: "1"
      house_districts: ["001", "002"]
      sources:
        - https://example.gov/psc-districts
"""


NEW_REP_ID = "3d813cbb-47fb-32ba-91df-831e1593ac29"
OVERRIDES = """\
openstates_overrides:
  - office: state-house
    district: "7"
    kind: holder
    since: 2026-12-07
    person:
      id: 3d813cbb-47fb-32ba-91df-831e1593ac29
      name: Nia Newrep
      party: Democratic
      contacts:
        phone: 217-555-0107
        office_address: Capitol, Springfield
    sources:
      - url: https://example.gov/roster
        quote: "District 7: Nia Newrep"
        read_on: 2026-12-07
      - url: https://example.gov/roster
        quote: "Sworn in December 7"
        read_on: 2026-12-07
      - url: https://example.gov/journal
        quote: "Nia Newrep took the oath"
        read_on: 2026-12-07
  - office: state-house
    district: 10A
    kind: vacant
    since: 2026-12-07
    until: 2027-02-01
    sources:
      - url: https://example.gov/roster
        quote: "District 10A: Vacant"
        read_on: 2026-12-07
"""


def overrides(conn):
    return rows(
        conn,
        """
        SELECT o.slug, v.district, v.district_codes, v.seat_label, v.kind,
               lower(v.applies), upper(v.applies), v.person_id::text, v.name,
               v.party, v.phone, v.office_address, v.email, v.website,
               v.contact_form, v.replaces::text, v.source_urls, v.source
        FROM state_openstates_overrides AS v
        JOIN state_offices AS o ON o.id = v.office_id
        ORDER BY v.district
        """,
    )


def test_a_states_openstates_overrides_are_stored_with_their_seats(committing_conn):
    with_overrides = (
        illinois(offices=(GOVERNOR, HOUSE), holders=()) + DISTRICT_NAMES + OVERRIDES
    )

    failed = curated_offices.load(
        committing_conn, {"il.yaml": with_overrides.encode()}, SHA
    )

    assert failed == []
    assert overrides(committing_conn) == [
        # A listed district name gives its codes and seat; a vacant seat
        # names nobody, and until is the first day it no longer applies.
        ("state-house", "10A", ["010"], "Seat A", "vacant", date(2026, 12, 7),
         date(2027, 2, 1), None, None, None, None, None, None, None, None, None,
         ["https://example.gov/roster"], SHA),
        # A district Open States writes as a number is padded to the map's
        # code; a page quoted twice is cited once.
        ("state-house", "7", ["007"], None, "holder", date(2026, 12, 7), None,
         NEW_REP_ID, "Nia Newrep", "Democratic", "217-555-0107",
         "Capitol, Springfield", None, None, None, None,
         ["https://example.gov/roster", "https://example.gov/journal"], SHA),
    ]  # fmt: skip


def test_overrides_are_replaced_on_each_load(committing_conn):
    with_overrides = (
        illinois(offices=(GOVERNOR, HOUSE), holders=()) + DISTRICT_NAMES + OVERRIDES
    )
    without = illinois(offices=(GOVERNOR, HOUSE), holders=()) + DISTRICT_NAMES
    curated_offices.load(committing_conn, {"il.yaml": with_overrides.encode()}, SHA)
    curated_offices.load(committing_conn, {"il.yaml": with_overrides.encode()}, SHA)
    assert len(overrides(committing_conn)) == 2

    curated_offices.load(committing_conn, {"il.yaml": without.encode()}, SHA)

    assert overrides(committing_conn) == []


def test_an_override_keeps_whose_seat_it_is_in_a_district_with_several(
    committing_conn,
):
    left = ["7c6b5a49-3827-4161-8f9e-0d1c2b3a4958", str(uuid4())]
    seats = HOUSE.replace(
        "    districts: lower\n",
        "    districts: lower\n    seats_by_district:\n      '7': 2\n",
    )
    text = illinois(offices=(GOVERNOR, seats), holders=()) + "openstates_overrides:\n"
    for person_id in left:
        text += (
            "  - office: state-house\n    district: '7'\n    kind: vacant\n"
            f"    since: 2026-12-07\n    replaces: {person_id}\n"
            "    sources:\n      - url: https://example.gov/roster\n"
            "        quote: 'District 7: Vacant'\n        read_on: 2026-12-07\n"
        )

    failed = curated_offices.load(committing_conn, {"il.yaml": text.encode()}, SHA)

    assert failed == []
    stored = committing_conn.execute(
        "SELECT replaces::text FROM state_openstates_overrides ORDER BY id"
    ).fetchall()
    assert [person_id for (person_id,) in stored] == left


def test_a_vacant_override_can_name_nobody(conn):
    # The database keeps a vacant seat empty even if a loader slips.
    office_id = conn.execute(
        """
        INSERT INTO state_offices
            (state_fips, slug, title, category, seats, district_chamber,
             seats_by_district, ballot, selection, term_years, holders_from,
             source_urls, source)
        VALUES ('17', 'state-house', 'State Representative', 'legislature', 1,
                'lower', '{}', 'party-nominated', 'contested', 2, 'openstates',
                '{https://example.gov/house}', 'x')
        RETURNING id
        """
    ).fetchone()[0]
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            """
            INSERT INTO state_openstates_overrides
                (office_id, district, district_codes, kind, applies, name,
                 source_urls, source)
            VALUES (%s, '7', '{007}', 'vacant', '[2026-12-07,)', 'Somebody',
                    '{https://example.gov/roster}', 'x')
            """,
            (office_id,),
        )


# Notices that a contact detail is known to be out of date. The test database
# holds Illinois's real maps, which have House districts 7 and 10 but no 777.

NOTICE = """\
  - office: {office}
    {whose}
    about: contact
    checked_on: 2026-12-29
    recheck_by: 2027-01-29
    sources:
      - url: https://example.gov/roster
        quote: "Phone: 217-555-0199"
        read_on: 2026-12-29
      - url: https://example.gov/roster
        quote: "Room 100"
        read_on: 2026-12-29
"""


def with_notices(*notices, offices=(GOVERNOR, HOUSE), holders=()) -> bytes:
    """Return the made-up Illinois file with notices, each an office and whose detail it is."""
    text = illinois(offices=offices, holders=holders) + DISTRICT_NAMES + "notices:\n"
    for office, whose in notices:
        text += NOTICE.format(office=office, whose=whose)
    return text.replace("    \n", "").encode()


def notices(conn):
    return rows(
        conn,
        """
        SELECT o.slug, n.person_id::text, n.district_codes, n.seat_label, n.about,
               n.checked_on, n.recheck_by, n.source_urls, n.source
        FROM state_notices AS n
        JOIN state_offices AS o ON o.id = n.office_id
        ORDER BY o.slug, n.district_codes NULLS LAST
        """,
    )


def test_a_states_notices_are_stored_for_a_seat_a_person_or_an_office(committing_conn):
    file = with_notices(
        ("state-house", 'district: "7"'),
        ("state-house", "district: 10A"),
        ("state-house", f"person: ocd-person/{NEW_REP_ID}"),
        ("governor", ""),
    )

    assert curated_offices.load(committing_conn, {"il.yaml": file}, SHA) == []

    # A page quoted twice is cited once.
    rest = ("contact", date(2026, 12, 29), date(2027, 1, 29),
            ["https://example.gov/roster"], SHA)  # fmt: skip
    assert notices(committing_conn) == [
        ("governor", None, None, None, *rest),
        ("state-house", None, ["007"], None, *rest),
        ("state-house", None, ["010"], "Seat A", *rest),
        ("state-house", NEW_REP_ID, None, None, *rest),
    ]


def test_a_notice_for_a_curated_seat_reaches_whoever_holds_it(committing_conn):
    # Stored as "07", as the congressional map and the holder's row write it.
    file = with_notices(
        ("state-board-of-education", 'district: "7"'),
        offices=(BOARD, HOUSE),
        holders=(BOARD_HOLDERS,),
    )

    assert curated_offices.load(committing_conn, {"il.yaml": file}, SHA) == []

    checked = {
        name: official["contacts_checked_on"]
        for person_id, name in rows(
            committing_conn, "SELECT person_id::text, name FROM state_officials"
        )
        if (official := find_state_official(committing_conn, person_id))
    }
    assert checked == {"Dana District": date(2026, 12, 29), "Avery Atlarge": None}


def test_notices_are_replaced_on_each_load(committing_conn):
    file = with_notices(("governor", ""))
    curated_offices.load(committing_conn, {"il.yaml": file}, SHA)
    curated_offices.load(committing_conn, {"il.yaml": file}, SHA)
    assert len(notices(committing_conn)) == 1

    # The change that corrects the detail takes the notice out of the file.
    corrected = illinois(offices=(GOVERNOR, HOUSE), holders=()).encode()
    curated_offices.load(committing_conn, {"il.yaml": corrected}, SHA)

    assert notices(committing_conn) == []


@pytest.mark.parametrize(
    ("whose", "problem"),
    [
        (['district: "777"'], "notice state-house: lower district '777' is not on"),
        (["district: Tribal seat"], "the seat has no district on the map, so name"),
        (
            ['district: "10"', 'district: "010"'],
            "is for the same seat under a different",
        ),
    ],
)
def test_a_notice_that_would_go_astray_fails_the_state_saying_why(
    committing_conn, capsys, whose, problem
):
    file = with_notices(*(("state-house", line) for line in whose))

    assert curated_offices.load(committing_conn, {"il.yaml": file}, SHA) == ["il.yaml"]

    assert problem in capsys.readouterr().out
    assert notices(committing_conn) == []


def with_district_parts() -> bytes:
    """Return the made-up Illinois file with a court and a commission built from parts."""
    file = illinois(offices=(COURT, COMMISSION), holders=(JUSTICE_HOLDER,))
    return (file + DISTRICT_PARTS).encode()


def test_a_states_district_parts_are_saved_for_building_its_maps(committing_conn):
    failed = curated_offices.load(
        committing_conn, {"il.yaml": with_district_parts()}, SHA
    )

    assert not failed
    parts = rows(
        committing_conn,
        """
        SELECT state_fips, chamber, code, takes_effect_on::text, name, counties,
               house_districts, source_urls, source
        FROM state_district_parts ORDER BY chamber DESC, code, takes_effect_on
        """,
    )
    # A list with no start day takes the first day DoPolitics has maps for.
    assert parts == [
        (
            "17",
            "supreme-court",
            "1",
            "2025-01-01",
            "First Judicial District",
            ["17031"],
            [],
            ["https://example.gov/districts"],
            SHA,
        ),
        (
            "17",
            "supreme-court",
            "2",
            "2025-01-01",
            None,
            ["17043", "17089"],
            [],
            ["https://example.gov/districts"],
            SHA,
        ),
        (
            "17",
            "supreme-court",
            "2",
            "2027-12-01",
            None,
            ["17043"],
            [],
            ["https://example.gov/redistricting"],
            SHA,
        ),
        (
            "17",
            "public-service-commission",
            "1",
            "2025-01-01",
            None,
            [],
            ["001", "002"],
            ["https://example.gov/psc-districts"],
            SHA,
        ),
    ]


def test_district_parts_are_replaced_on_each_load(committing_conn):
    curated_offices.load(committing_conn, {"il.yaml": with_district_parts()}, SHA)
    without = illinois(offices=(COURT, COMMISSION), holders=(JUSTICE_HOLDER,))

    curated_offices.load(committing_conn, {"il.yaml": without.encode()}, SHA)

    assert rows(committing_conn, "SELECT count(*) FROM state_district_parts") == [(0,)]


# The court's map is redrawn on 2027-12-01; the older file stays beside the new.
DISTRICT_MAPS = """\
district_maps:
  supreme-court:
    - url: https://example.gov/court-2021.zip
      format: shapefile-zip
      code_field: DISTRICT
      names:
        "1": First Judicial District
      source:
        url: https://example.gov/maps
        quote: The Supreme Court districts are shown on map SUP21.
        read_on: 2026-12-08
    - url: https://example.gov/court-2027.zip
      format: shapefile-zip
      layer: SUP27
      code_field: DIST_NUM
      takes_effect_on: 2027-12-01
      source:
        url: https://example.gov/maps-2027
        quote: The new districts take effect December 1, 2027.
        read_on: 2026-12-08
"""


def with_district_maps() -> bytes:
    """Return the made-up Illinois file with a court drawn from map files."""
    file = illinois(offices=(COURT,), holders=(JUSTICE_HOLDER,))
    return (file + DISTRICT_MAPS).encode()


def test_a_states_district_maps_are_saved_for_the_map_loader(committing_conn):
    failed = curated_offices.load(
        committing_conn, {"il.yaml": with_district_maps()}, SHA
    )

    assert not failed
    maps = rows(
        committing_conn,
        """
        SELECT state_fips, chamber, takes_effect_on::text, url, format, layer,
               code_field, names, source_urls, source
        FROM state_district_maps ORDER BY takes_effect_on
        """,
    )
    # A file with no start day takes the first day DoPolitics has maps for.
    assert maps == [
        (
            "17",
            "supreme-court",
            "2025-01-01",
            "https://example.gov/court-2021.zip",
            "shapefile-zip",
            None,
            "DISTRICT",
            {"1": "First Judicial District"},
            ["https://example.gov/maps"],
            SHA,
        ),
        (
            "17",
            "supreme-court",
            "2027-12-01",
            "https://example.gov/court-2027.zip",
            "shapefile-zip",
            "SUP27",
            "DIST_NUM",
            {},
            ["https://example.gov/maps-2027"],
            SHA,
        ),
    ]


def test_district_maps_are_replaced_on_each_load(committing_conn):
    curated_offices.load(committing_conn, {"il.yaml": with_district_maps()}, SHA)
    without = illinois(offices=(COURT,), holders=(JUSTICE_HOLDER,))

    curated_offices.load(committing_conn, {"il.yaml": without.encode()}, SHA)

    assert rows(committing_conn, "SELECT count(*) FROM state_district_maps") == [(0,)]


def test_a_district_part_holds_counties_or_house_districts_never_both(conn):
    # The table refuses a row the rules would never pass, as a second guard.
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            """
            INSERT INTO state_district_parts
                (state_fips, chamber, code, takes_effect_on, counties,
                 house_districts, source_urls, source)
            VALUES ('17', 'supreme-court', '1', '2025-01-01', '{17031}', '{001}',
                    '{https://example.gov}', 'test')
            """
        )


def test_loading_twice_changes_nothing(committing_conn):
    files = {"il.yaml": ILLINOIS.encode()}
    curated_offices.load(committing_conn, files, SHA)
    first = rows(committing_conn, "SELECT id, slug FROM state_offices ORDER BY id")

    curated_offices.load(committing_conn, files, SHA)

    assert rows(committing_conn, "SELECT id, slug FROM state_offices ORDER BY id") == (
        first
    )
    assert rows(committing_conn, "SELECT count(*) FROM state_officials") == [(2,)]
    assert rows(committing_conn, "SELECT count(*) FROM state_action_links") == [(2,)]


def test_an_office_taken_out_of_the_file_is_removed_with_its_people(committing_conn):
    curated_offices.load(committing_conn, {"il.yaml": ILLINOIS.encode()}, SHA)
    no_court = illinois(offices=(COMPTROLLER, GOVERNOR), holders=(COMPTROLLER_HOLDER,))

    curated_offices.load(committing_conn, {"il.yaml": no_court.encode()}, SHA)

    slugs = rows(committing_conn, "SELECT slug FROM state_offices ORDER BY slug")
    assert slugs == [("comptroller",), ("governor",)]
    names = rows(committing_conn, "SELECT name FROM state_officials")
    assert names == [("Alex Comptroller",)]


def test_a_holder_taken_out_of_the_file_is_removed(committing_conn):
    curated_offices.load(committing_conn, {"il.yaml": ILLINOIS.encode()}, SHA)
    no_justice = illinois(holders=(COMPTROLLER_HOLDER,))

    curated_offices.load(committing_conn, {"il.yaml": no_justice.encode()}, SHA)

    names = rows(committing_conn, "SELECT name FROM state_officials")
    assert names == [("Alex Comptroller",)]


def test_holders_from_open_states_are_left_alone(committing_conn):
    curated_offices.load(committing_conn, {"il.yaml": ILLINOIS.encode()}, SHA)
    committing_conn.execute(
        """
        INSERT INTO state_officials
            (person_id, office_id, name, party, took_office_on, terms, source,
             source_urls)
        SELECT gen_random_uuid(), id, 'Casey Governor', 'Democratic', '2027-01-11',
               '{[2027-01-11,)}', 'openstates', '{https://example.gov/governor}'
        FROM state_offices WHERE slug = 'governor'
        """
    )
    committing_conn.commit()

    curated_offices.load(committing_conn, {"il.yaml": ILLINOIS.encode()}, SHA)

    names = rows(committing_conn, "SELECT name FROM state_officials ORDER BY name")
    assert names == [("Alex Comptroller",), ("Blake Justice",), ("Casey Governor",)]


def test_one_broken_state_leaves_its_rows_alone_and_the_others_load(
    committing_conn, capsys
):
    curated_offices.load(committing_conn, {"tx.yaml": TEXAS.encode()}, SHA)
    broken_texas = TEXAS.replace("seats: 3", "seats: 0")

    failed = curated_offices.load(
        committing_conn,
        {"il.yaml": ILLINOIS.encode(), "tx.yaml": broken_texas.encode()},
        "f" * 40,
    )

    assert failed == ["tx.yaml"]
    states = rows(
        committing_conn,
        "SELECT state_fips, count(*) FROM state_offices GROUP BY 1 ORDER BY 1",
    )
    assert states == [("17", 3), ("48", 1)]
    texas = rows(
        committing_conn,
        "SELECT seats, source FROM state_offices WHERE state_fips = '48'",
    )
    assert texas == [(3, SHA)]
    run = last_run(committing_conn)
    assert run["status"] == "failed"
    assert run["source"] == f"{'f' * 12}/tx.yaml"
    # record_run stores the error's type in front of its message.
    assert run["error"].startswith("ValueError: offices.0.seats: ")
    assert "FAILED tx.yaml: offices.0.seats: " in capsys.readouterr().out


TREASURER = """\
  - slug: treasurer
    title: Treasurer
    category: statewide
    seats: 1
    ballot: top-two
    selection: contested
    term_years: 4
    holders_from: curated
    sources:
      - https://example.gov/treasurer
"""
# The comptroller, elected treasurer: the same person's next office.
COMPTROLLER_ELECTED_TREASURER = f"""\
  - id: {COMPTROLLER_ID}
    office: treasurer
    name: Alex Comptroller
    took_office_on: 2027-01-11
    terms:
      - began_on: 2027-01-11
        ends_on: 2031-01-13
    sources:
      - https://example.gov/canvass
"""
NO_TERMS_HOLDER = """\
  - id: 7c9e6679-7425-40de-944b-e07fc1f90ae7
    office: treasurer
    name: Robin Treasurer
    sources:
      - https://example.gov/treasurer
"""


def test_an_office_stores_how_its_seat_is_filled(committing_conn):
    file = illinois(offices=(COMPTROLLER, TREASURER), holders=())

    curated_offices.load(committing_conn, {"il.yaml": file.encode()}, SHA)

    ballots = rows(committing_conn, "SELECT slug, ballot FROM state_offices ORDER BY 1")
    assert ballots == [("comptroller", "party-nominated"), ("treasurer", "top-two")]


def test_a_majority_top_two_office_loads(committing_conn):
    # Louisiana's open primary: a majority wins outright, else a runoff.
    file = illinois(
        offices=(TREASURER.replace("top-two", "majority-top-two"),), holders=()
    )

    failed = curated_offices.load(committing_conn, {"il.yaml": file.encode()}, SHA)

    assert not failed
    ballots = rows(committing_conn, "SELECT slug, ballot FROM state_offices")
    assert ballots == [("treasurer", "majority-top-two")]


CHIEF_JUSTICE_ID = "9b2c3d4e-5f60-4a1b-8c2d-3e4f5a6b7c8d"
CHIEF_JUSTICE_HOLDER = """\
  - id: 9b2c3d4e-5f60-4a1b-8c2d-3e4f5a6b7c8d
    office: supreme-court
    seat: Chief Justice
    name: Casey Chief
    took_office_on: 2016-08-02
    sources:
      - https://example.gov/court
"""


def test_a_statewide_seat_on_a_court_elected_by_district_has_no_district(
    committing_conn,
):
    # Nebraska's Chief Justice: six justices by district, one retained by
    # the whole state (Joe, 2026-12-06, option B).
    court = COURT.replace("    seats: 1\n", "    seats: 1\n    statewide_seats: 1\n")
    file = illinois(offices=(court,), holders=(JUSTICE_HOLDER, CHIEF_JUSTICE_HOLDER))

    failed = curated_offices.load(committing_conn, {"il.yaml": file.encode()}, SHA)

    assert not failed
    holders = rows(
        committing_conn,
        """
        SELECT person_id::text, district_codes, seat_label
        FROM state_officials ORDER BY name
        """,
    )
    assert holders == [
        (JUSTICE_ID, ["2"], None),
        (CHIEF_JUSTICE_ID, None, "Chief Justice"),
    ]


def test_a_holder_stores_when_they_took_office_and_each_term(committing_conn):
    curated_offices.load(committing_conn, {"il.yaml": ILLINOIS.encode()}, SHA)

    holder = rows(
        committing_conn,
        """
        SELECT took_office_on::text, terms::text
        FROM state_officials WHERE name = 'Alex Comptroller'
        """,
    )
    # A term runs up to, not including, the day it ends.
    assert holder == [("2023-01-09", "{[2023-01-09,2027-01-11)}")]


def test_a_holder_with_no_terms_is_serving_with_dates_unknown(committing_conn):
    file = illinois(offices=(TREASURER,), holders=(NO_TERMS_HOLDER,))

    curated_offices.load(committing_conn, {"il.yaml": file.encode()}, SHA)

    holder = rows(
        committing_conn, "SELECT took_office_on, terms::text FROM state_officials"
    )
    assert holder == [(None, "{(,)}")]


def test_one_person_can_hold_rows_in_two_offices(committing_conn):
    file = illinois(
        offices=(COMPTROLLER, TREASURER),
        holders=(COMPTROLLER_HOLDER, COMPTROLLER_ELECTED_TREASURER),
    )

    curated_offices.load(committing_conn, {"il.yaml": file.encode()}, SHA)

    holders = rows(
        committing_conn,
        """
        SELECT s.person_id::text, o.slug
        FROM state_officials AS s JOIN state_offices AS o ON o.id = s.office_id
        ORDER BY o.slug
        """,
    )
    assert holders == [(COMPTROLLER_ID, "comptroller"), (COMPTROLLER_ID, "treasurer")]


def test_taking_out_one_of_a_persons_offices_keeps_the_other(committing_conn):
    both = illinois(
        offices=(COMPTROLLER, TREASURER),
        holders=(COMPTROLLER_HOLDER, COMPTROLLER_ELECTED_TREASURER),
    )
    curated_offices.load(committing_conn, {"il.yaml": both.encode()}, SHA)
    treasurer_only = illinois(
        offices=(COMPTROLLER, TREASURER), holders=(COMPTROLLER_ELECTED_TREASURER,)
    )

    curated_offices.load(committing_conn, {"il.yaml": treasurer_only.encode()}, SHA)

    holders = rows(
        committing_conn,
        """
        SELECT o.slug FROM state_officials AS s
        JOIN state_offices AS o ON o.id = s.office_id
        """,
    )
    assert holders == [("treasurer",)]


GOVERNOR_CONTACT = """\
contacts:
  - office: governor
    contact_form: https://example.gov/contact-us
    phone: 217-555-6830
    sources:
      - https://example.gov/contact-us
  - office: governor
    person: ocd-person/db3adc7a-d2f8-4e61-a017-bf5d3804ba33
    name: Casey Governor
    email: casey@example.gov
    sources:
      - https://example.gov/governor
"""


def test_a_states_official_contacts_are_stored(committing_conn):
    file = illinois(offices=(GOVERNOR,), holders=()) + GOVERNOR_CONTACT

    curated_offices.load(committing_conn, {"il.yaml": file.encode()}, SHA)

    contacts = rows(
        committing_conn,
        """
        SELECT person_id::text, email, phone, website, contact_form, source_urls, source
        FROM state_contacts ORDER BY person_id NULLS FIRST
        """,
    )
    assert contacts == [
        (
            None,
            None,
            "217-555-6830",
            None,
            "https://example.gov/contact-us",
            ["https://example.gov/contact-us"],
            SHA,
        ),
        (
            "db3adc7a-d2f8-4e61-a017-bf5d3804ba33",
            "casey@example.gov",
            None,
            None,
            None,
            ["https://example.gov/governor"],
            SHA,
        ),
    ]


def test_contacts_are_replaced_on_each_load(committing_conn):
    with_contacts = illinois(offices=(GOVERNOR,), holders=()) + GOVERNOR_CONTACT
    curated_offices.load(committing_conn, {"il.yaml": with_contacts.encode()}, SHA)
    without = illinois(offices=(GOVERNOR,), holders=())

    curated_offices.load(committing_conn, {"il.yaml": without.encode()}, SHA)

    assert rows(committing_conn, "SELECT count(*) FROM state_contacts") == [(0,)]


# The comptroller's portrait sits on the comptroller's own site; the
# governor's comes from the photos list, as Open States supplies governors.
COMPTROLLER_WITH_PHOTO = COMPTROLLER_HOLDER.replace(
    "    sources:\n",
    "    photo:\n"
    "      url: https://www.comptroller.example.gov/alex.jpg\n"
    "      page: https://www.comptroller.example.gov/about\n"
    "      credit: Office of the Comptroller\n"
    "    sources:\n",
    1,
)
PHOTO_TERMS = """\
photo_terms:
  - hosts: [www.comptroller.example.gov, www.governor.example.gov]
    offices: [comptroller, governor]
    classification: permission-with-conditions
    conditions: Free for noncommercial use, unaltered.
    noncommercial_only: true
    no_alterations: true
    notice_email: webmaster@example.gov
    terms_url: https://www.comptroller.example.gov/terms
    quote: Photos may be used for noncommercial purposes.
    read_on: 2026-12-06
photos:
  - office: governor
    person: ocd-person/db3adc7a-d2f8-4e61-a017-bf5d3804ba33
    url: https://www.governor.example.gov/casey.jpg
    page: https://www.governor.example.gov/bio
"""


def with_photos() -> bytes:
    file = illinois(offices=(COMPTROLLER, GOVERNOR), holders=(COMPTROLLER_WITH_PHOTO,))
    return (file + PHOTO_TERMS).encode()


def test_photo_terms_are_stored_once_per_office_they_cover(committing_conn):
    curated_offices.load(committing_conn, {"il.yaml": with_photos()}, SHA)

    terms = rows(
        committing_conn,
        """
        SELECT o.slug, t.hosts, t.classification, t.noncommercial_only,
               t.no_alterations, t.covers_all_photos, t.notice_email, t.terms_url,
               t.source
        FROM state_photo_terms AS t JOIN state_offices AS o ON o.id = t.office_id
        ORDER BY o.slug
        """,
    )
    hosts = ["www.comptroller.example.gov", "www.governor.example.gov"]
    terms_url = "https://www.comptroller.example.gov/terms"
    assert terms == [
        (
            slug,
            hosts,
            "permission-with-conditions",
            True,
            True,
            False,
            "webmaster@example.gov",
            terms_url,
            SHA,
        )
        for slug in ("comptroller", "governor")
    ]


def test_curated_and_open_states_portraits_are_stored(committing_conn):
    curated_offices.load(committing_conn, {"il.yaml": with_photos()}, SHA)

    portraits = rows(
        committing_conn,
        """
        SELECT o.slug, p.person_id::text, p.url, p.page, p.credit
        FROM state_official_photos AS p JOIN state_offices AS o ON o.id = p.office_id
        ORDER BY o.slug
        """,
    )
    assert portraits == [
        (
            "comptroller",
            COMPTROLLER_ID,
            "https://www.comptroller.example.gov/alex.jpg",
            "https://www.comptroller.example.gov/about",
            "Office of the Comptroller",
        ),
        (
            "governor",
            "db3adc7a-d2f8-4e61-a017-bf5d3804ba33",
            "https://www.governor.example.gov/casey.jpg",
            "https://www.governor.example.gov/bio",
            None,
        ),
    ]


def test_photo_terms_and_portraits_are_replaced_on_each_load(committing_conn):
    curated_offices.load(committing_conn, {"il.yaml": with_photos()}, SHA)
    without = illinois(offices=(COMPTROLLER, GOVERNOR), holders=(COMPTROLLER_HOLDER,))

    curated_offices.load(committing_conn, {"il.yaml": without.encode()}, SHA)

    assert rows(committing_conn, "SELECT count(*) FROM state_photo_terms") == [(0,)]
    assert rows(committing_conn, "SELECT count(*) FROM state_official_photos") == [(0,)]


PINNED_SHA = "c" * 40
# Written for rules DoPolitics doesn't have yet: a field the pinned rules don't know.
NEWER_RULES = ILLINOIS.replace("state: IL\n", "state: IL\nnewer_field: true\n")


def pinned_to(files: dict[str, bytes]):
    """Return a pinned commit whose files are the ones given."""
    return (PINNED_SHA, lambda: files)


def test_a_file_needing_newer_rules_loads_from_the_pinned_commit(
    committing_conn, capsys
):
    files = {"il.yaml": NEWER_RULES.encode()}
    pinned = pinned_to({"il.yaml": ILLINOIS.encode()})

    failed = curated_offices.load(committing_conn, files, SHA, pinned)

    assert failed == []
    assert rows(committing_conn, "SELECT DISTINCT source FROM state_offices") == [
        (PINNED_SHA,)
    ]
    assert last_run(committing_conn)["source"] == f"{PINNED_SHA[:12]}/il.yaml"
    assert "loading it from that commit" in capsys.readouterr().out


def test_a_state_only_under_newer_rules_is_skipped_not_failed(committing_conn, capsys):
    files = {"il.yaml": NEWER_RULES.encode()}

    failed = curated_offices.load(committing_conn, files, SHA, pinned_to({}))

    assert failed == []
    assert rows(committing_conn, "SELECT count(*) FROM state_offices") == [(0,)]
    assert "SKIPPED il.yaml" in capsys.readouterr().out


def test_a_file_that_fails_at_the_pinned_commit_too_fails(committing_conn):
    files = {"il.yaml": NEWER_RULES.encode()}
    pinned = pinned_to({"il.yaml": NEWER_RULES.encode()})

    failed = curated_offices.load(committing_conn, files, SHA, pinned)

    assert failed == ["il.yaml"]


def test_a_good_file_never_downloads_the_pinned_commit(committing_conn):
    def never():
        raise AssertionError("the pinned commit was downloaded")

    failed = curated_offices.load(
        committing_conn, {"il.yaml": ILLINOIS.encode()}, SHA, (PINNED_SHA, never)
    )

    assert failed == []


def test_the_pinned_commit_is_the_one_in_pyproject():
    pyproject = (Path(__file__).parents[1] / "pyproject.toml").read_text()

    assert f'rev = "{curated_offices.pinned_commit()}"' in pyproject


@pytest.fixture
def main_run(monkeypatch):
    """Run main() with the network and database replaced; return what it loaded."""
    calls = {}
    monkeypatch.setattr(curated_offices, "latest_commit", lambda repo: "a" * 40)
    monkeypatch.setattr(curated_offices, "pinned_commit", lambda: PINNED_SHA)
    monkeypatch.setattr(curated_offices, "download", lambda repo, sha, limit: sha)
    monkeypatch.setattr(curated_offices, "state_files", lambda archive: {})
    monkeypatch.setattr(curated_offices, "connect", lambda: nullcontext(None))

    def fake_load(conn, files, sha, pinned):
        calls["sha"], calls["pinned"] = sha, pinned[0]
        return []

    monkeypatch.setattr(curated_offices, "load", fake_load)

    def run(*argv):
        monkeypatch.setattr(sys, "argv", ["curated_offices", *argv])
        curated_offices.main()
        return calls

    return run


def test_main_loads_the_newest_commit_with_the_pinned_one_to_fall_back_on(main_run):
    assert main_run() == {"sha": "a" * 40, "pinned": PINNED_SHA}


def test_main_loads_the_commit_it_is_given(main_run):
    assert main_run("--commit", "d" * 40)["sha"] == "d" * 40


def test_main_refuses_a_short_commit_id(main_run):
    with pytest.raises(SystemExit):
        main_run("--commit", "abc123")


def add_open_states_holder(conn, slug, name, person_id=None):
    """Store a holder the Open States loader wrote, in the office with this slug."""
    conn.execute(
        """
        INSERT INTO state_officials
            (person_id, office_id, name, took_office_on, terms, source, source_urls)
        SELECT coalesce(%s::uuid, gen_random_uuid()), id, %s, '2019-01-14',
               '{[2019-01-14,2027-01-04)}', 'openstates',
               '{https://github.com/openstates/people/blob/x/p.yml}'
        FROM state_offices WHERE slug = %s
        """,
        [person_id, name, slug],
    )
    conn.commit()


# The governor's office, now with its holders listed in the file.
CURATED_GOVERNOR = GOVERNOR.replace("holders_from: openstates", "holders_from: curated")
CURATED_GOVERNOR_HOLDER = """\
  - id: 5f2b6a0e-7c1d-4e8a-9b3f-2d4c6e8a0b1c
    office: governor
    name: Casey Governor
    sources:
      - https://example.gov/governor
"""


def test_an_office_turned_curated_loses_its_open_states_holders(committing_conn):
    open_states = illinois(offices=(GOVERNOR,), holders=())
    curated_offices.load(committing_conn, {"il.yaml": open_states.encode()}, SHA)
    add_open_states_holder(committing_conn, "governor", "Casey Governor (Open States)")
    curated = illinois(offices=(CURATED_GOVERNOR,), holders=(CURATED_GOVERNOR_HOLDER,))

    curated_offices.load(committing_conn, {"il.yaml": curated.encode()}, SHA)

    holders = rows(committing_conn, "SELECT name, source FROM state_officials")
    assert holders == [("Casey Governor", "curated")]


def test_a_curated_holder_with_an_open_states_id_becomes_curated(committing_conn):
    open_states = illinois(offices=(GOVERNOR,), holders=())
    curated_offices.load(committing_conn, {"il.yaml": open_states.encode()}, SHA)
    same_id = "5f2b6a0e-7c1d-4e8a-9b3f-2d4c6e8a0b1c"
    add_open_states_holder(committing_conn, "governor", "Casey Governor", same_id)
    curated = illinois(offices=(CURATED_GOVERNOR,), holders=(CURATED_GOVERNOR_HOLDER,))

    curated_offices.load(committing_conn, {"il.yaml": curated.encode()}, SHA)

    holders = rows(
        committing_conn, "SELECT person_id::text, source FROM state_officials"
    )
    assert holders == [(same_id, "curated")]


def test_open_states_holders_in_its_own_offices_stay(committing_conn):
    file = illinois(offices=(GOVERNOR, COMPTROLLER), holders=(COMPTROLLER_HOLDER,))
    curated_offices.load(committing_conn, {"il.yaml": file.encode()}, SHA)
    add_open_states_holder(committing_conn, "governor", "Casey Governor")

    curated_offices.load(committing_conn, {"il.yaml": file.encode()}, SHA)

    holders = rows(
        committing_conn, "SELECT name, source FROM state_officials ORDER BY 1"
    )
    assert holders == [
        ("Alex Comptroller", "curated"),
        ("Casey Governor", "openstates"),
    ]


# Boards (DP-14): congressional districts, senate-district parts, other members

BOARD = """\
  - slug: state-board-of-education
    title: Member of the State Board of Education
    category: board
    seats: 1
    districts: congressional
    statewide_seats: 1
    ballot: party-nominated
    selection: contested
    term_years: 6
    holders_from: curated
    sources:
      - https://example.gov/board
    other_members:
      - count: 3
        how: appointed
        by: the Governor
        voting: true
        sources:
          - https://example.gov/board-law
      - count: 1
        how: ex_officio
        title: the Superintendent of Public Instruction
        voting: false
        sources:
          - https://example.gov/board-law
"""
BOARD_HOLDERS = """\
  - id: 2c1b0a99-8877-4655-9443-322110fedcba
    office: state-board-of-education
    district: "7"
    name: Dana District
    party: Democratic
    took_office_on: 2025-01-08
    sources:
      - https://example.gov/board
  - id: 3d2c1b0a-9988-4766-a554-433221fedcba
    office: state-board-of-education
    name: Avery Atlarge
    party: Republican
    took_office_on: 2023-01-10
    sources:
      - https://example.gov/board
"""
KANSAS_BOARD = """\
state: KS
offices:
  - slug: state-board-of-education
    title: Member of the State Board of Education
    category: board
    seats: 1
    districts: state-board-of-education
    ballot: party-nominated
    selection: contested
    term_years: 4
    holders_from: curated
    sources:
      - https://example.gov/ks-board
district_parts:
  state-board-of-education:
    - district: "1"
      upper_districts: ["001", "002", "003", "004"]
      sources:
        - https://example.gov/ks-board-districts
"""


def test_a_seat_elected_by_congressional_district_is_padded_to_the_map(
    committing_conn,
):
    file = illinois(offices=(BOARD,), holders=(BOARD_HOLDERS,))

    assert curated_offices.load(committing_conn, {"il.yaml": file.encode()}, SHA) == []

    # The congressional map writes district 7 as "07"; a seat the whole state
    # elects has no district.
    assert rows(
        committing_conn,
        "SELECT name, district_codes FROM state_officials ORDER BY name",
    ) == [("Avery Atlarge", None), ("Dana District", ["07"])]
    assert rows(
        committing_conn, "SELECT category, district_chamber FROM state_offices"
    ) == [("board", "congressional")]


def test_a_boards_other_members_are_stored_in_order(committing_conn):
    file = illinois(offices=(BOARD,), holders=(BOARD_HOLDERS,))

    curated_offices.load(committing_conn, {"il.yaml": file.encode()}, SHA)

    assert rows(
        committing_conn,
        """
        SELECT position, count, how, chosen_by, title, voting, source_urls
        FROM state_other_members ORDER BY position
        """,
    ) == [
        (0, 3, "appointed", "the Governor", None, True,
         ["https://example.gov/board-law"]),
        (1, 1, "ex_officio", None, "the Superintendent of Public Instruction",
         False, ["https://example.gov/board-law"]),
    ]  # fmt: skip


def test_other_members_are_replaced_on_each_load(committing_conn):
    file = illinois(offices=(BOARD,), holders=(BOARD_HOLDERS,))
    curated_offices.load(committing_conn, {"il.yaml": file.encode()}, SHA)
    curated_offices.load(committing_conn, {"il.yaml": file.encode()}, SHA)
    assert len(rows(committing_conn, "SELECT 1 FROM state_other_members")) == 2

    without = file.replace(
        file[file.index("    other_members:") : file.index("holders:")], ""
    )
    curated_offices.load(committing_conn, {"il.yaml": without.encode()}, SHA)

    assert rows(committing_conn, "SELECT 1 FROM state_other_members") == []


def test_a_district_made_of_senate_districts_is_stored(committing_conn):
    assert (
        curated_offices.load(committing_conn, {"ks.yaml": KANSAS_BOARD.encode()}, SHA)
        == []
    )

    assert rows(
        committing_conn,
        """
        SELECT chamber, code, counties, house_districts, upper_districts
        FROM state_district_parts
        """,
    ) == [("state-board-of-education", "1", [], [], ["001", "002", "003", "004"])]


def test_an_ex_officio_seat_needs_its_title(conn):
    office_id = conn.execute(
        """
        INSERT INTO state_offices
            (state_fips, slug, title, category, seats, district_chamber,
             seats_by_district, ballot, selection, term_years, holders_from,
             source_urls, source)
        VALUES ('17', 'board', 'Board Member', 'board', 1, NULL, '{}',
                'party-nominated', 'contested', 4, 'curated',
                '{https://example.gov/board}', 'x')
        RETURNING id
        """
    ).fetchone()[0]
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(
            """
            INSERT INTO state_other_members
                (office_id, position, count, how, chosen_by, voting, source_urls)
            VALUES (%s, 0, 1, 'ex_officio', 'the Governor', true,
                    '{https://example.gov/law}')
            """,
            (office_id,),
        )


# Reviewed descriptions: Joe's approvals and rejections can't be rebuilt, and
# an office deleted from the file takes its descriptions with it (ON DELETE
# CASCADE), so a load never deletes an office that has any.


def add_description(conn, slug, status):
    """Store a description for an office, approved, rejected or a draft."""
    reviewed = "now()" if status in ("approved", "rejected") else "NULL"
    conn.execute(
        f"""
        INSERT INTO state_office_copy
            (office_id, sources_hash, source_urls, what_it_does,
             how_it_reaches_you, model, prompt_version, status, reviewed_at,
             input_tokens, output_tokens, cost_usd)
        SELECT id, 'hash', '{{https://example.gov/court}}', 'Hears appeals.',
               'Its rulings reach you.', 'model', 'v1', %s, {reviewed}, 1, 1, 0
        FROM state_offices WHERE slug = %s
        """,
        [status, slug],
    )
    conn.commit()


@pytest.mark.parametrize("status", ["approved", "rejected"])
def test_an_office_with_reviewed_descriptions_is_never_deleted(committing_conn, status):
    curated_offices.load(committing_conn, {"il.yaml": ILLINOIS.encode()}, SHA)
    add_description(committing_conn, "supreme-court", status)
    no_court = illinois(offices=(COMPTROLLER, GOVERNOR), holders=(COMPTROLLER_HOLDER,))

    failed = curated_offices.load(committing_conn, {"il.yaml": no_court.encode()}, SHA)

    assert failed == ["il.yaml"]
    assert (
        "supreme-court is missing from the file but has reviewed descriptions"
        in last_run(committing_conn)["error"]
    )
    slugs = rows(committing_conn, "SELECT slug FROM state_offices ORDER BY slug")
    assert slugs == [("comptroller",), ("governor",), ("supreme-court",)]
    assert rows(committing_conn, "SELECT count(*) FROM state_office_copy") == [(1,)]


def test_an_office_with_only_unreviewed_drafts_can_be_removed(committing_conn):
    curated_offices.load(committing_conn, {"il.yaml": ILLINOIS.encode()}, SHA)
    add_description(committing_conn, "supreme-court", "draft")
    no_court = illinois(offices=(COMPTROLLER, GOVERNOR), holders=(COMPTROLLER_HOLDER,))

    failed = curated_offices.load(committing_conn, {"il.yaml": no_court.encode()}, SHA)

    assert failed == []
    slugs = rows(committing_conn, "SELECT slug FROM state_offices ORDER BY slug")
    assert slugs == [("comptroller",), ("governor",)]
