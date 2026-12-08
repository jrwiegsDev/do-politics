"""Tests for the job that downloads the official pages state offices cite.

No test touches the network: read_url is replaced, and the PDFs are tiny
ones built here.
"""

import ssl
import urllib.error
from email.message import Message
from types import SimpleNamespace

import pytest
from helpers import add_state_office, last_run

from ingest import office_sources
from ingest.fetch import Download

LONG = "The Treasurer keeps the state's money and invests it for the people. " * 5


def pdf(text: str) -> bytes:
    """Build a one-page PDF whose page shows the text, as a real file does."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792]"
            b" /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
    ]
    body, offsets = b"%PDF-1.4\n", []
    for number, content in enumerate(objects, start=1):
        offsets.append(len(body))
        body += b"%d 0 obj\n" % number + content + b"\nendobj\n"
    xref = len(body)
    body += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    body += b"".join(b"%010d 00000 n \n" % offset for offset in offsets)
    body += b"trailer\n<< /Size %d /Root 1 0 R >>\n" % (len(objects) + 1)
    return body + b"startxref\n%d\n%%%%EOF\n" % xref


def page(words: str) -> bytes:
    return (
        "<!DOCTYPE html><html><head><title>Treasurer</title>"
        "<script>track()</script><style>p{}</style></head><body>"
        "<header>Site menu</header><nav>Home | About</nav>"
        f"<main><h1>Office of the Treasurer</h1><p>{words}</p></main>"
        "<footer>Copyright</footer></body></html>"
    ).encode()


def http_error(url: str, code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "error", Message(), None)


class AllowAll(office_sources.Robots):
    def __init__(self) -> None:
        super().__init__(pause=0)

    def allows(self, url: str) -> bool:
        return True

    def prime(self, urls: list[str]) -> None:
        pass


def answer(monkeypatch, result) -> list[int]:
    """Make read_url return the body, or raise the error, for every address.

    Returns the list that collects the attempts each call asked for.
    """
    attempts_asked = []

    def read_url(
        request,
        timeout,
        max_bytes=None,
        attempts=4,
        before_attempt=None,
        before_redirect=None,
    ):
        if before_attempt is not None:
            before_attempt()
        attempts_asked.append(attempts)
        if isinstance(result, Exception):
            raise result
        return Download(request.full_url, result)

    monkeypatch.setattr(office_sources, "read_url", read_url)
    return attempts_asked


# Reading a body


def test_a_web_page_keeps_its_words_and_drops_the_site_around_them():
    text = office_sources.html_text(page("It keeps the money."))

    assert text == "Office of the Treasurer\nIt keeps the money."


def test_a_page_wrapped_in_one_form_keeps_its_words():
    # ASP.NET sites, such as legis.la.gov, put the whole page inside a form.
    body = (
        b'<!DOCTYPE html><html><body><form method="post" action="./Law.aspx">'
        b'<input type="hidden" name="__VIEWSTATE" value="abc123">'
        b"<main><p>RS 18:422. The secretary of state shall</p></main>"
        b'<input type="text" name="search"><button>Search</button>'
        b"</form></body></html>"
    )

    assert office_sources.html_text(body) == "RS 18:422. The secretary of state shall"


def test_a_pdf_is_read_with_pypdf():
    assert office_sources.pdf_text(pdf("Article V. The executive")) == (
        "Article V. The executive"
    )


def test_a_nul_character_becomes_a_space():
    # pypdf wrote "small\x00business" in California's voter guide, and
    # PostgreSQL text can't hold a NUL.
    assert office_sources.tidy("small\x00business\n\x00\n  owner  ") == (
        "small business\nowner"
    )
    assert "\x00" not in office_sources.html_text(page("small\x00business"))


def test_the_body_itself_says_what_it_is():
    assert office_sources.read_page(pdf("Words"))[0] == "application/pdf"
    assert office_sources.read_page(page("Words"))[0] == "text/html"
    assert office_sources.read_page(b"<title><p>Words</p></title>")[0] == (
        "application/xml"
    )
    with pytest.raises(ValueError, match="neither a PDF, a web page nor XML"):
        office_sources.read_page(b'{"json": true}')


def test_an_xml_statute_is_read_one_element_per_line():
    # Utah publishes its code as XML with no declaration, starting at <title>.
    body = (
        b'<title number="67"><catchline>State Officers</catchline>'
        b'<section number="67-1-1"><catchline>General powers.</catchline>'
        b"<tab/>The governor:<subsection>shall supervise the officers;"
        b"</subsection></section></title>"
    )

    assert office_sources.read_page(body) == (
        "application/xml",
        "State Officers\nGeneral powers.\nThe governor:\nshall supervise the officers;",
    )


def test_a_body_that_starts_like_xml_but_is_broken_is_unsupported(monkeypatch):
    answer(monkeypatch, b"<title>never closed")

    row = office_sources.fetch_page("https://example.gov/code.xml", AllowAll())

    assert row["status"] == "unsupported"
    assert "not well-formed XML" in row["error"]


# One page


def test_a_page_with_enough_words_is_kept_with_its_hash(monkeypatch):
    answer(monkeypatch, page(LONG))

    row = office_sources.fetch_page("https://example.gov/treasurer", AllowAll())

    assert row["status"] == "ok"
    assert row["content_type"] == "text/html"
    assert LONG.strip() in row["text"]
    assert len(row["sha256"]) == 64


def test_a_pdf_with_no_words_is_empty(monkeypatch):
    answer(monkeypatch, pdf(""))

    row = office_sources.fetch_page("https://example.gov/scan.pdf", AllowAll())

    assert row["status"] == "empty"
    assert row["text"] is None
    assert "scanned PDF" in row["error"]


def test_a_web_page_with_no_words_says_javascript_may_build_it(monkeypatch):
    shell = b'<!DOCTYPE html><html><body><div id="root"></div></body></html>'
    answer(monkeypatch, shell)

    row = office_sources.fetch_page("https://example.gov/app", AllowAll())

    assert row["status"] == "empty"
    assert "JavaScript" in row["error"]
    assert "PDF" not in row["error"]


def test_pages_and_robots_txt_get_two_short_tries(monkeypatch):
    # A page that waits for the next run shouldn't cost minutes in this one.
    attempts_asked = answer(monkeypatch, page(LONG))

    office_sources.fetch_page("https://example.gov/treasurer", AllowAll())
    office_sources.Robots(pause=0).read("https://example.gov")

    assert attempts_asked == [2, 2]
    assert office_sources.TIMEOUT_SECONDS == 20


def test_a_page_that_is_neither_pdf_nor_html_is_unsupported(monkeypatch):
    answer(monkeypatch, b"PK\x03\x04 a zip file")

    row = office_sources.fetch_page("https://example.gov/file.zip", AllowAll())

    assert row["status"] == "unsupported"


def test_a_page_that_fails_to_download_says_why(monkeypatch):
    answer(
        monkeypatch,
        http_error("https://example.gov/gone", 404),
    )

    row = office_sources.fetch_page("https://example.gov/gone", AllowAll())

    assert row == {
        "url": "https://example.gov/gone",
        "status": "failed",
        "content_type": None,
        "text": None,
        "sha256": None,
        "error": "HTTP 404",
    }


def test_a_broken_pdf_fails(monkeypatch):
    answer(monkeypatch, b"%PDF-1.4\nnot really a pdf")

    row = office_sources.fetch_page("https://example.gov/broken.pdf", AllowAll())

    assert row["status"] == "failed"
    assert row["error"].startswith("PDF could not be read")


# robots.txt


def test_robots_txt_decides_which_pages_are_downloaded(monkeypatch):
    answer(monkeypatch, b"User-agent: *\nDisallow: /private/\n")
    robots = office_sources.Robots(pause=0)

    assert robots.allows("https://example.gov/treasurer")
    assert not robots.allows("https://example.gov/private/report.pdf")


def test_a_disallowed_page_is_never_downloaded(monkeypatch):
    answer(monkeypatch, b"User-agent: *\nDisallow: /\n")

    row = office_sources.fetch_page(
        "https://example.gov/treasurer", office_sources.Robots(pause=0)
    )

    assert row["status"] == "robots"


def test_a_site_with_no_robots_txt_allows_everything(monkeypatch):
    answer(
        monkeypatch,
        http_error("https://example.gov/robots.txt", 404),
    )

    assert office_sources.Robots(pause=0).allows("https://example.gov/treasurer")


def test_a_robots_txt_that_cannot_be_read_allows_nothing(monkeypatch):
    answer(
        monkeypatch,
        http_error("https://example.gov/robots.txt", 503),
    )

    assert not office_sources.Robots(pause=0).allows("https://example.gov/treasurer")


def test_a_page_whose_robots_txt_cannot_be_read_fails_and_says_why(monkeypatch):
    # ilga.gov's certificate didn't verify; that isn't the site saying no.
    tls = urllib.error.URLError(ssl.SSLCertVerificationError(1, "verify failed"))
    answer(monkeypatch, tls)

    row = office_sources.fetch_page(
        "https://example.gov/treasurer", office_sources.Robots(pause=0)
    )

    assert row["status"] == "failed"
    assert row["error"].startswith("robots.txt could not be read (SSLCertVerif")


def test_a_page_robots_txt_refuses_is_robots(monkeypatch):
    answer(monkeypatch, b"User-agent: *\nDisallow: /\n")

    row = office_sources.fetch_page(
        "https://example.gov/treasurer", office_sources.Robots(pause=0)
    )

    assert row["status"] == "robots"
    assert row["error"].startswith("robots.txt disallows this page for DoPolitics")


@pytest.mark.parametrize(
    ("rules", "who"),
    [
        ("User-agent: Claude-User\nDisallow: /", "Claude-User"),
        ("User-agent: Claude-Web\nDisallow: /treasurer", "Claude-Web"),
        ("User-agent: ChatGPT-User\nDisallow: /", "ChatGPT-User"),
        ("User-agent: Perplexity-User\nDisallow: /", "Perplexity-User"),
    ],
)
def test_a_site_that_turns_away_ai_agents_is_closed(monkeypatch, rules, who):
    # The words go to Claude, so these sites' wishes count as much as ours.
    answer(monkeypatch, rules.encode())

    row = office_sources.fetch_page(
        "https://example.gov/treasurer", office_sources.Robots(pause=0)
    )

    assert row["status"] == "robots"
    assert row["error"].startswith("robots.txt disallows")
    assert row["error"].endswith(f" for {who}")


def test_blocking_chatgpt_from_one_folder_does_not_close_the_site(monkeypatch):
    answer(monkeypatch, b"User-agent: ChatGPT-User\nDisallow: /private/\n")

    assert office_sources.Robots(pause=0).allows("https://example.gov/treasurer")


def test_robots_txt_is_read_once_per_site(monkeypatch):
    reads = []

    def read_url(
        request,
        timeout,
        max_bytes=None,
        attempts=4,
        before_attempt=None,
        before_redirect=None,
    ):
        if before_attempt is not None:
            before_attempt()
        reads.append(request.full_url)
        return Download(request.full_url, b"User-agent: *\nAllow: /\n")

    monkeypatch.setattr(office_sources, "read_url", read_url)
    robots = office_sources.Robots(pause=0)

    robots.allows("https://example.gov/a")
    robots.allows("https://example.gov/b")
    robots.allows("https://other.gov/c")

    assert reads == ["https://example.gov/robots.txt", "https://other.gov/robots.txt"]


# Which pages are fetched, and what is stored


def fetched(monkeypatch) -> list[str]:
    """Answer every download with a good page and record the addresses asked for."""
    asked: list[str] = []

    def read_url(
        request,
        timeout,
        max_bytes=None,
        attempts=4,
        before_attempt=None,
        before_redirect=None,
    ):
        if before_attempt is not None:
            before_attempt()
        asked.append(request.full_url)
        return Download(request.full_url, page(LONG))

    monkeypatch.setattr(office_sources, "read_url", read_url)
    return asked


def store(conn, url: str, status: str = "ok", days_old: int = 0) -> None:
    text, sha = (LONG, "a" * 64) if status == "ok" else (None, None)
    conn.execute(
        """
        INSERT INTO state_source_pages (url, status, text, sha256, fetched_at)
        VALUES (%s, %s, %s, %s, now() - make_interval(days => %s))
        """,
        [url, status, text, sha, days_old],
    )
    conn.commit()


def test_each_cited_page_is_fetched_once_and_stored(committing_conn, monkeypatch):
    constitution = "https://example.gov/constitution.pdf"
    add_state_office(
        committing_conn, "governor", "Governor", source_urls=(constitution,)
    )
    add_state_office(
        committing_conn,
        "treasurer",
        "Treasurer",
        source_urls=(constitution, "https://example.gov/treasurer"),
    )
    committing_conn.commit()
    asked = fetched(monkeypatch)

    counts = office_sources.fetch_all(committing_conn, robots=AllowAll())

    assert counts == {"ok": 2}
    assert asked == [constitution, "https://example.gov/treasurer"]
    rows = committing_conn.execute(
        "SELECT url, status, content_type FROM state_source_pages ORDER BY url"
    ).fetchall()
    assert rows == [
        (constitution, "ok", "text/html"),
        ("https://example.gov/treasurer", "ok", "text/html"),
    ]
    assert last_run(committing_conn)["rows_loaded"] == 2


def test_a_fresh_good_page_is_not_fetched_again(committing_conn, monkeypatch):
    add_state_office(
        committing_conn,
        "governor",
        "Governor",
        source_urls=(
            "https://example.gov/fresh",
            "https://example.gov/stale",
            "https://example.gov/refused",
        ),
    )
    committing_conn.commit()
    store(committing_conn, "https://example.gov/fresh")
    store(committing_conn, "https://example.gov/stale", days_old=31)
    store(committing_conn, "https://example.gov/refused", status="robots")
    asked = fetched(monkeypatch)

    office_sources.fetch_all(committing_conn, robots=AllowAll())

    assert asked == ["https://example.gov/refused", "https://example.gov/stale"]


def test_all_fetches_every_page_again(committing_conn, monkeypatch):
    add_state_office(
        committing_conn, "governor", "Governor", source_urls=("https://example.gov/a",)
    )
    committing_conn.commit()
    store(committing_conn, "https://example.gov/a")
    asked = fetched(monkeypatch)

    office_sources.fetch_all(committing_conn, refetch_all=True, robots=AllowAll())

    assert asked == ["https://example.gov/a"]


def test_every_kind_of_office_is_fetched_boards_too(committing_conn, monkeypatch):
    # Elected boards are on the site since DP-14, so their pages are read
    # for office copy like every other office's.
    add_state_office(
        committing_conn,
        "board-of-education",
        "Member of the Board of Education",
        category="board",
        source_urls=("https://example.gov/board",),
    )
    add_state_office(
        committing_conn,
        "supreme-court",
        "Justice",
        category="court",
        source_urls=("https://example.gov/court",),
    )
    add_state_office(
        committing_conn,
        "state-senate",
        "State Senator",
        category="legislature",
        district_chamber="upper",
        source_urls=("https://example.gov/senate",),
    )
    committing_conn.commit()
    asked = fetched(monkeypatch)

    office_sources.fetch_all(committing_conn, robots=AllowAll())

    assert sorted(asked) == [
        "https://example.gov/board",
        "https://example.gov/court",
        "https://example.gov/senate",
    ]


def test_the_report_names_unusable_pages_and_offices_left_without_text(
    committing_conn, capsys
):
    add_state_office(
        committing_conn,
        "governor",
        "Governor",
        source_urls=("https://example.gov/good",),
    )
    add_state_office(
        committing_conn,
        "auditor",
        "Auditor",
        source_urls=("https://example.gov/scan.pdf",),
    )
    committing_conn.commit()
    store(committing_conn, "https://example.gov/good")
    store(committing_conn, "https://example.gov/scan.pdf", status="empty")

    office_sources.report(committing_conn)

    out = capsys.readouterr().out
    assert "1 pages can't be used" in out
    assert "empty       https://example.gov/scan.pdf" in out
    assert "cited by 17 auditor" in out
    assert "1 offices have no usable page yet:\n  17 auditor" in out


# Hosts run by the same organization (Joe's rule, 2026-12-05)


@pytest.mark.parametrize(
    ("host", "organization"),
    [
        ("www.knoxcounty.org", "knoxcounty.org"),
        ("criminalcourt.knoxcounty.org", "knoxcounty.org"),
        ("lrl.texas.gov", "lrl.texas.gov"),
        ("sos.texas.gov", "sos.texas.gov"),
        ("www.sco.ca.gov", "sco.ca.gov"),
        ("courts.idaho.gov", "courts.idaho.gov"),
        ("www.iowacourts.state.ia.us", "iowacourts.state.ia.us"),
        ("sos.wyo.gov", "sos.wyo.gov"),
        ("www.texas.gov", "www.texas.gov"),
        ("iowacourts.gov", "iowacourts.gov"),
    ],
)
def test_the_organization_is_the_domain_or_the_agency_on_a_state_portal(
    host, organization
):
    assert office_sources.organization(host) == organization


def answer_by_address(monkeypatch, bodies: dict) -> list[str]:
    """Answer each address with its body or error; any other address is a 404.

    A body may be a (final address, body) pair, for a redirect. Returns the
    list of addresses asked for.
    """
    asked: list[str] = []

    def read_url(
        request,
        timeout,
        max_bytes=None,
        attempts=4,
        before_attempt=None,
        before_redirect=None,
    ):
        if before_attempt is not None:
            before_attempt()
        url = request.full_url
        asked.append(url)
        result = bodies.get(url, http_error(url, 404))
        if isinstance(result, Exception):
            raise result
        if isinstance(result, tuple):
            final, body = result
            if before_redirect is not None:
                before_redirect(final)
            asked.append(final)
            return Download(final, body)
        return Download(url, result)

    monkeypatch.setattr(office_sources, "read_url", read_url)
    return asked


CLOSED = b"User-agent: Claude-User\nDisallow: /\n"


def test_a_host_run_by_the_same_organization_as_a_closed_host_is_closed(
    monkeypatch,
):
    # www.knoxcounty.org is closed; nothing cites it, but it closes its siblings.
    answer_by_address(
        monkeypatch,
        {
            "https://www.knoxcounty.org/robots.txt": CLOSED,
            "https://criminalcourt.knoxcounty.org/robots.txt": b"User-agent: *\n",
        },
    )
    url = "https://criminalcourt.knoxcounty.org/clerk"
    robots = office_sources.Robots(pause=0)
    robots.prime([url])

    row = office_sources.fetch_page(url, robots)

    assert row["status"] == "robots"
    assert "closes www.knoxcounty.org" in row["error"]


def test_another_agency_on_a_state_portal_stays_open(monkeypatch):
    answer_by_address(
        monkeypatch,
        {
            "https://lrl.texas.gov/robots.txt": CLOSED,
            "https://sos.texas.gov/office": page(LONG),
        },
    )
    robots = office_sources.Robots(pause=0)
    robots.prime(["https://lrl.texas.gov/x", "https://sos.texas.gov/office"])

    assert not robots.allows("https://lrl.texas.gov/x")
    assert robots.allows("https://sos.texas.gov/office")


def test_a_block_on_one_folder_closes_no_sibling(monkeypatch):
    answer_by_address(
        monkeypatch,
        {
            "https://www.knoxcounty.org/robots.txt": b"User-agent: Claude-User\nDisallow: /private/\n"
        },
    )
    robots = office_sources.Robots(pause=0)
    robots.prime(["https://criminalcourt.knoxcounty.org/clerk"])

    assert robots.allows("https://criminalcourt.knoxcounty.org/clerk")


@pytest.mark.parametrize(
    "closer",
    [
        b"User-agent: *\nDisallow: /\n",
        b"User-agent: DoPolitics\nDisallow: /\n",
        http_error("https://www.knoxcounty.org/robots.txt", 403),
    ],
)
def test_a_host_closed_without_an_ai_agent_group_closes_only_itself(
    monkeypatch, closer
):
    # Joe, 2026-12-05: only an AI-agent group closes a host's siblings.
    answer_by_address(
        monkeypatch,
        {
            "https://www.knoxcounty.org/robots.txt": closer,
            "https://criminalcourt.knoxcounty.org/robots.txt": b"User-agent: *\n",
        },
    )
    robots = office_sources.Robots(pause=0)
    robots.prime(["https://criminalcourt.knoxcounty.org/clerk"])

    assert not robots.allows("https://www.knoxcounty.org/")
    assert robots.allows("https://criminalcourt.knoxcounty.org/clerk")


def test_a_robots_txt_answering_403_closes_the_site(monkeypatch):
    # Kentucky's agency sites answer robots.txt with a 403 block page.
    answer_by_address(
        monkeypatch,
        {
            "https://www.sos.ky.gov/robots.txt": http_error(
                "https://www.sos.ky.gov/robots.txt", 403
            )
        },
    )

    row = office_sources.fetch_page(
        "https://www.sos.ky.gov/about", office_sources.Robots(pause=0)
    )

    assert row == row | {"status": "robots", "error": "robots.txt answered HTTP 403"}


def test_a_page_that_redirects_to_a_closed_host_is_closed(monkeypatch):
    asked = answer_by_address(
        monkeypatch,
        {
            "https://oklahoma.gov/auditor.html": (
                "https://www.sai.ok.gov/",
                page(LONG),
            ),
            "https://www.sai.ok.gov/robots.txt": b"User-agent: *\nDisallow: /\n",
        },
    )

    row = office_sources.fetch_page(
        "https://oklahoma.gov/auditor.html", office_sources.Robots(pause=0)
    )

    assert row["status"] == "robots"
    assert row["error"].startswith("redirects to www.sai.ok.gov, where robots.txt")
    assert row["text"] is None
    assert "https://www.sai.ok.gov/" not in asked  # the closed host is never asked


# Crawl-delay


@pytest.fixture
def clock(monkeypatch):
    """A clock that moves only when the code sleeps. Returns the sleeps taken."""
    now = [1000.0]
    slept = []

    def sleep(seconds):
        if seconds > 0:
            slept.append(seconds)
            now[0] += seconds

    fake = SimpleNamespace(monotonic=lambda: now[0], sleep=sleep)
    monkeypatch.setattr(office_sources, "time", fake)
    return SimpleNamespace(now=now, slept=slept)


def robots_with(monkeypatch, rules: str, pause: float = 1.0) -> office_sources.Robots:
    """A Robots whose every robots.txt says these rules, read for example.gov."""
    answer(monkeypatch, rules.encode())
    robots = office_sources.Robots(pause=pause)
    robots.prime(["https://example.gov/page"])
    return robots


@pytest.mark.parametrize(
    ("rules", "seconds"),
    [
        ("User-agent: *\nCrawl-delay: 10\n", 10.0),
        ("User-agent: DoPolitics\nCrawl-delay: 30\n", 30.0),
        ("User-agent: *\nRequest-rate: 1/5\n", 5.0),
        ("User-agent: *\nCrawl-delay: 2\nRequest-rate: 1/5\n", 5.0),
        ("User-agent: *\nDisallow:\n", 1.0),
        ("User-agent: *\nCrawl-delay: 0\n", 1.0),
        ("User-agent: OtherBot\nCrawl-delay: 60\n", 1.0),
    ],
    ids=[
        "crawl-delay for everyone",
        "crawl-delay for us",
        "request-rate",
        "the longer of the two",
        "none asked",
        "zero asked",
        "another bot's group",
    ],
)
def test_a_site_is_asked_as_far_apart_as_it_says_and_never_closer_than_the_pause(
    monkeypatch, clock, rules, seconds
):
    robots = robots_with(monkeypatch, rules)

    assert robots.delay("https://example.gov/page") == seconds


def test_the_first_page_waits_its_turn_after_robots_txt(monkeypatch, clock):
    robots = robots_with(monkeypatch, "User-agent: *\nCrawl-delay: 10\n", pause=0)
    clock.slept.clear()
    clock.now[0] += 3  # three seconds pass after robots.txt was read

    robots.wait("https://example.gov/page")

    assert clock.slept == [7]


def test_each_later_page_waits_the_whole_delay(monkeypatch, clock):
    robots = robots_with(monkeypatch, "User-agent: *\nCrawl-delay: 10\n", pause=0)
    clock.slept.clear()

    robots.wait("https://example.gov/one")
    robots.wait("https://example.gov/two")

    assert clock.slept == [10, 10]


def test_sites_do_not_wait_for_each_other(monkeypatch, clock):
    answer(monkeypatch, b"User-agent: *\nCrawl-delay: 10\n")
    robots = office_sources.Robots(pause=0)
    robots.prime(["https://a.example.gov/page", "https://b.example.gov/page"])
    clock.now[0] += 10
    clock.slept.clear()

    robots.wait("https://a.example.gov/page")
    robots.wait("https://b.example.gov/page")

    assert clock.slept == []


def test_fetching_a_page_waits_its_turn_before_downloading(monkeypatch, clock):
    robots = robots_with(monkeypatch, "User-agent: *\nCrawl-delay: 10\n", pause=0)
    clock.slept.clear()

    office_sources.fetch_page("https://example.gov/one", robots)
    office_sources.fetch_page("https://example.gov/two", robots)

    assert clock.slept == [10, 10]


def test_a_retry_after_a_failed_download_waits_the_whole_delay_too(monkeypatch, clock):
    # The real read_url this time, with its own backoff made instant, so
    # every second slept is the robots.txt wait.
    robots = office_sources.Robots(pause=0)
    rules = office_sources.RobotFileParser()
    rules.parse(["User-agent: *", "Crawl-delay: 10"])
    robots.sites["https://example.gov"] = rules
    robots.last_asked["https://example.gov"] = clock.now[0]
    outcomes = [urllib.error.URLError("connection reset"), page(LONG)]

    class Answer:
        def __init__(self, body):
            self.body, self.url = body, "https://example.gov/page"

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, size=-1):
            return self.body

    def urlopen(request, timeout, context=None):
        outcome = outcomes.pop(0)
        if isinstance(outcome, BaseException):
            raise outcome
        return Answer(outcome)

    # fetch_page checks redirects, so read_url opens through checked_opener.
    monkeypatch.setattr(
        "ingest.fetch.checked_opener",
        lambda before_redirect, context=None: SimpleNamespace(open=urlopen),
    )
    monkeypatch.setattr("ingest.fetch.backoff_delay", lambda attempt: 0)

    row = office_sources.fetch_page("https://example.gov/page", robots)

    assert row["status"] == "ok"
    assert clock.slept == [10, 10]  # before the first try, and before the retry


def test_a_redirect_on_the_same_site_waits_the_whole_delay_too(monkeypatch, clock):
    asked = answer_by_address(
        monkeypatch,
        {
            "https://example.gov/robots.txt": b"User-agent: *\nCrawl-delay: 10\n",
            "https://example.gov/old": ("https://example.gov/new", page(LONG)),
        },
    )

    row = office_sources.fetch_page("https://example.gov/old", office_sources.Robots(0))

    assert row["status"] == "ok"
    pages = [url for url in asked if not url.endswith("/robots.txt")]
    assert pages == ["https://example.gov/old", "https://example.gov/new"]
    assert clock.slept == [10, 10]  # before the page, and before its redirect


def test_a_site_asking_for_longer_than_the_cap_is_not_fetched(monkeypatch, clock):
    assert office_sources.MAX_CRAWL_DELAY_SECONDS == 300
    robots = robots_with(monkeypatch, "User-agent: *\nCrawl-delay: 301\n")
    asked = answer(monkeypatch, page(LONG))

    row = office_sources.fetch_page("https://example.gov/page", robots)

    assert row["status"] == "robots"
    assert row["error"] == (
        "robots.txt asks for 301 s between requests, more than the 300 s this job waits"
    )
    assert asked == []


def test_a_site_asking_for_exactly_the_cap_is_still_fetched(monkeypatch, clock):
    robots = robots_with(monkeypatch, "User-agent: *\nCrawl-delay: 300\n")

    assert robots.allows("https://example.gov/page")


def test_pages_are_taken_one_site_at_a_time_in_turn():
    urls = [
        "https://a.gov/1",
        "https://a.gov/2",
        "https://a.gov/3",
        "https://b.gov/1",
        "https://c.gov/1",
        "https://c.gov/2",
    ]

    assert office_sources.in_turn(urls, office_sources.site_of) == [
        "https://a.gov/1",
        "https://b.gov/1",
        "https://c.gov/1",
        "https://a.gov/2",
        "https://c.gov/2",
        "https://a.gov/3",
    ]


def test_every_robots_txt_is_read_before_any_page(committing_conn, monkeypatch):
    # a.knoxcounty.org sorts first, yet www.knoxcounty.org still closes it.
    add_state_office(
        committing_conn,
        "governor",
        "Governor",
        source_urls=["https://a.knoxcounty.org/page"],
    )
    committing_conn.commit()
    asked = answer_by_address(
        monkeypatch,
        {
            "https://www.knoxcounty.org/robots.txt": CLOSED,
            "https://a.knoxcounty.org/page": page(LONG),
        },
    )

    office_sources.fetch_all(committing_conn, robots=office_sources.Robots(pause=0))

    assert "https://a.knoxcounty.org/page" not in asked
    status = committing_conn.execute(
        "SELECT status FROM state_source_pages WHERE url = %s",
        ["https://a.knoxcounty.org/page"],
    ).fetchone()
    assert status == ("robots",)
