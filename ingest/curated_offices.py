"""Load each state's elected offices from the state-officeholders repository.

The newest commit of the repository's main branch is downloaded, each state
file in data/ is checked with the repository's own rules (installed as the
state-officeholders package), and each state is loaded in its own
transaction. A state whose file breaks a rule keeps the rows it had, and the
other states still load.

Usage:
    uv run --env-file .env python -m ingest.curated_offices
"""

import re
import sys

import yaml
from psycopg.types.json import Jsonb
from pydantic import ValidationError
from state_officeholders.models import StateFile

from ingest.db import connect
from ingest.github_archive import download, latest_commit, read_files
from ingest.logs import configure_logging
from ingest.runs import record_run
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
     partisan, selection, term_years, holders_from, source_urls, source)
VALUES
    (%(state_fips)s, %(slug)s, %(title)s, %(category)s, %(seats)s,
     %(district_chamber)s, %(seats_by_district)s, %(partisan)s, %(selection)s,
     %(term_years)s, %(holders_from)s, %(source_urls)s, %(source)s)
ON CONFLICT (state_fips, slug) DO UPDATE SET
    title = EXCLUDED.title,
    category = EXCLUDED.category,
    seats = EXCLUDED.seats,
    district_chamber = EXCLUDED.district_chamber,
    seats_by_district = EXCLUDED.seats_by_district,
    partisan = EXCLUDED.partisan,
    selection = EXCLUDED.selection,
    term_years = EXCLUDED.term_years,
    holders_from = EXCLUDED.holders_from,
    source_urls = EXCLUDED.source_urls,
    source = EXCLUDED.source,
    updated_at = now()
RETURNING id;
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

UPSERT_HOLDER_SQL = """
INSERT INTO state_officials
    (person_id, office_id, district_codes, seat_label, name, party, started_on,
     term_ends_on, next_election, next_election_kind, source, source_urls)
VALUES
    (%(person_id)s, %(office_id)s, %(district_codes)s, %(seat_label)s, %(name)s,
     %(party)s, %(started_on)s, %(term_ends_on)s, %(next_election)s,
     %(next_election_kind)s, 'curated', %(source_urls)s)
ON CONFLICT (person_id, office_id) DO UPDATE SET
    district_codes = EXCLUDED.district_codes,
    seat_label = EXCLUDED.seat_label,
    name = EXCLUDED.name,
    party = EXCLUDED.party,
    started_on = EXCLUDED.started_on,
    term_ends_on = EXCLUDED.term_ends_on,
    next_election = EXCLUDED.next_election,
    next_election_kind = EXCLUDED.next_election_kind,
    source_urls = EXCLUDED.source_urls,
    updated_at = now();
"""

DELETE_MISSING_HOLDERS_SQL = """
DELETE FROM state_officials AS holder
USING state_offices AS office
WHERE holder.office_id = office.id
  AND office.state_fips = %(state_fips)s
  AND holder.source = 'curated'
  AND NOT (holder.person_id = ANY(%(person_ids)s));
"""

DELETE_DISTRICT_NAMES_SQL = """
DELETE FROM state_district_names
WHERE state_fips = %(state_fips)s;
"""

INSERT_DISTRICT_NAME_SQL = """
INSERT INTO state_district_names
    (state_fips, chamber, name, codes, seat_label, note, source)
VALUES
    (%(state_fips)s, %(chamber)s, %(name)s, %(codes)s, %(seat_label)s, %(note)s,
     %(source)s);
"""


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
    """Write one state's offices, links, holders and district names. Returns rows.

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
                "partisan": office.partisan,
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

        cur.execute(
            DELETE_MISSING_OFFICES_SQL,
            {"state_fips": state_fips, "slugs": list(office_ids)},
        )

        for holder in state_file.holders:
            kind = holder.next_election_kind
            holder_row = {
                "person_id": holder.id,
                "office_id": office_ids[holder.office],
                "district_codes": [holder.district] if holder.district else None,
                "seat_label": holder.seat,
                "name": holder.name,
                "party": holder.party,
                "started_on": holder.started_on,
                "term_ends_on": holder.term_ends_on,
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
            },
        )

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
    return written


def load(conn, files: dict[str, bytes], sha: str) -> list[str]:
    """Load each state file as its own recorded run. Returns the files that failed.

    One state failing (a file that breaks a rule) should not stop the rest,
    so every kind of error is caught here, which the linter would otherwise
    flag. record_run rolls the failed state back and records the error.
    """
    failed = []
    for name in sorted(files):
        try:
            with record_run(conn, JOB, f"{sha[:12]}/{name}") as run:
                run.rows_loaded = load_state(conn, parse(name, files[name]), sha)
        except Exception as exc:  # noqa: BLE001
            failed.append(name)
            print(f"FAILED {name}: {exc}")
            continue
        print(f"{name}: {run.rows_loaded} rows from {sha[:12]}")
    return failed


def main() -> None:
    configure_logging()
    sha = latest_commit(REPO)
    files = state_files(download(REPO, sha, MAX_BYTES))
    print(f"{len(files)} state files at {REPO}@{sha[:12]}")
    with connect() as conn:
        failed = load(conn, files, sha)
    if failed:
        sys.exit(f"{len(failed)} of {len(files)} failed: {', '.join(failed)}")


if __name__ == "__main__":
    main()
