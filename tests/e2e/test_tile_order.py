"""Browser tests: the order of the tiles down the page.

Before a lookup or a search, the address form and Bill Search share a row on
a wide screen and stack on a phone. An address looked up shows its tiles
under the form, without Bill Search; a search shows Bill Search and its bill,
without the form. A bill appears next to where it was opened: under the
member from a vote, under Bill Search from a search. The order is set by the
stylesheet, so only a browser can check it.
"""

import pytest
from playwright.sync_api import FloatRect, Page, ViewportSize, expect

pytestmark = pytest.mark.usefixtures("illinois_officials", "census_finds_the_capitol")

PHONE: ViewportSize = {"width": 375, "height": 667}
WIDE: ViewportSize = {"width": 1280, "height": 800}
GAP = 16  # the grid's 1rem gap, in CSS pixels

# Every shown tile's id, top of the page first.
TILES_TOP_DOWN = """() =>
  [...document.querySelectorAll('.tiles > .tile')]
    .filter(t => t.offsetParent)
    .map(t => [t.id, t.getBoundingClientRect().top + scrollY])
    .sort((a, b) => a[1] - b[1])
    .map(t => t[0])"""

# The space between each pair of stacked tiles, in CSS pixels.
GAPS = """() => {
  const tiles = [...document.querySelectorAll('.tiles > .tile')]
    .filter(t => t.offsetParent)
    .map(t => t.getBoundingClientRect())
    .sort((a, b) => a.top - b.top);
  return tiles.slice(1)
    .map((t, i) => Math.round(t.top - tiles[i].bottom))
    .filter(gap => gap > 0);
}"""


def look_up_the_capitol(page: Page, size: ViewportSize) -> None:
    page.set_viewport_size(size)
    page.goto("/")
    page.get_by_label("Street address").fill("401 S 2nd St")
    page.get_by_label("ZIP code").fill("62701")
    page.get_by_role("button", name="Find my officials").click()
    expect(page.locator("#officials-tile")).to_contain_text("Casey Rep")


def open_from_search(page: Page) -> None:
    page.get_by_label("Find a bill").fill("example")
    results = page.locator("#bill-results")
    results.get_by_role("button", name="Example Act").click()
    expect(page.locator("#bill-tile")).to_contain_text("Does a thing.")


def tile_box(page: Page, tile: str) -> FloatRect:
    box = page.locator(f"#{tile}").bounding_box()
    assert box is not None
    return box


def test_on_a_wide_screen_the_form_and_bill_search_start_side_by_side(page: Page):
    page.set_viewport_size(WIDE)
    page.goto("/")

    address = tile_box(page, "address-tile")
    search = tile_box(page, "search-tile")
    assert address["y"] == search["y"]
    assert address["x"] + address["width"] < search["x"]


def test_on_a_phone_the_form_and_bill_search_start_stacked(page: Page):
    page.set_viewport_size(PHONE)
    page.goto("/")

    assert page.evaluate(TILES_TOP_DOWN) == ["address-tile", "search-tile"]
    assert page.evaluate(GAPS) == [GAP]


@pytest.mark.parametrize("size", [PHONE, WIDE], ids=["phone", "wide"])
def test_a_search_shows_bill_search_and_its_bill_without_the_form(
    page: Page, size: ViewportSize
):
    page.set_viewport_size(size)
    page.goto("/")

    open_from_search(page)

    assert page.evaluate(TILES_TOP_DOWN) == ["search-tile", "bill-tile"]
    assert page.evaluate(GAPS) == [GAP]


@pytest.mark.parametrize("size", [PHONE, WIDE], ids=["phone", "wide"])
def test_a_lookup_shows_the_officials_under_the_form_without_bill_search(
    page: Page, size: ViewportSize
):
    look_up_the_capitol(page, size)

    assert page.evaluate(TILES_TOP_DOWN) == ["address-tile", "officials-tile"]
    # An empty member or bill tile leaves no extra space under the officials.
    assert page.evaluate(GAPS) == [GAP]


@pytest.mark.parametrize("size", [PHONE, WIDE], ids=["phone", "wide"])
def test_a_bill_from_a_vote_sits_under_the_member(page: Page, size: ViewportSize):
    look_up_the_capitol(page, size)
    page.get_by_role("button", name="Casey Rep").click()

    page.locator("#member-tile").get_by_role("button", name="Example Act").click()
    expect(page.locator("#bill-tile")).to_contain_text("Does a thing.")

    order = page.evaluate(TILES_TOP_DOWN)
    assert order.index("member-tile") < order.index("bill-tile")
    assert "search-tile" not in order


def member_tile_height(page: Page) -> int:
    return page.evaluate("() => document.querySelector('#member-tile').clientHeight")


def test_on_a_wide_screen_choosing_a_member_leaves_the_page_where_it_is(page: Page):
    look_up_the_capitol(page, WIDE)

    page.get_by_role("button", name="Casey Rep").click()

    expect(page.locator("#member-tile")).to_contain_text("Votes")
    assert page.evaluate("() => scrollY") == 0


def test_on_a_wide_screen_a_bill_from_a_vote_scrolls_just_into_view(page: Page):
    look_up_the_capitol(page, WIDE)
    page.get_by_role("button", name="Casey Rep").click()
    expect(page.locator("#member-tile")).to_contain_text("Votes")
    full = member_tile_height(page)

    page.locator("#member-tile").get_by_role("button", name="Example Act").click()
    expect(page.locator("#bill-tile [data-opened-from='votes']")).to_be_attached()

    # The tiles above keep their height, and the page moves only far enough
    # to bring the bill's top a little past the middle of the screen.
    assert member_tile_height(page) == full
    assert page.evaluate("() => scrollY") > 0
    top = tile_box(page, "bill-tile")["y"]
    assert WIDE["height"] * 0.5 < top < WIDE["height"] * 0.6


def test_on_a_wide_screen_a_bill_from_bill_search_leaves_the_page_where_it_is(
    page: Page,
):
    page.set_viewport_size(WIDE)
    page.goto("/")

    open_from_search(page)

    assert page.evaluate("() => scrollY") == 0


def test_on_a_wide_screen_a_bill_from_search_is_as_wide_as_one_from_a_vote(
    page: Page,
):
    # Bill Search's view once kept the narrow single-column width (640 pixels
    # on a 1440-pixel screen), leaving empty space on both sides of a bill.
    look_up_the_capitol(page, WIDE)
    page.get_by_role("button", name="Casey Rep").click()
    page.locator("#member-tile").get_by_role("button", name="Example Act").click()
    expect(page.locator("#bill-tile [data-opened-from='votes']")).to_be_attached()
    from_a_vote = tile_box(page, "bill-tile")

    page.goto("/")
    open_from_search(page)
    expect(page.locator("#bill-tile [data-opened-from='search']")).to_be_attached()
    from_search = tile_box(page, "bill-tile")
    search = tile_box(page, "search-tile")

    assert from_search["width"] == from_a_vote["width"]
    assert from_search["x"] == from_a_vote["x"]
    # Bill Search runs the same width as its bill.
    assert search["width"] == from_search["width"]
