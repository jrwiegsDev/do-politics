"""Made-up officials, members, votes and bills shared by the tests."""

from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta

from psycopg.types.multirange import Multirange
from psycopg.types.range import Range

from ingest.bills import save as save_bill
from ingest.members import UPSERT_SQL as UPSERT_MEMBER_SQL
from ingest.officials import UPSERT_SQL
from ingest.photos import UPSERT_SQL as UPSERT_PHOTO_SQL
from ingest.photos import to_row as to_photo_row
from ingest.votes import save


def lend(conn):
    """Stand in for the app's get_borrow: every connection a route borrows is conn.

    nullcontext neither commits nor rolls back, so what the route writes
    stays in the test's own transaction, as with get_conn's override.
    """
    return lambda: nullcontext(conn)


def official(
    bioguide_id, name, chamber, district_code=None, state="IL", state_fips="17"
):
    """Build a made-up officials row with a term from 2025-01-03 to 2027-01-03."""
    return {
        "bioguide_id": bioguide_id,
        "name": name,
        "party": "Independent",
        "chamber": chamber,
        "state": state,
        "state_fips": state_fips,
        "district_code": district_code,
        "term_start": date(2025, 1, 3),
        "term_end": date(2027, 1, 3),
        "phone": None,
        "office_address": None,
        "website": None,
        "contact_form": None,
        "source": "test",
    }


SENATOR_A = official("T000010", "Alex Senator", "senate")
SENATOR_B = official("T000011", "Blake Senator", "senate")
REP_13 = official("T000012", "Casey Rep", "house", "13")
REP_12 = official("T000013", "Drew Rep", "house", "12")
MISSOURI_SENATOR = official(
    "T000014", "Eli Senator", "senate", state="MO", state_fips="29"
)


def add(conn, *rows):
    """Insert made-up officials rows."""
    for row in rows:
        conn.execute(UPSERT_SQL, row)


def add_terms(conn, bioguide_id, *terms):
    """Store an official's terms, oldest first, each a (chamber, starts_on, ends_on) tuple.

    The officials loader stores every sitting member's terms, and their pay
    is worked out from them. A House term is for Illinois's 13th district.
    """
    for position, (chamber, starts_on, ends_on) in enumerate(terms):
        district = 13 if chamber == "house" else None
        conn.execute(
            "INSERT INTO official_terms (bioguide_id, position, chamber, state,"
            " district, party, starts_on, ends_on) VALUES"
            " (%s, %s, %s, 'IL', %s, 'Democrat', %s, %s)",
            [bioguide_id, position, chamber, district, starts_on, ends_on],
        )


def add_roles(conn, bioguide_id, *roles):
    """Store an official's leadership roles, each a (title, starts_on, ends_on) tuple.

    ends_on is None for a role they still hold.
    """
    for position, (title, starts_on, ends_on) in enumerate(roles):
        conn.execute(
            "INSERT INTO official_leadership_roles"
            " (bioguide_id, position, title, starts_on, ends_on)"
            " VALUES (%s, %s, %s, %s, %s)",
            [bioguide_id, position, title, starts_on, ends_on],
        )


def names(officials):
    """Return just the names, in the order the lookup gave them."""
    return [o["name"] for o in officials]


def add_state_office(
    conn,
    slug,
    title,
    category="statewide",
    district_chamber=None,
    state_fips="17",
    ballot="party-nominated",
    selection="contested",
    term_years=4,
    source_urls=("https://example.gov/office",),
) -> int:
    """Store a made-up state office and return its id."""
    return conn.execute(
        """
        INSERT INTO state_offices
            (state_fips, slug, title, category, seats, district_chamber,
             ballot, selection, term_years, holders_from, source_urls, source)
        VALUES (%s, %s, %s, %s, 1, %s, %s, %s, %s, 'curated', %s, 'test')
        RETURNING id
        """,
        [
            state_fips,
            slug,
            title,
            category,
            district_chamber,
            ballot,
            selection,
            term_years,
            list(source_urls),
        ],
    ).fetchone()[0]


# The holder fields a test may set, beyond the name and party.
STATE_OFFICIAL_FIELDS = (
    "district_codes",
    "seat_label",
    "took_office_on",
    "terms",
    "next_election",
    "next_election_kind",
    "phone",
    "office_address",
    "email",
    "website",
    "contact_form",
    "source_urls",
)


def add_state_official(conn, office_id, name, party="Democrat", **fields) -> str:
    """Store a made-up holder of a state office and return their person_id.

    terms is a list of (began_on, ends_on) pairs, either None for an open
    end; left out, the holder is serving with dates unknown. person_id can be
    given, to seat one person in two offices.
    """
    unknown = set(fields) - set(STATE_OFFICIAL_FIELDS) - {"person_id"}
    assert not unknown, f"no such holder field: {unknown}"
    terms = fields.pop("terms", None) or [(None, None)]
    row = dict.fromkeys(STATE_OFFICIAL_FIELDS) | {
        "source_urls": ["https://example.gov/person"],
        "person_id": None,
    }
    row |= fields | {"office_id": office_id, "name": name, "party": party}
    row["terms"] = Multirange([Range(began, ends, "[)") for began, ends in terms])
    return str(
        conn.execute(
            """
            INSERT INTO state_officials
                (person_id, office_id, district_codes, seat_label, name, party,
                 took_office_on, terms, next_election, next_election_kind,
                 phone, office_address, email, website, contact_form,
                 source, source_urls)
            VALUES (coalesce(%(person_id)s, gen_random_uuid()), %(office_id)s,
                    %(district_codes)s, %(seat_label)s, %(name)s, %(party)s,
                    %(took_office_on)s, %(terms)s, %(next_election)s,
                    %(next_election_kind)s,
                    %(phone)s, %(office_address)s, %(email)s, %(website)s,
                    %(contact_form)s, 'curated', %(source_urls)s)
            RETURNING person_id
            """,
            row,
        ).fetchone()[0]
    )


def add_state_contact(conn, office_id, person_id=None, **fields) -> None:
    """Store an official contact for an office's holder, or for one person in it."""
    row = {"email": None, "phone": None, "website": None, "contact_form": None}
    row |= fields | {"office_id": office_id, "person_id": person_id}
    conn.execute(
        """
        INSERT INTO state_contacts
            (office_id, person_id, email, phone, website, contact_form,
             source_urls, source)
        VALUES (%(office_id)s, %(person_id)s, %(email)s, %(phone)s, %(website)s,
                %(contact_form)s, ARRAY['https://example.gov/contact-page'], 'test')
        """,
        row,
    )


def add_state_notice(conn, office_id, checked_on, **fields) -> None:
    """Store a notice that contacts are out of date: a person's, a seat's or the office's."""
    row = {
        "person_id": None,
        "district_codes": None,
        "seat_label": None,
        "about": "contact",
        "recheck_by": checked_on + timedelta(days=30),
    }
    row |= fields | {"office_id": office_id, "checked_on": checked_on}
    conn.execute(
        """
        INSERT INTO state_notices
            (office_id, person_id, district_codes, seat_label, about,
             checked_on, recheck_by, source_urls, source)
        VALUES (%(office_id)s, %(person_id)s, %(district_codes)s, %(seat_label)s,
                %(about)s, %(checked_on)s, %(recheck_by)s,
                ARRAY['https://roster.example.gov/members'], 'test')
        """,
        row,
    )


def add_action_link(conn, office_id, label, url, position=0) -> None:
    """Store an official page where a resident can act on a state office."""
    conn.execute(
        "INSERT INTO state_action_links (office_id, position, label, url)"
        " VALUES (%s, %s, %s, %s)",
        [office_id, position, label, url],
    )


def add_illinois_state_officials(conn) -> None:
    """Store a made-up senator and representative for the Capitol, and a governor."""
    senate = add_state_office(
        conn, "state-senate", "State Senator", "legislature", "upper"
    )
    house = add_state_office(
        conn, "state-house", "State Representative", "legislature", "lower"
    )
    governor = add_state_office(conn, "governor", "Governor")
    add_state_official(conn, senate, "Frankie Senator", district_codes=["048"])
    add_state_official(conn, house, "Gale Rep", "Republican", district_codes=["096"])
    add_state_official(conn, governor, "Harper Governor")


MEMBERS = [
    {
        "bioguide_id": "T000001",
        "lis_id": "S900",
        "name": "Pat Example",
        "source": "legislators-current",
    },
    {
        "bioguide_id": "T000002",
        "lis_id": "S901",
        "name": "Sam Sample",
        "source": "legislators-current",
    },
]


def add_members(conn) -> None:
    """Insert the two made-up members the sample votes refer to."""
    for member in MEMBERS:
        conn.execute(UPSERT_MEMBER_SQL, member)


def add_vote(
    conn,
    roll_number,
    day,
    positions,
    question="On Passage",
    chamber="house",
    title="Example Act",
    issue="H R 9999",
    session=2,
    parties=None,
):
    """Store a made-up vote held at noon UTC on the given day of January 2026.

    positions maps a bioguide ID to how that member voted, such as
    {"T000001": "Yea"}, and parties maps a bioguide ID to the member's party,
    which is "I" for anyone not named. The vote's category is worked out from
    its question, and its bill from its issue, exactly as the loader does it.
    """
    vote = {
        "chamber": chamber,
        "congress": 119,
        "session": session,
        "roll_number": roll_number,
        "voted_at": datetime(2026, 1, day, 12, 0, tzinfo=UTC),
        "question": question,
        "vote_type": None,
        "issue": issue,
        "title": title,
        "result": "Passed",
        "source_url": f"https://example.test/{chamber}/{roll_number}",
    }
    rows = [
        {
            "bioguide_id": b,
            "position": p,
            "party": (parties or {}).get(b, "I"),
            "state": "IL",
        }
        for b, p in positions.items()
    ]
    save(conn, vote, rows)


def summary(version_code, action_on, action_desc, text) -> dict:
    """Build a made-up bill_summaries row, minus its bill_id."""
    return {
        "version_code": version_code,
        "action_on": action_on,
        "action_desc": action_desc,
        "summary_text": text,
        "summary_html_source": f"<p>{text}</p>",
        "source_updated_at": datetime(2026, 1, 1, tzinfo=UTC),
    }


def add_bill(
    conn,
    bill_number=9999,
    summaries=(),
    policy_area="Energy",
    title="Example Act",
    bill_type="hr",
    actions=None,
) -> None:
    """Store a made-up bill of the 119th Congress, sponsored by Pat Example.

    It is a House bill unless another type is given. The default number is
    the bill the made-up votes name ('H R 9999'). actions are rows built
    with action(); with none given, the bill has the one every real bill
    has, its introduction. Pass an empty list for a bill with no actions,
    like a number reserved for the Speaker.
    """
    if actions is None:
        actions = [introduced(bill_type)]
    bill = {
        "congress": 119,
        "bill_type": bill_type,
        "bill_number": bill_number,
        "title": title,
        "policy_area": policy_area,
        "sponsor_bioguide_id": "T000001",
        "introduced_on": date(2025, 1, 15),
        "latest_action_on": date(2025, 5, 9),
        "latest_action": "Became Public Law.",
        "source_url": f"https://example.test/bill/{bill_number}",
        "source_updated_at": datetime(2026, 1, 1, tzinfo=UTC),
    }
    save_bill(conn, bill, list(summaries), list(actions))


def add_titles(conn, bill_number, titles):
    """Store a made-up bill's other titles, as (title, kind) pairs."""
    for title, kind in titles:
        conn.execute(
            "INSERT INTO bill_titles (bill_id, title, kind)"
            " SELECT id, %s, %s FROM bills WHERE bill_number = %s",
            [title, kind, bill_number],
        )


def introduced(bill_type="hr"):
    """Build the action a bill gets when it is introduced, as Congress.gov lists it."""
    chamber = "Senate" if bill_type.startswith("s") else "House"
    return action(
        0, date(2025, 1, 15), f"Introduced in {chamber}", action_type="IntroReferral"
    )


def action(
    position,
    acted_on,
    text,
    source="Library of Congress",
    code=None,
    action_type="Floor",
):
    """Build a made-up bill_actions row, without its bill_id.

    action_type is Congress.gov's kind of step, such as 'Floor' or 'BecameLaw'.
    """
    return {
        "position": position,
        "acted_on": acted_on,
        "acted_at": None,
        "action_code": code,
        "action_type": action_type,
        "source": source,
        "action_text": text,
    }


# Generated summaries are written in order, a minute apart, from this moment.
FIRST_WRITTEN = datetime(2026, 10, 18, 12, 0, tzinfo=UTC)


def add_generated(
    conn,
    text,
    status="approved",
    *,
    bill_number=9999,
    version_code="00",
    prompt_version="prompt-1",
    revised_from=None,
    minute=0,
) -> int:
    """Store a made-up generated summary of a stored bill and return its id.

    It is written `minute` minutes after FIRST_WRITTEN, so a test can say
    which came first. Anything but a draft is reviewed at the same moment.
    """
    written = FIRST_WRITTEN + timedelta(minutes=minute)
    row = conn.execute(
        """
        INSERT INTO generated_summaries (
            bill_id, source, source_version_code, plain_summary, impact, model,
            prompt_version, status, reviewed_at, input_tokens, output_tokens,
            cost_usd, generated_at, revised_from
        )
        SELECT id, 'crs_summary', %(version_code)s, %(text)s, %(impact)s,
               'claude-test', %(prompt_version)s, %(status)s, %(reviewed_at)s,
               100, 50, 0.001, %(written)s, %(revised_from)s
        FROM bills
        WHERE bill_number = %(bill_number)s
        RETURNING id
        """,
        {
            "version_code": version_code,
            "text": text,
            "impact": f"How {text} does you.",
            "prompt_version": prompt_version,
            "status": status,
            "reviewed_at": None if status == "draft" else written,
            "written": written,
            "revised_from": revised_from,
            "bill_number": bill_number,
        },
    )
    return row.fetchone()[0]


# The smallest thing the loader accepts as a JPEG: its three opening bytes.
JPEG = b"\xff\xd8\xff" + b"made-up photo"


def add_photo(conn, bioguide_id, image=JPEG, attribution=None) -> None:
    """Store a made-up photo. The member must already be in the members table."""
    source = "congress.gov" if attribution else "unitedstates"
    url = f"https://example.test/{bioguide_id}.jpg"
    conn.execute(
        UPSERT_PHOTO_SQL, to_photo_row(bioguide_id, image, source, url, attribution)
    )


def last_run(conn) -> dict:
    """Return the newest ingestion_runs row as a dict."""
    columns = "job, source, status, rows_loaded, error, finished_at"
    row = conn.execute(
        f"SELECT {columns} FROM ingestion_runs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return dict(zip(columns.split(", "), row, strict=True))
