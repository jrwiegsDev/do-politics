"""Tests that FastAPI's interactive API docs are served off Render and turned off on it.

The app reads RENDER once, when it is imported, so each test imports it in a
fresh Python process with the environment it needs.
"""

import os
import subprocess
import sys

# Prints the status of each docs page. TestClient without a with block skips
# the app's startup, so no database is needed.
PROBE = """
from fastapi.testclient import TestClient
from app.main import app
client = TestClient(app)
print(*(client.get(path).status_code for path in ("/docs", "/redoc", "/openapi.json")))
"""


def statuses(render: str | None) -> str:
    """Return the docs pages' statuses for an app started with RENDER set to render."""
    env = {name: value for name, value in os.environ.items() if name != "RENDER"}
    if render is not None:
        env["RENDER"] = render
    finished = subprocess.run(
        [sys.executable, "-c", PROBE],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return finished.stdout.strip()


def test_the_api_docs_are_off_on_render():
    # They load their scripts and styles from a CDN, and the privacy policy
    # says the site loads nothing from other sites. The API's description,
    # /openapi.json, is plain JSON from this site, so it stays.
    assert statuses("true") == "404 404 200"


def test_the_api_docs_are_served_everywhere_else():
    assert statuses(None) == "200 200 200"
