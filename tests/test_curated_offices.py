"""Tests for the loader of state offices from the state-officeholders repository.

No test here touches the network: archives are built in memory, and the
download functions are tested with read_url replaced.
"""

import io
import tarfile
import urllib.request

import pytest
from helpers import last_run

from ingest import curated_offices
from ingest.fetch import Download
from ingest.user_agent import USER_AGENT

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
    partisan: true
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
    partisan: true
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
    partisan: true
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
    started_on: 2023-01-09
    term_ends_on: 2027-01-11
    sources:
      - https://example.gov/comptroller
"""
JUSTICE_HOLDER = """\
  - id: 6fa459ea-ee8a-3ca4-894e-db77e160355e
    office: supreme-court
    district: "2"
    name: Blake Justice
    party: Republican
    started_on: 2020-12-07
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
    partisan: true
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
        SELECT person_id::text, district_code, name, next_election_kind, source
        FROM state_officials ORDER BY name
        """,
    )
    assert holders == [
        (COMPTROLLER_ID, None, "Alex Comptroller", None, "curated"),
        (JUSTICE_ID, "2", "Blake Justice", "retention", "curated"),
    ]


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
            (person_id, office_id, name, party, started_on, source, source_urls)
        SELECT gen_random_uuid(), id, 'Casey Governor', 'Democratic', '2027-01-11',
               'openstates', '{https://example.gov/governor}'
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


# Downloading


def test_the_latest_commit_comes_from_githubs_api(monkeypatch):
    asked = []

    def fake_read_url(request, timeout, max_bytes=None):
        asked.append(request)
        return Download(request.full_url, f'{{"sha": "{SHA}"}}'.encode())

    monkeypatch.setattr(curated_offices, "read_url", fake_read_url)

    assert curated_offices.latest_commit() == SHA
    assert asked[0].full_url == curated_offices.COMMIT_URL
    assert asked[0].get_header("User-agent") == USER_AGENT


def test_the_archive_is_downloaded_for_that_exact_commit(monkeypatch):
    asked = []
    body = archive({"data/il.yaml": ILLINOIS})

    def fake_read_url(request, timeout, max_bytes=None):
        asked.append(request)
        return Download(request.full_url, body)

    monkeypatch.setattr(curated_offices, "read_url", fake_read_url)
    monkeypatch.setattr(curated_offices, "sleep", lambda seconds: None)

    assert curated_offices.download(SHA) == body
    assert asked[0].full_url.endswith(f"/tar.gz/{SHA}")


def test_a_web_page_instead_of_an_archive_is_refused(monkeypatch):
    def refused(request, timeout, max_bytes=None):
        return Download(request.full_url, b"<html>Request Rejected</html>")

    monkeypatch.setattr(curated_offices, "read_url", refused)
    monkeypatch.setattr(curated_offices, "sleep", lambda seconds: None)

    with pytest.raises(curated_offices.NotAnArchive):
        curated_offices.download(SHA)


def test_a_commit_that_is_not_a_full_sha_is_refused(monkeypatch):
    def odd_answer(request, timeout, max_bytes=None):
        return Download(request.full_url, b'{"sha": "main"}')

    monkeypatch.setattr(curated_offices, "read_url", odd_answer)

    with pytest.raises(ValueError, match="not a commit"):
        curated_offices.latest_commit()


def test_github_requests_carry_our_user_agent_and_ask_for_json():
    request = curated_offices.github_request(curated_offices.COMMIT_URL)

    assert isinstance(request, urllib.request.Request)
    assert request.get_header("User-agent") == USER_AGENT
    assert request.get_header("Accept") == "application/vnd.github+json"
