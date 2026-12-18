"""Tests for the web app's connection pool: opened at startup, lent per request, closed at shutdown."""

import threading

import pytest
from fastapi.testclient import TestClient

from app.deps import POOL_MAX_SIZE, STATEMENT_TIMEOUT_SECONDS
from app.geocoder import GeocoderUnavailable
from app.main import app
from ingest.db import conninfo

CAPITOL = (-89.6548, 39.7984)
# Open ocean: the Census can place it, but no district contains it.
MID_ATLANTIC = (-40.0, 35.0)
ADDRESS = {
    "street": "401 S 2nd St",
    "city": "Springfield",
    "state": "IL",
    "zip_code": "62701",
}
# Twice what the pool holds: before the fix, half of these lookups could not
# even reach the Census, because the other half held every connection.
SLOW_LOOKUPS = POOL_MAX_SIZE * 2
# How long a test waits for a step before calling it stuck. Each step takes
# well under a second when the code is right.
STUCK_SECONDS = 5


def test_the_pool_opens_at_startup_and_closes_at_shutdown(database):
    # Used in a with block, TestClient runs the app's lifespan, as uvicorn does.
    with TestClient(app) as client:
        pool = app.state.pool
        assert not pool.closed
        assert client.get("/health").json() == {"status": "ok"}

    assert pool.closed


def test_the_pool_connects_to_the_database_set_when_the_app_starts(database):
    # The tests point POSTGRES_DB at the test database after the app's code
    # is imported, so the pool must read the settings at startup, not import.
    with TestClient(app), app.state.pool.connection() as conn:
        name = conn.execute("SELECT current_database()").fetchone()[0]

    assert name == "dopolitics_test"
    assert "dbname=dopolitics_test" in conninfo()


def test_more_requests_than_the_pool_holds_all_succeed(database):
    # Each request gives its connection back, so the pool never runs dry.
    with TestClient(app) as client:
        for _ in range(POOL_MAX_SIZE * 3):
            assert client.get("/health").status_code == 200

        assert app.state.pool.get_stats()["pool_size"] <= POOL_MAX_SIZE


def test_a_failed_request_gives_its_connection_back(database, monkeypatch):
    # A route that raises must still return its connection, rolled back, so
    # one error can't leak connections until the pool is empty.
    def broken_lookup(conn, bioguide_id):
        conn.execute("SELECT 1")
        raise RuntimeError("something went wrong mid-request")

    monkeypatch.setattr("app.main.find_member", broken_lookup)

    with TestClient(app, raise_server_exceptions=False) as client:
        for _ in range(POOL_MAX_SIZE + 2):
            response = client.get("/members/T000001/votes")
            assert response.status_code == 500

        assert client.get("/health").status_code == 200


def test_every_pooled_connection_has_a_time_limit(database):
    # A query that runs past the limit is cancelled, so one slow query can't
    # hold a connection, and a visitor waiting, without end.
    with TestClient(app), app.state.pool.connection() as conn:
        limit = conn.execute("SHOW statement_timeout").fetchone()[0]

    assert limit == f"{STATEMENT_TIMEOUT_SECONDS}s"


@pytest.mark.parametrize(
    ("path", "module", "send"),
    [
        ("/lookup", "app.main", "json"),
        ("/tiles/officials", "app.pages", "data"),
    ],
)
def test_lookups_waiting_on_the_census_hold_no_connection(
    conn, monkeypatch, path, module, send
):
    # A lookup asks the Census first and borrows a connection only after the
    # answer, so a slow Census leaves the pool free for everyone else.
    # (conn is unused here; it deletes the lookup counts these requests commit.)
    reached_census = threading.Semaphore(0)
    census_answers = threading.Event()

    def slow_geocode(address):
        reached_census.release()
        census_answers.wait(timeout=STUCK_SECONDS * 2)
        return CAPITOL

    monkeypatch.setattr(f"{module}.geocode", slow_geocode)
    # The rate limiter would stop this many lookups from one visitor.
    monkeypatch.setattr(f"{module}.lookup_wait", lambda request: None)

    with TestClient(app) as client:
        statuses = []

        def look_up():
            # The API takes JSON and the page takes a form.
            if send == "json":
                response = client.post(path, json=ADDRESS)
            else:
                response = client.post(path, data=ADDRESS)
            statuses.append(response.status_code)

        lookups = [threading.Thread(target=look_up) for _ in range(SLOW_LOOKUPS)]
        for thread in lookups:
            thread.start()
        try:
            for _ in range(SLOW_LOOKUPS):
                assert reached_census.acquire(timeout=STUCK_SECONDS), (
                    "a lookup never reached the Census"
                )

            # Every lookup is now waiting on the Census. /health runs in its
            # own thread, so a test that fails says so instead of hanging.
            health = []
            checker = threading.Thread(
                target=lambda: health.append(client.get("/health").status_code)
            )
            checker.start()
            checker.join(timeout=STUCK_SECONDS)
            assert health == [200], "/health had to wait for a connection"
        finally:
            census_answers.set()
            for thread in lookups:
                thread.join()

    assert statuses == [200] * SLOW_LOOKUPS


def census_down(address):
    raise GeocoderUnavailable("ConnectTimeout")


@pytest.mark.parametrize(
    ("answer", "status", "outcome"),
    [
        (lambda address: None, 404, "not_found"),
        (lambda address: MID_ATLANTIC, 404, "no_district"),
        (census_down, 503, "unavailable"),
    ],
)
def test_a_lookup_that_fails_still_saves_its_count(
    conn, monkeypatch, answer, status, outcome
):
    # Through the real pool: each count is committed when its with block
    # ends, before the error is raised, so the error can't roll it back.
    monkeypatch.setattr("app.main.geocode", answer)

    with TestClient(app) as client:
        assert client.post("/lookup", json=ADDRESS).status_code == status

    # conn is a separate connection, so it sees only what was committed.
    saved = conn.execute("SELECT outcome, lookups FROM lookup_counts").fetchall()
    assert saved == [(outcome, 1)]


def test_pooled_connections_never_prepare_statements(database):
    # psycopg prepares a query it has run five times on one connection, and
    # after five more runs Postgres switches a prepared query to one plan for
    # every value. Measured in production on 2026-12-17, that plan made a
    # Bill Search for "the" take 7.8 s instead of 0.02 s. Unprepared, each
    # query is planned for its own values.
    with TestClient(app), app.state.pool.connection() as conn:
        assert conn.prepare_threshold is None
