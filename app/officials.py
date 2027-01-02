"""Find the members of Congress who represent a state and district."""

from datetime import date

import psycopg
from psycopg.rows import dict_row

from ingest.congress import today_in_washington

FIND_OFFICIALS_SQL = """
SELECT bioguide_id, name, party, chamber, state, district_code,
       phone, office_address, website, contact_form,
       p.bioguide_id IS NOT NULL AS has_photo, p.attribution AS photo_credit
FROM officials
LEFT JOIN member_photos AS p USING (bioguide_id)
WHERE state_fips = %(state_fips)s
  AND (chamber = 'senate' OR district_code = %(district_code)s)
  AND term_start <= %(on_date)s
  AND term_end > %(on_date)s
ORDER BY chamber DESC, name;
"""

FIND_OFFICIAL_SQL = """
SELECT bioguide_id, name, party, chamber, state, district_code,
       phone, office_address, website, contact_form,
       p.bioguide_id IS NOT NULL AS has_photo, p.attribution AS photo_credit
FROM officials
LEFT JOIN member_photos AS p USING (bioguide_id)
WHERE bioguide_id = %(bioguide_id)s;
"""


def find_officials(
    conn: psycopg.Connection,
    state_fips: str,
    district_code: str,
    on_date: date | None = None,
) -> list[dict]:
    """Return the sitting senators, then the representative, for a state and district.

    A vacant House seat has no row, so the list then holds only the senators.
    """
    params = {
        "state_fips": state_fips,
        "district_code": district_code,
        "on_date": on_date or today_in_washington(),
    }
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(FIND_OFFICIALS_SQL, params).fetchall()


# Seats whose stored member's term has ended. A member who leaves early is
# taken out of the table by the next load, so a row past its term_end means
# the new term's members are not loaded yet: the days around January 3 of an
# odd year. A House seat that was empty when the old Congress ended has no row
# of its own, so it also counts while every stored House term has ended.
FIND_UPDATING_SEATS_SQL = """
SELECT
    count(*) FILTER (
        WHERE chamber = 'senate' AND state_fips = %(state_fips)s
          AND term_end <= %(on_date)s
    ) AS senators,
    coalesce(bool_or(
        state_fips = %(state_fips)s AND district_code = %(district_code)s
        AND term_end <= %(on_date)s
    ) FILTER (WHERE chamber = 'house'), false)
    OR coalesce(bool_and(term_end <= %(on_date)s)
                FILTER (WHERE chamber = 'house'), false) AS representative
FROM officials;
"""


def find_updating_seats(
    conn: psycopg.Connection,
    state_fips: str,
    district_code: str,
    on_date: date | None = None,
) -> dict:
    """Say which of a place's seats in Congress wait for the new term's members.

    "senators" is how many of the state's stored senators have ended their
    term, and "representative" is whether the House seat's has. Ask only about
    seats find_officials found nobody in: an empty one is either waiting for
    its new member, or vacant.
    """
    params = {
        "state_fips": state_fips,
        "district_code": district_code,
        "on_date": on_date or today_in_washington(),
    }
    with conn.cursor(row_factory=dict_row) as cur:
        seats = cur.execute(FIND_UPDATING_SEATS_SQL, params).fetchone()
    # An aggregate with no GROUP BY always gives exactly one row.
    assert seats is not None
    return seats


def find_official(conn: psycopg.Connection, bioguide_id: str) -> dict | None:
    """Return the sitting member with this Bioguide ID, or None if nobody holds a seat."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(FIND_OFFICIAL_SQL, {"bioguide_id": bioguide_id}).fetchone()


FIND_TERMS_SQL = """
SELECT chamber, starts_on, ends_on
FROM official_terms
WHERE bioguide_id = %(bioguide_id)s
ORDER BY position;
"""


def find_terms(conn: psycopg.Connection, bioguide_id: str) -> list[dict]:
    """Return every term a sitting member has served, oldest first."""
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(FIND_TERMS_SQL, {"bioguide_id": bioguide_id}).fetchall()


FIND_ROLES_SQL = """
SELECT title, starts_on, ends_on
FROM official_leadership_roles
WHERE bioguide_id = %(bioguide_id)s
ORDER BY position;
"""


def find_roles(conn: psycopg.Connection, bioguide_id: str) -> list[dict]:
    """Return every leadership role a sitting member has held, as the file lists them.

    ends_on is None for a role they still hold.
    """
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(FIND_ROLES_SQL, {"bioguide_id": bioguide_id}).fetchall()
