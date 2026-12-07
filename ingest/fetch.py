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
import warnings
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

import certifi
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.utils import CryptographyDeprecationWarning
from cryptography.x509.oid import AuthorityInformationAccessOID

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

# OpenSSL's code for "unable to get local issuer certificate": the server
# sent its own certificate but not the intermediate that links it to a root.
MISSING_ISSUER = 20
# An intermediate certificate is a couple of kilobytes; a larger answer
# isn't one.
MAX_CERTIFICATE_BYTES = 20_000
CERTIFICATE_TIMEOUT_SECONDS = 20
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
    context: ssl.SSLContext | None = None,
) -> urllib.request.OpenerDirector:
    """Return an opener that trusts the context (TLS_CONTEXT unless given) and checks each redirect first."""
    return urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=context or TLS_CONTEXT),
        CheckedRedirects(before_redirect),
    )


def issuer_url(certificate: x509.Certificate) -> str | None:
    """Return where the certificate says its issuer's certificate can be downloaded.

    That is the "CA Issuers" address in its Authority Information Access
    extension, the same one browsers follow to fill in a missing
    intermediate.
    """
    try:
        access = certificate.extensions.get_extension_for_class(
            x509.AuthorityInformationAccess
        ).value
    except x509.ExtensionNotFound:
        return None
    for description in access:
        location = description.access_location.value
        if description.access_method == AuthorityInformationAccessOID.CA_ISSUERS and (
            isinstance(location, str) and location.startswith(("http://", "https://"))
        ):
            return location
    return None


def load_certificate(body: bytes) -> x509.Certificate:
    """Read a certificate sent as PEM text or as DER bytes, as CAs publish either."""
    if body.lstrip().startswith(b"-----BEGIN"):
        return x509.load_pem_x509_certificate(body)
    return x509.load_der_x509_certificate(body)


class Intermediates:
    """Intermediate certificates fetched this run for servers that leave theirs out.

    Some state sites (house.mi.gov, ilga.gov) send only their own
    certificate. Browsers fill in the missing intermediate from the address
    the certificate names; Python doesn't, so the download fails. Here the
    server's certificate is read only to learn that address (it is not
    trusted for it), and the certificate found there is used only if it
    passes refusal(): a CA certificate, not self-signed, signed by one of
    our roots, and the issuer of the server's certificate.

    Accepted intermediates go into a second context that trusts the same
    roots and refuses partial chains. Python 3.13's default context accepts
    a partial chain, which would let any certificate in the trust list
    count as trusted on its own; with it off, an added intermediate only
    helps build a chain that must still end at one of our roots, and every
    other check (hostname, dates) runs as usual.
    """

    def __init__(self, roots: ssl.SSLContext | None = None) -> None:
        self.roots = roots or TLS_CONTEXT
        self.context: ssl.SSLContext | None = None
        # (host, port) -> whether its missing intermediate was found
        self.hosts: dict[tuple[str, int], bool] = {}
        # issuer address -> the certificate downloaded from it, so hosts
        # sharing an issuer (house.mi.gov, www.house.mi.gov) fetch it once
        self.downloaded: dict[str, x509.Certificate] = {}

    def known(self, host: str, port: int) -> ssl.SSLContext | None:
        """Return the context for a server whose intermediate was already found."""
        return self.context if self.hosts.get((host, port)) else None

    def context_for(self, host: str, port: int) -> ssl.SSLContext | None:
        """Return a context with the server's missing intermediate, or None.

        Each server is tried once a run; a failure is logged and the
        original certificate error stands.
        """
        if (host, port) not in self.hosts:
            self.hosts[(host, port)] = self.learn(host, port)
        return self.known(host, port)

    def learn(self, host: str, port: int) -> bool:
        try:
            pem = ssl.get_server_certificate(
                (host, port), timeout=CERTIFICATE_TIMEOUT_SECONDS
            )
            leaf = x509.load_pem_x509_certificate(pem.encode())
            url = issuer_url(leaf)
            if url is None:
                logger.warning("%s sends no intermediate and names none", host)
                return False
            if url not in self.downloaded:
                body = read_url(
                    url, CERTIFICATE_TIMEOUT_SECONDS, MAX_CERTIFICATE_BYTES, attempts=2
                ).body
                self.downloaded[url] = load_certificate(body)
            intermediate = self.downloaded[url]
        except (OSError, ValueError) as error:
            logger.warning(
                "%s sends no intermediate, and it couldn't be fetched: %s", host, error
            )
            return False
        if why := self.refusal(leaf, intermediate):
            logger.warning(
                "%s sends no intermediate; the one at %s was refused: %s",
                host,
                url,
                why,
            )
            return False
        self.add(intermediate)
        logger.warning(
            "%s sends no intermediate; using %s from %s",
            host,
            intermediate.subject.rfc4514_string(),
            url,
        )
        return True

    def refusal(
        self, leaf: x509.Certificate, intermediate: x509.Certificate
    ) -> str | None:
        """Return why a fetched certificate can't be used, or None if it can."""
        try:
            is_ca = intermediate.extensions.get_extension_for_class(
                x509.BasicConstraints
            ).value.ca
        except x509.ExtensionNotFound:
            is_ca = False
        if not is_ca:
            return "the certificate is not a CA certificate"
        # A self-signed certificate in the trust list would be a root of its
        # own, trusted with nothing behind it.
        if intermediate.issuer == intermediate.subject:
            return "the certificate is self-signed"
        try:
            leaf.verify_directly_issued_by(intermediate)
        except (ValueError, TypeError, InvalidSignature):
            return "the certificate did not issue the server's"
        if not any(
            self.signed_by(intermediate, root)
            for root in self.roots_named(intermediate)
        ):
            return "the certificate is not signed by one of our roots"
        return None

    def roots_named(self, intermediate: x509.Certificate) -> list[x509.Certificate]:
        """Return our roots whose name is the intermediate's issuer."""
        found = []
        for der in self.roots.get_ca_certs(binary_form=True):
            with warnings.catch_warnings():
                # One root certifi ships has a serial number newer cryptography
                # warns about; it is read only to compare names.
                warnings.simplefilter("ignore", CryptographyDeprecationWarning)
                root = x509.load_der_x509_certificate(der)
            if root.subject == intermediate.issuer:
                found.append(root)
        return found

    @staticmethod
    def signed_by(certificate: x509.Certificate, root: x509.Certificate) -> bool:
        try:
            certificate.verify_directly_issued_by(root)
        except (ValueError, TypeError, InvalidSignature):
            return False
        return True

    def add(self, intermediate: x509.Certificate) -> None:
        if self.context is None:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.verify_flags |= ssl.VERIFY_X509_STRICT
            context.verify_flags &= ~ssl.VERIFY_X509_PARTIAL_CHAIN
            context.load_verify_locations(
                cadata=b"".join(self.roots.get_ca_certs(binary_form=True))
            )
            self.context = context
        self.context.load_verify_locations(
            cadata=intermediate.public_bytes(serialization.Encoding.DER)
        )


# One per process: a loader run fetches each missing intermediate once.
INTERMEDIATES = Intermediates()


def missing_issuer_context(
    request: urllib.request.Request | str, error: urllib.error.URLError
) -> ssl.SSLContext | None:
    """Return a context to try again with, when the failure was a missing intermediate."""
    reason = getattr(error, "reason", None)
    if not (
        isinstance(reason, ssl.SSLCertVerificationError)
        and reason.verify_code == MISSING_ISSUER
    ):
        return None
    parts = urlsplit(address(request))
    if parts.scheme != "https" or parts.hostname is None:
        return None
    return INTERMEDIATES.context_for(parts.hostname, parts.port or 443)


def connect(
    request: urllib.request.Request | str,
    timeout: float,
    before_redirect: Callable[[str], None] | None,
    context: ssl.SSLContext,
):
    """Open the request with the context, checking redirects when asked."""
    if before_redirect is None:
        return urllib.request.urlopen(request, timeout=timeout, context=context)
    return checked_opener(before_redirect, context).open(request, timeout=timeout)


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
    parts = urlsplit(address(request))
    context = (
        INTERMEDIATES.known(parts.hostname, parts.port or 443)
        if parts.hostname
        else None
    ) or TLS_CONTEXT
    try:
        opened = connect(request, timeout, before_redirect, context)
    except urllib.error.URLError as error:
        # A server that leaves out its intermediate certificate: fetch it as
        # a browser would, check it, and try once more (see Intermediates).
        retry_context = missing_issuer_context(request, error)
        if retry_context is None:
            raise
        opened = connect(request, timeout, before_redirect, retry_context)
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
