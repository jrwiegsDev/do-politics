"""Tests for the votes loader.

The XML below is made up, in each chamber's real layout, so no test
downloads anything and none depends on a real member staying in office.
"""

import io
import urllib.error
import xml.etree.ElementTree as ET
from datetime import UTC, date, datetime

import psycopg
import pytest
from helpers import add_members, last_run

from ingest.fetch import Download
from ingest.votes import (
    EASTERN,
    NotPublished,
    OtherSession,
    VoteNotPosted,
    check_belongs,
    house_list,
    house_list_url,
    house_url,
    house_votes,
    load,
    load_current,
    parse_house,
    parse_senate,
    recategorize,
    required_attr,
    required_child,
    required_text,
    save,
    senate_menu_url,
    senate_url,
    senate_votes,
)

HOUSE_XML = """
<rollcall-vote>
  <vote-metadata>
    <congress>119</congress>
    <session>2nd</session>
    <rollcall-num>100</rollcall-num>
    <legis-num>H R 9999</legis-num>
    <vote-question>On Passage</vote-question>
    <vote-type>YEA-AND-NAY</vote-type>
    <vote-result>Passed</vote-result>
    <action-date>25-Mar-2026</action-date>
    <action-time time-etz="15:22">3:22 PM</action-time>
    <vote-desc>Example Act</vote-desc>
  </vote-metadata>
  <vote-data>
    <recorded-vote>
      <legislator name-id="T000001" party="D" state="IL">Example</legislator>
      <vote>Yea</vote>
    </recorded-vote>
    <recorded-vote>
      <legislator name-id="T000002" party="R" state="IL">Sample</legislator>
      <vote>Not Voting</vote>
    </recorded-vote>
  </vote-data>
</rollcall-vote>
"""

# What the Clerk sends for a roll call that does not exist: with HTTP 500 since
# 2026-12-30, and with HTTP 200 before that.
UNREADABLE = b"The vote file could not be read. Please try again later."
MISSING_XML = b'<xml>Error sanitizing file "roll999.xml". Please try again.</xml>'

# The Clerk's list of a year's votes, newest first, in its real layout. It
# shows only the latest votes, each with its day and month.
HOUSE_LIST_HTML = """
<HTML><BODY><H2 ALIGN="CENTER">U.S. House of Representatives Roll Call Votes<BR>
 {heading}<BR>
<FONT SIZE=-1>as compiled through the electronic voting machine</FONT></H2>
<TABLE BORDER="1" WIDTH="100%"><TR>
<TH><FONT FACE="Arial" SIZE="-1">Roll</FONT></TH>
<TH><FONT FACE="Arial" SIZE="-1">Date</FONT></TH>
<TH><FONT FACE="Arial" SIZE="-1">Issue</FONT></TH></TR>
{rows}</TABLE><BR><FONT SIZE="3">
<A HREF="ROLL_000.asp">Roll Calls 1 Thru 99</A><BR>
</FONT></BODY></HTML>
"""
HOUSE_LIST_ROW = """
<TR><TD><A HREF="http://clerk.house.gov/cgi-bin/vote.asp?year=2026&rollnumber={number}">{number}</A></TD>
<TD><FONT FACE="Arial" SIZE="-1">{day}</FONT></TD>
<TD><FONT FACE="Arial" SIZE="-1"><A HREF="https://www.congress.gov/bill/119th-congress/house-bill/9999">H R 9999</A></FONT></TD></TR>
"""

# The two spaces before the time are in the Senate's real files.
SENATE_XML = """
<roll_call_vote>
  <congress>119</congress>
  <session>2</session>
  <vote_number>7</vote_number>
  <vote_date>January 5, 2026,  05:31 PM</vote_date>
  <question>On the Nomination</question>
  <vote_title>Confirmation: Example Nominee</vote_title>
  <vote_result>Nomination Confirmed</vote_result>
  <document>
    <document_name>PN99</document_name>
  </document>
  <members>
    <member>
      <party>D</party>
      <state>IL</state>
      <vote_cast>Nay</vote_cast>
      <lis_member_id>S900</lis_member_id>
    </member>
    <member>
      <party>R</party>
      <state>IL</state>
      <vote_cast>Yea</vote_cast>
      <lis_member_id>S901</lis_member_id>
    </member>
  </members>
</roll_call_vote>
"""

# The list gives each vote's day and month, and the session's year once.
SENATE_MENU_XML = """
<vote_summary>
  <congress>119</congress>
  <session>2</session>
  <congress_year>2026</congress_year>
  <votes>
    <vote><vote_number>00003</vote_number><vote_date>07-Jan</vote_date></vote>
    <vote><vote_number>00002</vote_number><vote_date>06-Jan</vote_date></vote>
    <vote><vote_number>00001</vote_number><vote_date>05-Jan</vote_date></vote>
  </votes>
</vote_summary>
"""

BIOGUIDE_BY_LIS = {"S900": "T000001", "S901": "T000002"}


def house(number: int = 100) -> ET.Element:
    """A made-up House roll call with the given number."""
    return ET.fromstring(
        HOUSE_XML.replace("<rollcall-num>100<", f"<rollcall-num>{number}<")
    )


def senate(number: int = 7) -> ET.Element:
    """A made-up Senate vote with the given number."""
    return ET.fromstring(
        SENATE_XML.replace("<vote_number>7<", f"<vote_number>{number}<")
    )


def count(conn, table: str) -> int:
    return conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]


# How the Clerk's list names its session.
SESSION_119_2 = "119<SUP>th</SUP> Congress - 2<SUP>nd</SUP> Session (2026)"
SESSION_120_1 = "120<SUP>th</SUP> Congress - 1<SUP>st</SUP> Session (2027)"


def house_list_html(days: dict[int, str], heading: str = SESSION_119_2) -> bytes:
    """The Clerk's list showing these votes, by number, with their days ("25-Mar")."""
    rows = [
        HOUSE_LIST_ROW.format(number=number, day=days[number])
        for number in sorted(days, reverse=True)
    ]
    return HOUSE_LIST_HTML.format(heading=heading, rows="".join(rows)).encode()


def refused(url: str, code: int, body: bytes = b"") -> urllib.error.HTTPError:
    """The error urllib raises for an answer with this status."""
    return urllib.error.HTTPError(url, code, "", None, io.BytesIO(body))  # ty: ignore[invalid-argument-type]


@pytest.fixture
def clerk(monkeypatch, no_waiting):
    """Stand in for the Clerk's site, and return the requests it was sent.

    Call it with the votes that are up, by address, and each session's list,
    by address. As on the real site, a list that does not exist answers 404.
    missing is the answer for a vote that does not exist: a status, or a body
    sent with HTTP 200.
    """

    def start(votes, lists, missing=500):
        asked = []

        def read_url(request, timeout, attempts=4):
            url = request.full_url
            asked.append((url, attempts))
            if url in votes:
                return Download(url, ET.tostring(votes[url]))
            if url in lists:
                return Download(url, lists[url])
            if "/evslegacy/" in url:
                raise refused(url, 404)
            if isinstance(missing, bytes):
                return Download(url, missing)
            raise refused(url, missing, UNREADABLE if missing == 500 else b"")

        monkeypatch.setattr("ingest.votes.read_url", read_url)
        return asked

    return start


def fake_senate_fetch(documents: dict[str, ET.Element]):
    """Stand in for fetch_xml as the Senate answers: an unknown address is not published."""

    def fetch(url):
        if url not in documents:
            raise NotPublished(url)
        return documents[url]

    return fetch


@pytest.fixture
def no_waiting(monkeypatch):
    """Skip the pause between requests, since nothing is really requested."""
    monkeypatch.setattr("ingest.votes.sleep", lambda seconds: None)


def test_house_vote_becomes_a_row():
    vote, _ = parse_house(house(), "https://example.test/roll100.xml")

    assert vote == {
        "chamber": "house",
        "congress": 119,
        "session": 2,
        "roll_number": 100,
        "voted_at": datetime(2026, 3, 25, 15, 22, tzinfo=EASTERN),
        "question": "On Passage",
        "vote_type": "YEA-AND-NAY",
        "issue": "H R 9999",
        "title": "Example Act",
        "result": "Passed",
        "source_url": "https://example.test/roll100.xml",
    }


def test_house_time_during_daylight_saving_is_four_hours_behind_utc():
    vote, _ = parse_house(house(), "https://example.test/roll100.xml")

    assert vote["voted_at"] == datetime(2026, 3, 25, 19, 22, tzinfo=UTC)


def test_house_positions_carry_the_id_party_and_state():
    _, positions = parse_house(house(), "https://example.test/roll100.xml")

    assert positions == [
        {"bioguide_id": "T000001", "position": "Yea", "party": "D", "state": "IL"},
        {
            "bioguide_id": "T000002",
            "position": "Not Voting",
            "party": "R",
            "state": "IL",
        },
    ]


def test_empty_house_description_becomes_none():
    root = ET.fromstring(
        HOUSE_XML.replace(
            "<vote-desc>Example Act</vote-desc>", "<vote-desc></vote-desc>"
        )
    )

    vote, _ = parse_house(root, "https://example.test/roll100.xml")

    assert vote["title"] is None


def test_senate_vote_becomes_a_row():
    vote, _ = parse_senate(senate(), "https://example.test/vote7.xml", BIOGUIDE_BY_LIS)

    assert vote == {
        "chamber": "senate",
        "congress": 119,
        "session": 2,
        "roll_number": 7,
        "voted_at": datetime(2026, 1, 5, 17, 31, tzinfo=EASTERN),
        "question": "On the Nomination",
        "vote_type": None,
        "issue": "PN99",
        "title": "Confirmation: Example Nominee",
        "result": "Nomination Confirmed",
        "source_url": "https://example.test/vote7.xml",
    }


def test_senate_time_during_standard_time_is_five_hours_behind_utc():
    vote, _ = parse_senate(senate(), "https://example.test/vote7.xml", BIOGUIDE_BY_LIS)

    assert vote["voted_at"] == datetime(2026, 1, 5, 22, 31, tzinfo=UTC)


def test_senate_positions_are_translated_to_bioguide_ids():
    _, positions = parse_senate(
        senate(), "https://example.test/vote7.xml", BIOGUIDE_BY_LIS
    )

    assert positions == [
        {"bioguide_id": "T000001", "position": "Nay", "party": "D", "state": "IL"},
        {"bioguide_id": "T000002", "position": "Yea", "party": "R", "state": "IL"},
    ]


def test_senate_id_that_cannot_be_translated_is_refused_naming_the_id():
    # S901 is in the vote but not in members, as for a senator sworn in
    # before congress-legislators lists their Senate ID.
    with pytest.raises(ValueError, match=r"Senate ID S901 is not in members yet"):
        parse_senate(senate(), "https://example.test/vote7.xml", {"S900": "T000001"})


def test_senate_vote_with_no_document_has_no_issue():
    root = ET.fromstring(
        SENATE_XML.replace("<document_name>PN99</document_name>", "<document_name/>")
    )

    vote, _ = parse_senate(root, "https://example.test/vote7.xml", BIOGUIDE_BY_LIS)

    assert vote["issue"] is None


def test_required_child_names_the_missing_element():
    root = ET.fromstring("<vote><congress>119</congress></vote>")

    assert required_child(root, "congress").text == "119"
    with pytest.raises(ValueError, match="<vote> has no <session> element"):
        required_child(root, "session")


def test_required_text_refuses_an_empty_element():
    root = ET.fromstring("<vote><congress>119</congress><session/></vote>")

    assert required_text(root, "congress") == "119"
    with pytest.raises(ValueError, match="<session> in <vote> is empty"):
        required_text(root, "session")


def test_required_attr_names_the_missing_attribute():
    legislator = ET.fromstring('<legislator name-id="T000001">Example</legislator>')

    assert required_attr(legislator, "name-id") == "T000001"
    with pytest.raises(ValueError, match="<legislator> has no party attribute"):
        required_attr(legislator, "party")


@pytest.mark.parametrize(
    ("removed", "message"),
    [
        ("<action-date>25-Mar-2026</action-date>", "no <action-date> element"),
        ("<congress>119</congress>", "no <congress> element"),
        ("<rollcall-num>100</rollcall-num>", "no <rollcall-num> element"),
        (' name-id="T000001"', "no name-id attribute"),
    ],
)
def test_house_vote_missing_a_required_part_is_refused(removed, message):
    root = ET.fromstring(HOUSE_XML.replace(removed, ""))

    with pytest.raises(ValueError, match=message):
        parse_house(root, "https://example.test/roll100.xml")


def test_house_vote_with_no_metadata_is_refused():
    root = ET.fromstring("<rollcall-vote><vote-data/></rollcall-vote>")

    with pytest.raises(ValueError, match="no <vote-metadata> element"):
        parse_house(root, "https://example.test/roll100.xml")


def test_senate_vote_missing_a_required_part_is_refused():
    root = ET.fromstring(SENATE_XML.replace("<congress>119</congress>", ""))

    with pytest.raises(ValueError, match="no <congress> element"):
        parse_senate(root, "https://example.test/vote.xml", BIOGUIDE_BY_LIS)


def test_both_parsers_return_the_same_columns():
    house_vote, _ = parse_house(house(), "https://example.test/roll100.xml")
    senate_vote, _ = parse_senate(
        senate(), "https://example.test/vote7.xml", BIOGUIDE_BY_LIS
    )

    assert house_vote.keys() == senate_vote.keys()


def test_vote_from_another_session_is_refused():
    vote, _ = parse_house(house(), "https://example.test/roll100.xml")

    with pytest.raises(ValueError):
        check_belongs(vote, "house", 119, 1)


def test_saving_a_vote_twice_keeps_one_vote_and_one_position_per_member(conn):
    add_members(conn)
    vote, positions = parse_house(house(), "https://example.test/roll100.xml")

    save(conn, vote, positions)
    save(conn, vote, positions)

    assert count(conn, "votes") == 1
    assert count(conn, "vote_positions") == 2


def test_saving_a_corrected_vote_updates_the_position(conn):
    add_members(conn)
    vote, positions = parse_house(house(), "https://example.test/roll100.xml")
    save(conn, vote, positions)

    corrected = [positions[0] | {"position": "Nay"}, positions[1]]
    save(conn, vote, corrected)

    position = conn.execute(
        "SELECT position FROM vote_positions WHERE bioguide_id = 'T000001'"
    ).fetchone()[0]

    assert position == "Nay"


def test_position_for_an_unknown_member_is_refused(conn):
    vote, positions = parse_house(house(), "https://example.test/roll100.xml")

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        save(conn, vote, positions)


def test_deleting_a_vote_deletes_its_positions(conn):
    add_members(conn)
    vote, positions = parse_house(house(), "https://example.test/roll100.xml")
    save(conn, vote, positions)

    conn.execute("DELETE FROM votes")

    assert count(conn, "vote_positions") == 0


def test_member_with_a_vote_cannot_be_deleted(conn):
    add_members(conn)
    vote, positions = parse_house(house(), "https://example.test/roll100.xml")
    save(conn, vote, positions)

    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        conn.execute("DELETE FROM members WHERE bioguide_id = 'T000001'")


TWO_VOTES = {house_url(119, 2, 1): house(1), house_url(119, 2, 2): house(2)}
LIST_OF_TWO = {house_list_url(119, 2): house_list_html({1: "24-Mar", 2: "25-Mar"})}


def numbers(found) -> list[int]:
    """The roll numbers of the votes a loader yields."""
    return [vote["roll_number"] for vote, _ in found]


# Until 2026-12-30 a missing roll call came with HTTP 200, then with HTTP 500.
@pytest.mark.parametrize("missing", [500, 404, MISSING_XML, b"No such vote"])
def test_house_votes_end_with_the_clerks_list(clerk, missing):
    clerk(TWO_VOTES, LIST_OF_TWO, missing)

    assert numbers(house_votes(119, 2, 0, date(2026, 3, 27))) == [1, 2]


def test_house_votes_start_after_the_last_one_loaded(clerk):
    asked = clerk(TWO_VOTES, LIST_OF_TWO)

    assert numbers(house_votes(119, 2, 1, date(2026, 3, 27))) == [2]
    assert house_url(119, 2, 1) not in [url for url, _ in asked]


def test_house_with_nothing_new_asks_once_past_its_list(clerk):
    # That one request finds a vote the list has not caught up with. It is
    # never tried again, since normally there is no such vote.
    asked = clerk(TWO_VOTES, LIST_OF_TWO)

    assert numbers(house_votes(119, 2, 2, date(2026, 3, 27))) == []
    assert asked == [(house_list_url(119, 2), 4), (house_url(119, 2, 3), 1)]


def test_house_votes_missing_from_the_list_are_still_loaded(clerk, capsys):
    votes = TWO_VOTES | {house_url(119, 2, n): house(n) for n in (3, 4)}
    clerk(votes, LIST_OF_TWO)

    assert numbers(house_votes(119, 2, 0, date(2026, 3, 27))) == [1, 2, 3, 4]
    assert "House roll call 3 is up but not on the Clerk's list" in (
        capsys.readouterr().out
    )


def test_house_session_with_no_list_yet_has_no_votes(clerk):
    clerk({}, {})

    assert numbers(house_votes(120, 1, 0, date(2027, 1, 3))) == []


def test_house_votes_posted_before_the_years_first_list_are_loaded(clerk):
    clerk({house_url(119, 2, 1): house(1)}, {})

    assert numbers(house_votes(119, 2, 0, date(2026, 1, 6))) == [1]


def test_house_list_gone_for_a_session_with_votes_fails_the_run(clerk):
    clerk(TWO_VOTES, {})

    with pytest.raises(ValueError, match="evslegacy/2026/index.asp lists no votes"):
        list(house_votes(119, 2, 2, date(2026, 3, 27)))


def test_house_list_in_a_new_layout_fails_the_run(clerk):
    clerk(TWO_VOTES, {house_list_url(119, 2): b"<html><p>Votes</p></html>"})

    with pytest.raises(ValueError, match="evslegacy/2026/index.asp lists no votes"):
        list(house_votes(119, 2, 2, date(2026, 3, 27)))


def test_house_site_failing_on_a_listed_vote_fails_the_run(clerk):
    # Even on the day of the vote: this is an outage, not a late page.
    clerk({}, LIST_OF_TWO, missing=503)

    with pytest.raises(urllib.error.HTTPError):
        list(house_votes(119, 2, 0, date(2026, 3, 25)))


def test_house_list_dates_each_vote_in_its_session(clerk):
    # A session ends by January 3, so January 1 and 2 are in the year after
    # the one the list is filed under, and January 3 is in that year.
    days = {1: "03-Jan", 2: "31-Dec", 3: "02-Jan"}
    clerk({}, {house_list_url(119, 2): house_list_html(days)})

    assert house_list(119, 2) == {
        1: date(2026, 1, 3),
        2: date(2026, 12, 31),
        3: date(2027, 1, 2),
    }


def test_senate_votes_come_oldest_first_and_skip_those_already_loaded(
    monkeypatch, no_waiting
):
    documents = {senate_menu_url(119, 2): ET.fromstring(SENATE_MENU_XML)}
    documents |= {senate_url(119, 2, number): senate(number) for number in (1, 2, 3)}
    monkeypatch.setattr("ingest.votes.fetch_xml", fake_senate_fetch(documents))

    found = [
        vote["roll_number"]
        for vote, _ in senate_votes(
            119, 2, after=1, bioguide_by_lis=BIOGUIDE_BY_LIS, today=date(2026, 1, 9)
        )
    ]

    assert found == [2, 3]


# Roll call 2, held March 25, is on the list but not posted: still being posted
# through March 28, and stuck from March 29.
@pytest.mark.parametrize("missing", [500, MISSING_XML])
@pytest.mark.parametrize("today", [date(2026, 3, 25), date(2026, 3, 28)])
def test_house_vote_on_the_list_not_posted_yet_ends_the_run_quietly(
    clerk, capsys, today, missing
):
    clerk({house_url(119, 2, 1): house(1)}, LIST_OF_TWO, missing)

    assert numbers(house_votes(119, 2, 0, today)) == [1]
    assert "House roll call 2, held 2026-03-25, is not posted yet" in (
        capsys.readouterr().out
    )


def test_house_vote_on_the_list_still_not_posted_fails_the_run(clerk):
    clerk({house_url(119, 2, 1): house(1)}, LIST_OF_TWO)

    with pytest.raises(
        VoteNotPosted, match="House roll call 2, held 2026-03-25, is still not posted"
    ):
        list(house_votes(119, 2, 0, date(2026, 3, 29)))


def test_house_vote_older_than_the_list_shows_is_dated_by_the_next_one(clerk):
    # The list shows only the latest votes; roll call 1 was held by March 24.
    days = {2: "24-Mar", 3: "25-Mar"}
    clerk({}, {house_list_url(119, 2): house_list_html(days)})

    with pytest.raises(VoteNotPosted, match="House roll call 1, held 2026-03-24"):
        list(house_votes(119, 2, 0, date(2026, 3, 28)))


# Vote 3, held January 7, is on the list but not posted: still being posted
# through January 10, and stuck from January 11.
@pytest.mark.parametrize("today", [date(2026, 1, 7), date(2026, 1, 10)])
def test_senate_vote_on_the_list_not_posted_yet_ends_the_run_quietly(
    monkeypatch, no_waiting, capsys, today
):
    documents = {senate_menu_url(119, 2): ET.fromstring(SENATE_MENU_XML)}
    documents |= {senate_url(119, 2, number): senate(number) for number in (1, 2)}
    monkeypatch.setattr("ingest.votes.fetch_xml", fake_senate_fetch(documents))

    found = [
        vote["roll_number"]
        for vote, _ in senate_votes(119, 2, 0, BIOGUIDE_BY_LIS, today)
    ]

    assert found == [1, 2]
    assert "Senate vote 3, held 2026-01-07, is not posted yet" in (
        capsys.readouterr().out
    )


def test_senate_vote_on_the_list_still_not_posted_fails_the_run(
    monkeypatch, no_waiting
):
    documents = {senate_menu_url(119, 2): ET.fromstring(SENATE_MENU_XML)}
    documents |= {senate_url(119, 2, number): senate(number) for number in (1, 2)}
    monkeypatch.setattr("ingest.votes.fetch_xml", fake_senate_fetch(documents))

    with pytest.raises(
        VoteNotPosted, match="Senate vote 3, held 2026-01-07, is still not posted"
    ):
        list(senate_votes(119, 2, 0, BIOGUIDE_BY_LIS, date(2026, 1, 11)))


def test_senate_list_running_into_the_next_january_dates_those_votes_then(
    monkeypatch, no_waiting, capsys
):
    # Like January 1, 2021, when the 116th Congress voted two days before
    # its end: the list is still filed under the year the session began.
    menu = (
        SENATE_MENU_XML.replace("07-Jan", "02-Jan")
        .replace("05-Jan", "30-Dec")
        .replace("06-Jan", "31-Dec")
    )
    documents = {senate_menu_url(119, 2): ET.fromstring(menu)}
    documents |= {senate_url(119, 2, number): senate(number) for number in (1, 2)}
    monkeypatch.setattr("ingest.votes.fetch_xml", fake_senate_fetch(documents))

    found = [
        vote["roll_number"]
        for vote, _ in senate_votes(119, 2, 0, BIOGUIDE_BY_LIS, date(2027, 1, 3))
    ]

    assert found == [1, 2]
    assert "held 2027-01-02, is not posted yet" in capsys.readouterr().out


def test_load_saves_new_votes_and_a_second_run_finds_none(committing_conn, clerk):
    add_members(committing_conn)
    clerk(TWO_VOTES, LIST_OF_TWO)

    first = load(committing_conn, "house", 119, 2)
    second = load(committing_conn, "house", 119, 2)

    assert (first, second) == (2, 0)
    assert count(committing_conn, "votes") == 2


def test_saved_vote_carries_its_category(conn):
    add_members(conn)
    vote, positions = parse_house(house(), "https://example.test/roll100.xml")

    save(conn, vote, positions)

    assert conn.execute("SELECT category FROM votes").fetchone()[0] == "legislation"


def test_saved_vote_carries_its_bill(conn):
    add_members(conn)
    vote, positions = parse_house(house(), "https://example.test/roll100.xml")

    save(conn, vote, positions)

    bill = conn.execute("SELECT bill_type, bill_number FROM votes").fetchone()
    assert bill == ("hr", 9999)


def test_saved_nomination_names_no_bill(conn):
    add_members(conn)
    vote, positions = parse_senate(
        senate(), "https://example.test/vote7.xml", BIOGUIDE_BY_LIS
    )

    save(conn, vote, positions)

    bill = conn.execute("SELECT bill_type, bill_number FROM votes").fetchone()
    assert bill == (None, None)


def test_bill_type_without_a_number_is_refused(conn):
    add_members(conn)
    vote, positions = parse_house(house(), "https://example.test/roll100.xml")
    save(conn, vote, positions)

    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE votes SET bill_number = NULL")


def test_recategorize_fills_in_a_missing_bill(committing_conn):
    add_members(committing_conn)
    vote, positions = parse_house(house(), "https://example.test/roll100.xml")
    save(committing_conn, vote, positions)
    committing_conn.execute("UPDATE votes SET bill_type = NULL, bill_number = NULL")

    changed, _ = recategorize(committing_conn)

    bill = committing_conn.execute(
        "SELECT bill_type, bill_number FROM votes"
    ).fetchone()
    assert changed == 1
    assert bill == ("hr", 9999)


def test_category_outside_the_three_is_refused(conn):
    add_members(conn)
    vote, positions = parse_house(house(), "https://example.test/roll100.xml")
    save(conn, vote, positions)

    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE votes SET category = 'important'")


def test_recategorize_corrects_a_stale_category_and_reports_no_unknowns(
    committing_conn,
):
    add_members(committing_conn)
    vote, positions = parse_house(house(), "https://example.test/roll100.xml")
    save(committing_conn, vote, positions)
    committing_conn.execute("UPDATE votes SET category = 'procedural'")

    changed, unknown = recategorize(committing_conn)

    assert (changed, unknown) == (1, [])
    assert (
        committing_conn.execute("SELECT category FROM votes").fetchone()[0]
        == "legislation"
    )


def test_recategorize_reports_a_question_with_no_rule(committing_conn):
    add_members(committing_conn)
    root = ET.fromstring(HOUSE_XML.replace("On Passage", "On Something New"))
    vote, positions = parse_house(root, "https://example.test/roll100.xml")
    save(committing_conn, vote, positions)

    changed, unknown = recategorize(committing_conn)

    assert changed == 0
    assert [v["question"] for v in unknown] == ["On Something New"]


def test_load_stops_at_the_limit(committing_conn, clerk):
    add_members(committing_conn)
    clerk(TWO_VOTES, LIST_OF_TWO)

    loaded = load(committing_conn, "house", 119, 2, limit=1)

    assert loaded == 1


def test_load_reads_senate_votes_from_the_session_list(
    committing_conn, monkeypatch, no_waiting
):
    add_members(committing_conn)
    documents = {senate_menu_url(119, 2): ET.fromstring(SENATE_MENU_XML)}
    documents |= {senate_url(119, 2, number): senate(number) for number in (1, 2, 3)}
    monkeypatch.setattr("ingest.votes.fetch_xml", fake_senate_fetch(documents))

    loaded = load(committing_conn, "senate", 119, 2)

    recorded = last_run(committing_conn)
    assert loaded == 3
    assert count(committing_conn, "vote_positions") == 6
    assert (recorded["job"], recorded["status"]) == ("votes-senate", "succeeded")
    assert recorded["rows_loaded"] == 3


def test_load_reports_a_question_wording_with_no_rule(committing_conn, clerk, capsys):
    add_members(committing_conn)
    unfamiliar = ET.fromstring(
        HOUSE_XML.replace("<rollcall-num>100<", "<rollcall-num>1<").replace(
            "On Passage", "On Something New"
        )
    )
    clerk(
        {house_url(119, 2, 1): unfamiliar},
        {house_list_url(119, 2): house_list_html({1: "25-Mar"})},
    )

    load(committing_conn, "house", 119, 2)

    vote_line, wording_line = capsys.readouterr().out.splitlines()
    assert vote_line.startswith("House roll call 1: ")
    assert vote_line.endswith(" members' votes")
    # Indented under the vote it belongs to.
    assert wording_line.startswith("  new question wording")
    assert "On Something New" in wording_line


def test_addresses_follow_the_congress_and_session():
    assert house_url(119, 2, 7) == "https://clerk.house.gov/evs/2026/roll007.xml"
    assert house_url(120, 1, 7) == "https://clerk.house.gov/evs/2027/roll007.xml"
    assert house_list_url(120, 1) == "https://clerk.house.gov/evslegacy/2027/index.asp"
    assert senate_url(120, 1, 7).endswith("/vote1201/vote_120_1_00007.xml")
    assert senate_menu_url(120, 1).endswith("/vote_menu_120_1.xml")


def test_senate_session_with_no_list_yet_has_no_votes(monkeypatch, no_waiting):
    def not_published(url):
        raise NotPublished(url)

    monkeypatch.setattr("ingest.votes.fetch_xml", not_published)

    found = senate_votes(120, 1, 0, BIOGUIDE_BY_LIS, date(2027, 1, 3))

    assert list(found) == []


# On 2027-01-02 both chambers' addresses for the 120th's first session were
# already up, and still showed the 119th's second.


def test_house_list_still_showing_the_last_session_has_no_votes(clerk, capsys):
    last_session = house_list_html({382: "21-Dec", 383: "21-Dec"})
    asked = clerk({}, {house_list_url(120, 1): last_session})

    assert numbers(house_votes(120, 1, 0, date(2027, 1, 3))) == []
    assert asked == [(house_list_url(120, 1), 4), (house_url(120, 1, 1), 1)]
    assert (
        "https://clerk.house.gov/evslegacy/2027/index.asp shows Congress 119,"
        " session 2, not Congress 120, session 1"
    ) in capsys.readouterr().out


@pytest.mark.parametrize("after", [0, 1])
def test_house_votes_load_while_the_list_still_shows_the_last_session(clerk, after):
    # The next night too: the votes do not wait for the Clerk's list to move.
    votes = {house_url(120, 1, n): house(n) for n in (1, 2)}
    clerk(votes, {house_list_url(120, 1): house_list_html({383: "21-Dec"})})

    found = numbers(house_votes(120, 1, after, date(2027, 1, 4)))

    assert found == [1, 2][after:]


def test_house_list_that_does_not_name_its_session_is_still_read(clerk):
    clerk(TWO_VOTES, {house_list_url(119, 2): house_list_html({2: "25-Mar"}, "Votes")})

    assert numbers(house_votes(119, 2, 0, date(2026, 3, 27))) == [1, 2]


def test_senate_list_still_showing_the_last_session_has_no_votes(
    monkeypatch, no_waiting, capsys
):
    documents = {senate_menu_url(120, 1): ET.fromstring(SENATE_MENU_XML)}
    monkeypatch.setattr("ingest.votes.fetch_xml", fake_senate_fetch(documents))

    found = senate_votes(120, 1, 0, BIOGUIDE_BY_LIS, date(2027, 1, 12))

    assert list(found) == []
    assert (
        "vote_menu_120_1.xml shows Congress 119, session 2, not Congress 120, session 1"
    ) in capsys.readouterr().out


def test_senate_list_of_another_session_fails_once_the_session_has_votes(
    monkeypatch, no_waiting
):
    # Unlike the House's, no Senate vote is found without the list.
    documents = {senate_menu_url(120, 1): ET.fromstring(SENATE_MENU_XML)}
    monkeypatch.setattr("ingest.votes.fetch_xml", fake_senate_fetch(documents))

    with pytest.raises(OtherSession, match="vote_menu_120_1.xml shows Congress 119"):
        list(senate_votes(120, 1, 4, BIOGUIDE_BY_LIS, date(2027, 1, 12)))


def test_load_current_checks_the_earlier_session_too(committing_conn, clerk):
    add_members(committing_conn)
    first_of_the_120th = ET.fromstring(
        HOUSE_XML.replace("<congress>119<", "<congress>120<")
        .replace("<session>2nd<", "<session>1st<")
        .replace("<rollcall-num>100<", "<rollcall-num>1<")
    )
    clerk(
        {house_url(119, 2, 1): house(1), house_url(120, 1, 1): first_of_the_120th},
        {
            house_list_url(119, 2): house_list_html({1: "25-Mar"}),
            house_list_url(120, 1): house_list_html({1: "05-Jan"}, SESSION_120_1),
        },
    )

    loaded = load_current(committing_conn, "house", date(2027, 1, 5))

    stored = committing_conn.execute(
        "SELECT congress, session FROM votes ORDER BY congress"
    ).fetchall()
    assert loaded == 2
    assert stored == [(119, 2), (120, 1)]
