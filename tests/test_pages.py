"""Tests for the pages. The geocoder is replaced, so no test calls the Census."""

import html
import logging
import re
from datetime import date
from xml.etree import ElementTree

import pytest
from fastapi.testclient import TestClient
from helpers import (
    REP_13,
    SENATOR_A,
    SENATOR_B,
    action,
    add,
    add_action_link,
    add_bill,
    add_generated,
    add_illinois_state_officials,
    add_members,
    add_roles,
    add_state_contact,
    add_state_notice,
    add_state_office,
    add_state_official,
    add_terms,
    add_titles,
    add_vote,
    lend,
    official,
    summary,
)

from app.assets import static_url
from app.geocoder import GeocoderUnavailable
from app.main import app, get_borrow, get_conn
from app.pages import MAX_OFFSET, SITE_URL
from app.ratelimit import LOOKUP_LIMIT
from app.search import MAX_LENGTH
from ingest.congress import bill_label, ordinal, today_in_washington

CAPITOL = (-89.6548, 39.7984)
MID_ATLANTIC = (-40.0, 35.0)
STREET = "401 S 2nd St"
ADDRESS = {
    "street": STREET,
    "city": "Springfield",
    "state": "IL",
    "zip_code": "62701",
}


def seated(row):
    """Give a made-up official a term that is still running whenever the tests run."""
    return row | {"term_end": date(2099, 1, 3)}


@pytest.fixture
def client(conn):
    """A client whose requests use the test database."""
    app.dependency_overrides[get_conn] = lambda: conn
    app.dependency_overrides[get_borrow] = lambda: lend(conn)
    yield TestClient(app)
    app.dependency_overrides.clear()


def geocode_to(monkeypatch, point):
    """Make the pages' geocoder return a fixed point (or None) for any address."""
    monkeypatch.setattr("app.pages.geocode", lambda address: point)


def test_front_page_has_a_form_that_posts_the_address(client):
    response = client.get("/")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert 'method="post"' in response.text
    assert 'hx-post="/tiles/officials"' in response.text


@pytest.mark.parametrize(
    ("name", "autocomplete"),
    [
        ("street", "address-line1"),
        ("city", "address-level2"),
        ("state", "address-level1"),
        ("zip_code", "postal-code"),
    ],
)
def test_each_address_field_tells_the_browser_what_it_holds(client, name, autocomplete):
    page = client.get("/").text

    assert f'name="{name}"' in page
    assert f'autocomplete="{autocomplete}"' in page


@pytest.mark.parametrize("path", ["/", "/privacy", "/terms"])
def test_a_page_loads_nothing_from_another_site(client, path):
    # Scripts, images and stylesheets come from our own folder, so loading a
    # page tells no other site about the visit. A link the visitor chooses to
    # follow, such as the editorial policy on GitHub, is not a request.
    page = client.get(path).text

    assert 'src="http' not in page
    assert '<link rel="stylesheet" href="http' not in page
    assert "@import" not in page


def test_every_page_links_to_the_privacy_policy_and_terms(client):
    for path in ("/", "/privacy", "/terms"):
        page = client.get(path).text

        assert 'href="/privacy">Privacy</a>' in page, path
        assert 'href="/terms">Terms of Use</a>' in page, path
        assert "editorial-policy.md" in page, path


def test_the_footer_no_longer_carries_the_address_line(client):
    page = client.get("/").text

    assert "never stored" not in page


def test_privacy_policy_says_where_the_address_goes_and_what_is_kept(client):
    page = " ".join(client.get("/privacy").text.split())

    assert "<h2>Privacy Policy</h2>" in page
    assert "Census Bureau's Geocoder" in page
    assert "your congressional and state legislative districts" in page
    assert "We never store your address." in page
    assert "for about a minute" in page
    assert "for 14 days" in page
    assert "No accounts, no cookies, no analytics services, no tracking" in page
    assert "<h3>Usage counts</h3>" in page
    assert "A lookup that fails records no state at all." in page


def test_terms_of_use_name_where_the_people_come_from(client):
    page = client.get("/terms").text

    for project in (
        "unitedstates/congress-legislators",
        "openstates/people",
        "jrwiegsDev/state-officeholders",
    ):
        assert f'href="https://github.com/{project}"' in page, project


def test_terms_of_use_say_to_check_official_sources(client):
    page = " ".join(client.get("/terms").text.split())

    assert "<h2>Terms of Use</h2>" in page
    assert "Check the official source" in page
    assert "Not yet reviewed by human eyes" in page
    assert "Nothing on DoPolitics is legal advice." in page


@pytest.mark.parametrize("path", ["/privacy", "/terms"])
def test_policy_pages_point_nobody_to_github_issues(client, path):
    page = client.get(path).text

    assert "/issues" not in page


@pytest.mark.parametrize("path", ["/privacy", "/terms"])
def test_policy_pages_leave_out_questions_until_a_contact_email_is_set(
    client, monkeypatch, path
):
    monkeypatch.setattr("app.pages.CONTACT_EMAIL", "")

    page = client.get(path).text

    assert "<h3>Questions</h3>" not in page
    assert "mailto:" not in page


@pytest.mark.parametrize("path", ["/privacy", "/terms"])
def test_policy_pages_give_the_site_s_contact_email(client, path):
    page = client.get(path).text

    assert 'href="mailto:contact@dopolitics.org">contact@dopolitics.org</a>' in page


@pytest.mark.parametrize("path", ["/privacy", "/terms"])
def test_policy_pages_give_the_contact_email_once_it_is_set(client, monkeypatch, path):
    monkeypatch.setattr("app.pages.CONTACT_EMAIL", "privacy@example.test")

    page = client.get(path).text

    assert "<h3>Questions</h3>" in page
    assert 'href="mailto:privacy@example.test">privacy@example.test</a>' in page


@pytest.mark.parametrize("path", ["/privacy", "/terms"])
def test_policy_pages_have_their_own_title(client, path):
    page = client.get(path).text

    assert "· DoPolitics</title>" in page


def test_stylesheet_and_script_are_served_from_our_own_folder(client):
    assert client.get("/static/style.css").status_code == 200
    assert client.get("/static/htmx.min.js").status_code == 200


def test_every_page_points_to_the_icon_in_our_own_folder(client):
    for path in ("/", "/privacy", "/terms"):
        page = client.get(path).text

        assert (
            f'<link rel="icon" href="{static_url("favicon.svg")}" type="image/svg+xml">'
            in page
        ), path


@pytest.mark.parametrize("path", ["/static/favicon.svg", "/favicon.ico"])
def test_the_icon_is_served_as_an_svg(client, path):
    # Many browsers and crawlers ask for /favicon.ico without reading the
    # page, so that path answers with the same icon instead of a 404.
    response = client.get(path)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("image/svg+xml")
    assert response.content.startswith(b"<svg")


def test_the_old_icon_path_stays_out_of_the_api_docs(client):
    assert "/favicon.ico" not in client.get("/openapi.json").json()["paths"]


def test_every_page_points_to_png_icons_for_safari_and_iphones(client):
    # Safari does not reliably use an SVG favicon, and iPhones use their own
    # touch icon for the Home Screen and tabs.
    for path in ("/", "/privacy", "/terms"):
        page = client.get(path).text

        assert (
            f'<link rel="icon" href="{static_url("favicon-32.png")}" type="image/png"'
            ' sizes="32x32">' in page
        ), path
        assert (
            f'<link rel="apple-touch-icon" href="{static_url("apple-touch-icon.png")}">'
            in page
        )


PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"


@pytest.mark.parametrize(
    "path",
    [
        "/static/favicon-32.png",
        "/static/apple-touch-icon.png",
        "/apple-touch-icon.png",
        "/apple-touch-icon-precomposed.png",
    ],
)
def test_the_png_icons_are_served_as_pngs(client, path):
    response = client.get(path)

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(PNG_SIGNATURE)


def png_size(data: bytes) -> tuple[int, int]:
    """Read a PNG's width and height from its header (the IHDR chunk)."""
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def test_the_touch_icon_is_a_solid_180_pixel_square(client):
    # iOS fills transparent pixels with black, so the touch icon has no alpha
    # channel. PNG color type 2 is RGB; 6 would be RGB with alpha.
    data = client.get("/apple-touch-icon.png").content

    assert png_size(data) == (180, 180)
    assert data[25] == 2


def test_the_touch_icon_paths_stay_out_of_the_api_docs(client):
    paths = client.get("/openapi.json").json()["paths"]

    assert "/apple-touch-icon.png" not in paths
    assert "/apple-touch-icon-precomposed.png" not in paths


def test_robots_txt_lets_crawlers_read_the_pages_but_not_the_tiles(client):
    response = client.get("/robots.txt")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    lines = response.text.splitlines()
    assert lines[0] == "User-agent: *"
    # A crawler opening a bill tile would be counted as a reader of the bill.
    assert "Disallow: /tiles/" in lines
    assert "Disallow: /bills/" in lines
    assert "Disallow: /" not in lines
    assert f"Sitemap: {SITE_URL}/sitemap.xml" in lines


def sitemap_urls(client) -> list[str]:
    """Return the page addresses the sitemap lists, in order."""
    response = client.get("/sitemap.xml")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")
    root = ElementTree.fromstring(response.content)
    namespace = {"s": "http://www.sitemaps.org/schemas/sitemap/0.9"}
    return ["".join(loc.itertext()) for loc in root.findall("s:url/s:loc", namespace)]


def test_the_sitemap_lists_the_three_pages_at_the_public_address(client):
    assert sitemap_urls(client) == [
        f"{SITE_URL}/",
        f"{SITE_URL}/privacy",
        f"{SITE_URL}/terms",
    ]


def test_every_page_in_the_sitemap_loads(client):
    # A sitemap entry that answers 404 is reported as an error by Google.
    for url in sitemap_urls(client):
        path = url.removeprefix(SITE_URL)
        assert client.get(path).status_code == 200, path


def test_robots_and_sitemap_stay_out_of_the_api_docs(client):
    paths = client.get("/openapi.json").json()["paths"]

    assert "/robots.txt" not in paths
    assert "/sitemap.xml" not in paths


def meta_content(page: str, attribute: str, name: str) -> str:
    """Return the content of the <meta> tag whose name or property is name."""
    match = re.search(
        rf'<meta {attribute}="{re.escape(name)}" content="([^"]*)">', page
    )
    assert match, name
    return match.group(1)


@pytest.mark.parametrize("path", ["/", "/privacy", "/terms"])
def test_every_page_names_its_public_address(client, path):
    # The query string is left off, so a shared link with one is still
    # listed as the page itself.
    page = client.get(path, params={"utm_source": "linkedin"}).text

    assert f'<link rel="canonical" href="{SITE_URL}{path}">' in page
    assert meta_content(page, "property", "og:url") == f"{SITE_URL}{path}"


@pytest.mark.parametrize("path", ["/", "/privacy", "/terms"])
def test_every_page_has_a_description_and_a_link_preview(client, path):
    page = client.get(path).text
    title = re.search(r"<title>(.*)</title>", page)
    assert title
    description = meta_content(page, "name", "description")

    # Google cuts a description off after about 160 characters.
    assert 50 < len(description) <= 160, description
    assert meta_content(page, "property", "og:title") == title.group(1)
    assert meta_content(page, "property", "og:description") == description
    # The site reading the tag is not on this page, so the image address
    # must be absolute.
    assert meta_content(page, "property", "og:image") == (
        SITE_URL + static_url("social-card.png")
    )
    assert meta_content(page, "name", "twitter:card") == "summary_large_image"


def test_each_page_describes_itself(client):
    descriptions = {
        meta_content(client.get(path).text, "name", "description")
        for path in ("/", "/privacy", "/terms")
    }

    assert len(descriptions) == 3


def test_the_link_preview_card_is_1200_by_630(client):
    # The size LinkedIn, Facebook and X ask for, and what og:image:width and
    # og:image:height in base.html say.
    response = client.get("/static/social-card.png")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    assert png_size(response.content) == (1200, 630)


def test_every_page_links_to_the_source_code(client):
    for path in ("/", "/privacy", "/terms"):
        page = client.get(path).text

        assert 'href="https://github.com/jrwiegsDev/do-politics"' in page, path
        assert f">Source code{NEW_TAB}</a>" in page, path


# Read only by screen readers: a sighted visitor sees the new tab open.
NEW_TAB = '<span class="visually-hidden"> (opens in a new tab)</span>'


def outside_links(html: str) -> list[str]:
    """Return each link to another site, from its opening tag to its </a>."""
    return re.findall(r'<a href="https?://.*?</a>', html, re.DOTALL)


def test_every_outside_link_opens_in_a_new_tab_and_says_so(client, conn):
    add_pat(conn)
    add_bill(conn)
    pages = [client.get(path).text for path in ("/", "/privacy", "/terms")]
    pages.append(client.get(f"/tiles/members/{PAT}").text)
    pages.append(client.get(BILL).text)
    links = [link for page in pages for link in outside_links(page)]

    assert len(links) >= 10
    for link in links:
        assert 'rel="noopener" target="_blank"' in link, link
        assert link.endswith(f"{NEW_TAB}</a>"), link


def test_officials_tile_lists_the_senators_and_the_representative(
    client, conn, monkeypatch
):
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    geocode_to(monkeypatch, CAPITOL)

    response = client.post("/tiles/officials", data=ADDRESS)

    assert response.status_code == 200
    assert "Congressional District 13" in response.text
    assert "Alex Senator" in response.text
    assert "Blake Senator" in response.text
    assert "Casey Rep" in response.text
    assert "vacant" not in response.text


def test_officials_tile_is_a_fragment_not_a_whole_page(client, conn, monkeypatch):
    add(conn, seated(SENATOR_A))
    geocode_to(monkeypatch, CAPITOL)

    response = client.post("/tiles/officials", data=ADDRESS)

    assert "<html" not in response.text


def test_officials_tile_says_when_the_house_seat_is_vacant(client, conn, monkeypatch):
    add(conn, seated(SENATOR_A), seated(SENATOR_B))
    geocode_to(monkeypatch, CAPITOL)

    response = client.post("/tiles/officials", data=ADDRESS)

    assert response.status_code == 200
    assert "This House seat is currently vacant." in response.text


UPDATING = "A new term has begun; we're updating this seat."


def test_officials_tile_says_a_seat_is_being_updated_once_its_term_ends(
    client, conn, monkeypatch
):
    # As on January 3, before the new members are loaded: calling every seat
    # vacant would be wrong.
    yesterday = {"term_end": today_in_washington()}
    add(conn, seated(SENATOR_A), SENATOR_B | yesterday, REP_13 | yesterday)
    geocode_to(monkeypatch, CAPITOL)

    text = client.post("/tiles/officials", data=ADDRESS).text

    assert "vacant." not in text
    assert "Alex Senator" in text
    assert "Blake Senator" not in text
    assert "Casey Rep" not in text
    assert html.unescape(text).count(UPDATING) == 2


def test_officials_tile_says_a_state_office_is_being_updated(client, conn, monkeypatch):
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    ended = [(None, today_in_washington())]
    governor = add_state_office(conn, "governor", "Governor")
    add_state_official(conn, governor, "Harper Governor", terms=ended)
    court = add_state_office(
        conn, "supreme-court", "Justice of the Supreme Court", "court"
    )
    add_state_official(conn, court, "Sam Justice", terms=ended)
    geocode_to(monkeypatch, CAPITOL)

    response = client.post("/tiles/officials", data=ADDRESS)

    assert response.status_code == 200
    text = html.unescape(response.text)
    assert "Harper Governor" not in text
    assert "Sam Justice" not in text
    statewide, courts = text.split("Courts and commissions", 1)
    assert UPDATING in statewide.split("Statewide", 1)[1]
    assert "Governor" in statewide.split("Statewide", 1)[1]
    assert "Supreme Court" in courts
    assert UPDATING in courts


def test_officials_tile_says_a_legislature_seat_is_being_updated(
    client, conn, monkeypatch
):
    # Nobody is listed in either chamber: the section still shows, and it
    # doesn't claim a new term has begun, since the seat could be vacant.
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    add_state_office(conn, "state-senate", "State Senator", "legislature", "upper")
    add_state_office(
        conn, "state-house", "State Representative", "legislature", "lower"
    )
    geocode_to(monkeypatch, CAPITOL)

    response = client.post("/tiles/officials", data=ADDRESS)

    assert response.status_code == 200
    legislature = html.unescape(response.text).split("Your state legislature", 1)[1]
    assert re.findall(
        r'<div class="updating-role">([^<]+)</div>\s*<div class="vacant">([^<]+)</div>',
        legislature,
    ) == [
        ("State Senator", "We're updating this seat."),
        ("State Representative", "We're updating this seat."),
    ]
    assert UPDATING not in legislature


def test_officials_tile_says_when_a_state_seat_is_vacant(client, conn, monkeypatch):
    # state-officeholders shows the Capitol's senate seat vacant where Open
    # States still lists someone who left.
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    senate = add_state_office(
        conn, "state-senate", "State Senator", "legislature", "upper"
    )
    conn.execute(
        """
        INSERT INTO state_openstates_overrides
            (office_id, district, district_codes, kind, applies, source_urls, source)
        VALUES (%s, '48', '{048}', 'vacant', '[2026-01-01,)',
                '{https://example.gov/roster}', 'x')
        """,
        (senate,),
    )
    geocode_to(monkeypatch, CAPITOL)

    response = client.post("/tiles/officials", data=ADDRESS)

    assert response.status_code == 200
    legislature = response.text.split("Your state legislature", 1)[1]
    assert re.search(
        r'<div class="vacant">This seat is vacant\.</div>\s*'
        r'<div class="official-role">State Senator</div>',
        legislature,
    )


def test_officials_tile_lists_the_state_legislature_then_statewide_officials(
    client, conn, monkeypatch
):
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    add_illinois_state_officials(conn)
    geocode_to(monkeypatch, CAPITOL)

    text = client.post("/tiles/officials", data=ADDRESS).text

    order = [
        "In Congress",
        "Casey Rep",
        "Your state legislature",
        "State Senate District 48",
        "State House District 96",
        "Frankie Senator",
        "State Senator (Democrat)",
        "Gale Rep",
        "State Representative (Republican)",
        "Statewide",
        "Harper Governor",
        "Governor (Democrat)",
    ]
    positions = [text.index(words) for words in order]
    assert positions == sorted(positions)
    assert "being added" not in text


def test_a_state_officials_name_opens_their_office_tile(client, conn, monkeypatch):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor")
    geocode_to(monkeypatch, CAPITOL)

    text = " ".join(client.post("/tiles/officials", data=ADDRESS).text.split())

    assert (
        '<button type="button" class="official-name"'
        f' hx-get="/tiles/state-officials/{person_id}"'
        ' hx-target="#member-tile" hx-swap="innerHTML show:top">Harper Governor</button>'
    ) in text


def test_a_seat_label_follows_the_title(client, conn, monkeypatch):
    house = add_state_office(
        conn, "state-house", "State Representative", "legislature", "lower"
    )
    add_state_official(
        conn, house, "Max Rep", district_codes=["096"], seat_label="Subdistrict A"
    )
    geocode_to(monkeypatch, CAPITOL)

    text = client.post("/tiles/officials", data=ADDRESS).text

    assert "State Representative, Subdistrict A (Democrat)" in text


def test_a_holder_of_a_nonpartisan_office_is_shown_as_nonpartisan(
    client, conn, monkeypatch
):
    court = add_state_office(
        conn, "supreme-court", "Justice of the Supreme Court", ballot="nonpartisan"
    )
    add_state_official(conn, court, "Sam Justice", party=None)
    geocode_to(monkeypatch, CAPITOL)

    text = client.post("/tiles/officials", data=ADDRESS).text

    assert "Justice of the Supreme Court (Nonpartisan)" in text


def test_a_partisan_office_holder_with_no_party_says_party_not_listed(
    client, conn, monkeypatch
):
    # A curated holder whose official page names no party: not "Nonpartisan".
    governor = add_state_office(conn, "governor", "Governor")
    add_state_official(conn, governor, "Harper Governor", party=None)
    geocode_to(monkeypatch, CAPITOL)

    text = client.post("/tiles/officials", data=ADDRESS).text

    assert '<div class="official-role">Governor (Party not listed)</div>' in text
    assert "Nonpartisan" not in text


def test_a_state_not_loaded_yet_says_its_officials_are_being_added(
    client, conn, monkeypatch
):
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    geocode_to(monkeypatch, CAPITOL)

    text = client.post("/tiles/officials", data=ADDRESS).text

    assert "State officials for Illinois are being added." in text
    assert "Your state legislature" not in text
    assert "Statewide" not in text


def test_a_section_with_nobody_in_it_is_left_out(client, conn, monkeypatch):
    governor = add_state_office(conn, "governor", "Governor")
    add_state_official(conn, governor, "Harper Governor")
    geocode_to(monkeypatch, CAPITOL)

    text = client.post("/tiles/officials", data=ADDRESS).text

    assert "Statewide" in text
    assert "Your state legislature" not in text
    assert "being added" not in text


def test_a_state_officials_name_is_shown_as_text_and_never_as_html(
    client, conn, monkeypatch
):
    governor = add_state_office(conn, "governor", "Governor")
    add_state_official(conn, governor, "<b>Harper</b>")
    geocode_to(monkeypatch, CAPITOL)

    text = client.post("/tiles/officials", data=ADDRESS).text

    assert "&lt;b&gt;Harper&lt;/b&gt;" in text
    assert "<b>Harper</b>" not in text


def test_a_name_is_shown_as_text_and_never_as_html(client, conn, monkeypatch):
    add(conn, seated(REP_13 | {"name": "<b>Casey</b>"}))
    geocode_to(monkeypatch, CAPITOL)

    response = client.post("/tiles/officials", data=ADDRESS)

    assert "&lt;b&gt;Casey&lt;/b&gt;" in response.text
    assert "<b>Casey</b>" not in response.text


def test_address_the_geocoder_cannot_match_gets_a_message_and_404(client, monkeypatch):
    geocode_to(monkeypatch, None)

    response = client.post("/tiles/officials", data=ADDRESS)

    assert response.status_code == 404
    # The apostrophe is escaped in the HTML, so the test checks around it.
    assert "Sorry! We couldn" in response.text
    assert "find that address in the Census Bureau" in response.text
    assert "If your street is newer, the Census may not list it yet." in response.text


def test_point_outside_every_district_gets_a_message_and_404(client, monkeypatch):
    geocode_to(monkeypatch, MID_ATLANTIC)

    response = client.post("/tiles/officials", data=ADDRESS)

    assert response.status_code == 404
    assert "That address is not in a congressional district." in response.text


def test_geocoder_outage_gets_a_message_and_503(client, monkeypatch):
    def unavailable(address):
        raise GeocoderUnavailable("ConnectTimeout")

    monkeypatch.setattr("app.pages.geocode", unavailable)

    response = client.post("/tiles/officials", data=ADDRESS)

    assert response.status_code == 503
    assert "The address service is unavailable." in response.text


@pytest.mark.parametrize(
    "fields",
    [
        {"street": "x", "zip_code": "62701"},
        {"street": STREET},
        {"street": STREET, "city": "Springfield"},
        {"street": STREET, "zip_code": "6270"},
        {},
    ],
)
def test_an_address_that_breaks_a_rule_gets_a_message_and_422(client, fields):
    response = client.post("/tiles/officials", data=fields)

    assert response.status_code == 422
    assert "Enter a street address with a ZIP code" in response.text
    assert STREET not in response.text


def test_street_and_zip_code_alone_are_accepted(client, conn, monkeypatch):
    add(conn, seated(SENATOR_A))
    geocode_to(monkeypatch, CAPITOL)

    response = client.post(
        "/tiles/officials", data={"street": STREET, "zip_code": "62701"}
    )

    assert response.status_code == 200
    assert "Alex Senator" in response.text


def test_officials_tile_past_the_limit_says_to_wait_and_skips_the_census(
    client, conn, monkeypatch
):
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    asked = []
    monkeypatch.setattr("app.pages.geocode", lambda address: asked.append(1) or CAPITOL)

    for _ in range(LOOKUP_LIMIT):
        assert client.post("/tiles/officials", data=ADDRESS).status_code == 200
    refused = client.post("/tiles/officials", data=ADDRESS)

    assert refused.status_code == 429
    assert "Try again in a minute." in refused.text
    assert CLEARS_MEMBER in refused.text
    assert 1 <= int(refused.headers["Retry-After"]) <= 60
    assert len(asked) == LOOKUP_LIMIT


def test_address_cannot_be_sent_in_the_url(client):
    response = client.get("/tiles/officials", params=ADDRESS)

    assert response.status_code == 405


def test_address_is_never_sent_back_or_logged(client, conn, monkeypatch, caplog):
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    geocode_to(monkeypatch, CAPITOL)

    with caplog.at_level(logging.DEBUG):
        found = client.post("/tiles/officials", data=ADDRESS)
        geocode_to(monkeypatch, None)
        not_found = client.post("/tiles/officials", data=ADDRESS)

    assert STREET not in found.text
    assert STREET not in not_found.text
    assert STREET not in caplog.text


# What a response carries to empty a tile out of band.
CLEARS_OFFICIALS = '<section id="officials-tile" hx-swap-oob="innerHTML"></section>'
CLEARS_MEMBER = '<section id="member-tile" hx-swap-oob="innerHTML"></section>'
CLEARS_BILL = '<section id="bill-tile" hx-swap-oob="innerHTML"></section>'


def test_clear_button_empties_the_fields_and_asks_for_empty_tiles(client):
    page = client.get("/").text

    assert (
        '<button type="reset" hx-get="/tiles/clear" hx-swap="none">Clear</button>'
        in page
    )


def test_clear_returns_every_tile_below_the_address_empty_and_nothing_else(client):
    response = client.get("/tiles/clear")

    assert response.status_code == 200
    assert CLEARS_OFFICIALS in response.text
    assert CLEARS_MEMBER in response.text
    assert CLEARS_BILL in response.text
    rest = response.text
    for section in (CLEARS_OFFICIALS, CLEARS_MEMBER, CLEARS_BILL):
        rest = rest.replace(section, "")
    assert rest.strip() == ""


CLEARS_RESULTS = '<ul class="votes" id="bill-results" hx-swap-oob="innerHTML"></ul>'


def test_bill_search_has_its_own_clear_button_named_apart_from_the_address_one(
    client,
):
    page = " ".join(client.get("/").text.split())

    assert (
        '<button type="reset" class="search-clear" aria-label="Clear bill search"'
        ' hx-get="/tiles/bills/clear" hx-swap="none">Clear</button>' in page
    )
    # It sits inside the search form, so its reset empties only that form.
    search_form = page.split('id="search-tile"')[1].split("</form>")[0]
    assert 'class="search-clear"' in search_form


def test_bill_search_clear_empties_the_results_and_the_bill_tile_and_nothing_else(
    client,
):
    response = client.get("/tiles/bills/clear")

    assert response.status_code == 200
    rest = response.text
    for section in (CLEARS_RESULTS, CLEARS_BILL):
        assert section in rest
        rest = rest.replace(section, "")
    assert rest.strip() == ""
    assert CLEARS_OFFICIALS not in response.text
    assert CLEARS_MEMBER not in response.text


# The view switch's slot, and the two buttons it can hold, out of band.
SWITCH_SLOT = '<div id="view-switch" hx-swap-oob="innerHTML">'
TO_BILLS = (
    'hx-get="/tiles/view/bills" hx-swap="none">Search Congressional Bills</button>'
)
TO_ADDRESS = 'hx-get="/tiles/view/address" hx-swap="none">Address Lookup</button>'


def test_front_page_starts_with_an_empty_view_switch(client):
    page = client.get("/").text

    # Empty, not even a space, for the stylesheet's :empty rule.
    assert '<div id="view-switch"></div>' in page
    assert 'id="address-form"' in page
    assert 'id="bill-search-form"' in page


@pytest.mark.parametrize("path", ["/", "/privacy", "/terms"])
def test_every_page_has_a_home_page_link_and_a_plain_title(client, path):
    page = client.get(path).text

    assert '<a class="button-link home-link" href="/">Home Page</a>' in page
    assert "<h1>DoPolitics</h1>" in page


def test_the_policy_pages_have_no_view_switch(client):
    assert 'id="view-switch"' not in client.get("/privacy").text


def test_switching_to_bill_search_empties_the_lookup_and_resets_the_address(client):
    response = client.get("/tiles/view/bills")

    assert response.status_code == 200
    for section in (CLEARS_OFFICIALS, CLEARS_MEMBER, CLEARS_BILL, SWITCH_SLOT):
        assert section in response.text
    assert CLEARS_RESULTS not in response.text
    page = " ".join(response.text.split())
    # The new button goes back, and resets the search form it leaves.
    assert '<button type="reset" form="bill-search-form"' in page
    assert TO_ADDRESS in page


def test_switching_to_the_address_empties_the_search_and_leaves_the_lookup(client):
    response = client.get("/tiles/view/address")

    assert response.status_code == 200
    for section in (CLEARS_RESULTS, CLEARS_BILL, SWITCH_SLOT):
        assert section in response.text
    assert CLEARS_OFFICIALS not in response.text
    page = " ".join(response.text.split())
    assert '<button type="reset" form="address-form"' in page
    assert TO_BILLS in page


def test_there_is_no_third_view(client):
    assert client.get("/tiles/view/members").status_code == 422


def test_officials_tile_switches_to_the_address_view(client, conn, monkeypatch):
    add(conn, seated(SENATOR_A))
    geocode_to(monkeypatch, CAPITOL)

    page = " ".join(client.post("/tiles/officials", data=ADDRESS).text.split())

    assert SWITCH_SLOT in page
    assert TO_BILLS in page


def test_officials_tile_message_switches_to_the_address_view_too(client):
    response = client.post("/tiles/officials", data={"street": "401 S 2nd St"})

    assert response.status_code == 422
    assert TO_BILLS in " ".join(response.text.split())


def test_bill_search_results_switch_to_the_bill_search_view(client, conn):
    add_members(conn)
    add_bill(conn, 9999, title="Veterans Benefits Act")

    page = " ".join(search_rows(client, "veterans").split())

    assert "Veterans Benefits Act" in page
    assert TO_ADDRESS in page


def test_an_empty_bill_search_leaves_the_view_alone(client):
    assert search_rows(client, "") == ""


def test_clear_buttons_leave_the_view_alone(client):
    for path in ("/tiles/clear", "/tiles/bills/clear"):
        assert 'id="view-switch"' not in client.get(path).text


def test_officials_tile_empties_the_member_and_bill_tiles(client, conn, monkeypatch):
    add(conn, seated(SENATOR_A))
    geocode_to(monkeypatch, CAPITOL)

    tile = client.post("/tiles/officials", data=ADDRESS).text

    assert CLEARS_MEMBER in tile
    assert CLEARS_BILL in tile


def test_every_message_in_the_officials_tile_empties_the_tiles_below(
    client, monkeypatch
):
    def unavailable(address):
        raise GeocoderUnavailable("ConnectTimeout")

    responses = [client.post("/tiles/officials", data={})]
    geocode_to(monkeypatch, None)
    responses.append(client.post("/tiles/officials", data=ADDRESS))
    geocode_to(monkeypatch, MID_ATLANTIC)
    responses.append(client.post("/tiles/officials", data=ADDRESS))
    monkeypatch.setattr("app.pages.geocode", unavailable)
    responses.append(client.post("/tiles/officials", data=ADDRESS))

    assert [r.status_code for r in responses] == [422, 404, 404, 503]
    for response in responses:
        assert CLEARS_MEMBER in response.text
        assert CLEARS_BILL in response.text


# The member tile. Pat Example is in the made-up members, so votes can be
# stored for that ID, and here also holds a House seat.
PAT = "T000001"
PAT_IN_OFFICE = official(PAT, "Pat Example", "house", "13") | {
    "phone": "202-555-0100",
    "office_address": "1 Example House Office Building",
    "website": "https://example.test/pat",
}


def add_pat(conn):
    """Store Pat Example as a member and as a sitting representative."""
    add_members(conn)
    add(conn, seated(PAT_IN_OFFICE))


def test_each_official_in_the_tile_opens_their_member_tile(client, conn, monkeypatch):
    add(conn, seated(SENATOR_A), seated(REP_13))
    geocode_to(monkeypatch, CAPITOL)

    tile = client.post("/tiles/officials", data=ADDRESS).text

    assert 'hx-get="/tiles/members/T000010"' in tile
    assert 'hx-get="/tiles/members/T000012"' in tile
    assert 'hx-target="#member-tile"' in tile


def test_member_tile_shows_who_they_are_and_how_to_reach_them(client, conn):
    add_pat(conn)

    response = client.get(f"/tiles/members/{PAT}")

    assert response.status_code == 200
    assert "<html" not in response.text
    assert "Pat Example" in response.text
    assert "Representative" in response.text
    assert "202-555-0100" in response.text
    assert "1 Example House Office Building" in response.text
    assert 'href="https://example.test/pat"' in response.text


def test_member_tile_links_back_up_to_the_officials(client, conn):
    add_pat(conn)

    text = client.get(f"/tiles/members/{PAT}").text

    assert (
        '<a class="back-to-officials" href="#officials-tile">'
        "Back to elected officials</a>"
    ) in text


def test_member_tile_never_links_to_something_that_is_not_a_web_address(client, conn):
    add_members(conn)
    add(conn, seated(PAT_IN_OFFICE | {"website": "javascript:alert(1)"}))

    response = client.get(f"/tiles/members/{PAT}")

    assert "javascript:" not in response.text


SALARY_LINK = (
    '<a href="https://www.congress.gov/crs-product/RL30064" rel="noopener"'
    ' target="_blank">'
)


def test_member_tile_shows_attendance_with_the_votes_counted_in_a_tooltip(client, conn):
    add_pat(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})
    add_vote(conn, 2, day=6, positions={PAT: "Not Voting"})
    add_vote(conn, 3, day=7, positions={PAT: "Nay"})
    add_vote(conn, 4, day=8, positions={PAT: "Yea"})

    tile = " ".join(client.get(f"/tiles/members/{PAT}").text.split())

    # No year in these: "so far" depends on whether the year is over when the
    # tests run, which the finished-year test covers.
    assert "Attendance: <span" in tile
    assert ">75.0%</button>" in tile
    assert ">3 of 4 votes" in tile


def test_member_tile_shows_a_finished_year_s_pay_with_the_salary_in_a_tooltip(
    client, conn
):
    add_pat(conn)
    add_terms(conn, PAT, ("house", "2025-01-03", "2027-01-03"))
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, session=1)
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, session=1)

    tile = " ".join(client.get(f"/tiles/members/{PAT}").text.split())

    assert (
        'aria-describedby="salary-T000001-2025-house">$87,000 per day voted</button>'
        in tile
    )
    assert f"Salary: {SALARY_LINK}$174,000/year{NEW_TAB}</a>" in tile
    # A finished year counts every vote, so it is not "so far".
    assert 'id="votes-T000001-2025-house">2 of 2 votes</span>' in tile


def test_member_tile_pays_a_re_elected_member_for_the_years_before_the_new_term(
    client, conn
):
    # As the tile will be on January 3, 2027, when Pat's next term begins.
    add_members(conn)
    add(conn, seated(PAT_IN_OFFICE) | {"term_start": date(2027, 1, 3)})
    add_terms(
        conn,
        PAT,
        ("house", "2025-01-03", "2027-01-03"),
        ("house", "2027-01-03", "2029-01-03"),
    )
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, session=1)
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, session=1)

    tile = " ".join(client.get(f"/tiles/members/{PAT}").text.split())

    assert (
        'aria-describedby="salary-T000001-2025-house">$87,000 per day voted</button>'
        in tile
    )


def test_member_tile_pays_a_member_who_changed_chambers_for_their_house_years(
    client, conn
):
    # Sworn into the Senate on November 30, 2026, straight from the House.
    add_members(conn)
    add(
        conn,
        seated(PAT_IN_OFFICE)
        | {
            "chamber": "senate",
            "district_code": None,
            "term_start": date(2026, 11, 30),
        },
    )
    add_terms(
        conn,
        PAT,
        ("house", "2025-01-03", "2026-11-30"),
        ("senate", "2026-11-30", "2027-01-03"),
    )
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, session=1)
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, session=1)

    tile = " ".join(client.get(f"/tiles/members/{PAT}").text.split())

    assert (
        'aria-describedby="salary-T000001-2025-house">$87,000 per day voted</button>'
        in tile
    )


def test_member_tile_pays_a_leader_more(client, conn):
    add_members(conn)
    add(conn, seated(PAT_IN_OFFICE))
    add_terms(conn, PAT, ("house", "2025-01-03", "2027-01-03"))
    add_roles(conn, PAT, ("Speaker of the House", "2025-01-03", None))
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, session=1)

    tile = " ".join(client.get(f"/tiles/members/{PAT}").text.split())

    assert f"Salary: {SALARY_LINK}$223,500/year{NEW_TAB}</a>" in tile
    assert "$223,500 per day voted</button>" in tile


def test_member_tile_pays_each_year_by_the_role_held_then(client, conn):
    # Speaker through 2025, and no longer in 2026.
    add_members(conn)
    add(conn, seated(PAT_IN_OFFICE))
    add_terms(conn, PAT, ("house", "2025-01-03", "2027-01-03"))
    add_roles(conn, PAT, ("Speaker of the House", "2025-01-03", "2026-01-01"))
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, session=1)
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, session=2)

    tile = " ".join(client.get(f"/tiles/members/{PAT}").text.split())

    year_2026, year_2025 = tile.split('class="year-stats"')[1:3]
    assert f"Salary: {SALARY_LINK}$174,000/year{NEW_TAB}</a>" in year_2026
    assert f"Salary: {SALARY_LINK}$223,500/year{NEW_TAB}</a>" in year_2025
    assert "$223,500 per day voted</button>" in year_2025


def test_member_tile_has_no_minimum_wage_comparison(client, conn):
    add_pat(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})

    tile = client.get(f"/tiles/members/{PAT}").text

    # It waits for a page of its own that compares pay.
    assert "minimum wage" not in tile


def test_member_tile_has_one_year_pill_per_year_with_the_newest_chosen(client, conn):
    add_pat(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, session=1)
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, session=2)

    tile = " ".join(client.get(f"/tiles/members/{PAT}").text.split())

    assert tile.count('class="year-pill"') == 2
    assert tile.index(">2026</label>") < tile.index(">2025</label>")
    assert 'id="year-T000001-2026-house" checked>' in tile
    assert 'id="year-T000001-2025-house">' in tile
    # Radio buttons with one name, so the browser keeps exactly one chosen.
    assert tile.count('name="year-T000001"') == 2


def test_member_tile_names_the_chamber_when_a_year_has_both(client, conn):
    # Moved from the House to the Senate partway through 2026.
    add_pat(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})
    add_vote(conn, 1, day=6, positions={PAT: "Yea"}, chamber="senate")
    add_vote(conn, 2, day=7, positions={PAT: "Yea"}, session=1)

    tile = " ".join(client.get(f"/tiles/members/{PAT}").text.split())

    # The chamber they voted in last comes first and starts chosen; a year
    # in one chamber keeps its plain label.
    senate = tile.index(">2026 Senate</label>")
    house = tile.index(">2026 House</label>")
    assert senate < house < tile.index(">2025</label>")
    assert 'id="year-T000001-2026-senate" checked>' in tile
    assert 'for="year-T000001-2026-house"' in tile
    # A label points at the first element with its id, so no id may repeat.
    ids = re.findall(r'\bid="([^"]+)"', tile)
    assert len(ids) == len(set(ids))


def test_member_tile_says_how_long_the_member_has_served(client, conn):
    add_pat(conn)
    add_terms(
        conn,
        PAT,
        ("house", "2021-01-03", "2023-01-03"),
        ("house", "2023-01-03", "2025-01-03"),
        ("house", "2025-01-03", "2027-01-03"),
    )

    tile = " ".join(client.get(f"/tiles/members/{PAT}").text.split())

    assert '<ul class="service"> <li>House: 3rd term (since 2021)</li> </ul>' in tile


def test_member_tile_with_no_terms_stored_leaves_the_line_out(client, conn):
    add_pat(conn)

    tile = client.get(f"/tiles/members/{PAT}").text

    assert 'class="service"' not in tile


def test_member_tile_says_when_no_roll_calls_are_on_record(client, conn):
    add_pat(conn)

    tile = client.get(f"/tiles/members/{PAT}").text

    assert "No roll calls are on record for this member yet." in tile
    assert "year-pill" not in tile


def test_member_tile_pins_who_the_member_is_their_attendance_and_the_search(
    client, conn
):
    add_pat(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})

    tile = client.get(f"/tiles/members/{PAT}").text
    pinned = pinned_block(tile)

    assert "Pat Example" in pinned
    assert 'class="member-years"' in pinned
    assert 'id="vote-search"' in pinned
    assert 'id="topic"' in pinned
    assert 'id="vote-list"' not in pinned


def pinned_block(tile: str) -> str:
    """Return the HTML inside the member tile's pinned <div>, to its own close."""
    start = tile.index('<div class="member-pinned">') + len(
        '<div class="member-pinned">'
    )
    depth, at = 1, start
    while depth:
        opening = tile.find("<div", at)
        closing = tile.find("</div>", at)
        if opening != -1 and opening < closing:
            depth, at = depth + 1, opening + 4
        else:
            depth, at = depth - 1, closing + 6
    return tile[start : at - 6]


def test_member_tile_lists_votes_newest_first_with_the_position(client, conn):
    add_pat(conn)
    add_bill(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, title="Older Act")
    add_vote(conn, 2, day=6, positions={PAT: "Nay"}, issue="H R 7777", title="New Act")

    tile = client.get(f"/tiles/members/{PAT}").text

    assert tile.index("New Act") < tile.index("Example Act")
    assert "Nay" in tile
    assert "Yea" in tile
    assert "Jan 6, 2026" in tile


def test_member_tile_offers_each_topic_once(client, conn):
    add_pat(conn)
    add_bill(conn, 9999, policy_area="Health")
    add_bill(conn, 8888, policy_area="Energy")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 3, day=7, positions={PAT: "Yea"}, issue="H R 8888")

    tile = client.get(f"/tiles/members/{PAT}").text

    assert tile.count('<option value="Health">') == 1
    assert tile.count('<option value="Energy">') == 1
    assert '<option value="">All topics</option>' in tile


def test_member_tile_for_an_id_nobody_holds_a_seat_under_is_404(client, conn):
    add_members(conn)

    response = client.get(f"/tiles/members/{PAT}")

    assert response.status_code == 404
    assert "Nobody holding a seat in Congress has that ID." in response.text
    # The message goes into the member tile, so it must not empty that tile.
    assert "hx-swap-oob" not in response.text


def test_member_tile_refuses_a_malformed_id(client):
    assert client.get("/tiles/members/not-an-id").status_code == 422


def test_member_tile_with_no_votes_says_so(client, conn):
    add_pat(conn)

    tile = client.get(f"/tiles/members/{PAT}").text

    assert "No roll calls are on record for this member yet." in tile
    assert "No votes to show." in tile
    assert "Show more votes" not in tile


def add_votes(conn, how_many):
    """Store that many final votes for Pat, one a day, roll 1 the oldest."""
    for number in range(1, how_many + 1):
        title = f"Act {number}"
        add_vote(conn, number, day=number, positions={PAT: "Yea"}, title=title)


def test_first_page_holds_twenty_votes_and_offers_more(client, conn):
    add_pat(conn)
    add_votes(conn, 25)

    tile = client.get(f"/tiles/members/{PAT}").text

    assert tile.count('class="vote"') == 20
    assert "Act 25<" in tile
    assert "Act 6<" in tile
    assert "Act 5<" not in tile
    assert f"/tiles/members/{PAT}/votes?topic=&amp;q=&amp;offset=20" in tile


def test_next_page_holds_the_rest_and_offers_no_more(client, conn):
    add_pat(conn)
    add_votes(conn, 25)

    rows = client.get(f"/tiles/members/{PAT}/votes", params={"offset": 20}).text

    assert rows.count('class="vote"') == 5
    assert "Act 5<" in rows
    assert "Act 1<" in rows
    assert "Act 6<" not in rows
    assert "Show more votes" not in rows


def test_exactly_twenty_votes_offers_no_more(client, conn):
    add_pat(conn)
    add_votes(conn, 20)

    tile = client.get(f"/tiles/members/{PAT}").text

    assert tile.count('class="vote"') == 20
    assert "Show more votes" not in tile


def test_vote_rows_for_a_topic_hold_only_that_topic(client, conn):
    add_pat(conn)
    add_bill(conn, 9999, policy_area="Health")
    add_bill(conn, 8888, policy_area="Energy")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 9999", title="A")
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, issue="H R 8888", title="B")

    rows = client.get(f"/tiles/members/{PAT}/votes", params={"topic": "Health"}).text

    assert rows.count('class="vote"') == 1


def test_more_votes_for_a_topic_keep_the_topic(client, conn):
    add_pat(conn)
    add_bill(conn, 9999, policy_area="Crime and Law Enforcement")
    add_votes(conn, 21)

    rows = client.get(
        f"/tiles/members/{PAT}/votes", params={"topic": "Crime and Law Enforcement"}
    ).text

    assert "topic=Crime%20and%20Law%20Enforcement&amp;q=&amp;offset=20" in rows


def test_an_empty_topic_means_all_topics(client, conn):
    add_pat(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})

    rows = client.get(f"/tiles/members/{PAT}/votes", params={"topic": ""}).text

    assert rows.count('class="vote"') == 1


def test_member_tile_has_a_search_box_beside_the_topics(client, conn):
    add_pat(conn)

    tile = client.get(f"/tiles/members/{PAT}").text

    assert '<label for="vote-search">Search</label>' in tile
    assert 'type="search" id="vote-search" name="q"' in tile
    assert "Bill number or words" in tile
    assert 'hx-trigger="input delay:300ms, submit"' in tile


def test_vote_rows_for_a_search_hold_only_matching_bills(client, conn):
    add_pat(conn)
    add_bill(conn, 9999, title="Veterans Benefits Act")
    add_bill(conn, 8888, title="Energy Prices Act")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, issue="H R 8888")

    for search in ("veteran", "H.R. 9999", "9999"):
        rows = client.get(f"/tiles/members/{PAT}/votes", params={"q": search}).text

        assert rows.count('class="vote"') == 1, search
        assert "Veterans Benefits Act" in rows, search


def test_a_search_with_no_match_says_so(client, conn):
    add_pat(conn)
    add_bill(conn, 9999, title="Veterans Benefits Act")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})

    rows = client.get(f"/tiles/members/{PAT}/votes", params={"q": "tariffs"}).text

    assert 'class="vote"' not in rows
    assert "No votes to show." in rows


def test_vote_rows_say_when_a_search_found_the_bill_by_its_summary(client, conn):
    add_pat(conn)
    add_bill(
        conn,
        9999,
        title="Example Act",
        summaries=[summary("00", date(2025, 1, 15), "Introduced", "Raises tariffs.")],
    )
    add_bill(conn, 8888, title="Steel Tariffs Act")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, issue="H R 8888")

    rows = client.get(f"/tiles/members/{PAT}/votes", params={"q": "tariffs"}).text

    assert rows.count('class="vote"') == 2
    assert (
        rows.count('<p class="found-in-summary">Found in the official summary</p>') == 1
    )
    # Votes stay newest first, so the title match (the newer vote) leads, and
    # the note sits under the summary-only bill, not the title match.
    note = rows.index("Found in the official summary")
    assert rows.index("Steel Tariffs Act") < rows.index("Example Act") < note


def test_more_votes_for_a_search_keep_the_search_and_topic(client, conn):
    add_pat(conn)
    add_bill(conn, 9999, policy_area="Health", title="Clean Water Act")
    add_votes(conn, 21)

    rows = client.get(
        f"/tiles/members/{PAT}/votes", params={"q": "clean water", "topic": "Health"}
    ).text

    assert "topic=Health&amp;q=clean%20water&amp;offset=20" in rows


def test_a_search_is_shown_as_text_and_never_as_html(client, conn):
    add_pat(conn)
    add_bill(conn, 9999)
    add_votes(conn, 21)

    rows = client.get(
        f"/tiles/members/{PAT}/votes", params={"q": '"><script>alert(1)</script>'}
    ).text

    assert "<script>" not in rows


def test_vote_rows_refuse_a_search_over_the_limit(client):
    response = client.get(f"/tiles/members/{PAT}/votes", params={"q": "x" * 201})

    assert response.status_code == 422


def test_vote_rows_refuse_a_negative_offset(client):
    response = client.get(f"/tiles/members/{PAT}/votes", params={"offset": -1})

    assert response.status_code == 422


# The bill tile. add_bill stores H.R. 9999 of the 119th Congress, sponsored
# by Pat Example, which is the bill the made-up votes name by default.
BILL = "/tiles/bills/119/hr/9999"


def test_a_vote_on_a_stored_bill_opens_the_bill_tile(client, conn):
    add_pat(conn)
    add_bill(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})

    tile = client.get(f"/tiles/members/{PAT}").text

    assert f'hx-get="{BILL}?member={PAT}"' in tile
    assert 'hx-target="#bill-tile"' in tile


def test_a_vote_whose_bill_is_not_stored_opens_nothing(client, conn):
    add_pat(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 7777", title="New Act")

    tile = client.get(f"/tiles/members/{PAT}").text

    assert "New Act" in tile
    assert "/tiles/bills/" not in tile


def test_opening_a_member_empties_the_bill_tile(client, conn):
    add_pat(conn)

    tile = client.get(f"/tiles/members/{PAT}").text

    assert CLEARS_BILL in tile
    assert CLEARS_MEMBER not in tile


def test_bill_tile_says_whether_it_was_opened_from_search_or_votes(client, conn):
    # The stylesheet reads this to put the bill under Bill Search or under
    # the member.
    add_members(conn)
    add_bill(conn)

    from_search = client.get(BILL).text
    from_votes = client.get(BILL, params={"member": "T000001"}).text

    assert 'data-opened-from="search"' in from_search
    assert 'data-opened-from="votes"' in from_votes


def test_bill_tile_shows_the_bill_its_sponsor_and_where_it_stands(client, conn):
    add_members(conn)
    add_bill(conn)

    response = client.get(BILL)

    assert response.status_code == 200
    assert "<html" not in response.text
    assert "H.R. 9999" in response.text
    assert "Example Act" in response.text
    assert "Pat Example" in response.text
    assert "Jan 15, 2025" in response.text
    assert "May 9, 2025" in response.text
    assert "Became Public Law." in response.text
    assert "Energy" in response.text
    assert 'href="https://example.test/bill/9999"' in response.text


def test_bill_tile_shows_summaries_newest_stage_first_all_folded(client, conn):
    add_members(conn)
    add_bill(
        conn,
        summaries=[
            summary("00", date(2025, 1, 15), "Introduced in House", "First words."),
            summary("49", date(2025, 5, 9), "Public Law", "Last words."),
        ],
    )

    tile = client.get(BILL).text

    assert tile.index("Last words.") < tile.index("First words.")
    assert "Introduced in House, Jan 15, 2025" in tile
    assert '<details class="summary" open>' not in tile
    assert tile.count('<details class="summary">') == 2


def test_bill_tile_says_when_there_is_no_official_summary(client, conn):
    add_members(conn)
    add_bill(conn, actions=[])

    tile = client.get(BILL).text

    assert "No official summary has been published for this bill yet." in tile
    assert "<details" not in tile


def test_bill_tile_shows_how_the_bill_moved_oldest_first_folded(client, conn):
    add_members(conn)
    add_bill(
        conn,
        actions=[
            action(0, date(2025, 1, 15), "Introduced in House"),
            action(1, date(2025, 3, 2), "Passed/agreed to in House: By voice vote."),
        ],
    )

    tile = client.get(BILL).text

    assert '<details class="fold">' in tile
    assert "How this bill moved" in tile
    assert tile.index("Introduced in House") < tile.index("By voice vote.")
    assert "Mar 2, 2025" in tile


def test_bill_tile_leaves_out_how_the_bill_moved_until_actions_are_stored(client, conn):
    add_members(conn)
    add_bill(conn, actions=[])

    assert "How this bill moved" not in client.get(BILL).text


def test_an_action_is_shown_as_text_and_never_as_html(client, conn):
    add_members(conn)
    text = "<script>alert(1)</script>"
    add_bill(conn, actions=[action(0, date(2025, 1, 15), text)])

    tile = client.get(BILL).text

    assert text not in tile
    assert "&lt;script&gt;" in tile


def test_a_summary_is_shown_as_text_and_never_as_html(client, conn):
    add_members(conn)
    text = "<script>alert(1)</script>"
    add_bill(conn, summaries=[summary("00", date(2025, 1, 15), "Introduced", text)])

    tile = client.get(BILL).text

    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in tile
    assert "<script>" not in tile


def test_bill_tile_never_sends_a_summary_s_original_html(client, conn):
    add_members(conn)
    text = "Plain words."
    add_bill(conn, summaries=[summary("00", date(2025, 1, 15), "Introduced", text)])

    tile = client.get(BILL).text

    assert "Plain words." in tile
    # The made-up original HTML wraps the text in <p> and </p>.
    assert "<p>Plain words.</p>" not in tile


def test_bill_tile_never_links_to_something_that_is_not_a_web_address(client, conn):
    add_members(conn)
    add_bill(conn)
    conn.execute("UPDATE bills SET source_url = 'javascript:alert(1)'")

    tile = client.get(BILL).text

    assert "javascript:" not in tile


def test_bill_tile_shows_how_each_party_voted(client, conn):
    add_members(conn)
    add_bill(conn)
    parties = {"T000001": "R", "T000002": "D"}
    add_vote(
        conn, 7, day=5, positions={"T000001": "Yea", "T000002": "Nay"}, parties=parties
    )

    tile = client.get(BILL).text

    assert "How the parties voted" in tile
    assert "House" in tile
    assert "Jan 5, 2026" in tile
    assert "On Passage" in tile
    assert "Republicans 1 yes, 0 no" in tile
    assert "Democrats 0 yes, 1 no" in tile
    assert "Roll call 7" in tile


def test_party_votes_are_a_fold_that_starts_closed(client, conn):
    add_members(conn)
    add_bill(conn)
    add_vote(conn, 7, day=5, positions={"T000001": "Yea"})

    tile = client.get(BILL).text

    assert '<details class="fold">' in tile
    assert '<details class="fold" open>' not in tile
    assert "<summary><h3>How the parties voted</h3></summary>" in tile


def test_bill_tile_names_independents_only_when_one_voted(client, conn):
    add_members(conn)
    add_bill(conn)
    add_vote(conn, 7, day=5, positions={"T000001": "Yea"}, parties={"T000001": "R"})

    tile = client.get(BILL).text

    assert "Republicans 1 yes, 0 no" in tile
    assert "Independents" not in tile


def test_bill_tile_has_no_party_section_without_a_vote(client, conn):
    add_members(conn)
    add_bill(conn)

    tile = client.get(BILL).text

    assert "How the parties voted" not in tile


INTRODUCED = summary("00", date(2025, 1, 15), "Introduced in House", "CRS words.")
POLICY = "https://github.com/jrwiegsDev/do-politics/blob/main/docs/editorial-policy.md"


def test_bill_tile_shows_an_approved_summary_above_the_official_ones(client, conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Plain words")

    tile = client.get(BILL).text

    assert "In plain language" in tile
    assert "How this does you" in tile
    assert "How Plain words does you." in tile
    assert tile.index("Plain words") < tile.index("Official summaries")
    assert tile.index("Official summaries") < tile.index("CRS words.")


def test_an_approved_summary_is_labelled_as_generated_with_its_source(client, conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Plain words")

    tile = " ".join(client.get(BILL).text.split())

    assert "Written by Claude, an AI model, from the official summary below" in tile
    assert "(Introduced in House, Jan 15, 2025)" in tile
    assert "reviewed by DoPolitics" in tile
    assert f'href="{POLICY}"' in tile


def test_bill_tile_shows_a_draft_marked_as_not_yet_reviewed(client, conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Draft words", "draft")

    tile = " ".join(client.get(BILL).text.split())

    assert "In plain language" in tile
    assert "Draft words" in tile
    assert "Not yet reviewed by human eyes." in tile
    assert tile.index("Not yet reviewed") < tile.index("Draft words")
    assert "Written by Claude, an AI model, from the official summary below" in tile
    assert "(Introduced in House, Jan 15, 2025)." in tile
    assert "reviewed by DoPolitics" not in tile


def test_bill_tile_keeps_how_this_does_you_back_until_a_draft_is_approved(client, conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Draft words", "draft")

    tile = client.get(BILL).text

    assert "How Draft words does you." not in tile
    assert "<h4>How this does you</h4>" not in tile


def test_an_approved_summary_has_no_unreviewed_notice(client, conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Plain words")

    tile = client.get(BILL).text

    assert "Not yet reviewed" not in tile


def test_bill_tile_never_shows_a_rejected_summary(client, conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Rejected words", "rejected")

    tile = client.get(BILL).text

    assert "Rejected words" not in tile
    assert "In plain language" not in tile
    assert "CRS words." in tile


def test_a_generated_summary_is_shown_as_text_and_never_as_html(client, conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "<script>alert(1)</script>")

    tile = client.get(BILL).text

    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in tile
    assert "<script>" not in tile


def test_bill_tile_for_a_bill_not_stored_is_404(client, conn):
    response = client.get("/tiles/bills/119/hr/1")

    assert response.status_code == 404
    assert "That bill is not in our records yet." in response.text


@pytest.mark.parametrize(
    "path",
    ["/tiles/bills/119/xyz/1", "/tiles/bills/0/hr/1", "/tiles/bills/119/hr/0"],
)
def test_bill_tile_refuses_a_malformed_bill(client, path):
    assert client.get(path).status_code == 422


@pytest.mark.parametrize(
    ("bill_type", "bill_number", "label"),
    [
        ("hr", 1, "H.R. 1"),
        ("s", 5, "S. 5"),
        ("hjres", 12, "H.J.Res. 12"),
        ("sconres", 7, "S.Con.Res. 7"),
        ("sres", 300, "S.Res. 300"),
    ],
)
def test_a_bill_is_named_the_way_congress_writes_it(bill_type, bill_number, label):
    assert bill_label(bill_type, bill_number) == label


def test_bill_tile_order_is_votes_then_plain_language_then_official(client, conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Plain words")
    add_vote(conn, 7, day=5, positions={"T000001": "Yea"})

    tile = client.get(BILL).text

    votes = tile.index("How the parties voted")
    plain = tile.index("In plain language")
    impact = tile.index("How this does you")
    official = tile.index("Official summaries")
    assert votes < plain < impact < official


# How the member a bill was opened from voted on it.


def test_bill_tile_opened_from_a_member_says_how_they_voted(client, conn):
    add_pat(conn)
    add_bill(conn)
    add_vote(conn, 7, day=5, positions={PAT: "Yea"})
    add_vote(conn, 9, day=8, positions={PAT: "Nay"}, question="On Motion to Recommit")

    tile = client.get(f"{BILL}?member={PAT}").text

    assert '<details class="fold member-votes">' in tile
    assert "<summary><h3>How Pat Example voted</h3></summary>" in tile
    assert "Jan 8, 2026 · On Motion to Recommit: <strong>Nay</strong>" in tile
    assert "Jan 5, 2026 · On Passage: <strong>Yea</strong>" in tile
    assert tile.index("On Motion to Recommit: <strong>") < tile.index(
        "On Passage: <strong>"
    )


def test_bill_tile_leaves_out_a_member_s_amendment_votes(client, conn):
    add_pat(conn)
    add_bill(conn)
    add_vote(conn, 7, day=5, positions={PAT: "Yea"})
    add_vote(
        conn, 8, day=6, positions={PAT: "Nay"}, question="On Agreeing to the Amendment"
    )

    tile = client.get(f"{BILL}?member={PAT}").text

    assert "On Agreeing to the Amendment: <strong>" not in tile


def test_bill_tile_opened_on_its_own_names_no_member(client, conn):
    add_pat(conn)
    add_bill(conn)
    add_vote(conn, 7, day=5, positions={PAT: "Yea"})

    tile = client.get(BILL).text

    assert "How Pat Example voted" not in tile


def test_bill_tile_says_nothing_for_a_member_who_did_not_vote_on_it(client, conn):
    add_pat(conn)
    add_bill(conn)
    add_vote(conn, 7, day=5, positions={"T000002": "Yea"})

    tile = client.get(f"{BILL}?member={PAT}").text

    assert "member-votes" not in tile


def test_bill_tile_says_nothing_for_someone_who_holds_no_seat(client, conn):
    add_members(conn)
    add_bill(conn)
    add_vote(conn, 7, day=5, positions={PAT: "Yea"})

    response = client.get(f"{BILL}?member={PAT}")

    assert response.status_code == 200
    assert "member-votes" not in response.text


def test_bill_tile_refuses_a_member_that_is_not_a_bioguide_id(client, conn):
    add_members(conn)
    add_bill(conn)

    assert client.get(f"{BILL}?member=<script>").status_code == 422


# Bill Search.


def law_action():
    return action(
        0, date(2025, 5, 9), "Became Public Law No: 119-1.", action_type="BecameLaw"
    )


def search_rows(client, search, **params):
    return client.get("/tiles/bills/search", params={"q": search} | params).text


def test_front_page_has_bill_search_that_needs_no_address(client):
    page = client.get("/").text

    assert '<section class="tile" id="search-tile">' in page
    assert '<label for="bill-search">Find a bill</label>' in page
    assert 'hx-get="/tiles/bills/search"' in page
    assert 'hx-trigger="input delay:300ms, submit"' in page
    assert '<ul class="votes" id="bill-results"></ul>' in page
    assert "Look up a bill to see how its politics does you!" in page


def test_front_page_lists_the_newest_laws_by_their_better_known_name(client, conn):
    add_members(conn)
    add_bill(conn, 9999, actions=[law_action()])
    add_titles(conn, 9999, [("The Popular Name Act", "popular")])
    add_bill(conn, 9998, title="Not Law Act")

    page = " ".join(client.get("/").text.split())

    assert "Recently became law" in page
    assert (
        'hx-get="/tiles/bills/119/hr/9999?from=recent" hx-target="#bill-tile"'
        ' hx-swap="innerHTML show:top">The Popular Name Act</button>'
    ) in page
    assert "May 9, 2025" in page
    assert "Not Law Act" not in page


def test_front_page_leaves_out_the_laws_list_when_there_are_none(client):
    assert "Recently became law" not in client.get("/").text


def test_a_bill_opened_from_bill_search_switches_to_the_bill_search_view(client, conn):
    add_members(conn)
    add_bill(conn)

    assert TO_ADDRESS in " ".join(client.get(BILL).text.split())


def test_a_recent_law_opens_like_a_search_result(client, conn):
    add_members(conn)
    add_bill(conn)

    page = " ".join(client.get(BILL, params={"from": "recent"}).text.split())

    assert 'data-opened-from="search"' in page
    assert TO_ADDRESS in page


def test_a_bill_opened_from_a_vote_leaves_the_view_alone(client, conn):
    add_members(conn)
    add_bill(conn)

    assert 'id="view-switch"' not in client.get(f"{BILL}?member=T000001").text


def test_bill_search_finds_a_bill_by_words_by_its_name_or_by_its_number(client, conn):
    add_members(conn)
    add_bill(conn, 9999, title="Veterans Benefits Act")
    add_bill(conn, 8888, title="Energy Prices Act")

    for search in ("veteran", "H.R. 9999", "9999"):
        rows = search_rows(client, search)

        assert rows.count('class="vote"') == 1, search
        assert "Veterans Benefits Act" in rows, search


def test_bill_search_leaves_out_a_number_reserved_with_no_actions(client, conn):
    # At the start of a Congress the House reserves numbers for the Speaker
    # and the Minority Leader. Congress.gov lists each as a bill with no
    # actions until it is used; every real bill has at least its introduction.
    add_members(conn)
    add_bill(conn, 9, title="Reserved for the Speaker.", actions=[])
    add_bill(conn, 9999, title="Veterans Benefits Act")

    for search in ("reserved speaker", "H.R. 9", "9"):
        rows = search_rows(client, search)

        assert "Reserved for the Speaker." not in rows, search
        assert "No bills match that search." in rows, search
    # A direct link still opens it.
    assert "Reserved for the Speaker." in client.get("/tiles/bills/119/hr/9").text


def test_bill_search_finds_a_bill_by_its_popular_name_and_says_so(client, conn):
    # H.R. 1 is stored under its official title; people call it something else.
    add_members(conn)
    add_bill(conn, 1, title="An act to provide for reconciliation.")
    add_titles(conn, 1, [("One Big Beautiful Bill Act", "popular")])

    rows = " ".join(search_rows(client, "big beautiful bill").split())

    assert "An act to provide for reconciliation." in rows
    assert '<p class="known-as">Also known as: One Big Beautiful Bill Act</p>' in rows


def test_bill_search_finds_a_bill_by_a_title_for_one_part_of_it(client, conn):
    add_members(conn)
    add_bill(conn, 1, title="An act to provide for reconciliation.")
    add_titles(conn, 1, [("FEHB Protection Act of 2025", "portion")])

    rows = search_rows(client, "FEHB protection")

    assert "An act to provide for reconciliation." in rows
    # A part's name is not what the whole bill is known as.
    assert "Also known as" not in rows


def test_bill_search_ranks_a_bill_by_every_title_it_has(client, conn):
    # Each of a bill's titles is scored, whether or not it matches, and the
    # best score counts. Postgres scores a title by the words it shares with
    # the search, even a word the search leaves out, so for "water -tax" the
    # other title "Water Tax Act" lifts H.R. 2 above H.R. 1, though only their
    # stored titles match.
    add_members(conn)
    add_bill(conn, 1, title="Water Act One")
    add_bill(conn, 2, title="Water Act Two")
    add_titles(conn, 2, [("Water Tax Act", "short")])

    rows = search_rows(client, "water -tax")

    assert rows.index("Water Act Two") < rows.index("Water Act One")


def test_a_short_title_the_same_as_the_stored_one_is_not_repeated(client, conn):
    add_members(conn)
    add_bill(conn, 2102, title="Major Richard Star Act")
    add_titles(conn, 2102, [("Major Richard Star Act", "short")])

    rows = search_rows(client, "richard star")

    assert "Major Richard Star Act" in rows
    assert "Also known as" not in rows


def test_a_popular_name_wins_over_a_short_title_for_also_known_as(client, conn):
    add_members(conn)
    add_bill(conn, 1, title="An act to provide for reconciliation.")
    add_titles(
        conn,
        1,
        [
            ("Reconciliation Act of 2025", "short"),
            ("One Big Beautiful Bill Act", "popular"),
        ],
    )

    rows = search_rows(client, "reconciliation")

    assert "Also known as: One Big Beautiful Bill Act" in rows


def test_the_bill_tile_says_what_the_bill_is_also_known_as(client, conn):
    add_members(conn)
    add_bill(conn, 9999, title="An act to provide for reconciliation.")
    add_titles(conn, 9999, [("One Big Beautiful Bill Act", "popular")])

    tile = client.get(BILL).text

    assert '<p class="known-as">Also known as: One Big Beautiful Bill Act</p>' in tile


def test_bill_search_finds_bills_no_vote_names(client, conn):
    add_members(conn)
    add_bill(conn, 1234, title="Quiet Committee Act")

    assert "Quiet Committee Act" in search_rows(client, "quiet")


def test_bill_search_lists_laws_first_then_bills_with_a_roll_call(client, conn):
    add_members(conn)
    add_bill(conn, 1111, title="Clean Air Act")
    add_bill(conn, 2222, title="Clean Air Act Again")
    add_bill(conn, 3333, title="Clean Air Act Once More", actions=[law_action()])
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 2222")

    rows = search_rows(client, "clean air")

    law = rows.index("Clean Air Act Once More")
    voted = rows.index("Clean Air Act Again")
    neither = rows.index("Clean Air Act<")
    assert law < voted < neither
    assert rows.count("Became law") == 1


def test_bill_search_row_names_the_bill_and_its_congress(client, conn):
    add_members(conn)
    add_bill(conn, 9999, title="Veterans Benefits Act")

    rows = search_rows(client, "veteran")

    assert "H.R. 9999 · 119th Congress" in rows
    assert "Latest action May 9, 2025" in rows


def test_choosing_a_bill_from_search_opens_the_bill_tile_with_no_member(client, conn):
    add_members(conn)
    add_bill(conn, 9999, title="Veterans Benefits Act")

    rows = search_rows(client, "veteran")

    assert 'hx-get="/tiles/bills/119/hr/9999"' in rows
    assert 'hx-target="#bill-tile"' in rows
    assert "member=" not in rows


def test_a_bill_search_with_no_match_says_so(client, conn):
    add_members(conn)
    add_bill(conn, 9999, title="Veterans Benefits Act")

    assert "No bills match that search." in search_rows(client, "tariffs")


def test_bill_search_finds_a_bill_by_its_official_summary_and_says_so(client, conn):
    add_members(conn)
    add_bill(
        conn,
        9999,
        title="Example Act",
        summaries=[
            summary("00", date(2025, 1, 15), "Introduced", "Raises tariffs on steel.")
        ],
    )

    rows = search_rows(client, "tariffs")

    assert "Example Act" in rows
    assert '<p class="found-in-summary">Found in the official summary</p>' in rows


def test_bill_search_finds_words_in_an_older_summary_version(client, conn):
    add_members(conn)
    add_bill(
        conn,
        9999,
        title="Example Act",
        summaries=[
            summary("00", date(2025, 1, 15), "Introduced", "Raises tariffs on steel."),
            summary("49", date(2025, 5, 9), "Public Law", "Changes trade rules."),
        ],
    )

    assert "Example Act" in search_rows(client, "tariffs")


def test_bill_search_lists_title_matches_before_summary_only_ones(client, conn):
    # Neither is a law or got a roll call, so only where the words were found
    # sets the order. The summary-only bill was acted on more recently, so
    # without that rule it would come first.
    add_members(conn)
    add_bill(
        conn,
        1111,
        title="Steel Tariffs Act",
        summaries=[summary("00", date(2025, 1, 15), "Introduced", "About steel.")],
    )
    add_bill(
        conn,
        2222,
        title="Example Act",
        summaries=[summary("00", date(2025, 1, 15), "Introduced", "Raises tariffs.")],
    )
    conn.execute(
        "UPDATE bills SET latest_action_on = '2025-12-01' WHERE bill_number = 2222"
    )

    rows = search_rows(client, "tariffs")

    assert rows.index("Steel Tariffs Act") < rows.index("Example Act")
    assert rows.count("Found in the official summary") == 1


def test_bill_search_leaves_the_summary_note_off_a_title_match(client, conn):
    # The words are in both the title and the summary; the title is reason enough.
    add_members(conn)
    add_bill(
        conn,
        9999,
        title="Steel Tariffs Act",
        summaries=[summary("00", date(2025, 1, 15), "Introduced", "Raises tariffs.")],
    )

    rows = search_rows(client, "tariffs")

    assert "Steel Tariffs Act" in rows
    assert "Found in the official summary" not in rows


def test_bill_search_with_no_words_shows_no_summary_note(client, conn):
    add_members(conn)
    add_bill(
        conn,
        9999,
        policy_area="Health",
        summaries=[summary("00", date(2025, 1, 15), "Introduced", "Raises tariffs.")],
    )

    rows = search_rows(client, "", topic="Health")

    assert "Example Act" in rows
    assert "Found in the official summary" not in rows


@pytest.mark.parametrize("search", ["", "   "])
def test_an_empty_bill_search_returns_nothing_at_all(client, search):
    response = client.get("/tiles/bills/search", params={"q": search})

    assert response.status_code == 200
    assert response.text == ""


def test_more_bills_for_a_search_keep_the_search(client, conn):
    add_members(conn)
    for number in range(1, 22):
        add_bill(conn, number, title=f"Clean Water Act {number}")

    first = search_rows(client, "clean water")
    second = search_rows(client, "clean water", offset=20)

    assert first.count('class="vote"') == 20
    assert "q=clean%20water&amp;topic=&amp;offset=20" in first
    assert second.count('class="vote"') == 1
    assert "Show more bills" not in second


def test_a_bill_search_is_shown_as_text_and_never_as_html(client, conn):
    add_members(conn)
    add_bill(conn, 9999)

    assert "<script>" not in search_rows(client, '"><script>alert(1)</script>')


def test_bill_search_refuses_a_search_over_the_limit(client):
    response = client.get("/tiles/bills/search", params={"q": "x" * 201})

    assert response.status_code == 422


# Searches a box should never choke on. The first four crashed with a 500
# before 2026-12-18: numbers too long for a bill and digits that aren't
# ASCII. The rest are characters Postgres's text search reads as operators.
ODD_SEARCHES = [
    "99999999999999",
    "hr99999999999",
    "²",
    "١٢",
    "it's",
    "\\",
    "'''",
    "a:*",
    "!&|",
    "<->",
    "(",
    ")",
    '"',
    '""',
    "-",
    "--",
    "x" * MAX_LENGTH,
]
SEARCH_ROUTES = ["/tiles/bills/search", f"/tiles/members/{PAT}/votes"]


@pytest.mark.parametrize("path", SEARCH_ROUTES)
@pytest.mark.parametrize("search", ODD_SEARCHES)
def test_an_odd_search_is_answered_instead_of_failing(client, conn, path, search):
    add_members(conn)
    add_bill(conn, 1, title="Clean Water Act")

    assert client.get(path, params={"q": search}).status_code == 200


@pytest.mark.parametrize("path", SEARCH_ROUTES)
@pytest.mark.parametrize("params", [{"q": "clean\x00water"}, {"topic": "Health\x00"}])
def test_a_null_character_in_a_search_is_refused(client, conn, path, params):
    # Postgres can't store or compare text holding a null character, so it is
    # refused here instead of failing in the database.
    add_members(conn)

    assert client.get(path, params=params).status_code == 422


@pytest.mark.parametrize("path", SEARCH_ROUTES)
def test_an_offset_past_any_list_is_refused(client, conn, path):
    add_members(conn)
    params = {"q": "water"}

    assert client.get(path, params=params | {"offset": MAX_OFFSET}).status_code == 200
    assert (
        client.get(path, params=params | {"offset": MAX_OFFSET + 1}).status_code == 422
    )


@pytest.mark.parametrize(
    ("number", "expected"),
    [
        (119, "119th"),
        (120, "120th"),
        (121, "121st"),
        (122, "122nd"),
        (123, "123rd"),
        (111, "111th"),
        (112, "112th"),
        (113, "113th"),
        (101, "101st"),
    ],
)
def test_ordinal_writes_a_congress_the_way_people_say_it(number, expected):
    assert ordinal(number) == expected


def test_bill_search_finds_a_title_from_the_start_of_a_word(client, conn):
    add_members(conn)
    add_bill(conn, 2102, title="Major Richard Star Act")

    for search in ("richar", "Richard", "maj star"):
        assert "Major Richard Star Act" in search_rows(client, search), search


def test_bill_search_has_a_dropdown_of_the_stored_bills_topics(client, conn):
    add_members(conn)
    add_bill(conn, 1111, policy_area="Health")
    add_bill(conn, 2222, policy_area="Energy")
    add_bill(conn, 3333, policy_area="Health")

    page = client.get("/").text

    assert '<label for="bill-topic">Topic</label>' in page
    assert page.count('<option value="Health">Health</option>') == 1
    assert page.index('value="Energy"') < page.index('value="Health"')


def test_a_topic_alone_lists_that_topics_bills(client, conn):
    add_members(conn)
    add_bill(conn, 1111, policy_area="Health", title="Clinic Act")
    add_bill(conn, 2222, policy_area="Energy", title="Grid Act")

    rows = search_rows(client, "", topic="Health")

    assert "Clinic Act" in rows
    assert "Grid Act" not in rows


def test_words_and_a_topic_must_both_match(client, conn):
    add_members(conn)
    add_bill(conn, 1111, policy_area="Health", title="Clean Water Act")
    add_bill(conn, 2222, policy_area="Energy", title="Clean Energy Act")

    rows = search_rows(client, "clean", topic="Energy")

    assert rows.count('class="vote"') == 1
    assert "Clean Energy Act" in rows


def test_more_bills_for_a_topic_keep_the_topic(client, conn):
    add_members(conn)
    for number in range(1, 22):
        add_bill(conn, number, policy_area="Health", title=f"Health Act {number}")

    rows = search_rows(client, "", topic="Health")

    assert "q=&amp;topic=Health&amp;offset=20" in rows


def test_courts_and_commissions_fold_each_body_to_one_line(client, conn, monkeypatch):
    court = add_state_office(
        conn,
        "supreme-court",
        "Justice of the Supreme Court",
        "court",
        ballot="nonpartisan",
    )
    add_state_official(conn, court, "Sam Justice", party=None)
    add_state_official(conn, court, "Ash Justice", party=None)
    geocode_to(monkeypatch, CAPITOL)

    html = " ".join(client.post("/tiles/officials", data=ADDRESS).text.split())

    assert "<h3>Courts and commissions</h3>" in html
    assert (
        '<details class="fold body-fold"> <summary>Supreme Court, 2 justices</summary>'
        in html
    )
    assert html.index("Courts and commissions") < html.index("Ash Justice")


def test_a_body_elected_by_district_names_the_readers_district(
    client, conn, monkeypatch
):
    # A built map of the court's districts, here one district over the
    # Capitol (Joe chose to name the district, 2026-12-06).
    conn.execute(
        """
        INSERT INTO districts
            (level, chamber, state_fips, code, geoid, name, effective_from, source,
             boundary)
        SELECT 'state', 'supreme-court', '17', '4', '17-supreme-court-4',
               'Fourth Judicial District', effective_from, 'state-officeholders@test',
               boundary
        FROM districts
        WHERE level = 'state' AND chamber = 'upper' AND code = '048'
        """
    )
    court = add_state_office(
        conn,
        "supreme-court",
        "Justice of the Supreme Court",
        "court",
        ballot="nonpartisan",
        district_chamber="supreme-court",
    )
    add_state_official(conn, court, "Sam Justice", party=None, district_codes=["4"])
    add_state_official(conn, court, "Pat Justice", party=None, district_codes=["5"])
    geocode_to(monkeypatch, CAPITOL)

    html = " ".join(client.post("/tiles/officials", data=ADDRESS).text.split())

    assert (
        "<summary>Supreme Court, Fourth Judicial District: 1 justice</summary>" in html
    )
    assert "Sam Justice" in html
    assert "Pat Justice" not in html


def test_the_legislature_line_names_only_legislative_districts(
    client, conn, monkeypatch
):
    # A court district over the same point belongs to the court, not to the
    # line under "Your state legislature".
    conn.execute(
        """
        INSERT INTO districts
            (level, chamber, state_fips, code, geoid, name, effective_from, source,
             boundary)
        SELECT 'state', 'supreme-court', '17', '4', '17-supreme-court-4',
               'District 4', effective_from, 'state-officeholders@test', boundary
        FROM districts
        WHERE level = 'state' AND chamber = 'upper' AND code = '048'
        """
    )
    add_illinois_state_officials(conn)
    geocode_to(monkeypatch, CAPITOL)

    html = " ".join(client.post("/tiles/officials", data=ADDRESS).text.split())

    assert (
        '<p class="state-districts">State Senate District 48 · State House District 96</p>'
        in html
    )
    assert "· District 4<" not in html


# The office tile: a state official's tile, opened from the officials tile.


def office_tile(client, person_id) -> str:
    """Return the office tile with its whitespace folded, for exact matches."""
    response = client.get(f"/tiles/state-officials/{person_id}")
    assert response.status_code == 200
    return " ".join(response.text.split())


def test_office_tile_shows_who_they_are_and_how_to_reach_them(client, conn):
    senate = add_state_office(
        conn, "state-senate", "State Senator", "legislature", "upper"
    )
    person_id = add_state_official(
        conn,
        senate,
        "Frankie Senator",
        district_codes=["048"],
        took_office_on=date(2021, 2, 6),
        phone="217-555-0100",
        email="frankie@example.gov",
        website="https://example.gov/frankie",
        contact_form="https://example.gov/frankie/contact",
        office_address="Capitol Building, Springfield IL",
    )

    tile = office_tile(client, person_id)

    assert "<html" not in tile
    assert "<h2>Frankie Senator</h2>" in tile
    assert "State Senator (Democrat)" in tile
    assert "State Senate District 48" in tile
    assert "In office since Feb 6, 2021" in tile
    assert '<a href="tel:217-555-0100">217-555-0100</a>' in tile
    assert '<a href="mailto:frankie@example.gov">Email Frankie Senator</a>' in tile
    assert ">frankie@example.gov<" not in tile
    assert (
        f'href="https://example.gov/frankie" rel="noopener" target="_blank">Official website{NEW_TAB}'
        in tile
    )
    assert (
        f'href="https://example.gov/frankie/contact" rel="noopener" target="_blank">Contact form{NEW_TAB}'
        in tile
    )
    assert "Office: Capitol Building, Springfield IL" in tile
    assert '<a class="back-to-officials" href="#officials-tile">' in tile


OUTDATED = (
    "We know these contact details are out of date. We're working to confirm the"
    " current ones with official sources. Last checked Dec 1, 2026."
)


def test_office_tile_says_when_contacts_are_known_to_be_out_of_date(client, conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(
        conn, governor, "Harper Governor", phone="217-555-0100"
    )
    assert "out of date" not in office_tile(client, person_id)

    add_state_notice(conn, governor, date(2026, 12, 1))
    tile = office_tile(client, person_id)

    assert OUTDATED in " ".join(tile.split())
    # The warning comes before the number someone might call.
    assert tile.index("out of date") < tile.index("217-555-0100")
    assert "https://roster.example.gov/members" in tile


def test_office_tile_has_no_out_of_date_message_without_contacts(client, conn):
    # "These contact details" would point at nothing.
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor")
    add_state_notice(conn, governor, date(2026, 12, 1))

    assert "out of date" not in office_tile(client, person_id)


def test_office_tile_names_the_state_for_a_statewide_office(client, conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor")

    tile = office_tile(client, person_id)

    assert "Governor (Democrat)" in tile
    assert "Statewide, Illinois" in tile
    assert "In office since" not in tile


def test_office_tile_never_links_to_something_that_is_not_a_web_address(client, conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(
        conn,
        governor,
        "Harper Governor",
        website="javascript:alert(1)",
        contact_form="http://example.gov/form",
    )

    tile = office_tile(client, person_id)

    assert "javascript:" not in tile
    assert "http://example.gov/form" not in tile


def test_office_tile_says_how_a_partisan_seat_is_filled_and_when_the_term_ends(
    client, conn
):
    governor = add_state_office(conn, "governor", "Governor", term_years=4)
    person_id = add_state_official(
        conn,
        governor,
        "Harper Governor",
        terms=[(date(2023, 1, 9), date(2099, 1, 11))],
    )

    tile = office_tile(client, person_id)

    assert "<h3>When you get a say</h3>" in tile
    assert "A 4-year term, filled in a partisan election." in tile
    assert "This term ends Jan 11, 2099." in tile
    assert "Next election" not in tile


def test_office_tile_says_a_nonpartisan_seat_is_filled_without_parties(client, conn):
    senate = add_state_office(
        conn,
        "legislature",
        "State Senator",
        "legislature",
        "upper",
        ballot="nonpartisan",
    )
    person_id = add_state_official(
        conn, senate, "Ned Senator", party=None, district_codes=["048"]
    )

    tile = office_tile(client, person_id)

    assert "State Senator (Nonpartisan)" in tile
    assert "A 4-year term, filled in a nonpartisan election." in tile
    assert "This term ends" not in tile


def test_office_tile_says_party_not_listed_for_a_partisan_holder_with_none(
    client, conn
):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor", party=None)

    tile = office_tile(client, person_id)

    assert '<p class="official-role">Governor (Party not listed)</p>' in tile
    assert "Nonpartisan" not in tile


def test_office_tile_explains_a_retention_vote(client, conn):
    court = add_state_office(
        conn,
        "supreme-court",
        "Justice of the Supreme Court",
        "court",
        ballot="nonpartisan",
        selection="retention",
        term_years=10,
    )
    person_id = add_state_official(
        conn,
        court,
        "Sam Justice",
        party=None,
        next_election=date(2030, 11, 5),
        next_election_kind="retention",
    )

    tile = office_tile(client, person_id)

    assert (
        "A 10-year term. Voters decide in a yes-or-no retention vote"
        " whether to keep the person in office."
    ) in tile
    assert "Next election: Nov 5, 2030, a yes-or-no retention vote." in tile


def test_office_tile_gives_a_contested_next_election_plainly(client, conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(
        conn,
        governor,
        "Harper Governor",
        next_election=date(2030, 11, 5),
        next_election_kind="contested",
    )

    tile = office_tile(client, person_id)

    assert "Next election: Nov 5, 2030." in tile


def test_office_tile_has_no_office_description_until_one_is_written(client, conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor")

    tile = office_tile(client, person_id)

    assert "What this office does" not in tile
    assert "How this reaches you" not in tile


def add_office_copy(conn, office_id, status, what, how, hours_ago=0) -> None:
    """Store a made-up office description, written hours_ago hours ago."""
    conn.execute(
        """
        INSERT INTO state_office_copy (
            office_id, sources_hash, source_urls, what_it_does, how_it_reaches_you,
            model, prompt_version, status, reviewed_at, input_tokens,
            output_tokens, cost_usd, generated_at)
        VALUES (%s, %s, '{https://example.gov/office}', %s, %s, 'claude-opus-5-5',
                'test', %s, CASE WHEN %s = 'draft' THEN NULL ELSE now() END,
                1, 1, 0, now() - make_interval(hours => %s))
        """,
        [office_id, f"hash-{what}", what, how, status, status, hours_ago],
    )


def test_office_tile_shows_an_approved_description_in_full(client, conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor")
    add_office_copy(conn, governor, "approved", "It runs the state.", "It reaches you.")

    tile = office_tile(client, person_id)

    assert "<h3>What this office does in Illinois</h3>" in tile
    assert '<p class="generated-text">It runs the state.</p>' in tile
    assert "<h3>How this reaches you</h3>" in tile
    assert '<p class="generated-text">It reaches you.</p>' in tile
    assert "Not yet reviewed" not in tile
    assert "reviewed by DoPolitics before it appeared" in tile
    assert "editorial-policy.md" in tile
    # It leads the tile, before when voters get a say.
    assert tile.index("What this office does") < tile.index("When you get a say")


def test_office_tile_marks_a_draft_and_holds_back_how_it_reaches_you(client, conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor")
    add_office_copy(conn, governor, "draft", "It runs the state.", "It reaches you.")

    tile = office_tile(client, person_id)

    assert "It runs the state." in tile
    assert "<strong>Not yet reviewed by human eyes.</strong>" in tile
    assert "How this reaches you</h3>" not in tile
    assert "It reaches you." not in tile
    assert "reviewed by DoPolitics" not in tile


def test_office_tile_never_shows_a_rejected_description(client, conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor")
    add_office_copy(conn, governor, "rejected", "Wrong words.", "Wrong too.")

    tile = office_tile(client, person_id)

    assert "Wrong words." not in tile
    assert "What this office does" not in tile


def test_office_tile_keeps_approved_words_over_a_newer_draft(client, conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor")
    add_office_copy(conn, governor, "approved", "Approved words.", "Reaches.", 5)
    add_office_copy(conn, governor, "draft", "Newer draft.", "Reaches too.", 1)

    tile = office_tile(client, person_id)

    assert "Approved words." in tile
    assert "Newer draft." not in tile
    assert "Not yet reviewed" not in tile


def test_office_tile_shows_a_description_as_text_and_never_as_html(client, conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor")
    add_office_copy(conn, governor, "draft", "<script>alert(1)</script>", "x")

    tile = office_tile(client, person_id)

    assert "<script>alert(1)</script>" not in tile
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in tile


def test_office_tile_lists_its_sources_once_each_in_new_tabs(client, conn):
    governor = add_state_office(
        conn, "governor", "Governor", source_urls=["https://lrb.ilga.gov/con5.htm"]
    )
    person_id = add_state_official(
        conn,
        governor,
        "Harper Governor",
        source_urls=["https://github.com/openstates/people/blob/abc/x.yml"],
    )

    tile = office_tile(client, person_id)

    assert "Sources:" in tile
    assert (
        '<a href="https://github.com/openstates/people/blob/abc/x.yml"'
        f' rel="noopener" target="_blank">Open States{NEW_TAB}</a>'
    ) in tile
    assert (
        '<a href="https://lrb.ilga.gov/con5.htm"'
        f' rel="noopener" target="_blank">lrb.ilga.gov{NEW_TAB}</a>'
    ) in tile


def test_office_tile_lists_the_offices_actions_under_how_you_can_do_politics(
    client, conn
):
    secretary = add_state_office(conn, "secretary-of-state", "Secretary of State")
    person_id = add_state_official(conn, secretary, "Pat Secretary")
    add_action_link(conn, secretary, "Renew a license", "https://example.gov/2", 1)
    add_action_link(conn, secretary, "Register to vote", "https://example.gov/1", 0)

    tile = office_tile(client, person_id)

    say = tile.index("<h3>When you get a say</h3>")
    actions = tile.index("<h3>How you can Do Politics</h3>")
    first = tile.index(
        '<a href="https://example.gov/1" rel="noopener" target="_blank">'
        f"Register to vote{NEW_TAB}</a>"
    )
    second = tile.index(f"Renew a license{NEW_TAB}</a>")
    sources = tile.index("Sources:")
    assert say < actions < first < second < sources


def test_office_tile_leaves_out_how_you_can_do_politics_without_actions(client, conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor")

    tile = office_tile(client, person_id)

    assert "How you can Do Politics" not in tile


def test_office_tile_empties_the_bill_slot(client, conn):
    treasurer = add_state_office(conn, "treasurer", "Treasurer")
    person_id = add_state_official(conn, treasurer, "Quinn Treasurer")
    add_action_link(
        conn, treasurer, "Search for unclaimed money", "https://example.gov/cash"
    )

    tile = office_tile(client, person_id)

    assert CLEARS_BILL in tile


def test_office_tile_shows_a_name_as_text_and_never_as_html(client, conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "<b>Harper</b>")

    tile = office_tile(client, person_id)

    assert "&lt;b&gt;Harper&lt;/b&gt;" in tile
    assert "<b>Harper</b>" not in tile


def test_office_tile_for_nobody_says_so(client, conn):
    response = client.get("/tiles/state-officials/00000000-0000-4000-8000-000000000000")

    assert response.status_code == 404
    assert "Nobody holding a state office has that ID." in response.text


def test_office_tile_refuses_an_id_that_is_not_a_uuid(client):
    response = client.get("/tiles/state-officials/not-an-id")

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("ballot", "words"),
    [
        ("party-nominated", "filled in a partisan election."),
        (
            "top-two",
            (
                "filled in a top-two election: every candidate runs in one primary,"
                " and the top two face off."
            ),
        ),
        (
            "top-four",
            "filled in a top-four primary, then a ranked-choice general election.",
        ),
        (
            "majority-top-two",
            (
                "filled in an open primary: a majority wins outright, otherwise"
                " the top two meet in a runoff."
            ),
        ),
        ("nonpartisan", "filled in a nonpartisan election."),
    ],
)
def test_office_tile_says_how_each_kind_of_ballot_fills_the_seat(
    client, conn, ballot, words
):
    governor = add_state_office(conn, "governor", "Governor", ballot=ballot)
    person_id = add_state_official(conn, governor, "Harper Governor")

    tile = office_tile(client, person_id)

    assert f"A 4-year term, {words}" in tile


def test_office_tile_cites_an_official_contacts_source(client, conn):
    governor = add_state_office(conn, "governor", "Governor")
    person_id = add_state_official(conn, governor, "Harper Governor")
    add_state_contact(conn, governor, contact_form="https://example.gov/contact")

    tile = office_tile(client, person_id)

    assert 'href="https://example.gov/contact" rel="noopener"' in tile
    assert "Sources:" in tile
    assert ">example.gov<" in tile


# Boards (DP-14)


def test_officials_tile_folds_a_board_under_courts_commissions_and_boards(
    client, conn, monkeypatch
):
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    board = add_state_office(
        conn,
        "state-board-of-education",
        "Member of the State Board of Education",
        "board",
        "congressional",
    )
    add_state_official(conn, board, "Dana District", district_codes=["13"])
    geocode_to(monkeypatch, CAPITOL)

    html = " ".join(client.post("/tiles/officials", data=ADDRESS).text.split())

    assert "<h3>Courts, commissions and boards</h3>" in html
    assert (
        "<summary>State Board of Education, Congressional District 13: 1 member</summary>"
        in html
    )
    assert "Dana District" in html


def test_officials_tile_keeps_its_heading_when_no_board_is_shown(
    client, conn, monkeypatch
):
    add(conn, seated(SENATOR_A), seated(SENATOR_B), seated(REP_13))
    court = add_state_office(conn, "supreme-court", "Justice", "court")
    add_state_official(conn, court, "Sam Justice", party=None)
    geocode_to(monkeypatch, CAPITOL)

    html = client.post("/tiles/officials", data=ADDRESS).text

    assert "<h3>Courts and commissions</h3>" in html


def test_office_tile_says_who_else_sits_on_a_board_and_cites_it(client, conn):
    board = add_state_office(
        conn,
        "state-board-of-education",
        "Member of the State Board of Education",
        "board",
        "congressional",
    )
    person_id = add_state_official(conn, board, "Dana District", district_codes=["13"])
    conn.execute(
        """
        INSERT INTO state_other_members
            (office_id, position, count, how, chosen_by, voting, source_urls)
        VALUES (%s, 0, 3, 'appointed', 'the Governor', true,
                '{https://law.example.gov/board}')
        """,
        (board,),
    )

    html = office_tile(client, person_id)

    assert "Congressional District 13" in html
    assert "<li>The board also has 3 members appointed by the Governor.</li>" in html
    assert 'href="https://law.example.gov/board"' in html
