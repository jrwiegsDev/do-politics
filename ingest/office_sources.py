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
- robots.txt is read first, once per site, and a page it disallows is never
  downloaded (status 'robots').
- Requests are paced, PAUSE_SECONDS after each, so a run asks each state's
  servers for one page at a time.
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
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree

import psycopg
from bs4 import BeautifulSoup
from pypdf import PdfReader
from pypdf.errors import PdfReadError

from ingest.db import connect
from ingest.fetch import read_url
from ingest.logs import configure_logging
from ingest.runs import record_run
from ingest.user_agent import USER_AGENT

JOB = "office_sources"

PAUSE_SECONDS = 1.0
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
WHERE office.category IN ('statewide', 'legislature')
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
  AND office.category IN ('statewide', 'legislature')
GROUP BY page.status, page.url, page.error
ORDER BY page.status, page.url;
"""

# Offices with no page that can be used: no copy can be written for them.
OFFICES_WITHOUT_TEXT_SQL = """
SELECT office.state_fips, office.slug
FROM state_offices AS office
WHERE office.category IN ('statewide', 'legislature')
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
    """

    def __init__(self, pause: float = PAUSE_SECONDS) -> None:
        self.pause = pause
        self.sites: dict[str, RobotFileParser | None] = {}
        self.unread: dict[str, str] = {}

    def allows(self, url: str) -> bool:
        return self.refused(url) is None

    def refused(self, url: str) -> str | None:
        """Return who robots.txt turns away from the URL, or None if no one is.

        A robots.txt that couldn't be read turns everyone away ("everyone").
        """
        site = site_of(url)
        if site not in self.sites:
            self.sites[site] = self.read(site)
        parser = self.sites[site]
        if parser is None:
            return "everyone"
        for agent in (USER_AGENT, *PAGE_AGENTS):
            if not parser.can_fetch(agent, url):
                return agent
        for agent in SITE_AGENTS:
            if not parser.can_fetch(agent, f"{site}/"):
                return agent
        return None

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
            if not 400 <= error.code < 500:
                self.unread[site] = f"HTTP {error.code}"
                return None
            parser.parse([])  # no robots.txt: everything is allowed
        except urllib.error.URLError as error:
            self.unread[site] = f"{type(error.reason).__name__}: {error.reason}"
            return None
        except (TimeoutError, ConnectionError, ValueError) as error:
            self.unread[site] = f"{type(error).__name__}: {error}"
            return None
        finally:
            time.sleep(self.pause)
        return parser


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
        return row | {
            "status": "robots",
            "error": f"robots.txt disallows this page for {robots.refused(url)}",
        }
    try:
        download = read_url(request(url), TIMEOUT_SECONDS, MAX_BYTES, ATTEMPTS)
    except urllib.error.HTTPError as error:
        return row | {"status": "failed", "error": f"HTTP {error.code}"}
    except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as error:
        return row | {"status": "failed", "error": f"{type(error).__name__}: {error}"}
    finally:
        time.sleep(robots.pause)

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
