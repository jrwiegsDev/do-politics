"""Take the screenshot used in the README and on the portfolio card.

Opens the site in a real Chromium in dark mode, looks up the Illinois
State Capitol (its members of Congress and state officials), opens Senator
Tammy Duckworth's tile and saves the whole page as a PNG, from the title to
the footer's links.

Run it while the dev server is up, or point it at the live site:
    uv run python scripts/screenshot.py
    uv run python scripts/screenshot.py https://dopolitics.org
"""

import argparse
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

OUTPUT = Path("docs/screenshot.png")


def main() -> None:
    parser = argparse.ArgumentParser(description="Screenshot DoPolitics.")
    parser.add_argument("base_url", nargs="?", default="http://127.0.0.1:8000")
    args = parser.parse_args()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(
            viewport={"width": 1280, "height": 800},
            device_scale_factor=2,
            # Joe's pick (2026-12-12): the site's dark colors, to match the
            # portfolio's dark theme. The stylesheet follows the browser's
            # prefers-color-scheme, which this sets.
            color_scheme="dark",
        )
        page.goto(args.base_url)

        page.get_by_label("Street address").fill("401 S 2nd St")
        page.get_by_label("City").fill("Springfield")
        page.get_by_label("State").fill("IL")
        page.get_by_label("ZIP code").fill("62701")
        page.get_by_role("button", name="Find my officials").click()

        # Joe's pick for the picture (2026-12-08): Senator Tammy Duckworth,
        # chosen by name in Congress, the tile's first list (state officials
        # follow it). If she ever leaves the Senate, this step fails rather
        # than quietly picturing someone else.
        congress = page.locator("#officials-tile ul").first
        congress.get_by_role("button", name="Tammy Duckworth").click()

        member = page.locator("#member-tile")
        expect(member.get_by_role("heading", name="Votes")).to_be_visible()
        page.wait_for_load_state("networkidle")

        # The whole page, not just the window: the officials and member
        # tiles take most of a window's height, so the title and the footer
        # do not both fit in one.
        page.screenshot(path=OUTPUT, full_page=True)
        browser.close()

    print(f"Saved {OUTPUT}")


if __name__ == "__main__":
    main()
