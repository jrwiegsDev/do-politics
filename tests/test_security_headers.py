"""Tests that every response carries the security headers, with the right policy per page."""

import pytest
from fastapi.testclient import TestClient

from app.main import app, get_conn
from app.security import DOCS_POLICY, HEADERS, SITE_POLICY, policy_for

client = TestClient(app)


@pytest.mark.parametrize(
    "path",
    ["/", "/privacy", "/static/style.css", "/openapi.json", "/no-such-page"],
)
def test_every_response_carries_the_headers(path, conn):
    # The front page reads the bill topics, so requests use the test database.
    app.dependency_overrides[get_conn] = lambda: conn
    try:
        response = client.get(path)
    finally:
        app.dependency_overrides.clear()

    assert response.headers["Content-Security-Policy"] == SITE_POLICY
    for name, value in HEADERS.items():
        assert response.headers[name] == value


@pytest.mark.parametrize("path", ["/docs", "/redoc"])
def test_the_api_docs_get_their_own_policy(path):
    assert client.get(path).headers["Content-Security-Policy"] == DOCS_POLICY


def test_the_site_policy_allows_only_this_site():
    assert "'unsafe-inline'" not in SITE_POLICY
    assert "https://" not in SITE_POLICY
    assert "frame-ancestors 'none'" in SITE_POLICY


def test_only_the_docs_paths_get_the_looser_policy():
    assert policy_for("/docs") == DOCS_POLICY
    assert policy_for("/docs/../") == SITE_POLICY
    assert policy_for("/documents") == SITE_POLICY


def test_a_crashed_request_still_carries_the_headers_and_its_id():
    # A crash is answered by Starlette's outermost layer, outside the
    # middleware that adds the headers and the request ID, so the error
    # handler adds them itself. /health crashes here on a connection of None.
    app.dependency_overrides[get_conn] = lambda: None
    try:
        crashing = TestClient(app, raise_server_exceptions=False)
        response = crashing.get("/health", headers={"Rndr-Id": "abc-123"})
    finally:
        app.dependency_overrides.clear()

    assert response.status_code == 500
    assert response.text == "Internal Server Error"
    assert response.headers["Content-Security-Policy"] == SITE_POLICY
    for name, value in HEADERS.items():
        assert response.headers[name] == value
    assert response.headers["X-Request-ID"] == "abc-123"
