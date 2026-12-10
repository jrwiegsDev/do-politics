"""Load photos of state officials: from official state sites, then from Wikimedia Commons.

An official's photo comes first from the state's own site when the site's
terms, recorded in state-officeholders, let a public website show it: an
official portrait listed there, or the image Open States lists on a host
whose terms cover every photo. Each file passes robots.txt and is decoded
and, unless its terms forbid altering it, scaled down (see prepare()).
Anyone without one gets a Commons photo, found through Wikidata as below.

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

Statewide officials, justices, commissioners and board members are matched
the same way, from the state offices Wikidata shows them holding (no end
recorded, or one still to come, as for seats), with one rule more:
Wikidata must show them in this very office. Its name for the position, without the state's name and a few
small words, must be the office's title ("Governor of Montana" is
"Governor"; "Associate Justice of the Colorado Supreme Court" is "Justice
of the Supreme Court"), so a Lieutenant Governor never matches a
Governor's record, and someone found only through an old seat Wikidata
never closed gets no photo. Wikidata rarely records a justice's seat, so
most justices have none from here.

Anything less leaves the plain silhouette: a wrong face on the wrong person
is the one mistake this must never make. Each photo is stored with its
Commons page, license and credit line, which the office tile shows beside
it, and with the Wikidata item and the facts it was matched on.

The photos are kept in the database, like members' photos, and served from
this site, so a visitor's browser never asks Wikimedia for anything.
--dry-run reports the matches and stores nothing.

Official photos are stored and committed before Wikimedia is asked
anything, since they need nothing from it. If Wikidata or Commons still
can't be read after the retries, the run is recorded as failed, the
official photos stay, and every Commons photo is left as it was: nobody
loses a photo because Wikimedia was busy.
"""

import argparse
import hashlib
import io
import json
import re
import sys
import unicodedata
import urllib.parse
import urllib.request
import warnings
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import partial
from itertools import batched
from time import sleep

from PIL import Image, ImageOps, UnidentifiedImageError
from psycopg.rows import dict_row

from ingest.db import connect
from ingest.fetch import RedirectRefused, read_url
from ingest.logs import configure_logging
from ingest.office_sources import Robots, in_turn, site_of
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
# Wikidata's query service limits how much query time each client gets per
# minute. From Render's network it answered quick retries with cut-off
# bodies, a 502 and finally 429 Too Many Requests (2026-12-06 and
# 2026-12-07), while the same query took 5 s from a laptop. So its one
# heavy query gets three tries a minute apart (longer if Retry-After asks).
WIKIDATA_ATTEMPTS = 3
WIKIDATA_RETRY_WAIT_SECONDS = 60.0
# A pause between one state's query and the next, as Wikimedia asks of
# automated clients.
WIKIDATA_PAUSE_SECONDS = 1.0
# How a dry run names a Wikidata failure in its tally.
WIKIDATA_UNREADABLE = "Wikidata could not be read"
# Commons answers up to 50 files in one request.
COMMONS_BATCH = 50
# Wikimedia asks automated clients to send requests one at a time, with a
# pause; a full run downloads a couple of thousand small images.
PAUSE_SECONDS = 0.25

# Official sites serve their original files, some over 10 MB, which are
# scaled down here unless their terms forbid altering them.
OFFICIAL_MAX_BYTES = 20_000_000
# A state site gets one request at a time, at least this far apart, or as
# far apart as its robots.txt Crawl-delay asks (see office_sources.Robots).
OFFICIAL_PAUSE_SECONDS = 1.0
# Pillow refuses to decode a picture larger than this, so a small file that
# claims to be enormous (a "decompression bomb") can't exhaust memory.
MAX_PIXELS = 50_000_000
JPEG_QUALITY = 85

# How each kind of official terms reads on the tile.
OFFICIAL_LICENSE = {
    "public-domain": "Public domain",
    "permission-with-conditions": "Used with permission",
}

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
#
# A seat or office is held until its end date has passed. Wikidata often
# records the end of a term before it comes (Tim Walz, Governor of
# Minnesota, ends 2027-01-04, already recorded on 2026-12-09), so a
# statement whose end is still to come counts as held; one with no end
# recorded counts too. Both queries use this same line.
LEGISLATORS_QUERY = """
SELECT ?person ?personLabel ?positionLabel ?stateLabel ?image ?districtLabel WHERE {
  ?position wdt:P279* wd:Q106088317 ;
            wdt:P1001 ?state .
  ?person p:P39 ?held .
  ?held ps:P39 ?position ;
        pq:P580 ?start .
  FILTER (?start >= "2008-01-01"^^xsd:dateTime)
  FILTER NOT EXISTS { ?held pq:P582 ?end . FILTER (?end <= NOW()) }
  OPTIONAL { ?person wdt:P18 ?image }
  OPTIONAL { ?held pq:P768 ?district }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
}
"""

# Every other state office a person holds, with no end recorded or one still
# to come: a position that applies to the state (P1001) and isn't a
# legislative seat. Many
# statements have no start date, so none is required here; the office's own
# name must match instead (see same_office()).
OFFICES_QUERY = """
SELECT ?person ?personLabel ?positionLabel ?image WHERE {
  ?position wdt:P1001 ?state .
  FILTER NOT EXISTS { ?position wdt:P279* wd:Q106088317 }
  ?person p:P39 ?held .
  ?held ps:P39 ?position .
  FILTER NOT EXISTS { ?held pq:P582 ?end . FILTER (?end <= NOW()) }
  OPTIONAL { ?person wdt:P18 ?image }
  SERVICE wikibase:label { bd:serviceParam wikibase:language "en". }
}
"""

# Words left out when comparing an office's title with a Wikidata position's
# name, beside the state's own name: "Associate Justice of the Colorado
# Supreme Court" and "Justice of the Supreme Court" are the same office.
SMALL_WORDS = frozenset({"of", "the", "and", "state", "associate", "member"})

# The 50 states only, as the state offices are; not DC or the territories.
STATES = frozenset(
    fips for postal, fips in FIPS_BY_POSTAL.items() if postal not in NON_VOTING
)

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

# Each statewide official, justice, commissioner and board member serving
# today, once per office.
OFFICE_HOLDERS_SQL = """
SELECT DISTINCT holder.person_id, holder.name, office.state_fips, office.title
FROM state_officials AS holder
JOIN state_offices AS office ON office.id = holder.office_id
WHERE office.category <> 'legislature'
  AND holder.terms @> CURRENT_DATE;
"""

# Each official serving today who has an official portrait listed in
# state-officeholders, or an image from Open States, once per office.
OFFICIALS_SQL = """
SELECT holder.person_id::text AS person_id, holder.name, holder.office_id,
       office.state_fips, office.slug,
       portrait.url AS portrait_url, portrait.page AS portrait_page,
       portrait.credit AS portrait_credit, holder.image_url AS openstates_image
FROM state_officials AS holder
JOIN state_offices AS office ON office.id = holder.office_id
LEFT JOIN state_official_photos AS portrait
       ON portrait.office_id = holder.office_id
      AND portrait.person_id = holder.person_id
WHERE holder.terms @> CURRENT_DATE
  AND (portrait.id IS NOT NULL OR holder.image_url IS NOT NULL)
ORDER BY holder.person_id, portrait.id IS NULL, holder.office_id;
"""

# Each office's photo terms, from state-officeholders.
TERMS_SQL = """
SELECT office_id, hosts, classification, license, license_url, credit,
       notice_email, no_alterations, covers_all_photos, terms_url
FROM state_photo_terms;
"""

STORED_SQL = """
SELECT person_id::text, image_url FROM state_photos;
"""

UPSERT_SQL = """
INSERT INTO state_photos
    (person_id, image, content_type, sha256, source, source_url, image_url,
     license, license_url, credit, wikidata_id, matched_on, terms_url,
     notice_email, no_alterations, updated_at)
VALUES
    (%(person_id)s, %(image)s, %(content_type)s, %(sha256)s, %(source)s,
     %(source_url)s, %(image_url)s, %(license)s, %(license_url)s, %(credit)s,
     %(wikidata_id)s, %(matched_on)s, %(terms_url)s, %(notice_email)s,
     %(no_alterations)s, now())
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
    terms_url = EXCLUDED.terms_url,
    notice_email = EXCLUDED.notice_email,
    no_alterations = EXCLUDED.no_alterations,
    updated_at = now();
"""

# The same photo again: only what proves it may be shown is refreshed.
REFRESH_SQL = """
UPDATE state_photos
SET source = %(source)s, source_url = %(source_url)s, license = %(license)s,
    license_url = %(license_url)s, credit = %(credit)s,
    wikidata_id = %(wikidata_id)s, matched_on = %(matched_on)s,
    terms_url = %(terms_url)s, notice_email = %(notice_email)s,
    no_alterations = %(no_alterations)s, updated_at = now()
WHERE person_id = %(person_id)s;
"""

DELETE_SQL = """
DELETE FROM state_photos WHERE NOT (person_id = ANY (%(keep)s));
"""


@dataclass(frozen=True)
class Official:
    """An official's photo on a state site whose own terms let this site show it."""

    person_id: str
    url: str  # the image file
    page: str  # the official page offering it, or the file itself
    credit: str | None
    terms: dict  # the state_photo_terms row that covers it
    matched_on: str  # 'official portrait, www.ncleg.gov'


class Refused(Exception):
    """A downloaded official photo that can't be stored; the message says why."""


class WikimediaUnreadable(Exception):
    """Wikidata or Commons couldn't be read; the official photos were kept."""


@dataclass(frozen=True)
class Candidate:
    """One Wikidata person holding a seat: their item, name key, photo and district."""

    item: str  # 'Q12345'
    name: tuple[str, str, str]
    image: str | None  # the Commons file name
    district: int | None
    position: str = ""  # 'Governor of Montana', for an office other than a seat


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
    fips_by_name = {name: fips for fips, name in NAME_BY_FIPS.items() if fips in STATES}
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


def office_words(text: str, state_name: str) -> frozenset[str]:
    """Return the words that name an office, without the state's name or SMALL_WORDS.

    "Illinois Attorney General" and "Attorney General" both give
    {"attorney", "general"}.
    """
    words = re.findall(r"[a-z]+", plain(text))
    state = set(re.findall(r"[a-z]+", plain(state_name)))
    return frozenset(word for word in words if word not in state | SMALL_WORDS)


def same_office(title: str, position: str, state_name: str) -> bool:
    """Say whether a Wikidata position is the office with this title, in this state.

    The words must be the same, not just overlap, so a Lieutenant Governor
    never matches a Governor's record, or a Governor a Lieutenant
    Governor's.
    """
    return office_words(position, state_name) == office_words(title, state_name)


def office_candidates_from(bindings: list[dict]) -> list[Candidate]:
    """Return one state's holders of offices other than seats, from Wikidata's answer."""
    candidates = []
    for row in bindings:
        image = row.get("image", {}).get("value")
        candidates.append(
            Candidate(
                item=row["person"]["value"].rsplit("/", 1)[1],
                name=name_key(row["personLabel"]["value"]),
                image=urllib.parse.unquote(image.rsplit("/", 1)[1]) if image else None,
                district=None,
                position=row["positionLabel"]["value"],
            )
        )
    return candidates


def match_officials(
    holders: list[dict], candidates: dict[str, list[Candidate]]
) -> tuple[list[Match], Counter]:
    """Return each certain match for officials other than legislators, and why the rest got none.

    As for legislators, the Wikidata person has the same name, nobody else
    holding a state office in that state shares it, there is one photo and
    its file name carries their last name. On top of that, Wikidata must
    show them in this very office (same_office()): someone matched only
    through an old seat Wikidata never closed gets no photo, even when it
    is the right person. candidates is keyed by state FIPS.
    """
    postal_by_fips = {fips: postal for postal, fips in FIPS_BY_POSTAL.items()}
    # Someone holding two offices is one person, for the name count and
    # the tally; a match through either office is theirs.
    people = {
        (str(h["person_id"]), h["state_fips"], name_key(h["name"])) for h in holders
    }
    holder_names: Counter = Counter((fips, key) for _, fips, key in people)
    titles: dict[str, list[str]] = defaultdict(list)
    for h in holders:
        titles[str(h["person_id"])].append(h["title"])
    matches: dict[str, Match] = {}
    reasons: Counter = Counter()
    decided: set[str] = set()
    for holder in holders:
        person_id = str(holder["person_id"])
        if person_id in decided:
            continue
        decided.add(person_id)
        fips, key = holder["state_fips"], name_key(holder["name"])
        same_name = [c for c in candidates.get(fips, []) if c.name == key]
        items = {c.item for c in same_name}
        if not items:
            reasons["no Wikidata person with that name in a state office"] += 1
            continue
        if len(items) > 1 or holder_names[(fips, key)] > 1:
            reasons["more than one person with that name"] += 1
            continue
        state_name = NAME_BY_FIPS[fips]
        office = next(
            (
                title
                for title in titles[person_id]
                if any(same_office(title, c.position, state_name) for c in same_name)
            ),
            None,
        )
        if office is None:
            reasons["Wikidata doesn't show them in this office"] += 1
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
        matches[person_id] = Match(
            person_id=person_id,
            item=items.pop(),
            file_name=file_name,
            matched_on=f"{postal_by_fips[fips]} {office}, {holder['name']}",
        )
    return list(matches.values()), reasons


def host_of(url: str) -> str | None:
    return urllib.parse.urlsplit(url).hostname


def covering(terms: list[dict], url: str, all_photos: bool) -> dict | None:
    """Return the terms whose hosts include the image's own host, or None.

    With all_photos, only terms that cover every photo on their hosts count:
    an Open States image is shown only where the terms say so outright.
    """
    host = host_of(url)
    for entry in terms:
        if host in entry["hosts"] and (entry["covers_all_photos"] or not all_photos):
            return entry
    return None


def officials_from(rows: list[dict], terms_rows: list[dict]) -> list[Official]:
    """Choose each official's photo from a state site, at most one per person.

    An official portrait listed in state-officeholders comes first; then the
    image Open States lists, only on a host whose terms cover every photo.
    Either way the image file's own host must be covered for that office.
    """
    by_office = defaultdict(list)
    for entry in terms_rows:
        by_office[entry["office_id"]].append(entry)
    chosen: dict[str, Official] = {}
    for row in rows:
        if row["person_id"] in chosen:
            continue
        terms = by_office[row["office_id"]]
        portrait = row["portrait_url"]
        image = row["openstates_image"]
        if portrait and (entry := covering(terms, portrait, all_photos=False)):
            chosen[row["person_id"]] = Official(
                person_id=row["person_id"],
                url=portrait,
                page=row["portrait_page"],
                credit=row["portrait_credit"] or entry["credit"],
                terms=entry,
                matched_on=f"official portrait, {host_of(portrait)}",
            )
        elif (
            image
            and image.startswith("https://")
            and (entry := covering(terms, image, all_photos=True))
        ):
            chosen[row["person_id"]] = Official(
                person_id=row["person_id"],
                url=image,
                page=image,
                credit=entry["credit"],
                terms=entry,
                matched_on=f"Open States image, {host_of(image)}",
            )
    return list(chosen.values())


def image_type(body: bytes) -> str:
    if body.startswith(JPEG_SIGNATURE):
        return "image/jpeg"
    if body.startswith(PNG_SIGNATURE):
        return "image/png"
    raise Refused("official photo is not a JPEG or PNG")


def prepare(body: bytes, no_alterations: bool) -> tuple[bytes, str]:
    """Return the photo to store and its type, or raise Refused.

    A photo whose terms forbid altering it is stored exactly as published,
    so it must already be under the size limit. Any other photo is stored
    as published when it is small enough, else scaled to THUMB_WIDTH and
    saved as a JPEG. Every file is decoded first, so a damaged or hostile
    one is refused before it is stored.
    """
    content_type = image_type(body)
    if no_alterations and len(body) > MAX_BYTES:
        raise Refused("photo that may not be altered is over 1 MB")
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    try:
        with warnings.catch_warnings():
            # Pillow only warns between MAX_PIXELS and twice that; refuse those too.
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(body)) as picture:
                picture.load()
                if no_alterations or (
                    len(body) <= MAX_BYTES and picture.width <= THUMB_WIDTH
                ):
                    return body, content_type
                upright = ImageOps.exif_transpose(picture)
                upright.thumbnail((THUMB_WIDTH, THUMB_WIDTH * 4))
                if upright.mode != "RGB":
                    # A transparent PNG gets a white background, not a black one.
                    flat = Image.new("RGB", upright.size, "white")
                    rgba = upright.convert("RGBA")
                    flat.paste(rgba, mask=rgba.getchannel("A"))
                    upright = flat
                scaled = io.BytesIO()
                upright.save(scaled, "JPEG", quality=JPEG_QUALITY, optimize=True)
    except (
        Image.DecompressionBombError,
        Image.DecompressionBombWarning,
        UnidentifiedImageError,
        OSError,
    ) as exc:
        raise Refused("official photo could not be read") from exc
    if scaled.tell() > MAX_BYTES:
        raise Refused("official photo is over 1 MB even when scaled")
    return scaled.getvalue(), "image/jpeg"


def official_row(found: Official) -> dict:
    """The state_photos fields that prove an official photo may be shown."""
    terms = found.terms
    return {
        "person_id": found.person_id,
        "source": "state",
        "source_url": found.page,
        "image_url": found.url,
        "license": terms["license"]
        or OFFICIAL_LICENSE.get(terms["classification"], "Used with permission"),
        "license_url": terms["license_url"],
        "credit": found.credit,
        "wikidata_id": None,
        "matched_on": found.matched_on,
        "terms_url": terms["terms_url"],
        "notice_email": terms["notice_email"],
        "no_alterations": terms["no_alterations"],
    }


def follow_official(robots: Robots, found: Official, url: str) -> None:
    """Run before following a redirect for an official photo.

    The image must come from a host its terms list (Joe's strict rule, the
    image's own host), so a redirect anywhere else is refused, and robots.txt
    must allow the new address, after waiting its site's turn.
    """
    if host_of(url) not in found.terms["hosts"]:
        raise RedirectRefused(url, "the photo terms don't cover that host")
    robots.follow(url)


def load_officials(
    conn, officials: list[Official], stored: dict[str, str], tally: Counter
) -> set[str]:
    """Store each official's photo from a state site. Returns the people kept.

    A photo robots.txt closes, one that fails to download, and one that
    can't be stored are counted; that person may still get a Commons photo,
    unless a failed download leaves them the photo they had.
    """
    robots = Robots(pause=OFFICIAL_PAUSE_SECONDS)
    robots.prime([found.url for found in officials])
    kept = set()
    for found in in_turn(officials, lambda found: site_of(found.url)):
        if why := robots.refused(found.url):
            # "robots.txt disallows this page for DoPolitics", or "robots.txt
            # could not be read" when a site's robots.txt can't be fetched.
            tally[f"official photo skipped: {why}"] += 1
            continue
        row = official_row(found)
        if stored.get(found.person_id) == found.url:
            conn.execute(REFRESH_SQL, row)
            kept.add(found.person_id)
            tally["official unchanged"] += 1
            continue
        request = urllib.request.Request(found.url, headers={"User-Agent": USER_AGENT})
        try:
            body = read_url(
                request,
                TIMEOUT_SECONDS,
                OFFICIAL_MAX_BYTES,
                before_attempt=partial(robots.wait, found.url),
                before_redirect=partial(follow_official, robots, found),
            ).body
        except RedirectRefused as refusal:
            # Never fetched, so they may still get a Commons photo.
            tally["official photo skipped: redirect refused"] += 1
            print(f"  {found.matched_on}: {refusal}")
            continue
        except Exception as exc:  # noqa: BLE001
            tally["official download failed"] += 1
            print(f"  {found.matched_on}: {exc}")
            if found.person_id in stored:
                kept.add(found.person_id)
            continue
        try:
            image, content_type = prepare(body, found.terms["no_alterations"])
        except Refused as reason:
            tally[str(reason)] += 1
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
        kept.add(found.person_id)
        tally["official stored"] += 1
    return kept


def is_json(body: bytes) -> bool:
    """Say whether a body parses as JSON: an answer cut off partway doesn't."""
    try:
        json.loads(body)
    except ValueError:
        return False
    return True


def fetch_json(url: str, attempts: int = 4, min_wait: float = 0.0) -> dict:
    """Download a Wikimedia API answer as JSON, asking again if it arrives cut off.

    The body is parsed twice, once to check it and once here; the largest
    answer, Wikidata's 4 MB, takes a few hundredths of a second each time.
    """
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    body = read_url(
        request,
        timeout=TIMEOUT_SECONDS,
        attempts=attempts,
        complete=is_json,
        min_wait=min_wait,
    ).body
    return json.loads(body)


def state_query(name: str, query: str = LEGISLATORS_QUERY) -> str:
    """Return a query (LEGISLATORS_QUERY unless given) for one state, found by its English name.

    candidates_from() already relies on Wikidata's English state labels
    being the names in NAME_BY_FIPS ("Illinois"), so the same names pick
    the state here. A seat's position must still apply to that state, so
    the country of Georgia never matches the state. For offices other than
    seats, both Georgias share the label; same_office() and the name rules
    keep the country's officials from matching.
    """
    label = f"  ?state rdfs:label {json.dumps(name)}@en ."
    return query.replace("WHERE {", f"WHERE {{\n{label}", 1)


def query_wikidata() -> list[dict]:
    """Ask Wikidata for every state legislator it shows as serving, one state at a time.

    From Render's network the whole answer (4 MB) stalled and was cut off
    after 93 s, while one state's (about 100 KB) came whole in 7 s
    (2026-12-07), so each state is asked on its own, one after another.
    If any state still can't be read, the error is raised: a partial answer
    would make the run remove the photos of everyone in the missing states.
    """
    bindings: list[dict] = []
    for fips in sorted(STATES):
        query = state_query(NAME_BY_FIPS[fips])
        url = (
            f"{SPARQL_URL}?{urllib.parse.urlencode({'query': query, 'format': 'json'})}"
        )
        answer = fetch_json(
            url, attempts=WIKIDATA_ATTEMPTS, min_wait=WIKIDATA_RETRY_WAIT_SECONDS
        )
        bindings.extend(answer["results"]["bindings"])
        sleep(WIKIDATA_PAUSE_SECONDS)
    return bindings


def query_wikidata_offices() -> dict[str, list[dict]]:
    """Ask Wikidata who holds each state's other offices, one state at a time, keyed by FIPS.

    Asked state by state, as query_wikidata() is; the answer carries no
    state, so each state's rows are kept under its FIPS. An unreadable
    state raises, for the same reason.
    """
    answers: dict[str, list[dict]] = {}
    for fips in sorted(STATES):
        query = state_query(NAME_BY_FIPS[fips], OFFICES_QUERY)
        url = (
            f"{SPARQL_URL}?{urllib.parse.urlencode({'query': query, 'format': 'json'})}"
        )
        answer = fetch_json(
            url, attempts=WIKIDATA_ATTEMPTS, min_wait=WIKIDATA_RETRY_WAIT_SECONDS
        )
        answers[fips] = answer["results"]["bindings"]
        sleep(WIKIDATA_PAUSE_SECONDS)
    return answers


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


def unreadable(source: str, exc: Exception, kept: int) -> WikimediaUnreadable:
    """Name what failed and what was kept, for the run's error and the log.

    The cause's own message is left to the traceback: for Wikidata it
    carries the whole query in its address.
    """
    return WikimediaUnreadable(
        f"{source} could not be read ({type(exc).__name__}); official photos "
        f"kept: {kept}; Commons photos left as they were"
    )


def wikidata_matches(
    holders: list[dict],
    office_holders: list[dict],
    bindings: list[dict],
    office_answers: dict[str, list[dict]],
) -> tuple[list[Match], Counter]:
    """Return the certain matches for legislators and other officials, from Wikidata's answers.

    The other officials' reasons are tallied apart ("other officials: ..."),
    so the run's report says which rule left each group without a photo.
    """
    matches, tally = match(holders, candidates_from(bindings))
    office_candidates = {
        fips: office_candidates_from(rows) for fips, rows in office_answers.items()
    }
    found, reasons = match_officials(office_holders, office_candidates)
    seen = {m.person_id for m in matches}
    matches += [m for m in found if m.person_id not in seen]
    tally.update({f"other officials: {reason}": n for reason, n in reasons.items()})
    tally["other officials: matched"] = len(found)
    return matches, tally


def load(conn, dry_run: bool = False) -> Counter:
    """Store each official's photo, as one recorded run. Returns the tally.

    A photo from a state site whose terms allow it comes first; anyone
    without one gets a Commons photo when the match is certain. Official
    photos are committed before Wikimedia is asked, so a Wikimedia failure
    keeps them, removes nothing, and raises WikimediaUnreadable.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        holders = cur.execute(HOLDERS_SQL).fetchall()
        office_holders = cur.execute(OFFICE_HOLDERS_SQL).fetchall()
        officials = officials_from(
            cur.execute(OFFICIALS_SQL).fetchall(), cur.execute(TERMS_SQL).fetchall()
        )
    tally = Counter()
    tally["legislators"] = len({str(h["person_id"]) for h in holders})
    tally["other officials"] = len({str(h["person_id"]) for h in office_holders})
    tally["official photos to fetch"] = len(officials)
    if dry_run:
        # A dry run still reports what it can when Wikidata can't be read:
        # the official photos need nothing from it.
        try:
            bindings, office_answers = query_wikidata(), query_wikidata_offices()
        except Exception as exc:  # noqa: BLE001
            tally[f"{WIKIDATA_UNREADABLE} ({type(exc).__name__})"] = 1
            return tally
        matches, found_tally = wikidata_matches(
            holders, office_holders, bindings, office_answers
        )
        tally.update(found_tally)
        tally["matched"] = len(matches)
        return tally

    with record_run(conn, JOB, "state sites, wikidata, commons") as run:
        stored = dict(conn.execute(STORED_SQL).fetchall())
        kept = load_officials(conn, officials, stored, tally)
        run.rows_loaded = len(kept)
        run.commit(conn)
        # Each failure is raised before the DELETE below, so no Commons
        # photo is removed; the official photos are already committed.
        try:
            bindings, office_answers = query_wikidata(), query_wikidata_offices()
        except Exception as exc:
            raise unreadable("Wikidata", exc, len(kept)) from exc
        matches, found_tally = wikidata_matches(
            holders, office_holders, bindings, office_answers
        )
        tally.update(found_tally)
        tally["matched"] = len(matches)
        matches = [found for found in matches if found.person_id not in kept]
        try:
            files = commons_files(sorted({m.file_name for m in matches}))
        except Exception as exc:
            raise unreadable("Commons", exc, len(kept)) from exc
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
                "source": "commons",
                "wikidata_id": found.item,
                "matched_on": found.matched_on,
                "terms_url": None,
                "notice_email": None,
                "no_alterations": False,
            }
            if stored.get(found.person_id) == facts["image_url"]:
                conn.execute(REFRESH_SQL, row)
                kept.add(found.person_id)
                tally["unchanged"] += 1
                continue
            try:
                image, content_type = download_image(facts["image_url"])
            except Exception as exc:  # noqa: BLE001
                # One failed download keeps whatever that person had.
                tally["download failed"] += 1
                print(f"  {found.matched_on}: {exc}")
                if found.person_id in stored:
                    kept.add(found.person_id)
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
            kept.add(found.person_id)
            tally["stored"] += 1
            sleep(PAUSE_SECONDS)
        # Anyone no longer matched, or no longer serving, loses the photo.
        tally["removed"] = conn.execute(DELETE_SQL, {"keep": list(kept)}).rowcount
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
    if any(reason.startswith(WIKIDATA_UNREADABLE) for reason in tally):
        sys.exit(
            f"{WIKIDATA_UNREADABLE}; the official photos above need nothing from it"
        )


if __name__ == "__main__":
    main()
