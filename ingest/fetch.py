"""Download whole answers for the loaders, trying again when a failure is likely to pass.

One attempt is the whole download: connecting, the status and headers, and
reading the body to the end. A server that stalls or hangs up halfway
through the body is tried again like one that never answered.

Each retry is logged as a warning on the ingest.fetch logger, with the
address, what went wrong and how long the wait is, so a run that recovered
from failures can be told apart from one that was only slow. The line never
holds a request's headers, where the Congress.gov API key travels.
"""

import http.client
import logging
import random
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

import certifi

# Statuses worth asking again for. 429 means "too many requests, slow down",
# and the 5xx codes are the server's own failures. 403 normally means "not
# allowed", but senate.gov sends it now and then for an address it serves
# again a minute later.
RETRY_STATUSES = frozenset({403, 429, 500, 502, 503, 504})


class IncompleteBody(Exception):
    """A body that arrived whole by the network's measure but fails the caller's check.

    Wikidata's query service streams its answer with no length announced,
    so when it stops partway (as it did twice from Render on 2026-12-06)
    nothing at the network level notices: the status was 200 and the
    connection closed cleanly. Only the caller can tell, by trying to read it.
    """


class RedirectRefused(Exception):
    """A redirect the caller won't follow, refused before the new address is asked.

    Raised from a before_redirect check: the new site's robots.txt closes it,
    or the new address is somewhere the caller may not fetch from. Never
    tried again: asking again would be redirected the same way.
    """

    def __init__(self, url: str, reason: str) -> None:
        super().__init__(f"redirects to {url}, where {reason}")
        self.url = url
        self.reason = reason


class CheckedRedirects(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only after the caller's check has run on the new address.

    urllib follows redirects inside one urlopen() call, so without this a
    redirect is a second request the caller never sees: to the same site,
    sooner than its Crawl-delay allows, or to another site before its
    robots.txt was read. before_redirect(new_url) may wait, or raise
    RedirectRefused to stop before anything is sent there.
    """

    def __init__(self, before_redirect: Callable[[str], None]) -> None:
        super().__init__()
        self.before_redirect = before_redirect

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            self.before_redirect(newurl)
        except BaseException:
            fp.close()  # the redirect answer itself, left unread
            raise
        return super().redirect_request(req, fp, code, msg, headers, newurl)


# Failures of the network, not the address. URLError: no connection.
# TimeoutError: the server went quiet, before the headers or partway through
# the body. ConnectionError: it hung up. IncompleteRead: the body ended
# before the length its headers promised. IncompleteBody: the same, for an
# answer that promised no length.
NETWORK_ERRORS = (
    urllib.error.URLError,
    TimeoutError,
    ConnectionError,
    http.client.IncompleteRead,
    IncompleteBody,
)

ATTEMPTS = 4

# Every download trusts the same roots, Mozilla's list as certifi ships it,
# rather than the machine's own file: macOS's /etc/ssl/cert.pem lacked roots
# that state sites use (Sectigo Public Server Authentication Root R46, for
# revisor.mo.gov), so a run on a Mac and one on Render could disagree about
# the same site. Dependabot keeps certifi current. Hostnames and certificates
# are still checked as create_default_context() always checks them.
TLS_CONTEXT = ssl.create_default_context(cafile=certifi.where())
BASE_DELAY_SECONDS = 1.0
# A 429 or 503 may say how long to wait in a Retry-After header, and
# Wikimedia asks automated clients to honor it. A server asking for longer
# than this gets this long, so one site can't stall a nightly job for an hour.
MAX_RETRY_AFTER_SECONDS = 120.0

# A helper logs; each loader's main decides where the lines go.
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Download:
    """A whole answer: the address it came from, after any redirect, and its body."""

    url: str
    body: bytes


def backoff_delay(attempt: int) -> float:
    """Return how long to wait after a failed attempt: about 1, 2, then 4 seconds.

    Each wait doubles, plus up to a second of random jitter, so that many
    clients that failed together don't all try again at the same moment.
    """
    return BASE_DELAY_SECONDS * 2 ** (attempt - 1) + random.uniform(0, 1)


def retry_after(error: urllib.error.HTTPError) -> float | None:
    """Return the seconds a Retry-After header asks for, or None without one.

    Only the number-of-seconds form is read; the rarer date form, or
    anything unreadable, falls back to the usual wait.
    """
    value = error.headers.get("Retry-After") if error.headers else None
    if value is None or not value.strip().isdigit():
        return None
    return min(float(value), MAX_RETRY_AFTER_SECONDS)


def address(request: urllib.request.Request | str) -> str:
    """Return the address a request asks for, without its headers."""
    return request if isinstance(request, str) else request.full_url


def checked_opener(
    before_redirect: Callable[[str], None],
) -> urllib.request.OpenerDirector:
    """Return an opener that trusts TLS_CONTEXT and checks each redirect first."""
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=TLS_CONTEXT),
        CheckedRedirects(before_redirect),
    )


def read_once(
    request: urllib.request.Request | str,
    timeout: float,
    max_bytes: int | None,
    complete: Callable[[bytes], bool] | None = None,
    before_redirect: Callable[[str], None] | None = None,
) -> Download:
    """Make one attempt: connect, read the headers, then read the body to the end.

    With max_bytes, one byte more than allowed is read, so a body that is
    too large is caught without reading the rest of it. With complete, a
    body it rejects raises IncompleteBody, which is tried again.
    """
    if before_redirect is None:
        opened = urllib.request.urlopen(request, timeout=timeout, context=TLS_CONTEXT)
    else:
        opened = checked_opener(before_redirect).open(request, timeout=timeout)
    with opened as response:
        if max_bytes is None:
            body = response.read()
        else:
            body = response.read(max_bytes + 1)
            if len(body) > max_bytes:
                raise ValueError(f"{address(request)} is over {max_bytes} bytes")
        if complete is not None and not complete(body):
            raise IncompleteBody(f"{address(request)} sent an incomplete answer")
        return Download(response.url, body)


def read_url(
    request: urllib.request.Request | str,
    timeout: float,
    max_bytes: int | None = None,
    attempts: int = ATTEMPTS,
    complete: Callable[[bytes], bool] | None = None,
    before_attempt: Callable[[], None] | None = None,
    before_redirect: Callable[[str], None] | None = None,
    min_wait: float = 0.0,
) -> Download:
    """Download a URL whole, trying up to `attempts` times before giving up.

    A status not in RETRY_STATUSES, such as 404, is raised at once, since
    asking again would get the same answer, and so is a body over max_bytes.
    The last attempt sits outside the loop, so its failure is raised to the
    caller as it is. A job that visits many sites it doesn't depend on can
    pass fewer attempts, so one site that never answers costs less time.
    complete, when given, says whether a body is whole (a JSON loader
    passes "does it parse?"); one it rejects is tried again like a body
    cut short. A Retry-After header lengthens the wait, never shortens it.
    before_attempt, when given, runs before every attempt, the first and
    each retry: the state-site fetchers pass their robots.txt wait, so a
    retry after a failure waits out the site's Crawl-delay too, not only
    the backoff. before_redirect, when given, runs with the new address
    before each redirect is followed (see CheckedRedirects); its
    RedirectRefused is raised to the caller at once. min_wait, when given,
    is the least time between two attempts, for a service that answers
    quick retries worse than slow ones.
    """
    for attempt in range(1, attempts):
        asked = None
        if before_attempt is not None:
            before_attempt()
        try:
            return read_once(request, timeout, max_bytes, complete, before_redirect)
        except urllib.error.HTTPError as error:
            # Checked first: an HTTPError is also a URLError.
            if error.code not in RETRY_STATUSES:
                raise
            asked = retry_after(error)
            error.close()
            failure = f"HTTP {error.code}"
        except NETWORK_ERRORS as error:
            failure = type(error).__name__
        delay = max(backoff_delay(attempt), asked or 0, min_wait)
        logger.warning(
            "%s failed with %s; trying again in %.1f s (attempt %d of %d)",
            address(request),
            failure,
            delay,
            attempt,
            attempts,
        )
        time.sleep(delay)
    if before_attempt is not None:
        before_attempt()
    return read_once(request, timeout, max_bytes, complete, before_redirect)
