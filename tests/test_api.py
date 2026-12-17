"""Tests for the API. The geocoder is replaced, so no test calls the Census."""

from datetime import date
from typing import Any, cast
from unittest.mock import ANY

import pytest
from fastapi.testclient import TestClient
from helpers import (
    REP_13,
    SENATOR_A,
    SENATOR_B,
    action,
    add,
    add_bill,
    add_generated,
    add_illinois_state_officials,
    add_members,
    add_vote,
    lend,
    summary,
)
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.geocoder import GeocoderUnavailable
from app.main import app, get_borrow, get_conn
from app.ratelimit import LOOKUP_LIMIT

CAPITOL = (-89.6548, 39.7984)
MID_ATLANTIC = (-40.0, 35.0)
ADDRESS = {
    "street": "401 S 2nd St",
    "city": "Springfield",
    "state": "IL",
    "zip_code": "62701",
}


def seated(row):
    """Give a made-up official a term that is still running whenever the tests run."""
    return row | {"term_end": date(2099, 1, 3)}


@pytest.fixture
def client(conn):
    """An API client whose requests use the test database."""
    app.dependency_overrides[get_conn] = lambda: conn
    app.dependency_overrides[get_borrow] = lambda: lend(conn)
    yield TestClient(app)
    app.dependency_overrides.clear()


def geocode_to(monkeypatch, point):
    """Make the API's geocoder return a fixed point (or None) for any address."""
    monkeypatch.setattr("app.main.geocode", lambda address: point)


@pytest.mark.parametrize("path", ["/", "/health"])
def test_head_is_answered_like_get_without_a_body(client, path):
    # Render probes with HEAD when a deploy starts, as do uptime monitors.
    response = client.head(path)

    assert response.status_code == 200
    assert response.content == b""


def test_health_reports_ok(client):
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_lookup_returns_the_district_senators_and_representative(
    client, conn, monkeypatch
):
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    geocode_to(monkeypatch, CAPITOL)

    response = client.post("/lookup", json=ADDRESS)
    body = response.json()

    assert response.status_code == 200
    assert body["district"] == {
        "state_fips": "17",
        "code": "13",
        "name": "Congressional District 13",
    }
    assert [s["name"] for s in body["senators"]] == ["Alex Senator", "Blake Senator"]
    assert body["representative"]["name"] == "Casey Rep"


def test_lookup_also_returns_the_state_districts(client, conn, monkeypatch):
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    geocode_to(monkeypatch, CAPITOL)

    body = client.post("/lookup", json=ADDRESS).json()

    assert body["state_districts"] == [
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


def test_lookup_also_returns_the_state_officials(client, conn, monkeypatch):
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    add_illinois_state_officials(conn)
    geocode_to(monkeypatch, CAPITOL)

    body = client.post("/lookup", json=ADDRESS).json()

    legislature = body["state_officials"]["legislature"]
    assert [o["name"] for o in legislature] == ["Frankie Senator", "Gale Rep"]
    assert legislature[0] == {
        "person_id": ANY,  # the Open States or curated id
        "category": "legislature",
        "title": "State Senator",
        "ballot": "party-nominated",
        "name": "Frankie Senator",
        "party": "Democrat",
        "seat_label": None,
        "photo_path": None,
        "photo_whole": False,
        "vacant": False,
        "updating": False,
    }
    assert [o["name"] for o in body["state_officials"]["statewide"]] == [
        "Harper Governor"
    ]


def test_lookup_gives_null_state_officials_for_a_state_not_loaded_yet(
    client, conn, monkeypatch
):
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    geocode_to(monkeypatch, CAPITOL)

    body = client.post("/lookup", json=ADDRESS).json()

    assert body["state_officials"] is None


def test_lookups_past_the_limit_get_429_and_never_reach_the_census(
    client, conn, monkeypatch
):
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    asked = []
    monkeypatch.setattr("app.main.geocode", lambda address: asked.append(1) or CAPITOL)

    for _ in range(LOOKUP_LIMIT):
        assert client.post("/lookup", json=ADDRESS).status_code == 200
    refused = client.post("/lookup", json=ADDRESS)

    assert refused.status_code == 429
    assert 1 <= int(refused.headers["Retry-After"]) <= 60
    assert "Too many lookups" in refused.json()["detail"]
    assert len(asked) == LOOKUP_LIMIT


def test_faking_forwarded_for_does_not_dodge_the_limit(client, conn, monkeypatch):
    # The live spoof test on Render: a different fake X-Forwarded-For on each
    # lookup used to count each as a new visitor. The app is wrapped the way
    # the start command runs it (--proxy-headers --forwarded-allow-ips "*"),
    # which rewrites the client address from X-Forwarded-For's first entry.
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    geocode_to(monkeypatch, CAPITOL)
    # Both are standard ASGI apps; Starlette and uvicorn just type ASGI
    # differently, so the type checker is told they fit.
    proxied = ProxyHeadersMiddleware(cast(Any, app), trusted_hosts="*")
    behind_render = TestClient(cast(Any, proxied))

    codes = [
        behind_render.post(
            "/lookup",
            json=ADDRESS,
            headers={
                "CF-Connecting-IP": "8.8.4.4",
                "X-Forwarded-For": f"203.0.113.{n}",
            },
        ).status_code
        for n in range(LOOKUP_LIMIT + 1)
    ]

    assert codes[-1] == 429


def test_each_real_visitor_gets_their_own_limit(client, conn, monkeypatch):
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    geocode_to(monkeypatch, CAPITOL)
    for _ in range(LOOKUP_LIMIT):
        client.post("/lookup", json=ADDRESS, headers={"CF-Connecting-IP": "8.8.4.4"})

    assert (
        client.post(
            "/lookup", json=ADDRESS, headers={"CF-Connecting-IP": "8.8.4.4"}
        ).status_code
        == 429
    )
    assert (
        client.post(
            "/lookup", json=ADDRESS, headers={"CF-Connecting-IP": "1.1.1.1"}
        ).status_code
        == 200
    )


def test_an_invalid_address_is_not_counted_as_a_lookup(client):
    for _ in range(LOOKUP_LIMIT + 2):
        assert client.post("/lookup", json={"street": ""}).status_code == 422


def test_lookup_reports_a_vacant_seat_as_no_representative(client, conn, monkeypatch):
    add(conn, seated(SENATOR_A), seated(SENATOR_B))
    geocode_to(monkeypatch, CAPITOL)

    response = client.post("/lookup", json=ADDRESS)
    body = response.json()

    assert response.status_code == 200
    assert len(body["senators"]) == 2
    assert body["representative"] is None
    assert body["updating"] == {"senators": 0, "representative": False}


def test_address_the_geocoder_cannot_match_is_404(client, monkeypatch):
    geocode_to(monkeypatch, None)

    response = client.post("/lookup", json=ADDRESS)

    assert response.status_code == 404


def test_point_outside_every_district_is_404(client, monkeypatch):
    geocode_to(monkeypatch, MID_ATLANTIC)

    response = client.post("/lookup", json=ADDRESS)

    assert response.status_code == 404


def test_geocoder_outage_is_503(client, monkeypatch):
    def unavailable(address):
        raise GeocoderUnavailable("ConnectTimeout")

    monkeypatch.setattr("app.main.geocode", unavailable)

    response = client.post("/lookup", json=ADDRESS)

    assert response.status_code == 503


def test_street_that_is_too_short_is_rejected(client):
    response = client.post("/lookup", json={"street": "x", "zip_code": "62701"})

    assert response.status_code == 422


def test_street_with_no_zip_code_or_city_and_state_is_rejected(client):
    response = client.post("/lookup", json={"street": "401 S 2nd St"})

    assert response.status_code == 422


def test_street_and_zip_code_alone_are_accepted(client, conn, monkeypatch):
    add(conn, seated(SENATOR_A))
    geocode_to(monkeypatch, CAPITOL)

    response = client.post(
        "/lookup", json={"street": "401 S 2nd St", "zip_code": "62701"}
    )

    assert response.status_code == 200


def test_address_cannot_be_sent_in_the_url(client):
    response = client.get("/lookup", params=ADDRESS)

    assert response.status_code == 405


def test_member_votes_returns_the_member_and_their_final_votes(client, conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={"T000001": "Yea"})
    add_vote(
        conn, 2, day=6, positions={"T000001": "Nay"}, question="On Motion to Recommit"
    )

    response = client.get("/members/T000001/votes")
    body = response.json()

    assert response.status_code == 200
    assert body["member"] == {"bioguide_id": "T000001", "name": "Pat Example"}
    assert [
        (v["roll_number"], v["position"], v["category"]) for v in body["votes"]
    ] == [(1, "Yea", "legislation")]


def test_member_votes_gives_the_time_with_its_offset(client, conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={"T000001": "Yea"})

    body = client.get("/members/T000001/votes").json()

    assert body["votes"][0]["voted_at"] in (
        "2026-01-05T12:00:00Z",
        "2026-01-05T12:00:00+00:00",
    )


def test_show_all_adds_procedural_votes(client, conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={"T000001": "Yea"})
    add_vote(
        conn, 2, day=6, positions={"T000001": "Nay"}, question="On Motion to Recommit"
    )

    body = client.get("/members/T000001/votes", params={"show": "all"}).json()

    assert [v["roll_number"] for v in body["votes"]] == [2, 1]


def test_limit_caps_the_number_of_votes(client, conn):
    add_members(conn)
    for roll_number in (1, 2, 3):
        add_vote(conn, roll_number, day=roll_number, positions={"T000001": "Yea"})

    body = client.get("/members/T000001/votes", params={"limit": 2}).json()

    assert [v["roll_number"] for v in body["votes"]] == [3, 2]


def test_member_with_no_votes_gets_an_empty_list(client, conn):
    add_members(conn)

    response = client.get("/members/T000001/votes")

    assert response.status_code == 200
    assert response.json()["votes"] == []


def test_unknown_member_is_404(client):
    response = client.get("/members/Z999999/votes")

    assert response.status_code == 404


def test_member_votes_carry_the_bill_each_one_is_about(client, conn):
    add_members(conn)
    add_bill(conn)
    add_vote(conn, 1, day=5, positions={"T000001": "Yea"})

    body = client.get("/members/T000001/votes").json()

    assert body["votes"][0]["bill"] == {
        "congress": 119,
        "bill_type": "hr",
        "bill_number": 9999,
        "title": "Example Act",
        "policy_area": "Energy",
        "source_url": "https://example.test/bill/9999",
    }


def test_bill_returns_the_bill_and_its_summaries_newest_stage_first(client, conn):
    add_members(conn)
    add_bill(
        conn,
        summaries=[
            summary("00", date(2025, 1, 15), "Introduced in House", "As introduced."),
            summary("49", date(2025, 5, 9), "Public Law", "As enacted."),
        ],
    )

    response = client.get("/bills/119/hr/9999")

    assert response.status_code == 200
    assert response.json() == {
        "congress": 119,
        "bill_type": "hr",
        "bill_number": 9999,
        "title": "Example Act",
        "policy_area": "Energy",
        "sponsor_bioguide_id": "T000001",
        "sponsor_name": "Pat Example",
        "introduced_on": "2025-01-15",
        "latest_action_on": "2025-05-09",
        "latest_action": "Became Public Law.",
        "source_url": "https://example.test/bill/9999",
        "summaries": [
            {
                "version_code": "49",
                "action_on": "2025-05-09",
                "action_desc": "Public Law",
                "summary_text": "As enacted.",
            },
            {
                "version_code": "00",
                "action_on": "2025-01-15",
                "action_desc": "Introduced in House",
                "summary_text": "As introduced.",
            },
        ],
        "actions": [{"acted_on": "2025-01-15", "action_text": "Introduced in House"}],
    }


def test_bill_sends_its_major_steps_with_only_their_day_and_words(client, conn):
    add_members(conn)
    add_bill(
        conn,
        actions=[
            action(0, date(2025, 1, 15), "Introduced in House", code="1000"),
            action(1, date(2025, 3, 2), "Passed House by voice vote.", source="House"),
            action(2, date(2025, 3, 2), "Passed/agreed to in House: By voice vote."),
        ],
    )

    body = client.get("/bills/119/hr/9999").json()

    assert body["actions"] == [
        {"acted_on": "2025-01-15", "action_text": "Introduced in House"},
        {
            "acted_on": "2025-03-02",
            "action_text": "Passed/agreed to in House: By voice vote.",
        },
    ]


def test_bill_with_no_official_summary_has_an_empty_list(client, conn):
    add_members(conn)
    add_bill(conn)

    response = client.get("/bills/119/hr/9999")

    assert response.status_code == 200
    assert response.json()["summaries"] == []


def test_bill_does_not_send_the_generated_summary_yet(client, conn):
    # The bill tile shows an approved generated summary; the API is left as it
    # was until it is decided how the API should label one.
    add_members(conn)
    add_bill(
        conn,
        summaries=[summary("00", date(2025, 1, 15), "Introduced in House", "CRS.")],
    )
    add_generated(conn, "Plain words")

    body = client.get("/bills/119/hr/9999").json()

    assert "generated" not in body
    assert "Plain words" not in str(body)


def test_bill_never_sends_the_original_html_even_if_the_query_returns_it(
    client, conn, monkeypatch
):
    # The response's declared shape is the last guard. Here the lookup is
    # made to hand over the stored HTML and the database's own id, as a
    # careless change to the query might, and neither may be sent.
    add_members(conn)
    add_bill(conn)
    leaky = {
        "id": 1,
        "congress": 119,
        "bill_type": "hr",
        "bill_number": 9999,
        "title": "Example Act",
        "policy_area": None,
        "sponsor_bioguide_id": "T000001",
        "sponsor_name": "Pat Example",
        "introduced_on": date(2025, 1, 15),
        "latest_action_on": None,
        "latest_action": None,
        "source_url": "https://example.test/bill/9999",
        "summary_html_source": "<p>Top level.</p>",
        "summaries": [
            summary("49", date(2025, 5, 9), "Public Law", "As enacted.")
            | {"bill_id": 1}
        ],
        "actions": [action(0, date(2025, 1, 15), "Introduced") | {"bill_id": 1}],
    }
    monkeypatch.setattr("app.main.find_bill", lambda *args: leaky)

    response = client.get("/bills/119/hr/9999")

    assert set(response.json()["actions"][0]) == {"acted_on", "action_text"}

    assert response.status_code == 200
    assert "summary_html_source" not in response.text
    assert "<p>" not in response.text
    assert set(response.json()["summaries"][0]) == {
        "version_code",
        "action_on",
        "action_desc",
        "summary_text",
    }
    assert "id" not in response.json()


def test_unknown_bill_is_404(client):
    response = client.get("/bills/119/hr/1")

    assert response.status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "/members/not-an-id/votes",
        "/members/T000001/votes?limit=0",
        "/members/T000001/votes?limit=101",
        "/members/T000001/votes?show=some",
        "/bills/119/bill/1",
        "/bills/119/HR/1",
        "/bills/0/hr/1",
        "/bills/119/hr/0",
        "/bills/119/hr/one",
    ],
)
def test_malformed_requests_are_rejected(client, path):
    response = client.get(path)

    assert response.status_code == 422
