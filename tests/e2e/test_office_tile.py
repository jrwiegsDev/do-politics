"""Browser tests: opening a state official's office tile from the officials tile."""

import pytest
from helpers import add_action_link, add_state_office, add_state_official
from playwright.sync_api import Page, ViewportSize, expect

pytestmark = pytest.mark.usefixtures("illinois_officials", "census_finds_the_capitol")

PHONE: ViewportSize = {"width": 375, "height": 667}
WIDE: ViewportSize = {"width": 1280, "height": 800}


@pytest.fixture
def treasurer(committing_conn):
    """Seat a made-up Illinois Treasurer whose office has one action link."""
    office = add_state_office(committing_conn, "treasurer", "Treasurer", term_years=4)
    add_state_official(committing_conn, office, "Quinn Treasurer")
    add_action_link(
        committing_conn,
        office,
        "Search for unclaimed money",
        "https://example.gov/cash",
    )
    committing_conn.commit()


def look_up_the_capitol(page: Page, size: ViewportSize) -> None:
    """Look up the Capitol at the given screen size."""
    page.set_viewport_size(size)
    page.goto("/")
    page.get_by_label("Street address").fill("401 S 2nd St")
    page.get_by_label("City").fill("Springfield")
    page.get_by_label("State").fill("IL")
    page.get_by_label("ZIP code").fill("62701")
    page.get_by_role("button", name="Find my officials").click()
    expect(page.locator("#officials-tile")).to_contain_text("Quinn Treasurer")


@pytest.mark.usefixtures("treasurer")
def test_choosing_a_state_official_opens_their_tile_with_the_offices_links(
    page: Page,
):
    look_up_the_capitol(page, WIDE)

    page.get_by_role("button", name="Quinn Treasurer").click()

    office = page.locator("#member-tile")
    expect(office.get_by_role("heading", name="Quinn Treasurer")).to_be_visible()
    expect(office).to_contain_text("A 4-year term, filled in a partisan election.")
    expect(
        office.get_by_role("heading", name="How you can Do Politics")
    ).to_be_visible()
    expect(
        office.get_by_role("link", name="Search for unclaimed money")
    ).to_have_attribute("target", "_blank")
    expect(page.locator("#bill-tile")).to_be_empty()
    # The office and the officials share a row, as a member of Congress does.
    officials_box = page.locator("#officials-tile").bounding_box()
    office_box = office.bounding_box()
    assert officials_box and office_box
    assert abs(officials_box["y"] - office_box["y"]) < 2


@pytest.mark.usefixtures("treasurer")
def test_choosing_a_state_official_closes_a_bill_left_open(page: Page):
    look_up_the_capitol(page, WIDE)
    page.get_by_role("button", name="Casey Rep").click()
    page.locator("#member-tile").get_by_role("button", name="Example Act").click()
    expect(page.locator("#bill-tile")).to_contain_text("Example Act")

    page.get_by_role("button", name="Quinn Treasurer").click()

    expect(page.locator("#member-tile")).to_contain_text("Quinn Treasurer")
    expect(page.locator("#bill-tile")).to_be_empty()


@pytest.mark.usefixtures("treasurer")
def test_on_a_phone_choosing_a_state_official_scrolls_to_their_tile(page: Page):
    look_up_the_capitol(page, PHONE)

    page.get_by_role("button", name="Quinn Treasurer").click()

    office = page.locator("#member-tile")
    expect(office.get_by_role("heading", name="Quinn Treasurer")).to_be_visible()
    box = office.bounding_box()
    assert box is not None
    assert abs(box["y"]) < 5
    expect(office.get_by_role("link", name="Back to elected officials")).to_be_visible()
