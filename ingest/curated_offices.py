"""Load each state's elected offices from the state-officeholders repository.

The newest commit of the repository's main branch is downloaded, each state
file in data/ is checked with the repository's own rules (installed as the
state-officeholders package, pinned to one commit), and each state is loaded
in its own transaction. A state whose file breaks a rule keeps the rows it
had, and the other states still load.

The repository can change its rules before DoPolitics moves its pin. Its own
checks pass every file on main against its newest rules, so a newest file
that fails the pinned rules was written for rules DoPolitics doesn't have
yet: that state is loaded from the pinned commit instead, and logged. A
state that exists only under the newer rules is skipped until the pin moves.

Usage:
    uv run --env-file .env python -m ingest.curated_offices
    uv run --env-file .env python -m ingest.curated_offices --commit <sha>

--commit loads one commit instead of the newest, such as a pull request's
branch, to check it on a local database before it merges.
"""

import argparse
import json
import re
import sys
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import date
from functools import cache
from importlib.metadata import distribution
from uuid import UUID

import yaml
from psycopg.types.json import Jsonb
from psycopg.types.multirange import Multirange
from psycopg.types.range import Range
from pydantic import ValidationError
from state_officeholders.models import Holder, HoldersFrom, Notice, Office, StateFile

from ingest.db import connect
from ingest.github_archive import download, latest_commit, read_files
from ingest.logs import configure_logging
from ingest.openstates_people import MAP_CODES_SQL, place, seat_codes
from ingest.runs import record_run
from ingest.state_legislative_districts import FIRST_DATE
from ingest.states import FIPS_BY_POSTAL

JOB = "curated_offices"
REPO = "jrwiegsDev/state-officeholders"

# The archive is a few hundred kilobytes; anything near this is not it.
MAX_BYTES = 50_000_000
# One state file is a few kilobytes.
MAX_FILE_BYTES = 1_000_000

STATE_FILE_NAME = re.compile(r"^[a-z]{2}\.yaml$")


UPSERT_OFFICE_SQL = """
INSERT INTO state_offices
    (state_fips, slug, title, category, seats, district_chamber, seats_by_district,
     ballot, selection, term_years, holders_from, source_urls, source)
VALUES
    (%(state_fips)s, %(slug)s, %(title)s, %(category)s, %(seats)s,
     %(district_chamber)s, %(seats_by_district)s, %(ballot)s, %(selection)s,
     %(term_years)s, %(holders_from)s, %(source_urls)s, %(source)s)
ON CONFLICT (state_fips, slug) DO UPDATE SET
    title = EXCLUDED.title,
    category = EXCLUDED.category,
    seats = EXCLUDED.seats,
    district_chamber = EXCLUDED.district_chamber,
    seats_by_district = EXCLUDED.seats_by_district,
    ballot = EXCLUDED.ballot,
    selection = EXCLUDED.selection,
    term_years = EXCLUDED.term_years,
    holders_from = EXCLUDED.holders_from,
    source_urls = EXCLUDED.source_urls,
    source = EXCLUDED.source,
    updated_at = now()
RETURNING id;
"""

# An office the file no longer lists, with descriptions Joe approved or
# rejected. Deleting the office would take them with it (ON DELETE CASCADE),
# and a review can't be rebuilt, so the state's load stops instead: a renamed
# slug needs the descriptions moved by hand first.
REVIEWED_MISSING_OFFICES_SQL = """
SELECT office.slug
FROM state_offices AS office
WHERE office.state_fips = %(state_fips)s
  AND NOT (office.slug = ANY(%(slugs)s))
  AND EXISTS (
      SELECT 1
      FROM state_office_copy AS copy
      WHERE copy.office_id = office.id
        AND copy.status IN ('approved', 'rejected')
  )
ORDER BY office.slug;
"""

DELETE_MISSING_OFFICES_SQL = """
DELETE FROM state_offices
WHERE state_fips = %(state_fips)s
  AND NOT (slug = ANY(%(slugs)s));
"""

DELETE_LINKS_SQL = """
DELETE FROM state_action_links
WHERE office_id = %(office_id)s;
"""

INSERT_LINK_SQL = """
INSERT INTO state_action_links (office_id, position, label, url)
VALUES (%(office_id)s, %(position)s, %(label)s, %(url)s);
"""

DELETE_OTHER_MEMBERS_SQL = """
DELETE FROM state_other_members
WHERE office_id = %(office_id)s;
"""

INSERT_OTHER_MEMBER_SQL = """
INSERT INTO state_other_members
    (office_id, position, count, how, chosen_by, title, voting, source_urls)
VALUES
    (%(office_id)s, %(position)s, %(count)s, %(how)s, %(chosen_by)s, %(title)s,
     %(voting)s, %(source_urls)s);
"""

UPSERT_HOLDER_SQL = """
INSERT INTO state_officials
    (person_id, office_id, district_codes, seat_label, name, party, took_office_on,
     terms, next_election, next_election_kind, source, source_urls)
VALUES
    (%(person_id)s, %(office_id)s, %(district_codes)s, %(seat_label)s, %(name)s,
     %(party)s, %(took_office_on)s, %(terms)s, %(next_election)s,
     %(next_election_kind)s, 'curated', %(source_urls)s)
ON CONFLICT (person_id, office_id) DO UPDATE SET
    district_codes = EXCLUDED.district_codes,
    seat_label = EXCLUDED.seat_label,
    name = EXCLUDED.name,
    party = EXCLUDED.party,
    -- A holder Open States loaded, now listed in the file, becomes curated.
    source = EXCLUDED.source,
    took_office_on = EXCLUDED.took_office_on,
    terms = EXCLUDED.terms,
    next_election = EXCLUDED.next_election,
    next_election_kind = EXCLUDED.next_election_kind,
    source_urls = EXCLUDED.source_urls,
    updated_at = now();
"""

# A holder is a person in an office: the same person can hold rows in two
# offices whose terms follow one another, so a row stays only while its
# (person, office) pair is still in the file.
DELETE_MISSING_HOLDERS_SQL = """
DELETE FROM state_officials AS holder
USING state_offices AS office
WHERE holder.office_id = office.id
  AND office.state_fips = %(state_fips)s
  AND holder.source = 'curated'
  AND (holder.person_id, holder.office_id) NOT IN (
      SELECT * FROM unnest(%(person_ids)s::uuid[], %(office_ids)s::bigint[])
  );
"""

# An office whose holders the file now lists (it was Open States' before, and
# Open States let a term lapse) drops the rows the Open States loader wrote:
# that loader no longer looks at the office, so nothing else would.
DELETE_OPEN_STATES_IN_CURATED_SQL = """
DELETE FROM state_officials AS holder
USING state_offices AS office
WHERE holder.office_id = office.id
  AND office.state_fips = %(state_fips)s
  AND office.holders_from = 'curated'
  AND holder.source = 'openstates';
"""

DELETE_DISTRICT_NAMES_SQL = """
DELETE FROM state_district_names
WHERE state_fips = %(state_fips)s;
"""

DELETE_CONTACTS_SQL = """
DELETE FROM state_contacts AS contact
USING state_offices AS office
WHERE contact.office_id = office.id
  AND office.state_fips = %(state_fips)s;
"""

INSERT_CONTACT_SQL = """
INSERT INTO state_contacts
    (office_id, person_id, email, phone, website, contact_form, source_urls, source)
VALUES
    (%(office_id)s, %(person_id)s, %(email)s, %(phone)s, %(website)s,
     %(contact_form)s, %(source_urls)s, %(source)s);
"""

DELETE_PHOTO_TERMS_SQL = """
DELETE FROM state_photo_terms AS terms
USING state_offices AS office
WHERE terms.office_id = office.id
  AND office.state_fips = %(state_fips)s;
"""

INSERT_PHOTO_TERMS_SQL = """
INSERT INTO state_photo_terms
    (office_id, hosts, classification, license, license_url, conditions, credit,
     notice_email, noncommercial_only, no_alterations, covers_all_photos,
     terms_url, quote, read_on, source)
VALUES
    (%(office_id)s, %(hosts)s, %(classification)s, %(license)s, %(license_url)s,
     %(conditions)s, %(credit)s, %(notice_email)s, %(noncommercial_only)s,
     %(no_alterations)s, %(covers_all_photos)s, %(terms_url)s, %(quote)s,
     %(read_on)s, %(source)s);
"""

DELETE_OFFICIAL_PHOTOS_SQL = """
DELETE FROM state_official_photos AS photo
USING state_offices AS office
WHERE photo.office_id = office.id
  AND office.state_fips = %(state_fips)s;
"""

INSERT_OFFICIAL_PHOTO_SQL = """
INSERT INTO state_official_photos (office_id, person_id, url, page, credit, source)
VALUES (%(office_id)s, %(person_id)s, %(url)s, %(page)s, %(credit)s, %(source)s);
"""

INSERT_DISTRICT_NAME_SQL = """
INSERT INTO state_district_names
    (state_fips, chamber, name, codes, seat_label, note, source)
VALUES
    (%(state_fips)s, %(chamber)s, %(name)s, %(codes)s, %(seat_label)s, %(note)s,
     %(source)s);
"""

DELETE_DISTRICT_PARTS_SQL = """
DELETE FROM state_district_parts
WHERE state_fips = %(state_fips)s;
"""

INSERT_DISTRICT_PART_SQL = """
INSERT INTO state_district_parts
    (state_fips, chamber, code, takes_effect_on, name, counties, house_districts,
     upper_districts, source_urls, source)
VALUES
    (%(state_fips)s, %(chamber)s, %(code)s, %(takes_effect_on)s, %(name)s,
     %(counties)s, %(house_districts)s, %(upper_districts)s, %(source_urls)s,
     %(source)s);
"""

DELETE_DISTRICT_MAPS_SQL = """
DELETE FROM state_district_maps
WHERE state_fips = %(state_fips)s;
"""

INSERT_DISTRICT_MAP_SQL = """
INSERT INTO state_district_maps
    (state_fips, chamber, takes_effect_on, url, format, layer, code_field, names,
     source_urls, source)
VALUES
    (%(state_fips)s, %(chamber)s, %(takes_effect_on)s, %(url)s, %(format)s,
     %(layer)s, %(code_field)s, %(names)s, %(source_urls)s, %(source)s);
"""

DELETE_OVERRIDES_SQL = """
DELETE FROM state_openstates_overrides AS override
USING state_offices AS office
WHERE override.office_id = office.id
  AND office.state_fips = %(state_fips)s;
"""

INSERT_OVERRIDE_SQL = """
INSERT INTO state_openstates_overrides
    (office_id, district, district_codes, seat_label, kind, applies, replaces,
     person_id, name, party, phone, office_address, email, website,
     contact_form, source_urls, source)
VALUES
    (%(office_id)s, %(district)s, %(district_codes)s, %(seat_label)s, %(kind)s,
     daterange(%(since)s, %(until)s), %(replaces)s, %(person_id)s, %(name)s,
     %(party)s, %(phone)s, %(office_address)s, %(email)s, %(website)s,
     %(contact_form)s, %(source_urls)s, %(source)s);
"""

DELETE_NOTICES_SQL = """
DELETE FROM state_notices AS notice
USING state_offices AS office
WHERE notice.office_id = office.id
  AND office.state_fips = %(state_fips)s;
"""

INSERT_NOTICE_SQL = """
INSERT INTO state_notices
    (office_id, person_id, district_codes, seat_label, about, checked_on,
     recheck_by, source_urls, source)
VALUES
    (%(office_id)s, %(person_id)s, %(district_codes)s, %(seat_label)s, %(about)s,
     %(checked_on)s, %(recheck_by)s, %(source_urls)s, %(source)s);
"""


def person_uuid(person: str | UUID | None) -> UUID | None:
    """Return a contact's or notice's person as a UUID: Open States writes "ocd-person/<uuid>"."""
    if person is None or isinstance(person, UUID):
        return person
    return UUID(person.removeprefix("ocd-person/"))


def district_codes(district: str | None, districts: str | None) -> list[str] | None:
    """Return a curated holder's district as the codes the lookup matches.

    A seat elected from the state's U.S. House districts is written "1" in
    the file but "01" on the congressional map; any other map's districts
    are stored as written. None for a seat with no district.
    """
    if not district:
        return None
    if districts == "congressional":
        return [district.zfill(2)]
    return [district]


def notice_seat(
    notice: Notice,
    office: Office,
    names: Mapping[tuple[str, str], tuple[list[str], str | None]],
    map_codes: Mapping[str, set[str]],
) -> tuple[list[str], str | None]:
    """Return the map codes and seat label a notice's seat is stored under.

    Raises ValueError for a seat that would match nobody, or the wrong
    person, since a notice nobody sees looks like one that was never needed.
    The repository's rules check a curated office's district against its
    holders; only the map can check one that Open States names.
    """
    district, chamber = notice.district or "", office.districts or ""
    if office.holders_from is HoldersFrom.CURATED:
        return district_codes(district, chamber) or [], None
    try:
        codes, seat = place(district, chamber, names, map_codes)
    except ValueError as error:
        raise ValueError(f"notice {office.slug}: {error}") from None
    if not codes:
        raise ValueError(
            f"notice {office.slug} district {district!r}: the seat has no district"
            " on the map, so name the person"
        )
    return codes, seat


def pinned_commit() -> str:
    """Return the commit of state-officeholders that the installed package came from.

    uv records it in the package's direct_url.json when it installs from git.
    """
    record = json.loads(
        distribution("state-officeholders").read_text("direct_url.json") or "{}"
    )
    return record["vcs_info"]["commit_id"]


def terms_range(holder: Holder) -> Multirange:
    """Return the holder's terms as date ranges, each up to, not including, its end.

    A holder whose file lists no terms is serving with dates unknown: one
    range open at both ends.
    """
    ranges = [Range(term.began_on, term.ends_on, "[)") for term in holder.terms]
    return Multirange(ranges or [Range(None, None)])


def state_file_name(parts: tuple[str, ...]) -> str | None:
    """Pick data/<state>.yaml, directly inside data/, and keep its file name."""
    if len(parts) == 2 and parts[0] == "data" and STATE_FILE_NAME.match(parts[1]):
        return parts[1]
    return None


def state_files(archive: bytes) -> dict[str, bytes]:
    """Return each data/<state>.yaml in the archive, by file name."""
    return read_files(archive, state_file_name, MAX_FILE_BYTES)


def parse(name: str, content: bytes) -> StateFile:
    """Check one state file with the repository's rules and return it.

    Raises ValueError naming the field and the reason; the caller names the
    file, which is also in the run's source.
    """
    try:
        state_file = StateFile.model_validate(yaml.safe_load(content))
    except yaml.YAMLError as error:
        raise ValueError(f"not valid YAML: {error}") from None
    except ValidationError as error:
        problems = [
            f"{'.'.join(str(part) for part in item['loc']) or 'whole file'}:"
            f" {item['msg']}"
            for item in error.errors()
        ]
        raise ValueError("; ".join(problems)) from None

    expected = f"{state_file.state.lower()}.yaml"
    if name != expected:
        raise ValueError(f"a file for {state_file.state} must be named {expected}")
    if state_file.state not in FIPS_BY_POSTAL:
        raise ValueError(f"unknown state {state_file.state}")
    return state_file


def load_state(conn, state_file: StateFile, sha: str) -> int:
    """Write everything one state's file lists, from offices to notices. Returns rows.

    Runs inside the caller's transaction, so the state changes all at once
    or not at all.
    """
    state_fips = FIPS_BY_POSTAL[state_file.state]
    written = 0
    office_ids = {}
    with conn.cursor() as cur:
        for office in state_file.offices:
            office_row = {
                "state_fips": state_fips,
                "slug": office.slug,
                "title": office.title,
                "category": office.category.value,
                "seats": office.seats,
                "district_chamber": office.districts,
                "seats_by_district": Jsonb(office.seats_by_district),
                "ballot": office.ballot.value,
                "selection": office.selection.value,
                "term_years": office.term_years,
                "holders_from": office.holders_from.value,
                "source_urls": list(office.sources),
                "source": sha,
            }
            office_id = cur.execute(UPSERT_OFFICE_SQL, office_row).fetchone()[0]
            office_ids[office.slug] = office_id
            written += 1

            cur.execute(DELETE_LINKS_SQL, {"office_id": office_id})
            for position, action in enumerate(office.actions):
                link = {
                    "office_id": office_id,
                    "position": position,
                    "label": action.label,
                    "url": action.url,
                }
                cur.execute(INSERT_LINK_SQL, link)
                written += 1

            # Seats voters don't fill, said in one sentence each on the tile.
            cur.execute(DELETE_OTHER_MEMBERS_SQL, {"office_id": office_id})
            for position, member in enumerate(office.other_members):
                other_member = {
                    "office_id": office_id,
                    "position": position,
                    "count": member.count,
                    "how": member.how.value,
                    "chosen_by": member.by,
                    "title": member.title,
                    "voting": member.voting,
                    "source_urls": list(member.sources),
                }
                cur.execute(INSERT_OTHER_MEMBER_SQL, other_member)
                written += 1

        listed = {"state_fips": state_fips, "slugs": list(office_ids)}
        reviewed = [
            slug for (slug,) in cur.execute(REVIEWED_MISSING_OFFICES_SQL, listed)
        ]
        if reviewed:
            raise ValueError(
                "; ".join(
                    f"{slug} is missing from the file but has reviewed descriptions"
                    for slug in reviewed
                )
                + " (a renamed office needs its descriptions moved first)"
            )
        cur.execute(DELETE_MISSING_OFFICES_SQL, listed)

        districts_by_office = {
            office.slug: office.districts for office in state_file.offices
        }
        for holder in state_file.holders:
            kind = holder.next_election_kind
            holder_row = {
                "person_id": holder.id,
                "office_id": office_ids[holder.office],
                "district_codes": district_codes(
                    holder.district, districts_by_office[holder.office]
                ),
                "seat_label": holder.seat,
                "name": holder.name,
                "party": holder.party,
                "took_office_on": holder.took_office_on,
                "terms": terms_range(holder),
                "next_election": holder.next_election,
                "next_election_kind": kind.value if kind else None,
                "source_urls": list(holder.sources),
            }
            cur.execute(UPSERT_HOLDER_SQL, holder_row)
            written += 1

        cur.execute(
            DELETE_MISSING_HOLDERS_SQL,
            {
                "state_fips": state_fips,
                "person_ids": [holder.id for holder in state_file.holders],
                "office_ids": [
                    office_ids[holder.office] for holder in state_file.holders
                ],
            },
        )

        cur.execute(DELETE_OPEN_STATES_IN_CURATED_SQL, {"state_fips": state_fips})

        # Official contacts replace the state's rows on every load.
        cur.execute(DELETE_CONTACTS_SQL, {"state_fips": state_fips})
        for contact in state_file.contacts:
            contact_row = {
                "office_id": office_ids[contact.office],
                "person_id": person_uuid(contact.person),
                "email": contact.email,
                "phone": contact.phone,
                "website": contact.website,
                "contact_form": contact.contact_form,
                "source_urls": list(contact.sources),
                "source": sha,
            }
            cur.execute(INSERT_CONTACT_SQL, contact_row)
            written += 1

        # Photo terms and official portraits also replace the state's rows on
        # every load; ingest/state_photos.py reads them. Terms are stored once
        # per office they cover, so a photo's office finds its terms directly.
        cur.execute(DELETE_PHOTO_TERMS_SQL, {"state_fips": state_fips})
        for terms in state_file.photo_terms:
            for slug in terms.offices:
                terms_row = {
                    "office_id": office_ids[slug],
                    "hosts": list(terms.hosts),
                    "classification": terms.classification.value,
                    "license": terms.license,
                    "license_url": terms.license_url,
                    "conditions": terms.conditions,
                    "credit": terms.credit,
                    "notice_email": terms.notice_email,
                    "noncommercial_only": terms.noncommercial_only,
                    "no_alterations": terms.no_alterations,
                    "covers_all_photos": terms.covers_all_photos,
                    "terms_url": terms.terms_url,
                    "quote": terms.quote,
                    "read_on": terms.read_on,
                    "source": sha,
                }
                cur.execute(INSERT_PHOTO_TERMS_SQL, terms_row)
                written += 1

        # A curated holder carries its portrait; an Open States person's
        # portrait comes from the file's photos list, keyed like contacts.
        cur.execute(DELETE_OFFICIAL_PHOTOS_SQL, {"state_fips": state_fips})
        portraits = [
            (holder.office, holder.id, holder.photo)
            for holder in state_file.holders
            if holder.photo is not None
        ] + [
            (photo.office, person_uuid(photo.person), photo)
            for photo in state_file.photos
        ]
        for office, person_id, portrait in portraits:
            photo_row = {
                "office_id": office_ids[office],
                "person_id": person_id,
                "url": portrait.url,
                "page": portrait.page,
                "credit": portrait.credit,
                "source": sha,
            }
            cur.execute(INSERT_OFFICIAL_PHOTO_SQL, photo_row)
            written += 1

        # The Open States loader reads these to place each legislator.
        cur.execute(DELETE_DISTRICT_NAMES_SQL, {"state_fips": state_fips})
        for chamber, entries in state_file.district_names.items():
            for entry in entries:
                district_name = {
                    "state_fips": state_fips,
                    "chamber": chamber,
                    "name": entry.name,
                    "codes": list(entry.codes),
                    "seat_label": entry.seat,
                    "note": entry.note,
                    "source": sha,
                }
                cur.execute(INSERT_DISTRICT_NAME_SQL, district_name)
                written += 1

        # ingest/built_districts.py builds each district's shape from these.
        # A list with no start day was in effect before any day the file
        # tracks, which for DoPolitics is the first day it has maps for.
        cur.execute(DELETE_DISTRICT_PARTS_SQL, {"state_fips": state_fips})
        for chamber, entries in state_file.district_parts.items():
            for entry in entries:
                district_part = {
                    "state_fips": state_fips,
                    "chamber": chamber,
                    "code": entry.district,
                    "takes_effect_on": entry.takes_effect_on or FIRST_DATE,
                    "name": entry.name,
                    "counties": list(entry.counties),
                    "house_districts": list(entry.house_districts),
                    "upper_districts": list(entry.upper_districts),
                    "source_urls": list(entry.sources),
                    "source": sha,
                }
                cur.execute(INSERT_DISTRICT_PART_SQL, district_part)
                written += 1

        # ingest/state_maps.py downloads each file and draws the districts
        # from it. As with district parts, a map with no start day is dated
        # from the first day DoPolitics has maps for.
        cur.execute(DELETE_DISTRICT_MAPS_SQL, {"state_fips": state_fips})
        for chamber, entries in state_file.district_maps.items():
            for entry in entries:
                district_map = {
                    "state_fips": state_fips,
                    "chamber": chamber,
                    "takes_effect_on": entry.takes_effect_on or FIRST_DATE,
                    "url": entry.url,
                    "format": entry.format.value,
                    "layer": entry.layer,
                    "code_field": entry.code_field,
                    "names": Jsonb(entry.names),
                    "source_urls": [entry.source.url],
                    "source": sha,
                }
                cur.execute(INSERT_DISTRICT_MAP_SQL, district_map)
                written += 1

        # ingest/openstates_people.py applies these over Open States, and the
        # address lookup shows a vacant one. The seat's map codes come from
        # the same district names that place an Open States legislator.
        cur.execute(DELETE_OVERRIDES_SQL, {"state_fips": state_fips})
        offices = {office.slug: office for office in state_file.offices}
        names = {
            (chamber, entry.name): (list(entry.codes), entry.seat)
            for chamber, entries in state_file.district_names.items()
            for entry in entries
        }
        for override in state_file.openstates_overrides:
            chamber = offices[override.office].districts or ""
            codes, seat = seat_codes(override.district, chamber, names)
            person = override.person
            contacts = person.contacts if person else None
            override_row = {
                "office_id": office_ids[override.office],
                "district": override.district,
                "district_codes": codes,
                "seat_label": seat,
                "kind": override.kind.value,
                "since": override.since,
                "until": override.until,
                "replaces": override.replaces,
                "person_id": person.id if person else None,
                "name": person.name if person else None,
                "party": person.party if person else None,
                "phone": contacts.phone if contacts else None,
                "office_address": contacts.office_address if contacts else None,
                "email": contacts.email if contacts else None,
                "website": contacts.website if contacts else None,
                "contact_form": contacts.contact_form if contacts else None,
                # Two quotes can come from one page; the page is cited once.
                "source_urls": list(dict.fromkeys(q.url for q in override.sources)),
                "source": sha,
            }
            cur.execute(INSERT_OVERRIDE_SQL, override_row)
            written += 1

        # The office tile says these details are out of date. A seat's notice
        # is stored by its map codes, as its holder is, so whoever holds it
        # gets the message.
        cur.execute(DELETE_NOTICES_SQL, {"state_fips": state_fips})
        map_codes: dict[str, set[str]] = defaultdict(set)
        if state_file.notices:
            today = {"state_fips": state_fips, "on_date": date.today()}
            for chamber, code in cur.execute(MAP_CODES_SQL, today):
                map_codes[chamber].add(code)
        noticed = set()
        for notice in state_file.notices:
            office = offices[notice.office]
            codes, seat = None, None
            if notice.district is not None:
                codes, seat = notice_seat(notice, office, names, map_codes)
            person_id = person_uuid(notice.person)
            about = notice.about.value
            key = (office.slug, person_id, tuple(codes or ()), seat, about)
            if key in noticed:
                raise ValueError(
                    f"notice {office.slug} district {notice.district!r}: another"
                    " notice is for the same seat under a different name"
                )
            noticed.add(key)
            notice_row = {
                "office_id": office_ids[office.slug],
                "person_id": person_id,
                "district_codes": codes,
                "seat_label": seat,
                "about": about,
                "checked_on": notice.checked_on,
                "recheck_by": notice.recheck_by,
                "source_urls": list(dict.fromkeys(q.url for q in notice.sources)),
                "source": sha,
            }
            cur.execute(INSERT_NOTICE_SQL, notice_row)
            written += 1
    return written


# The pinned commit and a function returning its state files, downloaded
# only if a newer file needs them.
Pinned = tuple[str, Callable[[], dict[str, bytes]]]


def load(
    conn, files: dict[str, bytes], sha: str, pinned: Pinned | None = None
) -> list[str]:
    """Load each state file as its own recorded run. Returns the files that failed.

    With pinned, a file that fails the pinned rules is loaded from the pinned
    commit instead, or skipped if the pinned commit has no such file.

    One state failing (a file that breaks a rule) should not stop the rest,
    so every kind of error is caught here, which the linter would otherwise
    flag. record_run rolls the failed state back and records the error.
    """
    failed = []
    for name in sorted(files):
        source_sha, content = sha, files[name]
        if pinned is not None and pinned[0] != sha:
            try:
                parse(name, content)
            except ValueError as newer:
                pinned_sha, pinned_files = pinned[0], pinned[1]()
                if name not in pinned_files:
                    print(f"SKIPPED {name}: needs rules newer than {pinned_sha[:12]}")
                    continue
                print(
                    f"{name}: fails the rules pinned at {pinned_sha[:12]} ({newer});"
                    " loading it from that commit"
                )
                source_sha, content = pinned_sha, pinned_files[name]
        try:
            with record_run(conn, JOB, f"{source_sha[:12]}/{name}") as run:
                run.rows_loaded = load_state(conn, parse(name, content), source_sha)
        except Exception as exc:  # noqa: BLE001
            failed.append(name)
            print(f"FAILED {name}: {exc}")
            continue
        print(f"{name}: {run.rows_loaded} rows from {source_sha[:12]}")
    return failed


def main() -> None:
    configure_logging()
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--commit",
        help="load this commit (40 hex characters) instead of the newest on main",
    )
    args = parser.parse_args()
    if args.commit is not None and not re.fullmatch(r"[0-9a-f]{40}", args.commit):
        parser.error("--commit takes a full 40-character commit id")

    sha = args.commit or latest_commit(REPO)
    files = state_files(download(REPO, sha, MAX_BYTES))
    print(f"{len(files)} state files at {REPO}@{sha[:12]}")
    pinned_sha = pinned_commit()
    pinned: Pinned = (
        pinned_sha,
        cache(lambda: state_files(download(REPO, pinned_sha, MAX_BYTES))),
    )
    with connect() as conn:
        failed = load(conn, files, sha, pinned)
    if failed:
        sys.exit(f"{len(failed)} of {len(files)} failed: {', '.join(failed)}")


if __name__ == "__main__":
    main()
