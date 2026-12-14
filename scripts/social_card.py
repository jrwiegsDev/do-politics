"""Draw the link preview card, app/static/social-card.png.

When someone shares a DoPolitics link on LinkedIn, Facebook, Slack, iMessage
or X, that site fetches the page, reads its og:image tag (see base.html) and
shows this picture with the title and description. 1200x630 pixels is the
size those sites expect; they shrink it for small previews, so the text is
large and sits away from the edges.

Like scripts/favicon_pngs.py, this lays the card out in HTML, has Chromium
draw it, and saves a screenshot. The capitol is the favicon's own drawing,
in its light colors.

Run it after changing the card or the icon:
    uv run python scripts/social_card.py
"""

import base64
from pathlib import Path

from playwright.sync_api import sync_playwright

STATIC = Path("app/static")
ICON = STATIC / "favicon.svg"
CARD = STATIC / "social-card.png"

WIDTH, HEIGHT = 1200, 630

# The stylesheet's light colors (--paper, --ink, --muted, --accent), and the
# icon's red for the band along the bottom, like the capitol's steps.
PAPER = "#e8ebe6"
INK = "#27302e"
MUTED = "#56625f"
ACCENT = "#2f6b66"
RED = "#dc2626"


def card_html(icon_source: str) -> str:
    """Return the card's layout as one HTML page, styles included."""
    return f"""<!doctype html>
<html><head><style>
  * {{ box-sizing: border-box; margin: 0; }}
  body {{
    width: {WIDTH}px; height: {HEIGHT}px; background: {PAPER};
    font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
    display: grid; grid-template-columns: auto 1fr; align-items: center;
    gap: 64px; padding: 0 88px 24px; border-bottom: 24px solid {RED};
  }}
  img {{ width: 300px; height: 300px;
         filter: drop-shadow(0 6px 18px rgb(0 0 0 / 14%)); }}
  h1 {{ font-size: 104px; font-weight: 800; color: {INK};
        letter-spacing: -2px; line-height: 1; }}
  p {{ margin-top: 28px; font-size: 40px; line-height: 1.3; color: {MUTED};
        text-wrap: balance; }}
  .address {{ margin-top: 36px; font-size: 34px; font-weight: 600;
              color: {ACCENT}; }}
</style></head>
<body>
  <img src="{icon_source}" alt="">
  <div>
    <h1>DoPolitics</h1>
    <p>See everyone elected to represent you, what their office does, and how it affects you.</p>
    <p class="address">dopolitics.org</p>
  </div>
</body></html>"""


def main() -> None:
    data = base64.b64encode(ICON.read_bytes()).decode()
    source = f"data:image/svg+xml;base64,{data}"

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        # Light, so the icon is drawn in its light colors like the card.
        page = browser.new_page(
            viewport={"width": WIDTH, "height": HEIGHT}, color_scheme="light"
        )
        page.set_content(card_html(source))
        page.screenshot(path=CARD)
        browser.close()
    print(f"Saved {CARD}")


if __name__ == "__main__":
    main()
