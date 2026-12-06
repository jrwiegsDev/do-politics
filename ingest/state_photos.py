"""Load photos of state legislators from Wikimedia Commons, found through Wikidata.

Usage:
    uv run --env-file .env python -m ingest.state_photos
    uv run --env-file .env python -m ingest.state_photos --dry-run

Wikidata records who holds each state's legislative seats ("member of the
Illinois House of Representatives") and, for many, a photo on Wikimedia
Commons, where every file is free to reuse under the license its page
states. A legislator here gets a photo only when the match is certain:

- a Wikidata person currently holds a seat in the same state and chamber,
- with the same name (first and last name, and suffix when either has one),
- and nobody else in that state and chamber, on either side, shares it;
- where Wikidata names the district, it is the legislator's own (except in
  states whose districts are named for places, where names and map codes
  can't be compared);
- and the photo's file name carries the legislator's last name, so a
  crowd or event picture, where the face shown may be someone else's, is
  never used.

Anything less leaves the plain silhouette: a wrong face on the wrong person
is the one mistake this must never make. Each photo is stored with its
Commons page, license and credit line, which the office tile shows beside
it, and with the Wikidata item and the facts it was matched on.

The photos are kept in the database, like members' photos, and served from
this site, so a visitor's browser never asks Wikimedia for anything.
--dry-run reports the matches and stores nothing.
"""

import argparse
import hashlib
import json
import re
import unicodedata
import urllib.parse
import urllib.request
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import batched
from time import sleep

from psycopg.rows import dict_row

from ingest.db import connect
from ingest.fetch import read_url
from ingest.logs import configure_logging
from ingest.plain_text import html_to_text
from ingest.runs import record_run
from ingest.states import FIPS_BY_POSTAL, NAME_BY_FIPS, NON_VOTING
from ingest.user_agent import USER_AGENT

JOB = "state_photos"
SPARQL_URL = "https://query.wikidata.org/sparql"
COMMONS_API = "https://commons.wikimedia.org/w/api.php"

# Commons scales each photo to this width, a little over twice the size
# the office tile shows it at.
THUMB_WIDTH = 450
# The table refuses a larger image; this stops the download before that.
MAX_BYTES = 1_000_000
TIMEOUT_SECONDS = 60
# Commons answers up to 50 files in one request.
COMMONS_BATCH = 50
# Wikimedia asks automated clients to send requests one at a time, with a
# pause; a full run downloads a couple of thousand small images.
PAUSE_SECONDS = 0.25

JPEG_SIGNATURE = b"\xff\xd8\xff"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"

# The licenses a photo may have: Creative Commons Attribution, with or
# without ShareAlike, any version or port; CC0; and public domain. Commons
# hosts only free files, but anything else is left out rather than guessed.
FREE_LICENSE = re.compile(
    r"^(CC BY(-SA)? \d\.\d( [a-z]{2,3})?|CC0( 1\.0)?|Public domain)$", re.IGNORECASE
)
PUBLIC_DOMAIN = "public domain"

# "Public domain" on Commons is only a claim, and the category the file's
# license tag adds says why. Two reasons can be trusted: the photographer
# released it, or a federal agency took it, where the category names the
# agency. Left out: a state government's claim (PD California, PD-MAGov,
# PD Florida), which official pages have contradicted; the general "PD US
# Government" and "PD US Congress", found on state legislatures' own
# headshots; and a generic or missing reason. A file is kept when any of
# its categories is one of these.
PUBLIC_DOMAIN_REASONS = frozenset(
    {
        # Released by the photographer.
        "PD-author",
        "PD-author-FlickrPDM",
        "PD-self",
        # Taken by a named federal agency.
        "PD NASA",
        "PD US Air Force",
        "PD US Air National Guard",
        "PD US Army",
        "PD US Coast Guard",
        "PD US DOC",
        "PD US DOS",
        "PD US FEMA",
        "PD US HHS",
        "PD US HUD",
        "PD US Marines",
        "PD US Military",
        "PD US National Guard",
        "PD US NPS",
        "PD USDA",
        "PD VOA",
    }
)

# Every seat a state legislator holds is a position below "state legislator
# of the United States" (Q106088317), each naming its state (P1001). P768
# is the district a statement names, when it names one. Many people from
# long ago hold a seat with no end recorded, so only seats begun since
# 2008 count; a legislator whose seat has no start date gets no match,
# which is safe.
LEGISLATORS_QUERY = """
SELECT ?person ?personLabel ?positionLabel ?stateLabel ?image ?districtLabel WHERE {
  ?position wdt:P279* wd:Q106088317 ;
            wdt:P1001 ?state .
  ?person p:P39 ?held .
  ?held ps:P39 ?position ;
        pq:P580 ?start .
  FILTER (?start >= "2008-01-01"^^xsd:dateTime)
  FILTER NOT EXISTS { ?held pq:P582 ?end }
  OPTIONAL { ?person wdt:P18 ?image }
  OPTIONAL { ?held pq:P768 ?district }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
}
"""

# Officers' positions (Speaker, leaders) are held beside a member's seat,
# so they add nothing and are skipped.
OFFICER_WORDS = ("speaker", "leader", "pro tempore", "president", "whip", "clerk")
UPPER_WORDS = ("senate", "senator")
LOWER_WORDS = ("house", "assembly", "delegates", "representative")

NAME_SUFFIXES = {"jr", "sr", "ii", "iii", "iv", "v"}

# Massachusetts, New Hampshire and Vermont name House districts for places
# ("2nd Bristol"), which Wikidata writes as names and the maps as codes, so
# their district numbers can't be compared.
NAMED_DISTRICT_STATES = {"25", "33", "50"}

# Each state legislator serving today, once per seat they hold.
HOLDERS_SQL = """
SELECT DISTINCT holder.person_id, holder.name, office.state_fips,
       office.district_chamber AS chamber, holder.district_codes
FROM state_officials AS holder
JOIN state_offices AS office ON office.id = holder.office_id
WHERE office.category = 'legislature'
  AND office.district_chamber IN ('upper', 'lower')
  AND holder.terms @> CURRENT_DATE;
"""

STORED_SQL = """
SELECT person_id, image_url FROM state_photos WHERE source = 'commons';
"""

UPSERT_SQL = """
INSERT INTO state_photos
    (person_id, image, content_type, sha256, source, source_url, image_url,
     license, license_url, credit, wikidata_id, matched_on, updated_at)
VALUES
    (%(person_id)s, %(image)s, %(content_type)s, %(sha256)s, 'commons',
     %(source_url)s, %(image_url)s, %(license)s, %(license_url)s, %(credit)s,
     %(wikidata_id)s, %(matched_on)s, now())
ON CONFLICT (person_id) DO UPDATE SET
    image = EXCLUDED.image,
    content_type = EXCLUDED.content_type,
    sha256 = EXCLUDED.sha256,
    source = EXCLUDED.source,
    source_url = EXCLUDED.source_url,
    image_url = EXCLUDED.image_url,
    license = EXCLUDED.license,
    license_url = EXCLUDED.license_url,
    credit = EXCLUDED.credit,
    wikidata_id = EXCLUDED.wikidata_id,
    matched_on = EXCLUDED.matched_on,
    updated_at = now();
"""

# The same photo again: only its license facts and match are refreshed.
REFRESH_SQL = """
UPDATE state_photos
SET source_url = %(source_url)s, license = %(license)s,
    license_url = %(license_url)s, credit = %(credit)s,
    wikidata_id = %(wikidata_id)s, matched_on = %(matched_on)s, updated_at = now()
WHERE person_id = %(person_id)s;
"""

DELETE_SQL = """
DELETE FROM state_photos
WHERE source = 'commons' AND NOT (person_id = ANY (%(keep)s));
"""


@dataclass(frozen=True)
class Candidate:
    """One Wikidata person holding a seat: their item, name key, photo and district."""

    item: str  # 'Q12345'
    name: tuple[str, str, str]
    image: str | None  # the Commons file name
    district: int | None


@dataclass(frozen=True)
class Match:
    """A legislator, the Wikidata person certainly theirs, and the photo to fetch."""

    person_id: str
    item: str
    file_name: str
    matched_on: str


def name_key(name: str) -> tuple[str, str, str]:
    """Return (first, last, suffix) for comparing names written different ways.

    "James W. \\"Bill\\" Flanigan" and "James Flanigan" both give ("james",
    "flanigan", ""); "P. Scott Neville, Jr." gives ("scott", "neville", "jr").
    Accents, initials, nicknames in quotes and punctuation are left out.
    """
    text = re.sub(r"[\"“”].*?[\"“”]|\(.*?\)", " ", plain(name))
    words = re.findall(r"[a-z]+(?:['’-][a-z]+)*", text)
    suffix = ""
    while words and words[-1] in NAME_SUFFIXES:
        suffix = words.pop()
    words = [word for word in words if len(word) > 1]
    if not words:
        return ("", "", suffix)
    return (words[0], words[-1], suffix)


def leading_number(text: str | None) -> int | None:
    """Return the first number in a district's code or name: "096" and "96th district" give 96."""
    found = re.search(r"\d+", text or "")
    return int(found.group()) if found else None


def plain(text: str) -> str:
    """Return text in lower case without accents, for comparing names."""
    text = unicodedata.normalize("NFKD", text)
    return "".join(char for char in text if not unicodedata.combining(char)).lower()


def chamber_of(position: str) -> str | None:
    """Return 'upper' or 'lower' for a member's position, or None for anything else."""
    label = position.lower()
    if any(word in label for word in OFFICER_WORDS):
        return None
    if any(word in label for word in UPPER_WORDS):
        return "upper"
    if any(word in label for word in LOWER_WORDS):
        return "lower"
    return None


def candidates_from(bindings: list[dict]) -> dict[tuple[str, str], list[Candidate]]:
    """Group Wikidata's answer by (state FIPS, chamber)."""
    # The 50 states only, as the state offices are; not DC or the territories.
    states = {
        fips for postal, fips in FIPS_BY_POSTAL.items() if postal not in NON_VOTING
    }
    fips_by_name = {name: fips for fips, name in NAME_BY_FIPS.items() if fips in states}
    grouped: dict[tuple[str, str], list[Candidate]] = defaultdict(list)
    for row in bindings:
        fips = fips_by_name.get(row["stateLabel"]["value"])
        chamber = chamber_of(row["positionLabel"]["value"])
        if fips is None or chamber is None:
            continue
        image = row.get("image", {}).get("value")
        grouped[(fips, chamber)].append(
            Candidate(
                item=row["person"]["value"].rsplit("/", 1)[1],
                name=name_key(row["personLabel"]["value"]),
                image=urllib.parse.unquote(image.rsplit("/", 1)[1]) if image else None,
                district=leading_number(row.get("districtLabel", {}).get("value")),
            )
        )
    return grouped


def match(
    holders: list[dict], candidates: dict[tuple[str, str], list[Candidate]]
) -> tuple[list[Match], Counter]:
    """Return each certain match, and why every other legislator got none."""
    postal_by_fips = {fips: postal for postal, fips in FIPS_BY_POSTAL.items()}
    holder_names: Counter = Counter(
        (h["state_fips"], h["chamber"], name_key(h["name"])) for h in holders
    )
    matches: dict[str, Match] = {}
    reasons: Counter = Counter()
    for holder in holders:
        place = (holder["state_fips"], holder["chamber"])
        key = name_key(holder["name"])
        same_name = [c for c in candidates.get(place, []) if c.name == key]
        items = {c.item for c in same_name}
        if not items:
            reasons["no Wikidata person with that name and seat"] += 1
            continue
        if len(items) > 1 or holder_names[(*place, key)] > 1:
            reasons["more than one person with that name"] += 1
            continue
        codes = {leading_number(code) for code in holder["district_codes"] or []}
        districts = {c.district for c in same_name if c.district is not None}
        comparable = holder["state_fips"] not in NAMED_DISTRICT_STATES
        if comparable and districts and codes - {None} and not districts & codes:
            reasons["Wikidata names another district"] += 1
            continue
        images = {c.image for c in same_name if c.image}
        if not images:
            reasons["no photo on Wikidata"] += 1
            continue
        if len(images) > 1:
            reasons["more than one photo on Wikidata"] += 1
            continue
        file_name = images.pop()
        if key[1] not in plain(file_name):
            reasons["photo's file name lacks their last name"] += 1
            continue
        district = ",".join(holder["district_codes"] or []) or "statewide"
        matches[str(holder["person_id"])] = Match(
            person_id=str(holder["person_id"]),
            item=items.pop(),
            file_name=file_name,
            matched_on=(
                f"{postal_by_fips[holder['state_fips']]} {holder['chamber']} {district},"
                f" {holder['name']}"
            ),
        )
    return list(matches.values()), reasons


def fetch_json(url: str) -> dict:
    """Download a Wikimedia API answer as JSON."""
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    body = read_url(request, timeout=TIMEOUT_SECONDS).body
    return json.loads(body)


def query_wikidata() -> list[dict]:
    """Ask Wikidata for every state legislator it shows as serving."""
    url = f"{SPARQL_URL}?{urllib.parse.urlencode({'query': LEGISLATORS_QUERY, 'format': 'json'})}"
    return fetch_json(url)["results"]["bindings"]


def metadata_field(info: dict, name: str) -> str:
    """Return one of a file's Commons metadata fields as plain text."""
    value = info.get("extmetadata", {}).get(name, {}).get("value", "")
    return html_to_text(value).strip()


def refusal(info: dict) -> str | None:
    """Return why a file can't be shown, for the run's tally, or None when it can.

    A license outside FREE_LICENSE is left out, and so is public domain
    without one of PUBLIC_DOMAIN_REASONS among its categories, and a file
    whose license asks for credit but whose page names nobody to credit.
    """
    license_name = metadata_field(info, "LicenseShortName")
    if not FREE_LICENSE.match(license_name):
        return "license not free to reuse"
    categories = set(metadata_field(info, "Categories").split("|"))
    if license_name.lower() == PUBLIC_DOMAIN and not categories & PUBLIC_DOMAIN_REASONS:
        return "public domain without a provable reason"
    credit = metadata_field(info, "Artist") or metadata_field(info, "Credit")
    if metadata_field(info, "AttributionRequired").lower() == "true" and not credit:
        return "license asks for credit, page names nobody"
    return None


def license_facts(info: dict) -> dict | None:
    """Return a file's page, license and credit, or None when it can't be shown."""
    if refusal(info):
        return None
    credit = metadata_field(info, "Artist") or metadata_field(info, "Credit")
    return {
        "source_url": info["descriptionurl"],
        "image_url": info["thumburl"],
        "license": metadata_field(info, "LicenseShortName"),
        "license_url": info["extmetadata"].get("LicenseUrl", {}).get("value") or None,
        "credit": credit[:300] or None,
    }


def commons_files(file_names: list[str]) -> dict[str, dict]:
    """Return each file's Commons facts, 50 files a request, keyed by file name."""
    found = {}
    for batch in batched(file_names, COMMONS_BATCH):
        params = {
            "action": "query",
            "titles": "|".join(f"File:{name}" for name in batch),
            "prop": "imageinfo",
            "iiprop": "url|extmetadata",
            "iiurlwidth": THUMB_WIDTH,
            "iiextmetadatafilter": (
                "LicenseShortName|LicenseUrl|Artist|Credit|AttributionRequired|Categories"
            ),
            "format": "json",
        }
        data = fetch_json(f"{COMMONS_API}?{urllib.parse.urlencode(params)}")
        # Commons writes titles with spaces, where Wikidata's file names may
        # have underscores; the answer says how it read each one.
        aliases = {
            item["to"]: item["from"] for item in data["query"].get("normalized", [])
        }
        for page in data["query"]["pages"].values():
            if page.get("imageinfo"):
                asked = aliases.get(page["title"], page["title"])
                found[asked.removeprefix("File:")] = page["imageinfo"][0]
        sleep(PAUSE_SECONDS)
    return found


def download_image(url: str) -> tuple[bytes, str]:
    """Download one scaled photo, refusing anything but a JPEG or PNG."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    image = read_url(request, timeout=TIMEOUT_SECONDS, max_bytes=MAX_BYTES).body
    if image.startswith(JPEG_SIGNATURE):
        return image, "image/jpeg"
    if image.startswith(PNG_SIGNATURE):
        return image, "image/png"
    raise ValueError(f"{url} is not a JPEG or PNG image")


def load(conn, dry_run: bool = False) -> Counter:
    """Match, then store each matched photo, as one recorded run. Returns the tally."""
    with conn.cursor(row_factory=dict_row) as cur:
        holders = cur.execute(HOLDERS_SQL).fetchall()
    matches, tally = match(holders, candidates_from(query_wikidata()))
    tally["legislators"] = len({str(h["person_id"]) for h in holders})
    tally["matched"] = len(matches)
    if dry_run:
        return tally

    with record_run(conn, JOB, "wikidata, commons") as run:
        stored = {
            str(person_id): image_url
            for person_id, image_url in conn.execute(STORED_SQL)
        }
        files = commons_files(sorted({m.file_name for m in matches}))
        kept = []
        for found in matches:
            info = files.get(found.file_name)
            if info is None:
                tally["file not found on Commons"] += 1
                continue
            facts = license_facts(info)
            if facts is None:
                tally[refusal(info)] += 1
                continue
            row = {
                **facts,
                "person_id": found.person_id,
                "wikidata_id": found.item,
                "matched_on": found.matched_on,
            }
            if stored.get(found.person_id) == facts["image_url"]:
                conn.execute(REFRESH_SQL, row)
                kept.append(found.person_id)
                tally["unchanged"] += 1
                continue
            try:
                image, content_type = download_image(facts["image_url"])
            except Exception as exc:  # noqa: BLE001
                # One failed download keeps whatever that person had.
                tally["download failed"] += 1
                print(f"  {found.matched_on}: {exc}")
                if found.person_id in stored:
                    kept.append(found.person_id)
                continue
            conn.execute(
                UPSERT_SQL,
                {
                    **row,
                    "image": image,
                    "content_type": content_type,
                    "sha256": hashlib.sha256(image).hexdigest(),
                },
            )
            kept.append(found.person_id)
            tally["stored"] += 1
            sleep(PAUSE_SECONDS)
        # A legislator no longer matched, or no longer serving, loses the photo.
        tally["removed"] = conn.execute(DELETE_SQL, {"keep": kept}).rowcount
        run.rows_loaded = len(kept)
    return tally


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--dry-run", action="store_true", help="report the matches; store nothing"
    )
    args = parser.parse_args()
    with connect() as conn:
        tally = load(conn, dry_run=args.dry_run)
    for reason, count in sorted(tally.items(), key=lambda item: -item[1]):
        print(f"{count:>6}  {reason}")


if __name__ == "__main__":
    main()
