"""Download the official pages that state offices cite, and keep their words.

Usage:
    uv run --env-file .env python -m ingest.office_sources
    uv run --env-file .env python -m ingest.office_sources --all --limit 20

Each statewide office and legislative chamber in state_offices lists the
official pages its facts come from (source_urls). Claude writes an office's
"What this office does" and "How this reaches you" only from those pages'
words, as it writes a bill's summary only from the official one, so this job
downloads each page and stores its text in state_source_pages, one row per
address: several offices can cite one page, such as a state constitution.

A page is fetched when it is new, when it could not be used last time, or
when its text is over REFETCH_DAYS old; --all fetches every page again.

For each page:
- robots.txt is read first, once per site, and a page it closes is never
  downloaded (status 'robots'). A redirect is followed only after the new
  address passes the same check and waits its site's turn, so a closed
  host is never asked, even by a redirect. Robots says which pages are closed: those a
  site turns away from us or from AI agents, and every host of an
  organization one of whose hosts is closed.
- Requests to one site are spaced as its robots.txt asks (Crawl-delay, or
  Request-rate), counted from the robots.txt request itself, and never
  closer than PAUSE_SECONDS, before every try, a retry after a failure
  included. Pages are taken one site at a time in turn,
  so a site asking for 120 seconds waits while other sites are asked. A
  site asking for more than MAX_CRAWL_DELAY_SECONDS is not fetched (status
  'robots', with the delay it asks for).
- A body over MAX_BYTES is refused.
- Each download waits TIMEOUT_SECONDS and is tried ATTEMPTS times, fewer
  than the federal loaders: a page this job misses waits for the next run,
  so one site that never answers shouldn't hold up every other state's.
- The body itself says what it is: a PDF starts with "%PDF-", which is more
  reliable than the Content-Type header some servers get wrong. A PDF's text
  is read with pypdf, a web page's or an XML document's with BeautifulSoup;
  anything else is 'unsupported'.
- Text shorter than MIN_CHARACTERS is 'empty': a scanned PDF is a picture of
  words and has none to read, and a page built by JavaScript has none until
  a browser runs it.

A page that can't be used is stored with its status and the reason, and the
run ends by listing each one with the offices that cite it, so the research
session can find a better official page. One bad page never fails the run.
"""

import argparse
import hashlib
import io
import logging
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from functools import partial
from itertools import zip_longest
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree

import psycopg
from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from ingest.db import connect
from ingest.fetch import RedirectRefused, read_url
from ingest.logs import configure_logging
from ingest.runs import record_run
from ingest.user_agent import USER_AGENT

JOB = "office_sources"

PAUSE_SECONDS = 1.0
# A site whose robots.txt asks for more than this between requests is left
# out rather than fetched: honoring it would hold a run for hours, and going
# faster than a site asks is not an option. The longest any source asked
# for on 2026-12-07 was 120 s (www.azleg.gov).
MAX_CRAWL_DELAY_SECONDS = 300.0
# A page this job can't read just waits for the next run, so a site that
# never answers gets two 20-second tries (about 42 s), not fetch.py's
# default of four tries.
TIMEOUT_SECONDS = 20
ATTEMPTS = 2
MAX_BYTES = 25_000_000  # a whole state constitution as a PDF is a few MB
MIN_CHARACTERS = 200
REFETCH_DAYS = 30

# The parts of a web page that are the site around the words, not the words.
# Not <form> itself: ASP.NET sites wrap the whole page in one form, so only
# its controls are dropped.
PAGE_CHROME = (
    "script",
    "style",
    "noscript",
    "nav",
    "header",
    "footer",
    "svg",
    "input",
    "select",
    "button",
    "textarea",
)

# AI agents whose refusal closes a page, and those whose refusal of the whole
# site does (see Robots).
PAGE_AGENTS = ("Claude-User", "Claude-Web")
SITE_AGENTS = ("ChatGPT-User", "Perplexity-User")

logger = logging.getLogger(__name__)

PAGES_TO_FETCH_SQL = """
SELECT DISTINCT link.url
FROM state_offices AS office
CROSS JOIN unnest(office.source_urls) AS link (url)
LEFT JOIN state_source_pages AS page ON page.url = link.url
WHERE office.category IN ('statewide', 'legislature', 'commission', 'court')
  AND (link.url LIKE 'https://%%' OR link.url LIKE 'http://%%')
  AND (
      %(all)s
      OR page.url IS NULL
      OR page.status <> 'ok'
      OR page.fetched_at < now() - make_interval(days => %(refetch_days)s)
  )
ORDER BY link.url;
"""

UPSERT_PAGE_SQL = """
INSERT INTO state_source_pages (url, status, content_type, text, sha256, error)
VALUES (%(url)s, %(status)s, %(content_type)s, %(text)s, %(sha256)s, %(error)s)
ON CONFLICT (url) DO UPDATE SET
    status = EXCLUDED.status,
    content_type = EXCLUDED.content_type,
    text = EXCLUDED.text,
    sha256 = EXCLUDED.sha256,
    error = EXCLUDED.error,
    fetched_at = now();
"""

# Each page that can't be used, with the offices that cite it.
UNUSABLE_SQL = """
SELECT page.status, page.url, page.error,
       string_agg(DISTINCT office.state_fips || ' ' || office.slug, ', ') AS offices
FROM state_source_pages AS page
JOIN state_offices AS office ON page.url = ANY (office.source_urls)
WHERE page.status <> 'ok'
  AND office.category IN ('statewide', 'legislature', 'commission', 'court')
GROUP BY page.status, page.url, page.error
ORDER BY page.status, page.url;
"""

# Offices with no page that can be used: no copy can be written for them.
OFFICES_WITHOUT_TEXT_SQL = """
SELECT office.state_fips, office.slug
FROM state_offices AS office
WHERE office.category IN ('statewide', 'legislature', 'commission', 'court')
  AND NOT EXISTS (
      SELECT 1 FROM state_source_pages AS page
      WHERE page.url = ANY (office.source_urls) AND page.status = 'ok'
  )
ORDER BY office.state_fips, office.slug;
"""


def request(url: str) -> urllib.request.Request:
    """Return a request for a URL with our User-Agent."""
    return urllib.request.Request(url, headers={"User-Agent": USER_AGENT})


def site_of(url: str) -> str:
    """Return a URL's scheme and host, the part one robots.txt covers."""
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def host_of(url: str) -> str:
    """Return a URL's host name, lowercased, without a port."""
    return (urlsplit(url).hostname or "").lower()


# A state's portal domain is shared by many agencies: its name or postal code
# under .gov (texas.gov, in.gov), the short forms mass.gov and wyo.gov, or
# state.<xx>.us and <xx>.us.
POSTAL_CODES = frozenset(
    {
        "al",
        "ak",
        "az",
        "ar",
        "ca",
        "co",
        "ct",
        "de",
        "dc",
        "fl",
        "ga",
        "hi",
        "id",
        "il",
        "in",
        "ia",
        "ks",
        "ky",
        "la",
        "me",
        "md",
        "ma",
        "mi",
        "mn",
        "ms",
        "mo",
        "mt",
        "ne",
        "nv",
        "nh",
        "nj",
        "nm",
        "ny",
        "nc",
        "nd",
        "oh",
        "ok",
        "or",
        "pa",
        "ri",
        "sc",
        "sd",
        "tn",
        "tx",
        "ut",
        "vt",
        "va",
        "wa",
        "wv",
        "wi",
        "wy",
    }
)
STATE_NAMES = frozenset(
    {
        "alabama",
        "alaska",
        "arizona",
        "arkansas",
        "california",
        "colorado",
        "connecticut",
        "delaware",
        "florida",
        "georgia",
        "hawaii",
        "idaho",
        "illinois",
        "indiana",
        "iowa",
        "kansas",
        "kentucky",
        "louisiana",
        "maine",
        "maryland",
        "massachusetts",
        "michigan",
        "minnesota",
        "mississippi",
        "missouri",
        "montana",
        "nebraska",
        "nevada",
        "newhampshire",
        "newjersey",
        "newmexico",
        "newyork",
        "northcarolina",
        "northdakota",
        "ohio",
        "oklahoma",
        "oregon",
        "pennsylvania",
        "rhodeisland",
        "southcarolina",
        "southdakota",
        "tennessee",
        "texas",
        "utah",
        "vermont",
        "virginia",
        "washington",
        "westvirginia",
        "wisconsin",
        "wyoming",
    }
)
PORTAL_LABELS = POSTAL_CODES | STATE_NAMES | {"mass", "wyo"}


def portal_size(labels: list[str]) -> int:
    """Return how many labels at the end of a host name a state's portal domain, or 0."""
    if len(labels) < 2:
        return 0
    tld, second = labels[-1], labels[-2]
    if (
        len(labels) >= 3
        and tld == "us"
        and labels[-3] == "state"
        and second in POSTAL_CODES
    ):
        return 3
    if (tld == "us" and second in POSTAL_CODES) or (
        tld == "gov" and second in PORTAL_LABELS
    ):
        return 2
    return 0


def organization(host: str) -> str:
    """Return the domain that stands for the organization running a host.

    Usually the registrable domain: knoxcounty.org for www.knoxcounty.org.
    On a state's shared portal domain it is instead the agency's own name
    under it: lrl.texas.gov, sco.ca.gov, iowacourts.state.ia.us. The portal's
    own host (texas.gov, www.texas.gov) stands alone. Joe's rule, 2026-12-05.
    """
    labels = host.lower().rstrip(".").split(".")
    portal = portal_size(labels)
    if portal == 0:
        return ".".join(labels[-2:])
    if len(labels) == portal or labels[-portal - 1] == "www":
        return ".".join(labels)
    return ".".join(labels[-portal - 1 :])


def belongs_to(host: str, domain: str) -> bool:
    """Say whether a host is the domain itself or a host under it."""
    return host == domain or host.endswith(f".{domain}")


class Robots:
    """robots.txt for each site, read once per run.

    A site with no robots.txt (any 4xx) allows everything, as the standard
    says. A robots.txt that can't be read for any other reason (a 5xx, no
    answer, a certificate that doesn't verify) is taken as disallowing
    everything: we don't guess for a site that may be telling us to stay
    away. The reason is kept, so such a page is stored as 'failed' and tried
    again next run, not as 'robots', which means the site said no.

    The words are passed to Claude, so a site that turns away AI agents is
    respected too, by the rule the research session follows (Joe,
    2026-12-05): a page is closed when robots.txt disallows it for us, for
    Claude-User or for Claude-Web, or when it blocks ChatGPT-User or
    Perplexity-User from the whole site.

    Each site is asked no more often than its robots.txt Crawl-delay or
    Request-rate allows, and never closer than the pause: wait() sleeps
    until the site's turn, counting from our last request there, the
    robots.txt request included. Python's robotparser reads both rules from
    our own group, else the * group; it reads Crawl-delay only as whole
    seconds.

    A robots.txt answering 401 or 403 closes its host, as Python's own
    robotparser takes it. When a group naming an AI agent bars the whole
    site, every host of the same organization (see organization()) is closed
    too, whatever its own robots.txt says; any other refusal closes only its
    own host. prime() reads every robots.txt a run needs before any page, so
    a sibling met first is still caught.
    """

    def __init__(self, pause: float = PAUSE_SECONDS) -> None:
        self.pause = pause
        self.sites: dict[str, RobotFileParser | None] = {}
        self.unread: dict[str, str] = {}
        # sites whose robots.txt answered 401 or 403 -> that status
        self.forbidden: dict[str, int] = {}
        # organization -> the closed host that closed it
        self.closed: dict[str, str] = {}
        # site -> when we last sent it a request (time.monotonic())
        self.last_asked: dict[str, float] = {}

    def allows(self, url: str) -> bool:
        return self.refused(url) is None

    def prime(self, urls: list[str]) -> None:
        """Read robots.txt for each URL's host and its organization's own hosts.

        The organization's bare and www hosts are read too, since a closed
        host there closes the cited one even when nothing cites it.
        """
        sites: set[str] = set()
        for url in urls:
            scheme = urlsplit(url).scheme
            sites.add(site_of(url))
            domain = organization(host_of(url))
            sites.add(f"{scheme}://{domain}")
            if not domain.startswith("www."):
                sites.add(f"{scheme}://www.{domain}")
        for site in sorted(sites):
            self.parser(site)

    def parser(self, site: str) -> RobotFileParser | None:
        """Return the site's robots.txt, reading it the first time it is asked for."""
        if site not in self.sites:
            self.sites[site] = self.read(site)
            parser = self.sites[site]
            if parser is not None and self.turns_away_ai(parser, site):
                host = host_of(site)
                self.closed.setdefault(organization(host), host)
        return self.sites[site]

    @staticmethod
    def turns_away_ai(parser: RobotFileParser, site: str) -> bool:
        """Say whether robots.txt has a group naming an AI agent that bars the whole site.

        Only that closes the host's siblings. A User-agent: * group, a group
        for us alone, or a robots.txt answering 401 or 403 closes the host
        itself and nothing else (Joe, 2026-12-05).
        """
        entries = getattr(parser, "entries", [])
        for agent in (*PAGE_AGENTS, *SITE_AGENTS):
            named = any(
                agent.lower() in (name.lower() for name in entry.useragents)
                for entry in entries
            )
            if named and not parser.can_fetch(agent, f"{site}/"):
                return True
        return False

    def refused(self, url: str) -> str | None:
        """Return why robots.txt keeps us from the URL, or None if nothing does.

        A robots.txt that couldn't be read keeps everyone out; unreadable()
        says why.
        """
        site = site_of(url)
        parser = self.parser(site)
        if parser is None:
            return "robots.txt could not be read"
        host = host_of(url)
        closer = self.closed.get(organization(host))
        if closer is not None and closer != host:
            return (
                f"robots.txt closes {closer}, run by the same organization "
                f"({organization(host)})"
            )
        if site in self.forbidden:
            return f"robots.txt answered HTTP {self.forbidden[site]}"
        for agent in (USER_AGENT, *PAGE_AGENTS):
            if not parser.can_fetch(agent, url):
                return f"robots.txt disallows this page for {agent}"
        for agent in SITE_AGENTS:
            if not parser.can_fetch(agent, f"{site}/"):
                return f"robots.txt disallows the whole site for {agent}"
        delay = self.delay(url)
        if delay > MAX_CRAWL_DELAY_SECONDS:
            return (
                f"robots.txt asks for {delay:g} s between requests, more than "
                f"the {MAX_CRAWL_DELAY_SECONDS:g} s this job waits"
            )
        return None

    def delay(self, url: str) -> float:
        """Return the seconds to leave between two requests to the URL's site."""
        parser = self.sites.get(site_of(url))
        asked = 0.0
        if parser is not None:
            crawl_delay = parser.crawl_delay(USER_AGENT)
            if crawl_delay:
                asked = float(crawl_delay)
            rate = parser.request_rate(USER_AGENT)
            if rate and rate.requests:
                asked = max(asked, rate.seconds / rate.requests)
        return max(self.pause, asked)

    def follow(self, url: str) -> None:
        """Run before following a redirect to url: refuse it if closed, else wait its turn.

        The new site's robots.txt, and its organization's, are read first
        when this run hasn't read them yet, as prime() reads them.
        """
        self.prime([url])
        if why := self.refused(url):
            raise RedirectRefused(url, why)
        self.wait(url)

    def wait(self, url: str) -> None:
        """Sleep until the URL's site may be asked again, then count this request."""
        site = site_of(url)
        last = self.last_asked.get(site)
        if last is not None:
            remaining = last + self.delay(url) - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
        self.last_asked[site] = time.monotonic()

    def unreadable(self, url: str) -> str | None:
        """Return why the URL's robots.txt couldn't be read, or None if it was."""
        return self.unread.get(site_of(url))

    def read(self, site: str) -> RobotFileParser | None:
        parser = RobotFileParser()
        try:
            body = read_url(
                request(f"{site}/robots.txt"), TIMEOUT_SECONDS, 500_000, ATTEMPTS
            )
            parser.parse(body.body.decode("utf-8", errors="replace").splitlines())
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                # Refused, not missing: the site is saying no.
                self.forbidden[site] = error.code
                parser.parse(["User-agent: *", "Disallow: /"])
            elif 400 <= error.code < 500:
                parser.parse([])  # no robots.txt: everything is allowed
            else:
                self.unread[site] = f"HTTP {error.code}"
                return None
        except urllib.error.URLError as error:
            self.unread[site] = f"{type(error.reason).__name__}: {error.reason}"
            return None
        except (TimeoutError, ConnectionError, ValueError) as error:
            self.unread[site] = f"{type(error).__name__}: {error}"
            return None
        finally:
            # The robots.txt request counts: the first page waits its turn too.
            self.last_asked[site] = time.monotonic()
            time.sleep(self.pause)
        return parser


def in_turn[T](items: list[T], site: Callable[[T], str]) -> list[T]:
    """Order items one site at a time in turn: a1, b1, c1, a2, c2, a3.

    Each site keeps its own order. A site with a long Crawl-delay then waits
    while the other sites are asked, rather than holding up the whole run.
    """
    queues: dict[str, list[T]] = {}
    for item in items:
        queues.setdefault(site(item), []).append(item)
    rounds = zip_longest(*queues.values())
    return [item for round_ in rounds for item in round_ if item is not None]


def tidy(raw: str) -> str:
    """Return the words one block per line, spaces collapsed and blank lines dropped.

    A NUL character becomes a space: pypdf writes one in place of a space in
    some PDFs (California's 2026 voter guide), and PostgreSQL text can't
    hold one, so a single NUL would stop the run when the page is stored.
    """
    lines = (" ".join(line.replace("\x00", " ").split()) for line in raw.splitlines())
    return "\n".join(line for line in lines if line)


def html_text(body: bytes) -> str:
    """Return a web page's words, one block per line, without the site around them."""
    soup = BeautifulSoup(body, "html.parser")
    for element in soup.find_all(PAGE_CHROME):
        element.decompose()
    main = soup.find("main") or soup.body or soup
    return tidy(main.get_text("\n"))


def pdf_text(body: bytes) -> str:
    """Return a PDF's words, page by page. Raises PdfReadError for a broken file."""
    reader = PdfReader(io.BytesIO(body))
    if reader.is_encrypted:
        reader.decrypt("")  # many state PDFs are "encrypted" with no password
    return tidy("\n".join(page.extract_text() or "" for page in reader.pages))


def xml_text(body: bytes) -> str:
    """Return an XML document's words, such as a statute Utah publishes as XML.

    Each element starts a new line, so a section's heading and its text don't
    run together. ElementTree never fetches external entities, and the expat
    bundled with Python 3.13 refuses entity-expansion bombs. Raises
    ValueError for a body that isn't well-formed XML.
    """
    try:
        root = ElementTree.fromstring(body)
    except ElementTree.ParseError as error:
        raise ValueError(f"not well-formed XML: {error}") from None
    parts: list[str] = []

    def walk(element: ElementTree.Element) -> None:
        parts.append("\n")
        parts.append(element.text or "")
        for child in element:
            walk(child)
            parts.append(child.tail or "")

    walk(root)
    return tidy("".join(parts))


def read_page(body: bytes) -> tuple[str, str]:
    """Return (content type, text) for a downloaded body, judged by its first bytes.

    Any other body that starts with a tag is XML: Utah's statutes start with
    <title number="67"> and no XML declaration. Raises ValueError for
    anything else: JSON, CSV, a spreadsheet.
    """
    start = body[:1024].lstrip().lower()
    if body.startswith(b"%PDF-"):
        return "application/pdf", pdf_text(body)
    if start.startswith((b"<!doctype html", b"<html")) or b"<html" in start:
        return "text/html", html_text(body)
    if start.startswith(b"<"):
        return "application/xml", xml_text(body)
    raise ValueError("neither a PDF, a web page nor XML")


def fetch_page(url: str, robots: Robots) -> dict:
    """Download one page and return its state_source_pages row."""
    row = {
        "url": url,
        "status": "ok",
        "content_type": None,
        "text": None,
        "sha256": None,
        "error": None,
    }
    if not robots.allows(url):
        reason = robots.unreadable(url)
        if reason is not None:
            return row | {
                "status": "failed",
                "error": f"robots.txt could not be read ({reason})",
            }
        return row | {"status": "robots", "error": robots.refused(url)}
    try:
        download = read_url(
            request(url),
            TIMEOUT_SECONDS,
            MAX_BYTES,
            ATTEMPTS,
            before_attempt=partial(robots.wait, url),
            before_redirect=robots.follow,
        )
    except RedirectRefused as refusal:
        # A page that redirects to a closed host is closed too, and the
        # closed host is never asked for it.
        status = "failed" if robots.unreadable(refusal.url) else "robots"
        return row | {
            "status": status,
            "error": f"redirects to {host_of(refusal.url)}, where {refusal.reason}",
        }
    except urllib.error.HTTPError as error:
        return row | {"status": "failed", "error": f"HTTP {error.code}"}
    except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as error:
        return row | {"status": "failed", "error": f"{type(error).__name__}: {error}"}

    try:
        content_type, text = read_page(download.body)
    except ValueError as error:
        return row | {"status": "unsupported", "error": str(error)}
    except PdfReadError as error:
        return row | {"status": "failed", "error": f"PDF could not be read: {error}"}
    if len(text) < MIN_CHARACTERS:
        likely = (
            "a scanned PDF has none"
            if content_type == "application/pdf"
            else "a page built by JavaScript has none until a browser runs it"
        )
        return row | {
            "status": "empty",
            "content_type": content_type,
            "error": f"{len(text)} characters of text ({likely})",
        }
    sha256 = hashlib.sha256(text.encode()).hexdigest()
    return row | {"content_type": content_type, "text": text, "sha256": sha256}


def fetch_all(
    conn: psycopg.Connection,
    refetch_all: bool = False,
    limit: int | None = None,
    robots: Robots | None = None,
) -> dict[str, int]:
    """Fetch the pages that need it, one recorded run, committing after each page.

    Returns how many pages ended with each status.
    """
    robots = robots or Robots()
    urls = [
        url
        for (url,) in conn.execute(
            PAGES_TO_FETCH_SQL, {"all": refetch_all, "refetch_days": REFETCH_DAYS}
        )
    ][:limit]
    urls = in_turn(urls, site_of)
    robots.prime(urls)
    counts: dict[str, int] = {}
    with record_run(conn, JOB, f"{len(urls)} pages") as run:
        for number, url in enumerate(urls, start=1):
            row = fetch_page(url, robots)
            conn.execute(UPSERT_PAGE_SQL, row)
            run.rows_loaded += 1
            run.commit(conn)
            counts[row["status"]] = counts.get(row["status"], 0) + 1
            logger.info("%d/%d %s %s", number, len(urls), row["status"], url)
    return counts


def report(conn: psycopg.Connection) -> None:
    """Print each page that can't be used, and each office left with no text."""
    unusable = conn.execute(UNUSABLE_SQL).fetchall()
    if unusable:
        print(
            f"\n{len(unusable)} pages can't be used (status, address, reason, offices):"
        )
        for status, url, error, offices in unusable:
            print(f"  {status:<11} {url}\n              {error}; cited by {offices}")
    without = conn.execute(OFFICES_WITHOUT_TEXT_SQL).fetchall()
    if without:
        print(f"\n{len(without)} offices have no usable page yet:")
        print("  " + ", ".join(f"{fips} {slug}" for fips, slug in without))


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--all", action="store_true", help="fetch every page again")
    parser.add_argument("--limit", type=int, help="fetch at most this many pages")
    args = parser.parse_args()

    with connect() as conn:
        counts = fetch_all(conn, refetch_all=args.all, limit=args.limit)
        print(
            "Fetched "
            + ", ".join(f"{count} {status}" for status, count in sorted(counts.items()))
            if counts
            else "Nothing to fetch."
        )
        report(conn)


if __name__ == "__main__":
    sys.exit(main())
