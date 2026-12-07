"""Tests for read_url: which failures are tried again, how many times, and how long it waits."""

import http.client
import io
import logging
import re
import ssl
import sys
import threading
import urllib.error
import urllib.request
from email.message import Message
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from ingest.fetch import (
    ATTEMPTS,
    MAX_RETRY_AFTER_SECONDS,
    TLS_CONTEXT,
    Download,
    IncompleteBody,
    RedirectRefused,
    backoff_delay,
    read_url,
)
from ingest.logs import LOG_FORMAT, configure_logging
from ingest.votes import fetch_xml

URL = "https://example.test/vote.xml"


class FakeResponse(io.BytesIO):
    """Stands in for what urlopen returns: a file to read, at the address asked for."""

    url = URL


class StallingResponse(FakeResponse):
    """Headers arrived, then the body failed partway, as on 2026-11-18.

    Remembers whether it was closed, so a test can check the half-read
    connection was let go before the next attempt.
    """

    def __init__(self, error: BaseException):
        super().__init__(b"")
        self.error = error
        self.closed_by_caller = False

    def read(self, size=-1):
        raise self.error

    def close(self):
        self.closed_by_caller = True
        super().close()


class TrackedHTTPError(urllib.error.HTTPError):
    """An HTTPError that remembers whether it was closed."""

    closed_by_caller = False

    def close(self):
        self.closed_by_caller = True
        super().close()


def http_error(code: int, retry_after: str | None = None) -> TrackedHTTPError:
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return TrackedHTTPError(URL, code, "error", headers, None)


@pytest.fixture
def waits(monkeypatch):
    """Record each attempt number read_url waits after, instead of waiting."""
    seen = []
    monkeypatch.setattr(
        "ingest.fetch.backoff_delay", lambda attempt: seen.append(attempt) or 0
    )
    return seen


def fake_urlopen(monkeypatch, outcomes):
    """Make urlopen return or raise each outcome in turn, and count the calls."""
    calls = []

    def urlopen(request, timeout, context=None):
        outcome = outcomes[len(calls)]
        calls.append(request)
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    return calls


def test_a_first_success_is_returned_whole_without_waiting(monkeypatch, waits):
    calls = fake_urlopen(monkeypatch, [FakeResponse(b"ok")])

    assert read_url(URL, timeout=30) == Download(URL, b"ok")
    assert len(calls) == 1
    assert waits == []


def test_the_address_returned_is_the_one_the_answer_came_from(monkeypatch, waits):
    # The Senate redirects a missing vote to a "file not found" page, so the
    # votes loader compares this with the address it asked for.
    redirected = FakeResponse(b"<html>Not found</html>")
    redirected.url = "https://example.test/not-found.htm"
    fake_urlopen(monkeypatch, [redirected])

    assert read_url(URL, timeout=30).url == "https://example.test/not-found.htm"


@pytest.mark.parametrize("code", [403, 429, 500, 502, 503, 504])
def test_a_passing_failure_is_tried_again(monkeypatch, waits, code):
    calls = fake_urlopen(monkeypatch, [http_error(code), FakeResponse(b"ok")])

    assert read_url(URL, timeout=30).body == b"ok"
    assert len(calls) == 2
    assert waits == [1]


@pytest.mark.parametrize("code", [400, 401, 404, 410])
def test_a_lasting_failure_is_raised_at_once(monkeypatch, waits, code):
    calls = fake_urlopen(monkeypatch, [http_error(code)])

    with pytest.raises(urllib.error.HTTPError) as raised:
        read_url(URL, timeout=30)
    assert raised.value.code == code
    assert len(calls) == 1
    assert waits == []


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError("connection refused"),
        TimeoutError("timed out"),
        ConnectionResetError("connection reset by peer"),
    ],
    ids=["dropped connection", "timeout", "reset before the headers"],
)
def test_a_network_failure_before_the_headers_is_tried_again(monkeypatch, waits, error):
    calls = fake_urlopen(monkeypatch, [error, FakeResponse(b"ok")])

    assert read_url(URL, timeout=30).body == b"ok"
    assert len(calls) == 2
    assert waits == [1]


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError("The read operation timed out"),
        ConnectionResetError("connection reset by peer"),
        http.client.IncompleteRead(b"half", 100),
    ],
    ids=["stalled", "reset", "cut short"],
)
def test_a_body_that_fails_partway_is_tried_again(monkeypatch, waits, error):
    # The case that started this: the headers arrived, then the body stalled,
    # after open_url had already returned, so nothing tried again.
    stalled = StallingResponse(error)
    calls = fake_urlopen(monkeypatch, [stalled, FakeResponse(b"ok")])

    assert read_url(URL, timeout=30).body == b"ok"
    assert len(calls) == 2
    assert waits == [1]
    assert stalled.closed_by_caller


def test_a_body_that_stalls_every_time_raises_after_the_last_attempt(
    monkeypatch, waits
):
    stalls = [StallingResponse(TimeoutError("timed out")) for _ in range(ATTEMPTS)]
    calls = fake_urlopen(monkeypatch, stalls)

    with pytest.raises(TimeoutError):
        read_url(URL, timeout=30)
    assert len(calls) == ATTEMPTS
    assert waits == [1, 2, 3]


def test_it_gives_up_after_the_last_attempt_with_the_last_error(monkeypatch, waits):
    errors = [http_error(503) for _ in range(ATTEMPTS)]
    calls = fake_urlopen(monkeypatch, errors)

    with pytest.raises(urllib.error.HTTPError) as raised:
        read_url(URL, timeout=30)
    assert raised.value is errors[-1]
    assert len(calls) == ATTEMPTS
    assert waits == [1, 2, 3]


def test_a_caller_can_ask_for_fewer_attempts(monkeypatch, waits):
    stalls = [StallingResponse(TimeoutError("timed out")) for _ in range(2)]
    calls = fake_urlopen(monkeypatch, stalls)

    with pytest.raises(TimeoutError):
        read_url(URL, timeout=30, attempts=2)
    assert len(calls) == 2
    assert waits == [1]


def ends_with_brace(body: bytes) -> bool:
    return body.endswith(b"}")


def test_a_body_the_caller_finds_incomplete_is_tried_again(monkeypatch, waits):
    # Wikidata on 2026-12-06: status 200, a clean close, and JSON cut off
    # partway, which only the caller can notice.
    calls = fake_urlopen(
        monkeypatch, [FakeResponse(b'{"results": {"bin'), FakeResponse(b"{}")]
    )

    assert read_url(URL, timeout=30, complete=ends_with_brace).body == b"{}"
    assert len(calls) == 2
    assert waits == [1]


def test_a_body_incomplete_every_time_raises_after_the_last_attempt(monkeypatch, waits):
    cut = [FakeResponse(b'{"cut') for _ in range(ATTEMPTS)]
    calls = fake_urlopen(monkeypatch, cut)

    with pytest.raises(IncompleteBody, match="sent an incomplete answer"):
        read_url(URL, timeout=30, complete=ends_with_brace)
    assert len(calls) == ATTEMPTS
    assert waits == [1, 2, 3]


def test_without_a_check_any_body_is_returned_as_it_came(monkeypatch, waits):
    fake_urlopen(monkeypatch, [FakeResponse(b'{"cut')])

    assert read_url(URL, timeout=30).body == b'{"cut'
    assert waits == []


def test_before_attempt_runs_before_every_attempt_retries_included(monkeypatch, waits):
    events = []
    outcomes = [http_error(503), StallingResponse(TimeoutError("timed out"))]
    outcomes.append(FakeResponse(b"ok"))

    def urlopen(request, timeout, context=None):
        events.append("request")
        outcome = outcomes[events.count("request") - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    monkeypatch.setattr("urllib.request.urlopen", urlopen)

    read_url(URL, timeout=30, before_attempt=lambda: events.append("wait"))

    assert events == ["wait", "request", "wait", "request", "wait", "request"]


def test_before_attempt_runs_before_the_last_attempt_too(monkeypatch, waits):
    fake_urlopen(monkeypatch, [http_error(503) for _ in range(ATTEMPTS)])
    calls = []

    with pytest.raises(urllib.error.HTTPError):
        read_url(URL, timeout=30, before_attempt=lambda: calls.append(1))

    assert len(calls) == ATTEMPTS


@pytest.fixture
def redirecting_server():
    """A web server on this machine: /start redirects to /end, which answers "done".

    Returns its base address and the list of paths it was asked for.
    """
    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            if self.path == "/start":
                self.send_response(302)
                self.send_header("Location", "/end")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Length", "4")
            self.end_headers()
            self.wfile.write(b"done")

        def log_message(self, format, *args):
            pass  # keep test output quiet

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", asked
    server.shutdown()
    server.server_close()


def test_a_redirect_is_followed_only_after_the_check_sees_the_new_address(
    redirecting_server,
):
    base, asked = redirecting_server
    checked = []

    download = read_url(f"{base}/start", timeout=5, before_redirect=checked.append)

    assert checked == [f"{base}/end"]
    assert download == Download(f"{base}/end", b"done")
    assert asked == ["/start", "/end"]


def test_a_refused_redirect_is_never_asked_for_and_never_retried(
    redirecting_server, waits
):
    base, asked = redirecting_server

    def refuse(url):
        raise RedirectRefused(url, "robots.txt disallows it")

    with pytest.raises(RedirectRefused) as raised:
        read_url(f"{base}/start", timeout=5, before_redirect=refuse)

    assert raised.value.url == f"{base}/end"
    assert asked == ["/start"]
    assert waits == []


def test_without_a_check_a_redirect_is_followed_as_before(redirecting_server):
    base, asked = redirecting_server

    assert read_url(f"{base}/start", timeout=5).body == b"done"
    assert asked == ["/start", "/end"]


@pytest.fixture
def slept(monkeypatch):
    """Make every backoff 1.5 s and record each wait instead of taking it."""
    taken = []
    monkeypatch.setattr("ingest.fetch.backoff_delay", lambda attempt: 1.5)
    monkeypatch.setattr("ingest.fetch.time.sleep", taken.append)
    return taken


@pytest.mark.parametrize("code", [429, 503])
def test_a_retry_after_longer_than_the_backoff_is_waited(monkeypatch, slept, code):
    fake_urlopen(monkeypatch, [http_error(code, "30"), FakeResponse(b"ok")])

    assert read_url(URL, timeout=30).body == b"ok"
    assert slept == [30.0]


def test_a_retry_after_shorter_than_the_backoff_does_not_shorten_it(monkeypatch, slept):
    fake_urlopen(monkeypatch, [http_error(429, "0"), FakeResponse(b"ok")])

    read_url(URL, timeout=30)

    assert slept == [1.5]


def test_a_retry_after_over_the_cap_waits_only_the_cap(monkeypatch, slept):
    fake_urlopen(monkeypatch, [http_error(429, "3600"), FakeResponse(b"ok")])

    read_url(URL, timeout=30)

    assert slept == [MAX_RETRY_AFTER_SECONDS]


def test_a_minimum_wait_lengthens_a_short_backoff(monkeypatch, slept):
    fake_urlopen(monkeypatch, [http_error(502), FakeResponse(b"ok")])

    read_url(URL, timeout=30, min_wait=60)

    assert slept == [60]


def test_a_retry_after_longer_than_the_minimum_wait_still_wins(monkeypatch, slept):
    fake_urlopen(monkeypatch, [http_error(429, "90"), FakeResponse(b"ok")])

    read_url(URL, timeout=30, min_wait=60)

    assert slept == [90.0]


@pytest.mark.parametrize("value", ["Wed, 09 Dec 2026 18:20:00 GMT", "soon", ""])
def test_a_retry_after_that_is_not_seconds_keeps_the_backoff(monkeypatch, slept, value):
    fake_urlopen(monkeypatch, [http_error(429, value), FakeResponse(b"ok")])

    read_url(URL, timeout=30)

    assert slept == [1.5]


def test_a_failed_response_is_closed_before_trying_again(monkeypatch, waits):
    error = http_error(503)
    fake_urlopen(monkeypatch, [error, FakeResponse(b"ok")])

    read_url(URL, timeout=30)
    assert error.closed_by_caller


def test_the_request_and_timeout_are_passed_through_unchanged(monkeypatch):
    seen = {}

    def urlopen(request, timeout, context=None):
        seen["request"], seen["timeout"] = request, timeout
        seen["context"] = context
        return FakeResponse(b"ok")

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    read_url(URL, timeout=12)

    assert seen == {"request": URL, "timeout": 12, "context": TLS_CONTEXT}


def test_every_download_trusts_certifis_roots_and_still_checks_them():
    # The Mac's own root file lacked roots state sites use; certifi's has them.
    assert TLS_CONTEXT.verify_mode == ssl.CERT_REQUIRED
    assert TLS_CONTEXT.check_hostname
    roots = {
        value
        for cert in TLS_CONTEXT.get_ca_certs()
        for name in cert["subject"]
        for key, value in name
        if key == "commonName"
    }
    assert "Sectigo Public Server Authentication Root R46" in roots


@pytest.mark.parametrize(("attempt", "low", "high"), [(1, 1, 2), (2, 2, 3), (3, 4, 5)])
def test_each_wait_doubles_plus_up_to_a_second_of_jitter(attempt, low, high):
    for _ in range(50):
        assert low <= backoff_delay(attempt) <= high


def test_the_senate_refusing_once_does_not_fail_a_vote_download(monkeypatch, waits):
    # senate.gov answered 403 for a vote it served a minute later.
    xml = b"<roll_call_vote><vote_number>261</vote_number></roll_call_vote>"
    calls = fake_urlopen(monkeypatch, [http_error(403), FakeResponse(xml)])

    root = fetch_xml(URL)

    assert root.findtext("vote_number") == "261"
    assert len(calls) == 2


# A cap on the size of a body.


def test_a_body_at_the_cap_is_returned(monkeypatch, waits):
    fake_urlopen(monkeypatch, [FakeResponse(b"x" * 10)])

    assert read_url(URL, timeout=30, max_bytes=10).body == b"x" * 10


def test_a_body_over_the_cap_is_refused_without_trying_again(monkeypatch, waits):
    calls = fake_urlopen(monkeypatch, [FakeResponse(b"x" * 11)])

    with pytest.raises(ValueError, match=f"{URL} is over 10 bytes"):
        read_url(URL, timeout=30, max_bytes=10)
    assert len(calls) == 1
    assert waits == []


def test_a_capped_download_reads_only_one_byte_past_the_cap(monkeypatch, waits):
    asked = []

    class Huge(FakeResponse):
        def read(self, size=-1):
            asked.append(size)
            return super().read(size)

    fake_urlopen(monkeypatch, [Huge(b"x" * 1000)])

    with pytest.raises(ValueError):
        read_url(URL, timeout=30, max_bytes=10)
    assert asked == [11]


# What a retry leaves in the logs.


@pytest.fixture
def warnings(caplog):
    """Capture what read_url logs at WARNING and above."""
    caplog.set_level(logging.WARNING, logger="ingest.fetch")
    return caplog


def logged(caplog) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == "ingest.fetch"
    ]


def test_each_retry_logs_the_address_the_failure_the_wait_and_the_attempt(
    monkeypatch, warnings
):
    monkeypatch.setattr("ingest.fetch.backoff_delay", lambda attempt: attempt + 0.4)
    slept = []
    monkeypatch.setattr("ingest.fetch.time.sleep", slept.append)
    fake_urlopen(
        monkeypatch,
        [
            http_error(503),
            StallingResponse(TimeoutError("timed out")),
            FakeResponse(b"ok"),
        ],
    )

    read_url(URL, timeout=30)

    assert logged(warnings) == [
        f"{URL} failed with HTTP 503; trying again in 1.4 s (attempt 1 of 4)",
        f"{URL} failed with TimeoutError; trying again in 2.4 s (attempt 2 of 4)",
    ]
    assert {record.levelno for record in warnings.records} == {logging.WARNING}
    # The wait logged is the wait taken.
    assert slept == [1.4, 2.4]


def test_a_dropped_connection_is_named_in_the_log(monkeypatch, waits, warnings):
    error = urllib.error.URLError("connection refused")
    fake_urlopen(monkeypatch, [error, FakeResponse(b"ok")])

    read_url(URL, timeout=30)

    [message] = logged(warnings)
    assert f"{URL} failed with URLError;" in message


def test_a_body_cut_short_is_named_in_the_log(monkeypatch, waits, warnings):
    cut = StallingResponse(http.client.IncompleteRead(b"half", 100))
    fake_urlopen(monkeypatch, [cut, FakeResponse(b"ok")])

    read_url(URL, timeout=30)

    [message] = logged(warnings)
    assert f"{URL} failed with IncompleteRead;" in message


def test_an_incomplete_body_is_named_in_the_log(monkeypatch, waits, warnings):
    fake_urlopen(monkeypatch, [FakeResponse(b'{"cut'), FakeResponse(b"{}")])

    read_url(URL, timeout=30, complete=ends_with_brace)

    [message] = logged(warnings)
    assert f"{URL} failed with IncompleteBody;" in message


def test_the_log_gives_the_retry_after_wait_it_takes(monkeypatch, slept, warnings):
    fake_urlopen(monkeypatch, [http_error(429, "30"), FakeResponse(b"ok")])

    read_url(URL, timeout=30)

    [message] = logged(warnings)
    assert "failed with HTTP 429; trying again in 30.0 s (attempt 1 of 4)" in message


def test_nothing_is_logged_when_the_first_try_works(monkeypatch, waits, warnings):
    fake_urlopen(monkeypatch, [FakeResponse(b"ok")])

    read_url(URL, timeout=30)

    assert logged(warnings) == []


def test_nothing_is_logged_for_a_lasting_failure(monkeypatch, waits, warnings):
    # A 404 is not tried again, so there is no retry to report; the error
    # itself goes to the loader, which records the run as failed.
    fake_urlopen(monkeypatch, [http_error(404)])

    with pytest.raises(urllib.error.HTTPError):
        read_url(URL, timeout=30)

    assert logged(warnings) == []


def test_giving_up_logs_every_retry_before_the_error(monkeypatch, waits, warnings):
    fake_urlopen(monkeypatch, [http_error(503) for _ in range(ATTEMPTS)])

    with pytest.raises(urllib.error.HTTPError):
        read_url(URL, timeout=30)

    attempts = [message.split("(attempt ")[1] for message in logged(warnings)]
    assert attempts == ["1 of 4)", "2 of 4)", "3 of 4)"]


def test_a_retry_logs_the_address_and_never_the_headers(monkeypatch, waits, warnings):
    # The Congress.gov API key travels in a header, so it must never reach a log.
    request = urllib.request.Request(
        f"{URL}?format=json&limit=250", headers={"X-Api-Key": "fake-key-1234"}
    )
    fake_urlopen(monkeypatch, [http_error(503), FakeResponse(b"ok")])

    read_url(request, timeout=30)

    [message] = logged(warnings)
    assert message.startswith(f"{URL}?format=json&limit=250 failed with HTTP 503")
    assert "fake-key-1234" not in warnings.text
    # urllib stores the header as X-api-key, so compare without case.
    assert "x-api-key" not in warnings.text.lower()


def test_a_loader_sends_its_log_lines_to_standard_output(monkeypatch):
    root = logging.getLogger()
    # Start as a loader does, with no handlers, and put the real ones back after.
    monkeypatch.setattr(root, "handlers", [])
    monkeypatch.setattr(root, "level", root.level)

    configure_logging()
    configure_logging()

    [handler] = root.handlers
    assert isinstance(handler, logging.StreamHandler)
    assert handler.stream is sys.stdout
    assert handler.formatter is not None
    assert handler.formatter._fmt == LOG_FORMAT
    assert root.level == logging.INFO


def test_every_loader_that_fetches_sets_up_its_log_lines():
    ingest = Path(__file__).resolve().parent.parent / "ingest"
    # A loader can call read_url itself, or download through ingest.tiger or
    # ingest.github_archive, which call it; either way its retries must reach
    # the logs.
    downloads = re.compile(
        r"^from ingest\.fetch import .*\bread_url\b"
        r"|^from ingest\.tiger import"
        r"|^from ingest\.github_archive import",
        re.MULTILINE,
    )
    loaders = [
        path
        for path in ingest.glob("*.py")
        if downloads.search(path.read_text()) and "def main(" in path.read_text()
    ]
    missing = [
        path.name
        for path in loaders
        if "def main() -> None:\n    configure_logging()\n" not in path.read_text()
    ]

    assert sorted(path.name for path in loaders) == [
        "bills.py",
        "congressional_districts.py",
        "counties.py",
        "curated_offices.py",
        "members.py",
        "office_sources.py",
        "officials.py",
        "openstates_people.py",
        "photos.py",
        "state_legislative_districts.py",
        "state_maps.py",
        "state_photos.py",
        "votes.py",
    ]
    assert missing == []


def test_no_loader_reads_a_body_outside_the_retry():
    # open_url returned before the body was read, which is how a stalled
    # body escaped every retry. It is gone; nothing should bring it back.
    ingest = Path(__file__).resolve().parent.parent / "ingest"
    using = [
        path.name
        for path in ingest.glob("*.py")
        if "open_url" in path.read_text() or "urlopen(" in path.read_text()
    ]

    assert using == ["fetch.py"]
