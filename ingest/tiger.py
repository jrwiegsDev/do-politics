"""Download Census TIGER/Line files and store their districts, for every kind of map.

Congressional maps are in the CD folder of a TIGER release, state senate maps
in SLDU, state house maps in SLDL, and counties in COUNTY. Each loader reads
its own shapefile fields; the download and the two SQL statements are shared.
"""

import urllib.request
import zipfile
from pathlib import Path
from time import sleep

from ingest.fetch import read_url
from ingest.user_agent import USER_AGENT

DATA_DIR = Path("data/tiger")
TIGER_URL = "https://www2.census.gov/geo/tiger/TIGER{vintage}/{folder}/{name}.zip"

# The largest state files are a few megabytes and the national county file
# is under 100 MB, so anything bigger than this is not a TIGER file.
MAX_BYTES = 200_000_000
TIMEOUT_SECONDS = 120

# A pause after each download, so a run over every state asks the Census for
# one file a second at most. On 2026-12-03, about 100 downloads back to back
# made the Census refuse requests for a while.
PAUSE_SECONDS = 1.0

# Every zip file starts with these bytes.
ZIP_SIGNATURE = b"PK\x03\x04"


class NotAZipFile(ValueError):
    """The Census answered with something other than the zip file asked for."""


UPSERT_SQL = """
INSERT INTO districts (level, chamber, state_fips, code, geoid, name, effective_from, source, boundary)
VALUES (%(level)s, %(chamber)s, %(state_fips)s, %(code)s, %(geoid)s, %(name)s, %(effective_from)s, %(source)s, ST_Multi(ST_SetSRID(ST_GeomFromGeoJSON(%(boundary)s), 4269)))
ON CONFLICT (level, chamber, geoid, effective_from)
DO UPDATE SET
    name = EXCLUDED.name,
    source = EXCLUDED.source,
    boundary = EXCLUDED.boundary;
"""

# A newer map ends the one before it: the old rows stop matching the day the
# new ones start. Rows already closed are left alone, so a re-run changes nothing.
CLOSE_OLDER_MAPS_SQL = """
UPDATE districts
SET effective_to = %(effective_from)s
WHERE level = %(level)s
  AND chamber = %(chamber)s
  AND state_fips = %(state_fips)s
  AND effective_from < %(effective_from)s
  AND effective_to IS NULL;
"""


def fetch(folder: str, name: str, vintage: int) -> Path:
    """Download and unzip one TIGER/Line file, reusing a copy already on disk.

    folder is the release's folder for the kind of map, such as CD or SLDU,
    and name is the file name without .zip, such as tl_2026_17_sldu.
    """
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    archive = DATA_DIR / f"{name}.zip"
    extracted = DATA_DIR / name

    if not archive.exists():
        url = TIGER_URL.format(vintage=vintage, folder=folder, name=name)
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        body = read_url(request, timeout=TIMEOUT_SECONDS, max_bytes=MAX_BYTES).body
        # The Census answers a refused request with HTTP 200 and a web page
        # instead of the file, so the body must look like a zip to be saved.
        if not body.startswith(ZIP_SIGNATURE):
            raise NotAZipFile(
                f"{url} did not send a zip file; the Census may be refusing requests for now"
            )
        # Written under a temporary name first, so a run that dies while
        # writing never leaves a file that looks complete to the next run.
        partial = archive.with_suffix(".part")
        partial.write_bytes(body)
        partial.rename(archive)
        sleep(PAUSE_SECONDS)
    if not extracted.exists():
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(extracted)

    return extracted / f"{name}.shp"
