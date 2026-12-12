"""Browser tests: the switch between the address lookup and Bill Search.

The page starts with both tiles showing and no switch. Looking up an address
shows the address view and a "Search Congressional Bills" button at the top
left; searching for a bill shows the Bill Search view and an "Address Lookup"
button. Each button clears the view it leaves, the words typed in it too,
and shows the other.
"""

from datetime import date

import pytest
from helpers import action, add_bill, introduced, summary
from playwright.sync_api import Page, Request, expect

pytestmark = pytest.mark.usefixtures("illinois_officials", "census_finds_the_capitol")

TO_BILLS = "Search Congressional Bills"
TO_ADDRESS = "Address Lookup"


def look_up_the_capitol(page: Page) -> None:
    page.goto("/")
    page.get_by_label("Street address").fill("401 S 2nd St")
    page.get_by_label("ZIP code").fill("62701")
    page.get_by_role("button", name="Find my officials").click()
    expect(page.locator("#officials-tile")).to_contain_text("Casey Rep")


def search_for_a_bill(page: Page) -> None:
    page.get_by_label("Find a bill").fill("example")
    expect(page.locator("#bill-results")).to_contain_text("Example Act")


def test_before_a_lookup_or_a_search_there_is_no_switch(page: Page):
    page.goto("/")

    expect(page.locator("#view-switch")).to_be_empty()
    expect(page.locator("#address-tile")).to_be_visible()
    expect(page.locator("#search-tile")).to_be_visible()


def test_the_address_clear_before_a_lookup_leaves_both_tiles_showing(page: Page):
    page.goto("/")
    page.get_by_label("Street address").fill("401 S 2nd St")

    page.locator("#address-tile").get_by_role("button", name="Clear").click()

    expect(page.get_by_label("Street address")).to_have_value("")
    expect(page.locator("#view-switch")).to_be_empty()
    expect(page.locator("#search-tile")).to_be_visible()


def test_a_lookup_hides_bill_search_behind_a_button(page: Page):
    look_up_the_capitol(page)

    expect(page.locator("#search-tile")).to_be_hidden()
    expect(page.get_by_role("button", name=TO_BILLS)).to_be_visible()


def test_a_lookup_answered_with_a_message_still_shows_the_address_view(page: Page):
    page.goto("/")
    # A street with no ZIP code, city or state passes the browser's checks,
    # and the server answers with a message instead of officials.
    page.get_by_label("Street address").fill("401 S 2nd St")
    page.get_by_role("button", name="Find my officials").click()

    expect(page.locator("#officials-tile .message")).to_be_visible()
    expect(page.get_by_role("button", name=TO_BILLS)).to_be_visible()
    expect(page.locator("#search-tile")).to_be_hidden()


def test_a_search_hides_the_address_form_behind_a_button(page: Page):
    page.goto("/")

    search_for_a_bill(page)

    expect(page.locator("#address-tile")).to_be_hidden()
    expect(page.get_by_role("button", name=TO_ADDRESS)).to_be_visible()


def test_search_congressional_bills_clears_the_lookup_and_shows_bill_search(
    page: Page,
):
    look_up_the_capitol(page)
    page.get_by_role("button", name="Casey Rep").click()
    expect(page.locator("#member-tile")).to_contain_text("Votes")

    page.get_by_role("button", name=TO_BILLS).click()

    expect(page.locator("#officials-tile")).to_be_empty()
    expect(page.locator("#member-tile")).to_be_empty()
    expect(page.get_by_label("Street address")).to_have_value("")
    expect(page.locator("#address-tile")).to_be_hidden()
    expect(page.locator("#search-tile")).to_be_visible()
    expect(page.get_by_role("button", name=TO_ADDRESS)).to_be_visible()


def test_address_lookup_clears_the_search_and_shows_the_address_form(page: Page):
    page.goto("/")
    search_for_a_bill(page)
    page.locator("#bill-results").get_by_role("button", name="Example Act").click()
    expect(page.locator("#bill-tile")).to_contain_text("Does a thing.")

    page.get_by_role("button", name=TO_ADDRESS).click()

    expect(page.locator("#bill-results")).to_be_empty()
    expect(page.locator("#bill-tile")).to_be_empty()
    expect(page.get_by_label("Find a bill")).to_have_value("")
    expect(page.locator("#search-tile")).to_be_hidden()
    expect(page.locator("#address-tile")).to_be_visible()
    expect(page.get_by_role("button", name=TO_BILLS)).to_be_visible()


def test_the_switch_sends_nothing_that_was_typed(page: Page):
    look_up_the_capitol(page)
    sent: list[Request] = []
    page.on("request", lambda request: sent.append(request))

    page.get_by_role("button", name=TO_BILLS).click()
    expect(page.get_by_role("button", name=TO_ADDRESS)).to_be_visible()

    switches = [r for r in sent if "/tiles/view/" in r.url]
    assert [r.url.split("/", 3)[3] for r in switches] == ["tiles/view/bills"]
    assert switches[0].post_data is None


def test_each_view_s_clear_keeps_the_view(page: Page):
    look_up_the_capitol(page)
    page.locator("#address-tile").get_by_role("button", name="Clear").click()
    expect(page.locator("#officials-tile")).to_be_empty()
    expect(page.get_by_role("button", name=TO_BILLS)).to_be_visible()
    expect(page.locator("#search-tile")).to_be_hidden()

    page.get_by_role("button", name=TO_BILLS).click()
    search_for_a_bill(page)
    page.get_by_role("button", name="Clear bill search").click()
    expect(page.locator("#bill-results")).to_be_empty()
    expect(page.get_by_role("button", name=TO_ADDRESS)).to_be_visible()
    expect(page.locator("#address-tile")).to_be_hidden()


def test_home_page_shows_once_a_view_is_chosen_and_goes_back_to_the_start(
    page: Page,
):
    page.goto("/")
    home = page.get_by_role("link", name="Home Page")
    expect(home).to_be_hidden()

    search_for_a_bill(page)
    expect(home).to_be_visible()
    home.click()

    expect(page.locator("#view-switch")).to_be_empty()
    expect(page.locator("#address-tile")).to_be_visible()
    expect(page.locator("#search-tile")).to_be_visible()
    expect(page.get_by_label("Find a bill")).to_have_value("")


@pytest.fixture
def a_recent_law(illinois_officials, committing_conn):
    """Store a made-up bill that became law, for the list under Bill Search.

    It needs the made-up officials first: their Pat Example sponsors it.
    """
    add_bill(
        committing_conn,
        bill_number=9998,
        title="Signed Into Law Act",
        summaries=[summary("49", date(2026, 9, 1), "Public Law", "Now the law.")],
        actions=[
            introduced(),
            action(1, date(2026, 9, 1), "Became Public Law.", action_type="BecameLaw"),
        ],
    )
    committing_conn.commit()


@pytest.mark.usefixtures("a_recent_law")
def test_a_recent_law_opens_in_the_bill_search_view(page: Page):
    page.goto("/")
    laws = page.locator(".recent-laws")
    expect(laws).to_contain_text("Sep 1, 2026")

    laws.get_by_role("button", name="Signed Into Law Act").click()

    expect(page.locator("#bill-tile")).to_contain_text("Now the law.")
    expect(page.locator("#address-tile")).to_be_hidden()
    expect(page.get_by_role("button", name=TO_ADDRESS)).to_be_visible()


@pytest.mark.usefixtures("a_recent_law")
def test_search_results_take_the_place_of_the_recent_laws(page: Page):
    page.goto("/")
    expect(page.locator(".recent-laws")).to_be_visible()

    search_for_a_bill(page)
    expect(page.locator(".recent-laws")).to_be_hidden()

    page.get_by_role("button", name="Clear bill search").click()
    expect(page.locator(".recent-laws")).to_be_visible()


@pytest.mark.usefixtures("a_recent_law")
def test_beside_the_address_form_the_laws_leave_the_row_its_height(page: Page):
    page.set_viewport_size({"width": 1280, "height": 800})
    page.goto("/")

    def height(tile: str) -> float:
        box = page.locator(tile).bounding_box()
        assert box is not None
        return box["height"]

    assert height("#search-tile") == height("#address-tile")
