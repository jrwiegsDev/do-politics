"""Load sitting state legislators and statewide officials from Open States.

The newest commit of openstates/people is downloaded, and each person's file
in data/<state>/legislature/ and data/<state>/executive/ is read in memory.
A person is loaded for each role they hold today whose office
state-officeholders marks as coming from Open States (holders_from:
openstates); the offices and district names were loaded just before by
ingest.curated_offices.

Each state loads in its own transaction. A district that matches no map
district, or an Open States office that Open States lists nobody for, fails
that state: it keeps the rows it had, and the other states still load.

Usage:
    uv run --env-file .env python -m ingest.openstates_people
"""

import re
import sys
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from uuid import UUID

import yaml
from psycopg.types.multirange import Multirange
from psycopg.types.range import Range
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ingest.db import connect
from ingest.github_archive import download, latest_commit, read_files
from ingest.logs import configure_logging
from ingest.runs import record_run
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


# The parts of an Open States person file this loader reads. Open States adds
# fields over time, so unknown fields are ignored rather than refused.


class Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True, coerce_numbers_to_str=True)


class Party(Lenient):
    name: str
    end_date: date | None = None


class Role(Lenient):
    type: str
    district: str | None = None
    start_date: date | None = None
    end_date: date | None = None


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
  AND NOT (holder.id = ANY(%(kept_ids)s));
"""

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
    """Whether the role is held on the day: from its start, until (not on) its end."""
    started = role.start_date is None or role.start_date <= day
    not_ended = role.end_date is None or day < role.end_date
    return started and not_ended


def party_on(person: Person, day: date, state_fips: str) -> str | None:
    """The person's party on the day, in the site's words for that state."""
    current = [
        party
        for party in person.party
        if party.end_date is None or day < party.end_date
    ]
    if not current:
        return None
    name = current[-1].name
    return STATE_PARTY_NAMES.get((state_fips, name)) or PARTY_NAMES.get(name, name)


def web_link(url: str | None) -> str | None:
    """The link if a browser would treat it as a web page, otherwise None."""
    return url if url and WEB_LINK.match(url) else None


def contacts(person: Person) -> dict[str, str | None]:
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
        "website": web_link(by_note.get("homepage")),
        "contact_form": web_link(by_note.get("webform")),
    }


def place(
    district: str | None,
    chamber: str,
    names: Mapping[tuple[str, str], tuple[list[str], str | None]],
    map_codes: Mapping[str, set[str]],
) -> tuple[list[str], str | None]:
    """Return the map district codes and seat label for an Open States district.

    A district listed in state-officeholders' district names takes its codes
    from there (an empty list: a seat with no district). Any other is a
    number, padded to the map's three characters ("7" is "007"). Raises
    ValueError when a code is not on today's map.
    """
    if district is None:
        raise ValueError(f"a {chamber} role with no district")
    codes, seat = names.get((chamber, district), ([district.zfill(3)], None))
    missing = [code for code in codes if code not in map_codes.get(chamber, set())]
    if missing:
        raise ValueError(
            f"{chamber} district {district!r} is not on the map ({', '.join(missing)})"
        )
    return codes, seat


def holder_rows(
    state_fips: str,
    people: dict[str, bytes],
    offices: list[Office],
    names: Mapping[tuple[str, str], tuple[list[str], str | None]],
    map_codes: Mapping[str, set[str]],
    sha: str,
    today: date,
    curated_today: frozenset[UUID] = frozenset(),
) -> tuple[list[dict], int]:
    """Work out one state's rows, without touching the database.

    Returns the rows and how many current roles had no office here. Raises
    ValueError listing every problem, so one run shows them all.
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
    for path, content in sorted(people.items()):
        try:
            person = parse_person(content)
        except ValueError as error:
            problems.append(f"{path}: {error}")
            continue
        for role in person.roles:
            if not holds_on(role, today):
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
                    problems.append(f"{person.name}: {error}")
                    continue
                if not codes:
                    # A seat with no district on the map, such as a
                    # nonvoting tribal seat; its note says why.
                    continue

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
                    # first day of the person's stretch in the office.
                    "took_office_on": role.start_date,
                    "terms": Multirange([Range(role.start_date, role.end_date, "[)")]),
                    **contacts(person),
                    "image_url": web_link(person.image),
                    "source_urls": sources,
                }
            )

    problems += over_seats(rows, offices, curated_today)
    filled = {row["office_slug"] for row in rows}
    for office in offices:
        if office.slug not in filled:
            problems.append(f"{office.slug}: Open States lists nobody in this office")
    if problems:
        raise ValueError("; ".join(problems))
    return rows, skipped


def over_seats(
    rows: list[dict], offices: list[Office], curated_today: frozenset[UUID]
) -> list[str]:
    """Name each district, or statewide office, with more holders than seats.

    More holders than seats means Open States still lists someone who left,
    beside their successor. A legislature office's seats are counted per
    district, by the name Open States writes (seats_by_district, else the
    office's seats); a statewide office's in all. A person in a curated
    office today is not counted: that office ends their Open States role.
    """
    by_slug = {office.slug: office for office in offices}
    holders: dict[tuple[str, str | None], list[str]] = defaultdict(list)
    for row in rows:
        if row["person_id"] in curated_today:
            continue
        office = by_slug[row["office_slug"]]
        district = row["district_name"] if office.category == "legislature" else None
        holders[(office.slug, district)].append(row["name"])

    problems = []
    for (slug, district), names in sorted(
        holders.items(), key=lambda item: (item[0][0], item[0][1] or "")
    ):
        office = by_slug[slug]
        seats = (
            office.seats_by_district.get(district, office.seats)
            if district is not None
            else office.seats
        )
        if len(names) > seats:
            where = f"{slug} district '{district}'" if district is not None else slug
            problems.append(
                f"{where}: {len(names)} holders for {seats} seats"
                f" ({', '.join(sorted(names))})"
            )
    return problems


def load_state(
    conn, state_fips: str, people: dict[str, bytes], sha: str, today: date
) -> int:
    """Write one state's Open States holders. Returns rows written.

    Runs inside the caller's transaction, so the state changes all at once
    or not at all.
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
        map_codes: dict[str, set[str]] = defaultdict(set)
        for chamber, code in cur.execute(
            MAP_CODES_SQL, {"state_fips": state_fips, "on_date": today}
        ):
            map_codes[chamber].add(code)

        curated_today = frozenset(
            person_id
            for (person_id,) in cur.execute(CURATED_TODAY_SQL, {"on_date": today})
        )
        rows, skipped = holder_rows(
            state_fips, people, offices, names, map_codes, sha, today, curated_today
        )
        kept_ids = [cur.execute(UPSERT_HOLDER_SQL, row).fetchone()[0] for row in rows]
        cur.execute(
            DELETE_MISSING_HOLDERS_SQL, {"state_fips": state_fips, "kept_ids": kept_ids}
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
    return len(rows)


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
                run.rows_loaded = load_state(conn, state_fips, people, sha, today)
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
        failed = load(conn, files, sha, date.today())
    if failed:
        sys.exit(f"{len(failed)} states failed: {', '.join(failed)}")


if __name__ == "__main__":
    main()
