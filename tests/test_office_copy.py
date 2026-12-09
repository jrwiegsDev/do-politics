"""Tests for the office copy job. A fake client stands in for Claude, so no test
sends a request or spends anything."""

import hashlib
import json
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import psycopg
import pytest
from helpers import add_state_office, add_state_official

from ingest import office_copy, prompt
from ingest.office_copy import (
    GAP,
    MAX_SOURCE_CHARS,
    WHOLE_PAGE_CHARS,
    OverBudget,
    collect,
    custom_id,
    excerpt,
    find_offices,
    members_lines,
    naming,
    offices_to_write,
    request_params,
    review,
    revise,
    rewrite_params,
    rewrites_due,
    sample,
    search_terms,
    source_text,
    submit,
    user_message,
)
from ingest.office_prompt import (
    OFFICE_RULES_HEADING,
    PROMPT_VERSION,
    REDRAFT_SYSTEM_PROMPT,
    RETRY_SYSTEM_PROMPT,
    REVISION_PROMPT_VERSION,
    REVISION_SYSTEM_PROMPT,
    SYSTEM_PROMPT,
    system_prompt,
)

OPUS = "claude-opus-5-5"
SONNET = "claude-sonnet-5-5"
URL = "https://example.gov/comptroller"
DUTIES = "The Comptroller pays the state's bills and keeps its books. " * 3


def office(slug="comptroller", title="Comptroller") -> dict:
    return {"slug": slug, "title": title}


def answer(
    stop_reason="end_turn", what=(" It pays the bills. ",), how=("You get paid.",)
):
    """Build a made-up answer from Claude, with a thinking block before the text.

    Each part is a list of sentences, as the output format asks.
    """
    text = json.dumps({"what_it_does": list(what), "how_it_reaches_you": list(how)})
    return SimpleNamespace(
        stop_reason=stop_reason,
        model=OPUS,
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=text),
        ],
        usage=SimpleNamespace(
            input_tokens=1000,
            output_tokens=500,
            cache_creation_input_tokens=None,
            cache_read_input_tokens=None,
        ),
    )


class FakeBatches:
    """Stands in for client.messages.batches."""

    def __init__(self, status="ended", results=()):
        self.status = status
        self.results_to_return = list(results)
        self.created = []

    def create(self, requests):
        self.created.append(requests)
        return SimpleNamespace(id="msgbatch_test")

    def retrieve(self, batch_id):
        return SimpleNamespace(processing_status=self.status)

    def results(self, batch_id):
        return iter(self.results_to_return)


class FakeMessages:
    """Stands in for client.messages: counts every request as the same size."""

    def __init__(self, answers=(), tokens=1000, batches=None):
        self.answers = list(answers)
        self.tokens = tokens
        self.sent = []
        self.batches = batches or FakeBatches()

    def count_tokens(self, **params):
        return SimpleNamespace(input_tokens=self.tokens)

    def create(self, **params):
        self.sent.append(params)
        return self.answers.pop(0)


def fake_client(**kwargs):
    return SimpleNamespace(messages=FakeMessages(**kwargs))


def add_page(conn, url=URL, text=DUTIES, status="ok") -> None:
    sha = hashlib.sha256(text.encode()).hexdigest() if status == "ok" else None
    conn.execute(
        """
        INSERT INTO state_source_pages (url, status, text, sha256)
        VALUES (%s, %s, %s, %s)
        ON CONFLICT (url) DO UPDATE SET status = EXCLUDED.status,
            text = EXCLUDED.text, sha256 = EXCLUDED.sha256
        """,
        [url, status, text if status == "ok" else None, sha],
    )


def add_comptroller(conn, text=DUTIES) -> int:
    office_id = add_state_office(conn, "comptroller", "Comptroller", source_urls=[URL])
    add_page(conn, text=text)
    return office_id


def add_copy(conn, office_id, sources_hash, prompt_version, model=OPUS, status="draft"):
    conn.execute(
        """
        INSERT INTO state_office_copy (
            office_id, sources_hash, source_urls, what_it_does, how_it_reaches_you,
            model, prompt_version, status, reviewed_at, input_tokens,
            output_tokens, cost_usd)
        VALUES (%s, %s, %s, 'Does.', 'Reaches.', %s, %s, %s,
                CASE WHEN %s = 'draft' THEN NULL ELSE now() END, 1, 1, 0)
        """,
        [office_id, sources_hash, [URL], model, prompt_version, status, status],
    )


# Which words name an office


def test_search_terms_include_the_title_its_slug_and_what_the_title_is_of():
    terms = search_terms(
        office("land-commissioner", "Commissioner of the General Land Office")
    )

    assert "Commissioner of the General Land Office" in terms
    assert "General Land Office" in terms
    assert "land commissioner" in terms


def test_secretary_of_state_never_searches_for_state_alone():
    assert "State" not in search_terms(
        office("secretary-of-state", "Secretary of State")
    )


def test_a_chamber_is_found_by_the_words_constitutions_use():
    terms = search_terms(office("state-house", "State Representative"))

    assert "House of Representatives" in terms
    assert "Assembly" in terms


def test_the_words_of_a_term_may_be_joined_by_a_hyphen():
    # Connecticut's constitution writes "lieutenant-governor".
    pattern = naming(office("lieutenant-governor", "Lieutenant Governor"))

    assert pattern.search("The lieutenant-governor shall preside")
    assert not pattern.search("The governor shall")


# Cutting a long page down


def numbered(count: int, naming_lines=()) -> str:
    return "\n".join(
        f"line {n} names the Comptroller" if n in naming_lines else f"line {n}"
        for n in range(count)
    )


def test_an_excerpt_keeps_each_naming_line_with_the_lines_around_it():
    text = excerpt(numbered(30, {15}), naming(office()))
    lines = text.splitlines()

    assert lines[0] == GAP and lines[-1] == GAP
    assert lines[1:-1] == [
        "line 13",
        "line 14",
        "line 15 names the Comptroller",
        *(f"line {n}" for n in range(16, 22)),
    ]


def test_windows_that_overlap_are_joined_and_no_line_appears_twice():
    text = excerpt(numbered(30, {10, 13}), naming(office()))

    assert text.count(GAP) == 2  # before and after, none between
    assert text.count("line 12") == 1


def test_a_page_that_never_names_the_office_has_no_excerpt():
    assert excerpt(numbered(30), naming(office())) == ""


def test_short_pages_go_in_whole_and_pages_keep_the_order_they_are_cited_in():
    long_page = numbered(2000, {1000})
    pages = [("https://example.gov/long", long_page), (URL, DUTIES)]

    text, used = source_text(office(), pages)

    assert used == ["https://example.gov/long", URL]
    assert text.index("https://example.gov/long") < text.index(URL)
    assert DUTIES.strip() in text
    assert "line 1000 names the Comptroller" in text
    assert "line 1\n" not in text


def test_a_short_page_cited_last_still_fits_when_long_pages_fill_the_cap():
    every_line = numbered(3000, set(range(3000)))
    pages = [("https://example.gov/long", every_line), (URL, DUTIES)]

    text, used = source_text(office(), pages)

    assert used == ["https://example.gov/long", URL]
    assert DUTIES.strip() in text
    assert len(text) <= MAX_SOURCE_CHARS


def test_a_long_page_that_never_names_the_office_is_left_out():
    pages = [(URL, DUTIES), ("https://example.gov/long", numbered(2000))]

    _, used = source_text(office(), pages)

    assert used == [URL]


def test_an_office_never_gets_more_than_the_cap():
    every_line = numbered(3000, set(range(3000)))
    pages = [(f"https://example.gov/{n}", every_line) for n in range(5)]
    assert len(every_line) > WHOLE_PAGE_CHARS

    text, used = source_text(office(), pages)

    assert len(text) <= MAX_SOURCE_CHARS
    assert used and text.rstrip().endswith("</source>")


# The instructions


def test_the_office_prompt_holds_the_office_rules_and_not_the_bill_rules():
    assert OFFICE_RULES_HEADING in SYSTEM_PROMPT
    assert prompt.WRITING_RULES_HEADING not in SYSTEM_PROMPT


def test_editing_the_office_rules_changes_only_the_office_prompt():
    policy = prompt.POLICY_FILE.read_text()
    edited = policy.replace(
        OFFICE_RULES_HEADING, f"{OFFICE_RULES_HEADING}\n\n- A new rule."
    )

    assert system_prompt(edited) != system_prompt(policy)
    assert prompt.system_prompt(edited) == prompt.system_prompt(policy)


def test_a_policy_without_the_office_heading_fails():
    with pytest.raises(ValueError, match="How we write about an office"):
        system_prompt("# Editorial policy\n\n## How we write about a bill\n")


# Which offices are due


def test_an_office_with_a_readable_page_is_due_with_its_words_and_hash(conn):
    office_id = add_comptroller(conn)

    [due] = offices_to_write(conn, OPUS)

    assert due["office_id"] == office_id
    assert due["used_urls"] == [URL]
    assert DUTIES.strip() in due["source_text"]
    assert (
        due["sources_hash"] == hashlib.sha256(due["source_text"].encode()).hexdigest()
    )


def test_an_office_with_no_readable_page_is_named_and_left_out(conn, capsys):
    add_state_office(conn, "comptroller", "Comptroller", source_urls=[URL])
    add_page(conn, status="failed")

    assert offices_to_write(conn, OPUS) == []
    assert "IL/comptroller" in capsys.readouterr().out


def test_an_office_written_from_the_same_words_is_not_due_again(conn):
    office_id = add_comptroller(conn)
    [due] = offices_to_write(conn, OPUS)
    add_copy(conn, office_id, due["sources_hash"], PROMPT_VERSION)

    assert offices_to_write(conn, OPUS) == []
    assert len(offices_to_write(conn, SONNET)) == 1


def test_new_words_make_an_office_due_again(conn):
    office_id = add_comptroller(conn)
    [due] = offices_to_write(conn, OPUS)
    add_copy(conn, office_id, due["sources_hash"], PROMPT_VERSION)

    add_page(conn, text=DUTIES + "It also audits every agency.")

    assert len(offices_to_write(conn, OPUS)) == 1


def test_an_approved_office_is_done_unless_named(conn):
    office_id = add_comptroller(conn)
    [due] = offices_to_write(conn, OPUS)
    add_copy(conn, office_id, due["sources_hash"], "oldprompt", status="approved")

    assert offices_to_write(conn, OPUS) == []
    assert len(offices_to_write(conn, OPUS, offices=["IL/comptroller"])) == 1


def test_an_approved_office_whose_words_changed_keeps_its_text_and_is_named(
    conn, capsys
):
    office_id = add_comptroller(conn)
    [due] = offices_to_write(conn, OPUS)
    add_copy(conn, office_id, due["sources_hash"], PROMPT_VERSION, status="approved")
    add_page(conn, text=DUTIES + "It also audits every agency.")

    assert offices_to_write(conn, OPUS) == []
    assert "changed since approval" in capsys.readouterr().out
    assert len(offices_to_write(conn, OPUS, offices=["IL/comptroller"])) == 1


def test_an_office_approved_for_its_words_is_not_named_as_changed(conn, capsys):
    office_id = add_comptroller(conn)
    [due] = offices_to_write(conn, OPUS)
    add_copy(conn, office_id, due["sources_hash"], "oldprompt", status="approved")

    offices_to_write(conn, OPUS)

    assert "changed since approval" not in capsys.readouterr().out


def test_courts_commissions_and_boards_are_all_written(conn):
    add_state_office(
        conn,
        "supreme-court",
        "Justice of the Supreme Court",
        category="court",
        source_urls=[URL],
    )
    add_state_office(
        conn,
        "board-of-education",
        "Board Member",
        category="board",
        source_urls=[URL],
    )
    add_page(conn, text="The Supreme Court decides appeals. " * 5)

    assert [office["slug"] for office in offices_to_write(conn, OPUS)] == [
        "board-of-education",
        "supreme-court",
    ]


# The request


def test_the_message_gives_the_state_the_title_how_it_is_filled_and_the_sources(conn):
    add_comptroller(conn)
    [due] = offices_to_write(conn, OPUS)

    message = user_message(due)

    assert message.startswith(
        "State: Illinois\nOffice: Comptroller\nElected statewide, for 4-year terms\n\n"
    )
    assert f'<source url="{URL}">' in message


# How many members an office has


def size(total, holders=None, districts=None, uneven=False) -> dict:
    holders = total if holders is None else holders
    return {
        "seats_total": total,
        "holders": holders,
        "districts": districts,
        "uneven": uneven,
    }


def test_members_elected_evenly_by_district_add_up_and_each_share_is_counted():
    assert members_lines(size(60, districts=30)) == (
        "Members: 60, two from each of 30 districts\n"
        "Of all 60 members: a majority is 31, three-fifths is 36, two-thirds is 40,"
        " three-fourths is 45\n"
    )


def test_a_share_is_the_fewest_members_that_make_it():
    lines = members_lines(size(65, districts=65))

    assert "one from each of 65 districts" in lines
    assert (
        "a majority is 33, three-fifths is 39, two-thirds is 44, three-fourths is 49"
        in lines
    )


def test_districts_of_different_sizes_are_not_counted():
    lines = members_lines(size(141, districts=71, uneven=True))

    assert lines.startswith("Members: 141, from districts that elect different numbers")
    assert "71 districts" not in lines


def test_a_body_elected_statewide_gives_only_its_size():
    assert members_lines(size(7)).startswith(
        "Members: 7\nOf all 7 members: a majority is 4,"
    )


@pytest.mark.parametrize(
    ("total", "holders"),
    [
        (1, 1),  # one holder: nothing to count
        (8, 9),  # more holders than seats: a seat the count misses
        (7, 3),  # more empty seats than vacancies explain
        (None, 0),
    ],
)
def test_no_count_is_given_when_it_is_in_doubt(total, holders):
    assert members_lines(size(total, holders)) == ""


def test_a_few_vacancies_still_trust_the_count():
    assert members_lines(size(400, holders=382, uneven=True)).startswith("Members: 400")
    assert members_lines(size(60, holders=58, districts=30)).startswith("Members: 60")


# The test database holds Illinois's real legislative maps, so these tests
# draw their own.
MAP = "test-map"


def add_district(conn, chamber, code, effective_to=None, level="state"):
    conn.execute(
        """
        INSERT INTO districts
            (level, chamber, state_fips, code, geoid, name, effective_from,
             effective_to, source, boundary)
        VALUES (%s, %s, '17', %s, %s, %s, '2020-01-01', %s, 'test',
                ST_Multi(ST_MakeEnvelope(-89, 38, -88, 39, 4269)))
        """,
        [level, chamber, code, f"17{code}", f"District {code}", effective_to],
    )


def add_district_name(conn, chamber, name, codes, seat_label=None, note=None):
    conn.execute(
        """
        INSERT INTO state_district_names
            (state_fips, chamber, name, codes, seat_label, note, source)
        VALUES ('17', %s, %s, %s, %s, %s, 'test')
        """,
        [chamber, name, codes, seat_label, note],
    )


def house(conn, seats=1, seats_by_district="{}") -> int:
    office_id = add_state_office(
        conn, "state-house", "State Representative", "legislature", MAP
    )
    conn.execute(
        "UPDATE state_offices SET seats = %s, seats_by_district = %s WHERE id = %s",
        [seats, seats_by_district, office_id],
    )
    return office_id


def found(conn) -> dict:
    [office] = find_offices(conn, offices=["IL/state-house"])
    return office


def test_seats_are_counted_over_the_districts_in_force_today(conn):
    house(conn, seats=2)
    for code in ("001", "002", "003"):
        add_district(conn, MAP, code)
    add_district(conn, MAP, "004", effective_to="2021-01-01")

    office = found(conn)

    assert (office["seats_total"], office["districts"]) == (6, 3)


def test_named_districts_that_cover_the_map_count_the_seats(conn):
    # New Hampshire: an overlapping district the map doesn't draw adds seats.
    house(conn, seats_by_district='{"Floterial 1": 3}')
    add_district(conn, MAP, "001")
    add_district(conn, MAP, "002")
    add_district_name(conn, MAP, "District 1", ["001"])
    add_district_name(conn, MAP, "District 2", ["002"])
    add_district_name(conn, MAP, "Floterial 1", ["001", "002"])

    office = found(conn)

    assert (office["seats_total"], office["districts"]) == (5, 3)


def test_a_named_seat_is_one_seat_in_the_district_its_code_names(conn):
    # Idaho: "1A" and "1B" are the two seats of District 1.
    house(conn, seats=2)
    add_district(conn, MAP, "001")
    add_district_name(conn, MAP, "1A", ["001"], seat_label="Seat A")
    add_district_name(conn, MAP, "1B", ["001"], seat_label="Seat B")

    office = found(conn)

    assert (office["seats_total"], office["districts"]) == (2, 1)


def test_names_without_a_district_leave_the_map_to_count(conn):
    # Maine: two nonvoting tribal seats are named, every other district isn't.
    house(conn)
    for code in ("001", "002", "003"):
        add_district(conn, MAP, code)
    add_district_name(conn, MAP, "Tribe", [], note="Nonvoting, not on the map.")

    assert found(conn)["seats_total"] == 3


def test_seats_by_district_match_a_map_code_with_leading_zeros(conn):
    # Maryland: the map says "01A", the seats say "1A".
    house(conn, seats=3, seats_by_district='{"1A": 1}')
    add_district(conn, MAP, "01A")
    add_district(conn, MAP, "002")

    assert found(conn)["seats_total"] == 4


def test_only_holders_serving_today_are_counted(conn):
    office_id = house(conn)
    add_district(conn, MAP, "001")
    add_state_official(conn, office_id, "Serving")
    add_state_official(
        conn, office_id, "Gone", terms=[(date(2001, 1, 1), date(2003, 1, 1))]
    )

    assert found(conn)["holders"] == 1


def test_the_message_gives_the_members_before_the_sources(conn):
    office_id = house(conn)
    conn.execute(
        "UPDATE state_offices SET source_urls = %s WHERE id = %s", [[URL], office_id]
    )
    add_page(conn, text="The House of Representatives passes bills. " * 5)
    add_district(conn, MAP, "001")
    add_district(conn, MAP, "002")
    add_state_official(conn, office_id, "First")
    add_state_official(conn, office_id, "Second")
    [due] = offices_to_write(conn, OPUS, offices=["IL/state-house"])

    message = user_message(due)

    assert message.startswith(
        "State: Illinois\nOffice: State Representative\n"
        "Elected by district, for 4-year terms\n"
        "Members: 2, one from each of 2 districts\n"
    )
    assert message.index("Of all 2 members") < message.index("<source")


def test_the_request_uses_the_office_prompt_and_asks_for_the_two_parts(conn):
    add_comptroller(conn)
    [due] = offices_to_write(conn, OPUS)

    params = request_params(due, OPUS)

    assert params["system"] == SYSTEM_PROMPT
    schema = params["output_config"]["format"]["schema"]
    assert schema["required"] == ["what_it_does", "how_it_reaches_you"]
    for part in schema["required"]:
        assert schema["properties"][part]["type"] == "array"


# Sending and storing


def stored(conn) -> list[tuple]:
    return conn.execute(
        """
        SELECT what_it_does, how_it_reaches_you, prompt_version, source_urls,
               status, cost_usd
        FROM state_office_copy
        """
    ).fetchall()


def test_sample_stores_each_answer_as_a_draft(committing_conn):
    add_comptroller(committing_conn)
    committing_conn.commit()
    offices = offices_to_write(committing_conn, OPUS)
    client = fake_client(answers=[answer()])

    spent = sample(committing_conn, client, offices, OPUS, budget=1)

    # 1,000 tokens in at $4 and 500 out at $20 per million.
    assert spent == Decimal("0.014")
    assert stored(committing_conn) == [
        ("It pays the bills.", "You get paid.", PROMPT_VERSION, [URL], "draft", spent)
    ]


def statuses(conn) -> list[tuple]:
    return conn.execute(
        "SELECT id, office_id, status FROM state_office_copy ORDER BY id"
    ).fetchall()


def ready_office(conn, office_id) -> dict:
    return {"office_id": office_id, "sources_hash": "newhash", "used_urls": [URL]}


def test_a_new_draft_supersedes_the_older_drafts_no_one_reviewed(conn):
    office_id = add_comptroller(conn)
    other = add_state_office(conn, "treasurer", "Treasurer")
    add_copy(conn, office_id, "hash1", "oldprompt")
    add_copy(conn, office_id, "hash2", "oldprompt", status="approved")
    add_copy(conn, office_id, "hash3", "oldprompt", status="rejected")
    add_copy(conn, other, "hash1", "oldprompt")

    assert office_copy.store(
        conn, ready_office(conn, office_id), PROMPT_VERSION, answer(), Decimal(0)
    )

    assert [status for _, _, status in statuses(conn)] == [
        "superseded",
        "approved",
        "rejected",
        "draft",  # another office's draft
        "draft",  # the new one
    ]


def test_a_rewrite_leaves_the_other_drafts_alone(conn):
    office_id = add_comptroller(conn)
    add_copy(conn, office_id, "hash1", "oldprompt", status="approved")
    add_copy(conn, office_id, "hash2", "oldprompt")
    [approved_id, draft_id] = [row[0] for row in statuses(conn)]

    office_copy.store(
        conn,
        ready_office(conn, office_id),
        REVISION_PROMPT_VERSION,
        answer(),
        Decimal(0),
        revised_from=approved_id,
    )

    assert (draft_id, office_id, "draft") in statuses(conn)


def test_an_answer_already_stored_supersedes_nothing(conn):
    office_id = add_comptroller(conn)
    add_copy(conn, office_id, "newhash", PROMPT_VERSION)
    add_copy(conn, office_id, "hash1", "oldprompt")

    assert not office_copy.store(
        conn, ready_office(conn, office_id), PROMPT_VERSION, answer(), Decimal(0)
    )
    assert [status for _, _, status in statuses(conn)] == ["draft", "draft"]


def test_a_superseded_row_is_never_reviewed(conn):
    office_id = add_comptroller(conn)
    add_copy(conn, office_id, "hash1", "oldprompt")
    conn.execute("UPDATE state_office_copy SET status = 'superseded'")

    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute("UPDATE state_office_copy SET reviewed_at = now()")


def test_review_shows_one_draft_per_office_once_one_is_superseded(conn, capsys):
    office_id = add_comptroller(conn)
    add_copy(conn, office_id, "hash1", "oldprompt")
    office_copy.store(
        conn, ready_office(conn, office_id), PROMPT_VERSION, answer(), Decimal(0)
    )

    review(conn, ask=scripted("s"))

    assert "[1 of 1]" in capsys.readouterr().out


def test_an_answer_cut_short_is_not_stored(committing_conn):
    add_comptroller(committing_conn)
    committing_conn.commit()
    offices = offices_to_write(committing_conn, OPUS)

    sample(
        committing_conn, fake_client(answers=[answer("max_tokens")]), offices, OPUS, 1
    )

    assert stored(committing_conn) == []


def test_the_sentences_of_each_part_are_stored_as_one_text(committing_conn):
    add_comptroller(committing_conn)
    committing_conn.commit()
    offices = offices_to_write(committing_conn, OPUS)
    reply = answer(what=["It pays the bills. ", " It keeps the books."])

    sample(committing_conn, fake_client(answers=[reply]), offices, OPUS, 1)

    [(what, *_)] = stored(committing_conn)
    assert what == "It pays the bills. It keeps the books."


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("It pays bills. It keeps books! Does it audit? Yes.", 4),
        ("Art. IV of the constitution sets it up. It pays bills.", 2),
        ("It reports to the U.S. Senate and to Sec. 5 boards.", 1),
        ("Its office is in St. Louis. It pays bills.", 2),
        ('It is called the "fiscal officer." It pays bills.', 2),
        ("It repealed the rule in 2011. 40 members must agree.", 2),
        ("It pays $1.5 billion in bills a year.", 1),
        ("", 0),
    ],
)
def test_sentences_are_counted_past_abbreviations_and_initials(text, count):
    assert len(office_copy.split_sentences(text)) == count


def long_part(sentences=3, words_each=10) -> str:
    """Return sentences of words_each words: "Word word ... end." """
    sentence = " ".join(["Word"] + ["word"] * (words_each - 2) + ["end."])
    return " ".join([sentence] * sentences)


def test_an_answer_within_the_limits_has_no_problems():
    # 110 words: the prompt asks for 100, and the check allows ten more.
    texts = {
        "what_it_does": long_part(2, 37) + " " + long_part(1, 36),
        "how_it_reaches_you": "You get paid.",
    }
    assert office_copy.answer_problems(texts) == []


def test_the_prompt_still_asks_for_100_words():
    assert "at most 100 words in each part" in " ".join(SYSTEM_PROMPT.split())


def test_too_many_sentences_too_many_words_and_semicolons_are_problems():
    texts = {
        "what_it_does": long_part(4),
        "how_it_reaches_you": long_part(3, 37) + " You pay; it counts.",
    }

    assert office_copy.answer_problems(texts) == [
        "What this office does has 4 sentences, over 3",
        "How this reaches you has 4 sentences, over 3",
        "How this reaches you has 115 words, over 110",
        "How this reaches you has a semicolon",
    ]


def test_a_revision_may_be_as_long_as_the_approved_text_but_no_longer():
    approved = {"what_it_does": long_part(4), "how_it_reaches_you": "A; b."}
    same = {"what_it_does": long_part(4), "how_it_reaches_you": "A; c."}
    longer = {"what_it_does": long_part(5), "how_it_reaches_you": "A; c."}

    assert office_copy.answer_problems(same, revising=approved) == []
    assert office_copy.answer_problems(longer, revising=approved) == [
        "What this office does has 5 sentences, over 4"
    ]


def test_an_answer_over_the_limits_is_shown_but_not_stored(committing_conn, capsys):
    add_comptroller(committing_conn)
    committing_conn.commit()
    offices = offices_to_write(committing_conn, OPUS)
    reply = answer(what=["One.", "Two.", "Three.", "Four."])

    sample(committing_conn, fake_client(answers=[reply]), offices, OPUS, 1)

    assert stored(committing_conn) == []
    out = capsys.readouterr().out
    assert "Not stored: What this office does has 4 sentences, over 3." in out
    assert "One. Two. Three. Four." in out
    # Nothing was stored, so the next run writes the office again.
    assert len(offices_to_write(committing_conn, OPUS)) == 1


def test_collect_names_an_answer_over_the_limits_and_stores_nothing(
    committing_conn, capsys
):
    add_comptroller(committing_conn)
    committing_conn.commit()
    [due] = offices_to_write(committing_conn, OPUS)
    reply = answer(how=["You pay; it counts."])
    client = fake_client(batches=FakeBatches(results=[batch_result(due, reply)]))

    collect(committing_conn, client, "msgbatch_test")

    assert stored(committing_conn) == []
    assert "not stored, How this reaches you has a semicolon" in capsys.readouterr().out


def test_nothing_is_sent_over_budget(conn):
    add_comptroller(conn)
    offices = offices_to_write(conn, OPUS)
    client = fake_client(tokens=10_000_000)

    with pytest.raises(OverBudget):
        sample(conn, client, offices, OPUS, budget=1)
    assert client.messages.sent == []


def test_submit_sends_one_batch_whose_ids_collect_can_read(conn):
    add_comptroller(conn)
    offices = offices_to_write(conn, OPUS)
    client = fake_client()

    assert submit(client, offices, OPUS, budget=1) == "msgbatch_test"

    [requests] = client.messages.batches.created
    assert [request["custom_id"] for request in requests] == [custom_id(offices[0])]
    assert office_copy.CUSTOM_ID.fullmatch(requests[0]["custom_id"])
    assert len(requests[0]["custom_id"]) <= 64


def batch_result(office: dict, message=None):
    return SimpleNamespace(
        custom_id=custom_id(office),
        result=SimpleNamespace(type="succeeded", message=message or answer()),
    )


def test_collect_stores_the_answers_at_half_price(committing_conn):
    add_comptroller(committing_conn)
    committing_conn.commit()
    [due] = offices_to_write(committing_conn, OPUS)
    client = fake_client(batches=FakeBatches(results=[batch_result(due)]))

    assert collect(committing_conn, client, "msgbatch_test") == Decimal("0.007")
    assert len(stored(committing_conn)) == 1


def test_collect_skips_an_answer_whose_words_changed_since_it_was_sent(
    committing_conn, capsys
):
    add_comptroller(committing_conn)
    committing_conn.commit()
    [due] = offices_to_write(committing_conn, OPUS)
    add_page(committing_conn, text=DUTIES + "It also audits every agency.")
    committing_conn.commit()
    client = fake_client(batches=FakeBatches(results=[batch_result(due)]))

    collect(committing_conn, client, "msgbatch_test")

    assert stored(committing_conn) == []
    assert "words changed" in capsys.readouterr().out


def test_collect_waits_for_a_batch_still_running(conn):
    client = fake_client(batches=FakeBatches(status="in_progress"))

    assert collect(conn, client, "msgbatch_test") is None


# Review


def scripted(*replies):
    replies = list(replies)
    return lambda question: replies.pop(0)


def drafts(conn, count=2) -> list[int]:
    ids = []
    for n in range(count):
        office_id = add_state_office(
            conn, f"office-{n}", f"Office {n}", source_urls=[URL]
        )
        add_copy(conn, office_id, f"hash{n}", PROMPT_VERSION)
        ids.append(office_id)
    add_page(conn)
    return ids


def decisions(conn) -> list[tuple]:
    return conn.execute(
        """
        SELECT office.slug, copy.status, copy.review_note, copy.reviewed_at IS NOT NULL
        FROM state_office_copy AS copy
        JOIN state_offices AS office ON office.id = copy.office_id
        ORDER BY office.slug
        """
    ).fetchall()


def test_review_approves_with_a_note_and_rejects(committing_conn):
    drafts(committing_conn)

    decided = review(committing_conn, ask=scripted("a", "Shorter, please", "r", ""))

    assert decided == 2
    assert decisions(committing_conn) == [
        ("office-0", "approved", "Shorter, please", True),
        ("office-1", "rejected", None, True),
    ]


def test_view_prints_the_source_text_and_asks_again(committing_conn, capsys):
    drafts(committing_conn, count=1)

    review(committing_conn, ask=scripted("v", "s"))

    assert DUTIES.strip() in capsys.readouterr().out
    assert decisions(committing_conn) == [("office-0", "draft", None, False)]


def test_quit_stops_without_deciding_the_rest(committing_conn):
    drafts(committing_conn)

    assert review(committing_conn, ask=scripted("q")) == 0
    assert [status for _, status, _, _ in decisions(committing_conn)] == [
        "draft",
        "draft",
    ]


# Rewrites from review notes


def add_row(
    conn,
    office_id,
    status,
    what="Does.",
    note=None,
    revised_from=None,
    hours_ago=0,
) -> int:
    """Store a description row and return its id; newer rows have smaller hours_ago."""
    return conn.execute(
        """
        INSERT INTO state_office_copy (
            office_id, sources_hash, source_urls, what_it_does, how_it_reaches_you,
            model, prompt_version, status, review_note, reviewed_at, input_tokens,
            output_tokens, cost_usd, generated_at, revised_from)
        VALUES (%s, %s, %s, %s, 'Reaches.', %s, 'p', %s, %s,
                CASE WHEN %s = 'draft' THEN NULL
                     ELSE now() - make_interval(hours => %s) END,
                1, 1, 0, now() - make_interval(hours => %s), %s)
        RETURNING id
        """,
        [
            office_id,
            f"h-{what}-{hours_ago}",
            [URL],
            what,
            OPUS,
            status,
            note,
            status,
            hours_ago,
            hours_ago,
            revised_from,
        ],
    ).fetchone()[0]


def kinds(conn) -> list[tuple]:
    return [(row["kind"], row["revised_from"]) for row in rewrites_due(conn)]


def test_an_approved_description_with_a_note_is_due_for_a_revision(conn):
    office_id = add_comptroller(conn)
    approved = add_row(conn, office_id, "approved", note="Mention audits.")

    assert kinds(conn) == [("revision", approved)]


def test_an_approved_description_without_a_note_needs_nothing(conn):
    office_id = add_comptroller(conn)
    add_row(conn, office_id, "approved")

    assert kinds(conn) == []


def test_each_row_is_rewritten_once(conn):
    office_id = add_comptroller(conn)
    approved = add_row(conn, office_id, "approved", note="Shorter.", hours_ago=2)
    add_row(conn, office_id, "draft", "Revised.", revised_from=approved, hours_ago=1)

    assert kinds(conn) == []


def test_a_rejected_draft_is_redrafted_when_nothing_else_stands(conn):
    office_id = add_comptroller(conn)
    rejected = add_row(conn, office_id, "rejected", note="Too vague.")

    assert kinds(conn) == [("redraft", rejected)]


def test_a_rejected_draft_waits_while_another_draft_stands(conn):
    office_id = add_comptroller(conn)
    add_row(conn, office_id, "rejected", hours_ago=2)
    add_row(conn, office_id, "draft", "Newer.", hours_ago=1)

    assert kinds(conn) == []


def test_a_rejected_revision_with_a_note_gets_another_try(conn):
    office_id = add_comptroller(conn)
    approved = add_row(conn, office_id, "approved", note="Shorter.", hours_ago=3)
    revision = add_row(
        conn, office_id, "rejected", "Too short.", "Keep the audits.", approved, 2
    )

    assert kinds(conn) == [("retry", revision)]


def test_a_rejected_revision_without_a_note_keeps_the_approved_text(conn):
    office_id = add_comptroller(conn)
    approved = add_row(conn, office_id, "approved", note="Shorter.", hours_ago=3)
    add_row(conn, office_id, "rejected", "Too short.", None, approved, 2)

    assert kinds(conn) == []


def test_a_revision_quotes_the_approved_text_and_the_note(conn):
    office_id = add_comptroller(conn)
    add_row(conn, office_id, "approved", "It pays bills.", note="Mention audits.")
    [row] = rewrites_due(conn)

    params = rewrite_params(row, OPUS)
    content = params["messages"][0]["content"]

    assert params["system"] == REVISION_SYSTEM_PROMPT
    assert '"what_it_does": [\n    "It pays bills."\n  ]' in content
    assert "<editor_note>\nMention audits.\n</editor_note>" in content
    assert "<rejected_text>" not in content
    assert DUTIES.strip() in content


def test_a_redraft_quotes_the_rejected_text_and_its_note(conn):
    office_id = add_comptroller(conn)
    add_row(conn, office_id, "rejected", "Vague words.", note="Too vague.")
    [row] = rewrites_due(conn)

    params = rewrite_params(row, OPUS)
    content = params["messages"][0]["content"]

    assert params["system"] == REDRAFT_SYSTEM_PROMPT
    assert '"what_it_does": [\n    "Vague words."\n  ]' in content
    assert "<rejection_note>\nToo vague.\n</rejection_note>" in content
    assert "<approved_text>" not in content


def test_another_try_quotes_both(conn):
    office_id = add_comptroller(conn)
    approved = add_row(conn, office_id, "approved", "Old.", "Shorter.", hours_ago=3)
    add_row(conn, office_id, "rejected", "Too short.", "Keep audits.", approved, 2)
    [row] = rewrites_due(conn)

    params = rewrite_params(row, OPUS)
    content = params["messages"][0]["content"]

    assert params["system"] == RETRY_SYSTEM_PROMPT
    assert "<approved_text>" in content and "<rejected_text>" in content
    assert "<editor_note>\nShorter.\n</editor_note>" in content
    assert "<rejection_note>\nKeep audits.\n</rejection_note>" in content


def test_revise_stores_each_rewrite_as_a_draft_pointing_back(committing_conn):
    office_id = add_comptroller(committing_conn)
    approved = add_row(committing_conn, office_id, "approved", note="Shorter.")
    committing_conn.commit()
    rows = rewrites_due(committing_conn)

    revise(committing_conn, fake_client(answers=[answer()]), rows, OPUS, budget=1)

    stored_rows = committing_conn.execute(
        "SELECT status, revised_from, prompt_version FROM state_office_copy "
        "WHERE revised_from IS NOT NULL"
    ).fetchall()
    assert stored_rows == [("draft", approved, REVISION_PROMPT_VERSION)]
    assert rewrites_due(committing_conn) == []


def test_revise_stores_no_revision_longer_than_the_approved_text(committing_conn):
    office_id = add_comptroller(committing_conn)
    add_row(committing_conn, office_id, "approved", "Does.", note="Mention audits.")
    committing_conn.commit()
    rows = rewrites_due(committing_conn)
    reply = answer(what=["One.", "Two.", "Three.", "Four."])

    revise(committing_conn, fake_client(answers=[reply]), rows, OPUS, budget=1)

    assert committing_conn.execute(
        "SELECT count(*) FROM state_office_copy WHERE revised_from IS NOT NULL"
    ).fetchone() == (0,)


def test_a_redraft_keeps_the_full_limits(committing_conn):
    office_id = add_comptroller(committing_conn)
    add_row(committing_conn, office_id, "rejected", "Vague words.", note="Too vague.")
    committing_conn.commit()
    rows = rewrites_due(committing_conn) * 2
    replies = [answer(what=["One.", "Two.", "Three.", "Four."]), answer()]

    revise(committing_conn, fake_client(answers=replies), rows, OPUS, budget=1)

    assert committing_conn.execute(
        "SELECT what_it_does FROM state_office_copy WHERE revised_from IS NOT NULL"
    ).fetchall() == [("It pays the bills.",)]


def test_review_shows_a_revision_with_its_changes_marked(committing_conn, capsys):
    office_id = add_comptroller(committing_conn)
    approved = add_row(
        committing_conn, office_id, "approved", "It pays bills.", "Add audits.", None, 2
    )
    add_row(
        committing_conn,
        office_id,
        "draft",
        "It pays bills and audits.",
        revised_from=approved,
        hours_ago=1,
    )
    committing_conn.commit()

    review(committing_conn, ask=scripted("s"))

    out = capsys.readouterr().out
    assert "Revision. Approved" in out and '"Add audits."' in out
    assert "It pays [-bills.-] {+bills and audits.+}" in out
