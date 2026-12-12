"""Browser tests: the page on a phone-sized screen, and the wide layout kept.

Below the 50rem breakpoint (800px) the tiles stack, each as tall as what it
holds, and the page itself scrolls; opening a member scrolls to their tile.
Above it a long officials tile scrolls inside itself, the officials and
member tiles share a row, each scrolls inside itself, and the member's
details stay pinned. These tests check both sides of the breakpoint.
"""

import pytest
from helpers import (
    REP_13,
    add_illinois_state_officials,
    add_state_office,
    add_state_official,
    add_vote,
)
from playwright.sync_api import Page, ViewportSize, expect

pytestmark = pytest.mark.usefixtures("illinois_officials", "census_finds_the_capitol")

# The iPhone SE's screen in CSS pixels, the narrowest phone in common use.
PHONE: ViewportSize = {"width": 375, "height": 667}
WIDE: ViewportSize = {"width": 1280, "height": 800}

REP = REP_13["bioguide_id"]

# Longer than any real topic, standing in for the longest one in the list.
LONG_TOPIC = "Armed Forces and National Security, Science, Technology, Communications"


def open_a_member(page: Page, size: ViewportSize) -> None:
    """Look up the Capitol at the given screen size and open the representative."""
    page.set_viewport_size(size)
    page.goto("/")
    page.get_by_label("Street address").fill("401 S 2nd St")
    page.get_by_label("City").fill("Springfield")
    page.get_by_label("State").fill("IL")
    page.get_by_label("ZIP code").fill("62701")
    page.get_by_role("button", name="Find my officials").click()
    page.get_by_role("button", name="Casey Rep").click()
    expect(
        page.locator("#member-tile").get_by_role("heading", name="Votes")
    ).to_be_visible()


def test_on_a_phone_the_page_never_scrolls_sideways(page: Page):
    open_a_member(page, PHONE)
    # A dropdown is as wide as its longest option unless the layout lets it
    # shrink; the longest real topic once pushed the tile past the screen.
    page.locator("#topic").evaluate(
        "(select, text) => select.add(new Option(text, ''))", LONG_TOPIC
    )

    widths = page.evaluate(
        """() => ({
            page: document.documentElement.scrollWidth,
            screen: window.innerWidth,
            tile: document.getElementById('member-tile').scrollWidth,
            tileBox: document.getElementById('member-tile').clientWidth,
        })"""
    )

    assert widths["page"] <= widths["screen"]
    assert widths["tile"] <= widths["tileBox"]


def test_on_a_phone_a_tile_is_only_as_tall_as_what_it_holds(page: Page):
    open_a_member(page, PHONE)

    # The tile's height against its content plus padding and border: no
    # fixed height leaving empty space under the officials.
    spare = page.locator("#officials-tile").evaluate(
        """tile => {
            const style = getComputedStyle(tile);
            const frame = ['paddingTop', 'paddingBottom', 'borderTopWidth', 'borderBottomWidth']
                .reduce((sum, side) => sum + parseFloat(style[side]), 0);
            const content = [...tile.children]
                .reduce((sum, child) => sum + child.getBoundingClientRect().height, 0);
            return tile.getBoundingClientRect().height - frame - content;
        }"""
    )

    assert spare < 40  # margins between the heading and the list, not a gap


def test_on_a_phone_the_member_s_details_do_not_cover_the_votes(page: Page):
    open_a_member(page, PHONE)
    pinned = page.locator(".member-pinned")
    first_vote = page.locator("#member-tile .vote").first

    position = pinned.evaluate("el => getComputedStyle(el).position")
    # bounding_box() is None for an element that is not drawn on the page.
    pinned_box = pinned.bounding_box()
    vote_box = first_vote.bounding_box()
    assert pinned_box is not None
    assert vote_box is not None

    assert position != "sticky"
    assert vote_box["y"] >= pinned_box["y"] + pinned_box["height"]
    expect(first_vote).to_be_visible()


def add_rows(page: Page, list_selector: str, count: int = 60) -> None:
    """Fill a list with made-up rows, as many "Show more votes" clicks would."""
    page.locator(list_selector).evaluate(
        """(list, count) => {
            for (let i = 0; i < count; i++) {
                list.insertAdjacentHTML('beforeend', '<li class="vote">A vote</li>');
            }
        }""",
        count,
    )


@pytest.mark.parametrize("list_selector", ["#vote-list", ".officials"])
def test_on_a_phone_a_long_list_scrolls_inside_its_own_box(page: Page, list_selector):
    open_a_member(page, PHONE)
    page_height_before = page.evaluate("document.documentElement.scrollHeight")

    add_rows(page, list_selector)

    box = page.locator(list_selector).evaluate(
        """list => ({
            height: list.getBoundingClientRect().height,
            content: list.scrollHeight,
            screen: window.innerHeight,
        })"""
    )
    page_height_after = page.evaluate("document.documentElement.scrollHeight")

    assert box["height"] <= 0.7 * box["screen"] + 1
    assert box["content"] > box["height"]
    # The page grows by at most the box, however many rows it holds.
    assert page_height_after - page_height_before <= 0.7 * box["screen"] + 1


def look_up_the_capitol(page: Page, size: ViewportSize) -> None:
    """Look up the Capitol at the given screen size, opening nobody."""
    page.set_viewport_size(size)
    page.goto("/")
    page.get_by_label("Street address").fill("401 S 2nd St")
    page.get_by_label("City").fill("Springfield")
    page.get_by_label("State").fill("IL")
    page.get_by_label("ZIP code").fill("62701")
    page.get_by_role("button", name="Find my officials").click()
    expect(page.locator("#officials-tile")).to_contain_text("Casey Rep")


def add_statewide_officials(conn, count: int) -> None:
    """Store Illinois's made-up legislators and governor, then more statewide."""
    add_illinois_state_officials(conn)
    for number in range(count):
        office = add_state_office(conn, f"office-{number}", f"Office {number}")
        add_state_official(conn, office, f"Holder {number}")
    conn.commit()


def test_on_a_phone_opening_a_member_scrolls_to_their_tile(page: Page):
    look_up_the_capitol(page, PHONE)
    member = page.locator("#member-tile")

    page.get_by_role("button", name="Casey Rep").click()

    expect(member.get_by_role("heading", name="Votes")).to_be_visible()
    box = member.bounding_box()
    assert box is not None
    # show:top puts the tile's top at the top of the screen. The made-up
    # member has few votes, so the page may end before the tile's top
    # reaches it: then it is scrolled as far as it goes, and the tile has
    # moved up from where it was.
    at_the_end = page.evaluate(
        "() => Math.abs(innerHeight + scrollY - document.body.scrollHeight) < 2"
    )
    assert abs(box["y"]) < 5 or (at_the_end and page.evaluate("() => scrollY") > 0)


def test_on_a_phone_the_member_tile_links_back_up_to_the_officials(page: Page):
    open_a_member(page, PHONE)
    officials = page.locator("#officials-tile")
    expect(officials.get_by_role("button", name="Casey Rep")).not_to_be_in_viewport()

    page.get_by_role("link", name="Back to elected officials").click()

    box = officials.bounding_box()
    assert box is not None
    assert abs(box["y"]) < 5
    # The member stays open, so the reader can come back to them.
    expect(page.locator("#member-tile")).to_contain_text("Casey Rep")


def test_on_a_wide_screen_the_link_back_to_the_officials_is_hidden(page: Page):
    # The officials sit beside the member tile there.
    open_a_member(page, WIDE)

    expect(page.get_by_role("link", name="Back to elected officials")).to_be_hidden()


def test_on_a_wide_screen_a_long_officials_tile_scrolls_before_a_member_opens(
    page: Page, committing_conn
):
    add_statewide_officials(committing_conn, 12)
    look_up_the_capitol(page, WIDE)

    box = page.locator("#officials-tile").evaluate(
        """tile => ({
            height: tile.getBoundingClientRect().height,
            content: tile.scrollHeight,
            visible: tile.clientHeight,
            screen: window.innerHeight,
        })"""
    )

    assert box["height"] <= 0.72 * box["screen"] + 1
    assert box["content"] > box["visible"]


def test_on_a_wide_screen_a_short_officials_tile_keeps_its_own_height(page: Page):
    # A state with no offices loaded: Congress and one line, no empty space.
    look_up_the_capitol(page, WIDE)

    box = page.locator("#officials-tile").evaluate(
        "tile => ({content: tile.scrollHeight, visible: tile.clientHeight})"
    )

    assert box["content"] == box["visible"]
    expect(page.locator("#officials-tile")).to_contain_text(
        "State officials for Illinois are being added."
    )


def test_on_a_wide_screen_the_votes_list_does_not_scroll_inside_the_tile(page: Page):
    # The whole member tile scrolls there; a second scroll box inside it
    # would trap the pointer.
    open_a_member(page, WIDE)
    add_rows(page, "#vote-list")

    overflow = page.locator("#vote-list").evaluate(
        "el => getComputedStyle(el).overflowY"
    )

    assert overflow == "visible"


def test_on_a_wide_screen_the_member_s_details_stay_pinned_in_a_scrolling_tile(
    page: Page,
):
    open_a_member(page, WIDE)

    styles = page.evaluate(
        """() => ({
            pinned: getComputedStyle(document.querySelector('.member-pinned')).position,
            overflow: getComputedStyle(document.getElementById('member-tile')).overflowY,
        })"""
    )

    assert styles == {"pinned": "sticky", "overflow": "auto"}


def test_on_a_wide_screen_the_pinned_details_leave_room_for_two_votes(page: Page):
    # Pinned: the photo, name, attendance and pay, contact, and the vote
    # search. A vote row with a one-line title is about 90 px tall.
    open_a_member(page, WIDE)

    pinned, tile = page.evaluate(
        """() => [document.querySelector('.member-pinned').offsetHeight,
                  document.querySelector('#member-tile').clientHeight]"""
    )

    assert tile - pinned >= 2 * 90


def test_the_vote_search_stays_in_reach_after_scrolling_the_votes(
    page: Page, committing_conn
):
    # Enough votes that the list scrolls inside the tile.
    for roll in range(2, 12):
        add_vote(committing_conn, roll, day=roll + 5, positions={REP: "Yea"})
    committing_conn.commit()
    open_a_member(page, WIDE)
    member = page.locator("#member-tile")
    scrolled = member.evaluate(
        "tile => { tile.scrollTop = tile.scrollHeight; return tile.scrollTop; }"
    )
    assert scrolled > 0

    search = page.get_by_label("Search", exact=True)
    expect(search).to_be_in_viewport()
    box = search.bounding_box()
    tile = member.bounding_box()
    assert box and tile
    assert tile["y"] <= box["y"] <= tile["y"] + tile["height"]


def test_choosing_a_year_shows_that_years_numbers(page: Page, committing_conn):
    # A second year: the representative missed the one roll call of 2025.
    add_vote(committing_conn, 2, day=6, positions={REP: "Not Voting"}, session=1)
    committing_conn.commit()
    open_a_member(page, WIDE)
    member = page.locator("#member-tile")
    shown = member.locator(".year-stats:visible")
    expect(member.locator(".year-pill")).to_have_text(["2026", "2025"])
    expect(shown).to_have_count(1)
    expect(shown).to_contain_text("Attendance: 100.0%")

    member.locator(".year-pill", has_text="2025").click()

    expect(shown).to_have_count(1)
    expect(shown).to_contain_text("Attendance: 0.0%")

    # The pills are radio buttons, so arrow keys move between years.
    member.get_by_role("radio", name="2025").press("ArrowLeft")
    expect(shown).to_contain_text("Attendance: 100.0%")


def test_a_year_in_both_chambers_has_a_pill_for_each(page: Page, committing_conn):
    # Moved to the Senate after the House vote of January 5, then missed the
    # Senate's first roll call.
    add_vote(committing_conn, 1, day=6, positions={REP: "Not Voting"}, chamber="senate")
    committing_conn.commit()
    open_a_member(page, WIDE)
    member = page.locator("#member-tile")
    shown = member.locator(".year-stats:visible")
    expect(member.locator(".year-pill")).to_have_text(["2026 Senate", "2026 House"])
    expect(shown).to_contain_text("Attendance: 0.0%")

    member.locator(".year-pill", has_text="2026 House").click()

    expect(shown).to_have_count(1)
    expect(shown).to_contain_text("Attendance: 100.0%")


def test_a_numbers_detail_shows_on_hover_and_keeps_its_link_in_reach(page: Page):
    open_a_member(page, WIDE)
    shown = page.locator("#member-tile .year-stats:visible")
    salary = shown.locator(".tip-text").nth(1)
    expect(salary).to_be_hidden()

    shown.locator(".tip-trigger").nth(1).hover()
    expect(salary).to_be_visible()
    expect(salary).to_contain_text("Salary: $174,000/year")

    # Moving the pointer onto the link keeps the box open.
    link = salary.get_by_role("link", name="$174,000/year")
    link.hover()
    expect(link).to_be_visible()


def test_a_numbers_detail_shows_on_keyboard_focus(page: Page):
    open_a_member(page, WIDE)
    shown = page.locator("#member-tile .year-stats:visible")

    shown.locator(".tip-trigger").first.focus()

    expect(shown.locator(".tip-text").first).to_be_visible()
    expect(shown.locator(".tip-text").first).to_contain_text("1 of 1 votes")


def test_on_a_phone_a_shown_detail_stays_on_the_screen(page: Page):
    open_a_member(page, PHONE)
    shown = page.locator("#member-tile .year-stats:visible")

    for index in (0, 1):
        shown.locator(".tip-trigger").nth(index).focus()
        box = shown.locator(".tip-text").nth(index).bounding_box()
        assert box and box["x"] + box["width"] <= PHONE["width"]
        assert page.evaluate("document.documentElement.scrollWidth") <= PHONE["width"]
