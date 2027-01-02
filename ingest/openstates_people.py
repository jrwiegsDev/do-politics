"""Load sitting state legislators and statewide officials from Open States.

The newest commit of openstates/people is downloaded, and each person's file
in data/<state>/legislature/ and data/<state>/executive/ is read in memory.
A person is loaded for each role they hold today whose office
state-officeholders marks as coming from Open States (holders_from:
openstates); the offices and district names were loaded just before by
ingest.curated_offices.

Where Open States lags, state-officeholders lists overrides (stored by
ingest.curated_offices): each one in force today replaces every Open States
role in its legislature seat, leaving the seat vacant or giving it to the
person named. A seated person's row is written here like any other, with
the official roster as its source.

Each load also works out tomorrow's rows and stores the seats that change
hands then (with_tomorrow). The site checks terms when a page loads, so such
a seat changes at midnight in Washington, not hours later at the next load.

Each state loads in its own transaction. A district that matches no map
district, or an Open States office that Open States lists nobody for, fails
that state: it keeps the rows it had, and the other states still load.

Usage:
    uv run --env-file .env python -m ingest.openstates_people
"""

import calendar
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Annotated, Any
from uuid import UUID

import yaml
from psycopg.types.multirange import Multirange
from psycopg.types.range import Range
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from ingest.congress import today_in_washington
from ingest.db import connect
from ingest.github_archive import download, latest_commit, read_files
from ingest.logs import configure_logging
from ingest.runs import Run, record_run
from ingest.states import FIPS_BY_POSTAL

JOB = "openstates_people"
REPO = "openstates/people"
FILE_URL = "https://github.com/openstates/people/blob/{sha}/data/{path}"

# The archive is about 5 MB; anything near this is not it.
MAX_BYTES = 100_000_000
# One person's file is a few kilobytes.
MAX_FILE_BYTES = 1_000_000

POSTAL_BY_FIPS = {fips: postal for postal, fips in FIPS_BY_POSTAL.items()}
PERSON_FILE_NAME = re.compile(r"^[^/]+\.yml$")
# Folders of people who hold office today; retired/ and committees/ are not.
KINDS = ("legislature", "executive")

# Open States role types and the state-officeholders office each one fills.
# A role with no office here, such as an appointed Secretary of State, is
# skipped.
EXECUTIVE_OFFICES = {
    "governor": "governor",
    "lt_governor": "lieutenant-governor",
    "attorney general": "attorney-general",
    "secretary of state": "secretary-of-state",
    "auditor": "auditor",
    "treasurer": "treasurer",
}
# Legislative role types and the map each is elected from. Nebraska's one
# chamber ("legislature") is stored as upper.
LEGISLATIVE_MAPS = {"upper": "upper", "lower": "lower", "legislature": "upper"}

# The site says "Democrat", as the federal data does.
PARTY_NAMES = {"Democratic": "Democrat"}
# A state's own name for a party, by state and the name Open States writes,
# checked before PARTY_NAMES. Minnesota's Democratic party is the
# Democratic-Farmer-Labor party: Open States writes its legislators that way
# but some of its statewide officials as "Democratic". North Dakota's is the
# Democratic-Nonpartisan League, written "Democratic-NPL".
STATE_PARTY_NAMES = {
    (FIPS_BY_POSTAL["MN"], "Democratic"): "Democratic-Farmer-Labor",
    (FIPS_BY_POSTAL["ND"], "Democratic"): "Democratic-NPL",
}
# Only links a browser treats as web pages; anything else (javascript:) is
# dropped, since these are shown as links on the site.
WEB_LINK = re.compile(r"^https?://\S+$")
# How a page's address shows which chamber's member it is for. "Statehouse"
# is a building: South Carolina's scstatehouse.gov covers both chambers.
# Maine's senators are at legislature.maine.gov/District17, which doesn't say
# "senate".
CHAMBER_PAGES = {
    "upper": re.compile(r"senat|//legislature\.maine\.gov/district", re.IGNORECASE),
    "lower": re.compile(r"(?<!state)house|assembly", re.IGNORECASE),
}
# Hosts only a government can have, and Pennsylvania's General Assembly.
# Anyone can register another .us, .com or .org address.
OFFICIAL_HOST = re.compile(
    r"^https?://(?:[\w-]+\.)*(?:[\w-]+\.gov|state\.[a-z]{2}\.us|palegis\.us)(?:/|$)",
    re.IGNORECASE,
)
# Illinois's current page for a member. Open States labels the site's older
# .asp pages as homepages, and those no longer open (#175).
ILLINOIS_PAGE = re.compile(
    r"^https://(?:www\.)?ilga\.gov/(?:senate|house)/members/details/\d+$",
    re.IGNORECASE,
)
# A date Open States knows only to the year or the month: "2023", "2020-09".
PARTIAL_DATE = re.compile(r"(\d{4})(?:-(0[1-9]|1[0-2]))?")


def partial_date_span(value: object) -> tuple[date, date] | None:
    """Return the first and last day of a year or month, or None for anything else.

    YAML reads a bare 2023 as a number and 2020-09 as text, so both are
    matched as text.
    """
    match = PARTIAL_DATE.fullmatch(str(value))
    if match is None:
        return None
    year = int(match[1])
    first, last = (int(match[2]), int(match[2])) if match[2] else (1, 12)
    _, days = calendar.monthrange(year, last)
    return date(year, first, 1), date(year, last, days)


def first_day(value: object) -> object:
    """Read a partial date as its first day; leave any other value alone."""
    span = partial_date_span(value)
    return span[0] if span else value


def last_day(value: object) -> object:
    """Read a partial date as its last day; leave any other value alone."""
    span = partial_date_span(value)
    return span[1] if span else value


# A start counts from the first day it could mean and an end from the last,
# so someone who may still hold a seat keeps it.
StartDate = Annotated[date | None, BeforeValidator(first_day)]
EndDate = Annotated[date | None, BeforeValidator(last_day)]


# The parts of an Open States person file this loader reads. Open States adds
# fields over time, so unknown fields are ignored rather than refused.


class Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, coerce_numbers_to_str=True)


class Party(Lenient):
    name: str
    end_date: EndDate = None


class Role(Lenient):
    type: str
    district: str | None = None
    start_date: StartDate = None
    end_date: EndDate = None
    # Whether each date is only a year or a month. Such a date says whether
    # the role is held today, but is never shown as an exact day.
    start_is_partial: bool = False
    end_is_partial: bool = False

    @model_validator(mode="before")
    @classmethod
    def mark_partial_dates(cls, data: Any) -> Any:
        """Note which dates are partial, before they are read as full ones."""
        if not isinstance(data, dict):
            return data
        return data | {
            "start_is_partial": partial_date_span(data.get("start_date")) is not None,
            "end_is_partial": partial_date_span(data.get("end_date")) is not None,
        }


class ContactOffice(Lenient):
    classification: str
    address: str | None = None
    voice: str | None = None


class Link(Lenient):
    url: str
    note: str | None = None


class Person(Lenient):
    id: str = Field(pattern=r"^ocd-person/[0-9a-f-]{36}$")
    name: str
    email: str | None = None
    # A photo of the person; ingest/state_photos.py uses it only where an
    # official site's terms cover every photo on its host.
    image: str | None = None
    party: list[Party] = []
    roles: list[Role] = []
    offices: list[ContactOffice] = []
    links: list[Link] = []
    sources: list[Link] = []


@dataclass(frozen=True)
class Office:
    """An office in our state_offices table whose holders come from Open States."""

    id: int
    slug: str
    category: str
    district_chamber: str | None
    ballot: str
    seats: int  # per district for a legislature office, else in all
    seats_by_district: dict[str, int]  # by district name as Open States writes it


@dataclass(frozen=True)
class Override:
    """A seat state-officeholders fixes where Open States lags, in force today.

    Stored by ingest/curated_offices.py. A holder override names the person;
    a vacant one does not.
    """

    office_id: int
    district: str  # as Open States writes it
    kind: str  # "vacant" or "holder"
    since: date
    until: date | None
    # In a district with several seats, whose Open States role it replaces.
    # None in a district with one, where it replaces whoever is listed.
    replaces: UUID | None
    person_id: UUID | None
    name: str | None
    party: str | None
    phone: str | None
    office_address: str | None
    email: str | None
    website: str | None
    contact_form: str | None
    source_urls: list[str]

    def names(self, row: dict) -> bool:
        """Whether the row is the person the override seats."""
        return self.kind == "holder" and (
            row["person_id"] == self.person_id or row["name"] == self.name
        )

    def takes_over(self, row: dict) -> bool:
        """Whether the override replaces this Open States role in its district."""
        return (
            self.replaces is None
            or row["person_id"] == self.replaces
            or self.names(row)
        )

    def is_older_than(self, row: dict) -> bool:
        """Whether the person in the row took office after its first day."""
        return row["took_office_on"] is not None and row["took_office_on"] > self.since


STATES_SQL = """
SELECT DISTINCT state_fips
FROM state_offices
WHERE holders_from = 'openstates'
ORDER BY state_fips;
"""

OFFICES_SQL = """
SELECT id, slug, category, district_chamber, ballot, seats, seats_by_district
FROM state_offices
WHERE state_fips = %(state_fips)s
  AND holders_from = 'openstates';
"""

# People in a curated office today. A curated office ends the person's
# overlapping Open States role (END_AT_CURATED_OFFICE_SQL), so they no
# longer hold a seat from Open States.
CURATED_TODAY_SQL = """
SELECT DISTINCT person_id
FROM state_officials
WHERE source = 'curated'
  AND terms @> %(on_date)s::date;
"""

# Overrides in force on a day.
OVERRIDES_SQL = """
SELECT override.office_id, override.district, override.kind,
       lower(override.applies) AS since, upper(override.applies) AS until,
       override.replaces, override.person_id, override.name, override.party,
       override.phone, override.office_address, override.email,
       override.website, override.contact_form, override.source_urls
FROM state_openstates_overrides AS override
JOIN state_offices AS office ON office.id = override.office_id
WHERE office.state_fips = %(state_fips)s
  AND override.applies @> %(on_date)s::date
ORDER BY override.office_id, override.district;
"""

DISTRICT_NAMES_SQL = """
SELECT chamber, name, codes, seat_label
FROM state_district_names
WHERE state_fips = %(state_fips)s;
"""

MAP_CODES_SQL = """
SELECT chamber, code
FROM districts
WHERE level = 'state'
  AND state_fips = %(state_fips)s
  AND effective_from <= %(on_date)s
  AND (effective_to IS NULL OR effective_to > %(on_date)s);
"""

UPSERT_HOLDER_SQL = """
INSERT INTO state_officials
    (person_id, office_id, district_codes, seat_label, name, party, took_office_on,
     terms, phone, office_address, email, website, contact_form, image_url,
     source, source_urls)
VALUES
    (%(person_id)s, %(office_id)s, %(district_codes)s, %(seat_label)s, %(name)s,
     %(party)s, %(took_office_on)s, %(terms)s, %(phone)s, %(office_address)s,
     %(email)s, %(website)s, %(contact_form)s, %(image_url)s, 'openstates',
     %(source_urls)s)
ON CONFLICT (person_id, office_id) DO UPDATE SET
    district_codes = EXCLUDED.district_codes,
    seat_label = EXCLUDED.seat_label,
    name = EXCLUDED.name,
    party = EXCLUDED.party,
    took_office_on = EXCLUDED.took_office_on,
    terms = EXCLUDED.terms,
    phone = EXCLUDED.phone,
    office_address = EXCLUDED.office_address,
    email = EXCLUDED.email,
    website = EXCLUDED.website,
    contact_form = EXCLUDED.contact_form,
    image_url = EXCLUDED.image_url,
    source_urls = EXCLUDED.source_urls,
    updated_at = now()
RETURNING id;
"""

DELETE_MISSING_HOLDERS_SQL = """
DELETE FROM state_officials AS holder
USING state_offices AS office
WHERE holder.office_id = office.id
  AND office.state_fips = %(state_fips)s
  AND holder.source = 'openstates'
  AND NOT (holder.id = ANY(%(kept_ids)s))
  AND NOT (holder.office_id = ANY(%(held_office_ids)s));
"""

# How many holders an office stores from Open States today. A load that would
# leave an office with fewer than half of them keeps that office as it was: a
# broken or cut-off source is likelier than an election. Below MIN_HOLDERS_TO_COMPARE
# real turnover can look the same, so those offices are not compared.
STORED_HOLDERS_SQL = """
SELECT office.id, count(*)
FROM state_officials AS holder
JOIN state_offices AS office ON office.id = holder.office_id
WHERE office.state_fips = %(state_fips)s
  AND holder.source = 'openstates'
  AND holder.terms @> %(on_date)s::date
GROUP BY office.id;
"""
MIN_HOLDERS_TO_COMPARE = 4

# A person curated in another office has left their Open States office by
# the first day the two overlap, such as a state senator who becomes
# lieutenant governor: Open States keeps the old role open until someone
# ends it. Curated data wins, so the Open States terms end that day. The
# overlap's lower bound is its first day; cutting rather than subtracting
# the curated terms keeps the old office from coming back after them.
END_AT_CURATED_OFFICE_SQL = """
UPDATE state_officials AS holder
SET terms = holder.terms
            * datemultirange(daterange(NULL, lower(holder.terms * curated.terms)))
FROM state_offices AS office,
     (
         SELECT person_id, range_agg(terms) AS terms
         FROM state_officials
         WHERE source = 'curated'
         GROUP BY person_id
     ) AS curated
WHERE holder.office_id = office.id
  AND office.state_fips = %(state_fips)s
  AND holder.source = 'openstates'
  AND holder.person_id = curated.person_id
  AND holder.terms && curated.terms
RETURNING holder.name;
"""


def person_file_name(parts: tuple[str, ...]) -> str | None:
    """Pick data/<st>/legislature|executive/<person>.yml, named by its path below data/."""
    if len(parts) != 4 or parts[0] != "data" or parts[2] not in KINDS:
        return None
    if parts[1].upper() not in FIPS_BY_POSTAL or not PERSON_FILE_NAME.match(parts[3]):
        return None
    return "/".join(parts[1:])


def person_files(archive: bytes) -> dict[str, bytes]:
    """Return each person's file in the archive, by its path below data/."""
    return read_files(archive, person_file_name, MAX_FILE_BYTES)


def parse_person(content: bytes) -> Person:
    """Read one person's file. Raises ValueError naming the field and the reason."""
    try:
        return Person.model_validate(yaml.safe_load(content))
    except yaml.YAMLError as error:
        raise ValueError(f"not valid YAML: {error}") from None
    except ValidationError as error:
        problems = [
            f"{'.'.join(str(part) for part in item['loc']) or 'whole file'}:"
            f" {item['msg']}"
            for item in error.errors()
        ]
        raise ValueError("; ".join(problems)) from None


def people_by_state(files: dict[str, bytes]) -> dict[str, dict[str, bytes]]:
    """Group the person files by state postal code ('IL'), keeping their paths."""
    grouped: dict[str, dict[str, bytes]] = defaultdict(dict)
    for path, content in files.items():
        grouped[path.split("/", 1)[0].upper()][path] = content
    return dict(grouped)


def holds_on(role: Role, day: date) -> bool:
    """Whether the role is held on the day: from its start through its end.

    Open States writes an end either as the last day served or as the day the
    next term begins, and nothing in a file says which. Read as the last day,
    a seat is never shown as empty while its member still holds it; hands_over
    ends the role a day sooner when the dates show the second meaning.
    """
    started = role.start_date is None or role.start_date <= day
    not_ended = role.end_date is None or day <= role.end_date
    return started and not_ended


def hands_over(
    role: Role, person: Person, day: date, taken: set[tuple[str, str | None]]
) -> bool:
    """Whether a role ending on the day is already over, since the next one starts then.

    Either someone starts in the same seat that day (taken holds each role's
    type and district), or the person starts another role: a member who moves
    from the house to the senate is not in both for a day.
    """
    if role.end_date != day or role.start_date == day:
        return False
    moves = any(other.start_date == day for other in person.roles)
    return moves or (role.type, role.district) in taken


def party_on(person: Person, day: date, state_fips: str) -> str | None:
    """The person's party on the day, in the site's words for that state."""
    current = [
        party
        for party in person.party
        if party.end_date is None or day < party.end_date
    ]
    if not current:
        return None
    return site_party(current[-1].name, state_fips)


def site_party(name: str, state_fips: str) -> str:
    """A party Open States names, in the site's words for that state."""
    return STATE_PARTY_NAMES.get((state_fips, name)) or PARTY_NAMES.get(name, name)


def web_link(url: str | None) -> str | None:
    """The link if a browser would treat it as a web page, otherwise None."""
    return url if url and WEB_LINK.match(url) else None


def chambers_named(url: str) -> set[str]:
    """The chambers a page's address names: {"upper"}, {"lower"}, both or neither."""
    return {chamber for chamber, page in CHAMBER_PAGES.items() if page.search(url)}


def website(person: Person, chamber: str | None) -> str | None:
    """The person's homepage, for the seat they hold now.

    chamber is the seat's map, or None for a statewide office. Open States
    keeps the pages of past seats, often ahead of the current one, and a past
    seat's page may now be someone else's. So a homepage that names only
    another chamber is passed over. If that leaves none, an official page
    naming this chamber is used, even with no label; party and campaign pages
    are not. Illinois's current page comes before any homepage.
    """
    pages = [link for link in person.links if web_link(link.url)]
    for link in pages:
        if ILLINOIS_PAGE.match(link.url) and chamber in chambers_named(link.url):
            return link.url
    homepages = [link.url for link in pages if link.note == "homepage"]
    for url in homepages:
        named = chambers_named(url)
        if not named or chamber in named:
            return url
    if not homepages:
        return None
    return next(
        (
            link.url
            for link in pages
            if link.note is None
            and OFFICIAL_HOST.match(link.url)
            and chamber in chambers_named(link.url)
        ),
        None,
    )


def contacts(person: Person, chamber: str | None) -> dict[str, str | None]:
    """Phone, address, email, website and contact form; the capitol office first."""
    offices = sorted(
        person.offices, key=lambda office: office.classification != "capitol"
    )
    phone = next((office.voice for office in offices if office.voice), None)
    address = next((office.address for office in offices if office.address), None)
    by_note = {link.note: link.url for link in reversed(person.links) if link.note}
    return {
        "phone": phone,
        "office_address": address,
        "email": person.email,
        "website": website(person, chamber),
        "contact_form": web_link(by_note.get("webform")),
    }


def seat_codes(
    district: str,
    chamber: str,
    names: Mapping[tuple[str, str], tuple[list[str], str | None]],
) -> tuple[list[str], str | None]:
    """Return the map district codes and seat label for an Open States district.

    A district listed in state-officeholders' district names takes its codes
    from there (an empty list: a seat with no district). Any other is a
    number, padded to the map's three characters ("7" is "007").
    """
    return names.get((chamber, district), ([district.zfill(3)], None))


def place(
    district: str | None,
    chamber: str,
    names: Mapping[tuple[str, str], tuple[list[str], str | None]],
    map_codes: Mapping[str, set[str]],
) -> tuple[list[str], str | None]:
    """Return seat_codes() for a district, checked against today's map.

    Raises ValueError when a code is not on today's map.
    """
    if district is None:
        raise ValueError(f"a {chamber} role with no district")
    codes, seat = seat_codes(district, chamber, names)
    missing = [code for code in codes if code not in map_codes.get(chamber, set())]
    if missing:
        raise ValueError(
            f"{chamber} district {district!r} is not on the map ({', '.join(missing)})"
        )
    return codes, seat


def parse_people(
    people: dict[str, bytes],
) -> tuple[list[tuple[str, Person]], list[str]]:
    """Read one state's files. Returns each path and person, and what can't be read."""
    parsed: list[tuple[str, Person]] = []
    unreadable: list[str] = []
    for path, content in sorted(people.items()):
        try:
            parsed.append((path, parse_person(content)))
        except ValueError as error:
            unreadable.append(f"{path}: {error}")
    return parsed, unreadable


def holder_rows(
    state_fips: str,
    parsed: list[tuple[str, Person]],
    offices: list[Office],
    names: Mapping[tuple[str, str], tuple[list[str], str | None]],
    map_codes: Mapping[str, set[str]],
    sha: str,
    today: date,
    curated_today: frozenset[UUID] = frozenset(),
    overrides: list[Override] | None = None,
    unreadable: Iterable[str] = (),
) -> tuple[list[dict], int, list[str], list[tuple[str, str]]]:
    """Work out one state's rows for a day, without touching the database.

    today is the day the rows are for: the load day, or the one after it.
    unreadable names the files parse_people() couldn't read.

    Returns the rows, how many current roles had no office here, notes on
    overrides Open States may have moved past and on seats it lists twice
    that the later start settled, and each problem as its
    office's slug and a message. An office with a problem has no rows here:
    it keeps what it had, and the rest of the state still loads. A problem
    tied to no office raises ValueError listing every problem, so one run
    shows them all.
    """
    by_slug = {
        office.slug: office for office in offices if office.category != "legislature"
    }
    by_map = {
        office.district_chamber: office
        for office in offices
        if office.category == "legislature"
    }
    rows, problems, skipped = [], [], 0
    problems += [(None, message) for message in unreadable]
    taken = {
        (role.type, role.district)
        for _, person in parsed
        for role in person.roles
        if role.start_date == today
    }
    for path, person in parsed:
        for role in person.roles:
            if not holds_on(role, today) or hands_over(role, person, today, taken):
                continue
            if role.type in LEGISLATIVE_MAPS:
                office = by_map.get(LEGISLATIVE_MAPS[role.type])
            else:
                office = by_slug.get(EXECUTIVE_OFFICES.get(role.type, ""))
            if office is None:
                skipped += 1
                continue

            codes, seat = None, None
            if office.district_chamber is not None:
                try:
                    codes, seat = place(
                        role.district, office.district_chamber, names, map_codes
                    )
                except ValueError as error:
                    problems.append((office.slug, f"{person.name}: {error}"))
                    continue
                if not codes:
                    # A seat with no district on the map, such as a
                    # nonvoting tribal seat; its note says why.
                    continue

            # A range stops before its upper day, so the last day is inside.
            last = None if role.end_is_partial else role.end_date
            until = last + timedelta(days=1) if last else None

            sources = [FILE_URL.format(sha=sha, path=path)]
            sources += [link.url for link in person.sources if web_link(link.url)]
            rows.append(
                {
                    "person_id": UUID(person.id.removeprefix("ocd-person/")),
                    "office_id": office.id,
                    "office_slug": office.slug,
                    "district_name": role.district,
                    "district_codes": codes,
                    "seat_label": seat,
                    "name": person.name,
                    # Top-two and top-four ballots print a party too.
                    "party": (
                        party_on(person, today, state_fips)
                        if office.ballot != "nonpartisan"
                        else None
                    ),
                    # Open States gives the role's dates: its start is the
                    # first day of the person's stretch in the office. The
                    # tile shows both dates, so a partial one is left out;
                    # the load that finds the role over removes the row.
                    "took_office_on": None
                    if role.start_is_partial
                    else role.start_date,
                    "terms": Multirange([Range(role.start_date, until, "[)")]),
                    # The day is a guess: the last one of a month or a year.
                    "may_end_today": role.end_is_partial and role.end_date == today,
                    **contacts(person, office.district_chamber),
                    "image_url": web_link(person.image),
                    "source_urls": sources,
                }
            )

    rows, override_problems, notes = apply_overrides(
        rows, overrides or [], offices, names, map_codes, state_fips
    )
    problems += override_problems
    rows, settled = settle_by_latest_start(rows, offices, curated_today)
    notes += settled
    problems += over_seats(rows, offices, curated_today)
    filled = {row["office_slug"] for row in rows}
    for office in offices:
        if office.slug not in filled:
            problems.append(
                (office.slug, f"{office.slug}: Open States lists nobody in this office")
            )
    # A problem tied to no office, such as a file that can't be read, could
    # touch any seat, so the whole state keeps what it had.
    if any(slug is None for slug, _ in problems):
        raise ValueError("; ".join(dict.fromkeys(message for _, message in problems)))
    held = {slug for slug, _ in problems}
    rows = [row for row in rows if row["office_slug"] not in held]
    return rows, skipped, notes, problems


def newer_note(where: str, row: dict, override: Override, shown: bool) -> str:
    """Say that Open States lists someone who took office after the override began."""
    return (
        f"{where}: Open States lists {row['name']} from {row['took_office_on']},"
        f" after the override's {override.since};"
        f"{' the seat now shows them;' if shown else ''}"
        " check whether the override is out of date"
    )


def apply_overrides(
    rows: list[dict],
    overrides: list[Override],
    offices: list[Office],
    names: Mapping[tuple[str, str], tuple[list[str], str | None]],
    map_codes: Mapping[str, set[str]],
    state_fips: str,
) -> tuple[list[dict], list[tuple[str | None, str]], list[str]]:
    """Put state-officeholders' overrides on top of Open States' rows.

    Each override replaces every Open States role in its seat (office and
    district as Open States writes it): a vacant seat is left empty, and a
    holder seat gets the person named. In a district with several seats, one
    with replaces takes over only that person's role, and the other members
    stay. A vacant override with no last day ends by itself when Open States
    lists someone who took office after its first day; a holder override
    never does. A person an override seats who still holds an Open States
    role no override replaces is a problem, not quietly dropped: the seat
    they left needs its own override, or it would show nobody without anyone
    having checked it.

    Returns the rows, the problems, and a note for each seat where Open
    States now lists the override's own person or someone newer, so the
    override can end.
    """
    by_id = {office.id: office for office in offices}
    seats: dict[tuple[int, str], list[Override]] = defaultdict(list)
    for override in overrides:
        seats[(override.office_id, override.district)].append(override)
    seated = {
        override.person_id: override
        for override in overrides
        if override.person_id is not None
    }
    kept: list[dict] = []
    problems: list[tuple[str | None, str]] = []
    notes: list[str] = []
    for row in rows:
        here = seats.get((row["office_id"], row["district_name"]), [])
        where = f"{row['office_slug']} district '{row['district_name']}'"
        override = next((one for one in here if one.takes_over(row)), None)
        if override is None:
            kept.append(row)
            # Someone new beside a vacancy: they may have filled it.
            for one in here:
                if one.kind == "vacant" and one.is_older_than(row):
                    notes.append(newer_note(where, row, one, shown=True))
                    break
            continue
        if override.names(row):
            notes.append(
                f"{where}: Open States now lists {row['name']}; the override may"
                " no longer be needed"
            )
        elif override.is_older_than(row):
            # Someone Open States added after the override was written, such
            # as the member elected to a seat the override holds vacant. A
            # vacancy with no last day ends here, so the seat shows them the
            # same night. One with a last day was given it on purpose, and a
            # person another override seats has left this seat.
            shown = (
                override.kind == "vacant"
                and override.until is None
                and row["person_id"] not in seated
            )
            if shown:
                kept.append(row)
            notes.append(newer_note(where, row, override, shown))

    for row in kept:
        override = seated.get(row["person_id"])
        if override is not None:
            message = (
                f"{row['name']}: an override seats them in"
                f" {by_id[override.office_id].slug} district '{override.district}',"
                f" but Open States still lists them in {row['office_slug']}"
                f" district '{row['district_name']}', where no override replaces"
                " them"
            )
            # Both offices wait, or the person would show in both.
            problems.append((row["office_slug"], message))
            problems.append((by_id[override.office_id].slug, message))

    for override in overrides:
        if override.kind != "holder":
            continue
        office = by_id.get(override.office_id)
        if office is None or office.district_chamber is None:
            problems.append(
                (
                    None,
                    (
                        f"override district '{override.district}': its office takes"
                        " no Open States holders"
                    ),
                )
            )
            continue
        try:
            codes, seat = place(
                override.district, office.district_chamber, names, map_codes
            )
        except ValueError as error:
            problems.append((office.slug, f"{override.name}: {error}"))
            continue
        kept.append(
            {
                "person_id": override.person_id,
                "office_id": office.id,
                "office_slug": office.slug,
                "district_name": override.district,
                "district_codes": codes,
                "seat_label": seat,
                "name": override.name,
                "party": (
                    site_party(override.party, state_fips)
                    if override.party is not None and office.ballot != "nonpartisan"
                    else None
                ),
                "took_office_on": override.since,
                "terms": Multirange([Range(override.since, override.until, "[)")]),
                "phone": override.phone,
                "office_address": override.office_address,
                "email": override.email,
                "website": override.website,
                "contact_form": override.contact_form,
                "image_url": None,
                "source_urls": list(override.source_urls),
            }
        )
    return kept, problems, notes


def rows_by_seat(
    rows: list[dict], offices: list[Office], curated_today: frozenset[UUID]
) -> list[tuple[str, str, int, list[dict]]]:
    """Group the rows by legislative district, or by statewide office.

    Each group is its office's slug, the words that name it in a message, how
    many seats it has, and its rows. A legislature office's seats are counted
    per district, by the name Open States writes (seats_by_district, else the
    office's seats); a statewide office's in all. A person in a curated
    office today is left out: that office ends their Open States role.
    """
    by_slug = {office.slug: office for office in offices}
    groups: dict[tuple[str, str | None], list[dict]] = defaultdict(list)
    for row in rows:
        if row["person_id"] in curated_today:
            continue
        office = by_slug[row["office_slug"]]
        district = row["district_name"] if office.category == "legislature" else None
        groups[(office.slug, district)].append(row)

    seats = []
    for (slug, district), group in sorted(
        groups.items(), key=lambda item: (item[0][0], item[0][1] or "")
    ):
        office = by_slug[slug]
        if district is None:
            seats.append((slug, slug, office.seats, group))
        else:
            count = office.seats_by_district.get(district, office.seats)
            seats.append((slug, f"{slug} district '{district}'", count, group))
    return seats


def settle_by_latest_start(
    rows: list[dict], offices: list[Office], curated_today: frozenset[UUID]
) -> tuple[list[dict], list[str]]:
    """Where a one-person seat is listed twice, keep whoever started last.

    Open States often adds a new member before it ends the old one's role,
    most of all in January, and one such district would hold back its whole
    chamber (over_seats). A tie or an unknown start settles nothing, and
    neither does a district with several seats: the newest replaced one of
    the others, and nothing says which.

    Returns the rows and a note for each seat settled, so a person can check.
    """
    dropped: set[int] = set()
    notes: list[str] = []
    for _, where, seats, group in rows_by_seat(rows, offices, curated_today):
        starts = [row["took_office_on"] for row in group]
        if seats != 1 or len(group) < 2 or None in starts:
            continue
        latest = max(starts)
        if starts.count(latest) > 1:
            continue
        [newest] = [row for row in group if row["took_office_on"] == latest]
        others = [row for row in group if row is not newest]
        dropped |= {id(row) for row in others}
        notes.append(
            f"{where}: Open States lists {len(group)} people for one seat; showing"
            f" {newest['name']}, who started last ({latest}), not"
            f" {', '.join(sorted(row['name'] for row in others))}; check who holds it"
        )
    return [row for row in rows if id(row) not in dropped], notes


def over_seats(
    rows: list[dict], offices: list[Office], curated_today: frozenset[UUID]
) -> list[tuple[str, str]]:
    """Name each district, or statewide office, with more holders than seats.

    More holders than seats means Open States still lists someone who left,
    beside their successor, and their dates don't say which is which
    (settle_by_latest_start).
    """
    return [
        (
            slug,
            (
                f"{where}: {len(group)} holders for {seats} seats"
                f" ({', '.join(sorted(row['name'] for row in group))})"
            ),
        )
        for slug, where, seats, group in rows_by_seat(rows, offices, curated_today)
        if len(group) > seats
    ]


def sharp_drops(
    rows: list[dict], offices: list[Office], stored: dict[int, int]
) -> list[tuple[Office, str]]:
    """Name each office that would keep fewer than half the holders it stores.

    stored is each office's Open States holders serving today, by office id.
    """
    listed = Counter(row["office_id"] for row in rows)
    return [
        (
            office,
            (
                f"{office.slug}: Open States lists {listed[office.id]} holders,"
                f" down from {stored[office.id]} stored; a cut-off source is"
                " likelier than an election"
            ),
        )
        for office in offices
        if stored.get(office.id, 0) >= MIN_HOLDERS_TO_COMPARE
        and listed[office.id] * 2 < stored[office.id]
    ]


def starting(row: dict, day: date) -> dict:
    """The row, with its term starting on the day or later."""
    [term] = row["terms"]
    first = day if term.lower is None else max(term.lower, day)
    return row | {"terms": Multirange([Range(first, term.upper, "[)")])}


def ending(row: dict, day: date) -> dict:
    """The row, with its term over by the day."""
    [term] = row["terms"]
    until = day if term.upper is None else min(term.upper, day)
    return row | {"terms": Multirange([Range(term.lower, until, "[)")])}


def with_tomorrow(
    rows: list[dict], coming: list[dict], tomorrow: date, held: set[str]
) -> tuple[list[dict], int, list[str]]:
    """Add tomorrow's changes to today's rows, each starting or ending tomorrow.

    rows and coming are holder_rows() for the two days. Someone only in rows
    leaves tomorrow, someone only in coming arrives, and someone in both
    serves on both days. An office in held (its slug) had a problem on either
    day, so its rows stay as they are today. The table has one row for a
    person in an office, so someone who changes seats within an office only
    leaves the old one here; the next load gives them the new one. The tile
    prints an end, so one known only to the month or year is not stored
    unless a successor's first day confirms it.

    Returns the rows, how many people arrive, and a note for each person
    whose new seat has to wait.
    """
    arriving = {
        (row["person_id"], row["office_id"]): row
        for row in coming
        if row["office_slug"] not in held
    }

    def seat(row: dict) -> tuple:
        return row["office_id"], row["district_codes"], row["seat_label"]

    taken = [seat(row) for row in arriving.values()]
    result: list[dict] = []
    notes: list[str] = []
    for row in rows:
        if row["office_slug"] in held:
            result.append(row)
            continue
        later = arriving.pop((row["person_id"], row["office_id"]), None)
        if later is None:
            unsure = row.get("may_end_today") and seat(row) not in taken
            result.append(row if unsure else ending(row, tomorrow))
        elif seat(later) != seat(row):
            result.append(ending(row, tomorrow))
            notes.append(
                f"{row['name']} changes seats in {row['office_slug']} tomorrow"
                f" ({tomorrow}); the new seat shows them after the next load"
            )
        else:
            # The same seat on both days, such as a new term an override
            # gives. Postgres joins ranges that touch or overlap.
            terms = Multirange([*row["terms"], *later["terms"]])
            result.append(row | {"terms": terms})
    result += [starting(row, tomorrow) for row in arriving.values()]
    return result, len(arriving), notes


def load_state(
    conn,
    state_fips: str,
    people: dict[str, bytes],
    sha: str,
    today: date,
    run: Run | None = None,
) -> int:
    """Write one state's Open States holders. Returns how many serve today.

    Seats that change hands tomorrow are stored too, starting tomorrow. A
    problem only tomorrow has is printed, not raised: today is right, and
    tomorrow's load raises it if it is still there.

    Runs inside the caller's transaction. An office with a problem keeps the
    holders it had and the rest of the state is written; with run given,
    that much is committed before ValueError names the problems. A problem
    tied to no office changes nothing.
    """
    with conn.cursor() as cur:
        offices = [
            Office(*row) for row in cur.execute(OFFICES_SQL, {"state_fips": state_fips})
        ]
        names = {
            (chamber, name): (codes, seat)
            for chamber, name, codes, seat in cur.execute(
                DISTRICT_NAMES_SQL, {"state_fips": state_fips}
            )
        }
        parsed, unreadable = parse_people(people)

        def rows_on(day: date) -> tuple[list[dict], int, list[str], list]:
            """holder_rows() with the map, curated people and overrides of the day."""
            on_day = {"state_fips": state_fips, "on_date": day}
            map_codes: dict[str, set[str]] = defaultdict(set)
            for chamber, code in cur.execute(MAP_CODES_SQL, on_day):
                map_codes[chamber].add(code)
            curated = frozenset(
                person_id for (person_id,) in cur.execute(CURATED_TODAY_SQL, on_day)
            )
            overrides = [Override(*row) for row in cur.execute(OVERRIDES_SQL, on_day)]
            return holder_rows(
                state_fips,
                parsed,
                offices,
                names,
                map_codes,
                sha,
                day,
                curated,
                overrides,
                unreadable,
            )

        rows, skipped, notes, problems = rows_on(today)
        stored = dict(
            cur.execute(
                STORED_HOLDERS_SQL, {"state_fips": state_fips, "on_date": today}
            ).fetchall()
        )
        held = {slug for slug, _ in problems}
        drops = [
            (office.slug, message)
            for office, message in sharp_drops(rows, offices, stored)
            if office.slug not in held
        ]
        problems += drops
        held |= {slug for slug, _ in drops}
        rows = [row for row in rows if row["office_slug"] not in held]
        held_office_ids = [office.id for office in offices if office.slug in held]
        serving = len(rows)

        tomorrow = today + timedelta(days=1)
        try:
            coming, _, later_notes, later_problems = rows_on(tomorrow)
        except ValueError as error:
            coming, later_notes, later_problems = rows, [], []
            notes.append(f"starting tomorrow ({tomorrow}), {error}")
        notes += [
            f"starting tomorrow ({tomorrow}), {note}"
            for note in [*later_notes, *(message for _, message in later_problems)]
            if note not in notes and note not in {message for _, message in problems}
        ]
        rows, arriving, waiting = with_tomorrow(
            rows, coming, tomorrow, held | {slug for slug, _ in later_problems}
        )
        notes += waiting

        kept_ids = [cur.execute(UPSERT_HOLDER_SQL, row).fetchone()[0] for row in rows]
        cur.execute(
            DELETE_MISSING_HOLDERS_SQL,
            {
                "state_fips": state_fips,
                "kept_ids": kept_ids,
                "held_office_ids": held_office_ids,
            },
        )
        ended = [
            name
            for (name,) in cur.execute(
                END_AT_CURATED_OFFICE_SQL, {"state_fips": state_fips}
            ).fetchall()
        ]
    if ended:
        print(
            f"{POSTAL_BY_FIPS[state_fips]}: Open States roles ended where a curated"
            f" office begins: {', '.join(sorted(ended))}"
        )
    if skipped:
        print(
            f"{POSTAL_BY_FIPS[state_fips]}: skipped roles with no office here: {skipped}"
        )
    if arriving:
        print(
            f"{POSTAL_BY_FIPS[state_fips]}: new holders starting tomorrow"
            f" ({tomorrow}): {arriving}"
        )
    for note in notes:
        print(f"{POSTAL_BY_FIPS[state_fips]}: {note}")
    if problems:
        # The rest of the state is saved, and the run is still recorded as
        # failed, so the nightly job fails and someone looks.
        if run is not None:
            run.rows_loaded = serving
            run.commit(conn)
        held_back = sorted({slug for slug, _ in problems})
        raise ValueError(
            f"kept the stored holders of {', '.join(held_back)} and loaded the rest: "
            + "; ".join(dict.fromkeys(message for _, message in problems))
        )
    return serving


def load(conn, files: dict[str, bytes], sha: str, today: date) -> list[str]:
    """Load each state that has Open States offices, as its own recorded run.

    Returns the states that failed. One state failing should not stop the
    rest, so every kind of error is caught here, which the linter would
    otherwise flag. record_run rolls the failed state back and records the
    error.
    """
    grouped = people_by_state(files)
    states = [row[0] for row in conn.execute(STATES_SQL).fetchall()]
    failed = []
    for state_fips in states:
        postal = POSTAL_BY_FIPS[state_fips]
        try:
            with record_run(conn, JOB, f"{sha[:12]}/{postal.lower()}") as run:
                people = grouped.get(postal, {})
                run.rows_loaded = load_state(
                    conn, state_fips, people, sha, today, run=run
                )
        except Exception as exc:  # noqa: BLE001
            failed.append(postal)
            print(f"FAILED {postal}: {exc}")
            continue
        print(f"{postal}: {run.rows_loaded} holders from {sha[:12]}")
    return failed


def main() -> None:
    configure_logging()
    sha = latest_commit(REPO)
    files = person_files(download(REPO, sha, MAX_BYTES))
    print(f"{len(files)} person files at {REPO}@{sha[:12]}")
    with connect() as conn:
        failed = load(conn, files, sha, today_in_washington())
    if failed:
        sys.exit(f"{len(failed)} states failed: {', '.join(failed)}")


if __name__ == "__main__":
    main()
