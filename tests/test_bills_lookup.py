"""Tests for looking up a bill, its summaries, and how each party voted on it."""

from datetime import date

import pytest
from helpers import (
    action,
    add_bill,
    add_generated,
    add_members,
    add_titles,
    add_vote,
    introduced,
    summary,
)

from app.bills import find_bill, find_recent_laws

INTRODUCED = summary("00", date(2025, 1, 15), "Introduced in House", "As introduced.")
PASSED = summary("36", date(2025, 3, 2), "Passed House", "As passed.")
LAW = summary("49", date(2025, 5, 9), "Public Law", "As enacted.")


def stored(conn, bill_number: int = 9999) -> dict:
    """Look up a made-up House bill that the test has stored."""
    bill = find_bill(conn, 119, "hr", bill_number)
    assert bill is not None
    return bill


def test_bill_comes_back_with_its_sponsors_name(conn):
    add_members(conn)
    add_bill(conn)

    bill = find_bill(conn, 119, "hr", 9999)

    assert bill == {
        "congress": 119,
        "bill_type": "hr",
        "bill_number": 9999,
        "title": "Example Act",
        "policy_area": "Energy",
        "sponsor_bioguide_id": "T000001",
        "sponsor_name": "Pat Example",
        "introduced_on": date(2025, 1, 15),
        "latest_action_on": date(2025, 5, 9),
        "latest_action": "Became Public Law.",
        "source_url": "https://example.test/bill/9999",
        "known_as": None,
        "summaries": [],
        "generated": None,
        "votes": [],
        "actions": [
            {"acted_on": date(2025, 1, 15), "action_text": "Introduced in House"}
        ],
    }


def test_summaries_come_newest_stage_first(conn):
    add_members(conn)
    add_bill(conn, summaries=[PASSED, LAW, INTRODUCED])

    bill = stored(conn)

    assert [s["action_desc"] for s in bill["summaries"]] == [
        "Public Law",
        "Passed House",
        "Introduced in House",
    ]


def test_two_summaries_on_the_same_day_come_highest_version_first(conn):
    add_members(conn)
    same_day = summary("07", date(2025, 1, 15), "Reported to House", "As reported.")
    add_bill(conn, summaries=[INTRODUCED, same_day])

    bill = stored(conn)

    assert [s["version_code"] for s in bill["summaries"]] == ["07", "00"]


def test_a_summary_carries_its_stage_its_date_and_its_text(conn):
    add_members(conn)
    add_bill(conn, summaries=[LAW])

    bill = stored(conn)

    assert bill["summaries"] == [
        {
            "version_code": "49",
            "action_on": date(2025, 5, 9),
            "action_desc": "Public Law",
            "summary_text": "As enacted.",
        }
    ]


def test_the_original_html_is_not_returned(conn):
    add_members(conn)
    add_bill(conn, summaries=[LAW])

    bill = stored(conn)

    assert "summary_html_source" not in bill["summaries"][0]


def test_only_the_bill_asked_for_is_returned(conn):
    add_members(conn)
    add_bill(conn, 1, summaries=[INTRODUCED])
    add_bill(conn, 2, summaries=[LAW])

    bill = stored(conn, 2)

    assert bill["bill_number"] == 2
    assert [s["action_desc"] for s in bill["summaries"]] == ["Public Law"]


def test_a_bill_that_is_not_stored_is_none(conn):
    add_members(conn)
    add_bill(conn)

    assert find_bill(conn, 119, "hr", 1) is None
    assert find_bill(conn, 119, "s", 9999) is None
    assert find_bill(conn, 118, "hr", 9999) is None


# Generated summaries. The rule: show the newest approved row, or with none
# approved the newest draft, never a rejected row, and only beside the
# official summary it was written from. A draft comes without its impact.


def generated_text(conn) -> str | None:
    """Return the plain-language text the stored bill would show, if any."""
    generated = stored(conn)["generated"]
    return generated and generated["plain_summary"]


def test_an_approved_summary_comes_with_the_stage_it_was_written_from(conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Plain words")

    assert stored(conn)["generated"] == {
        "reviewed": True,
        "plain_summary": "Plain words",
        "impact": "How Plain words does you.",
        "source_action_desc": "Introduced in House",
        "source_action_on": date(2025, 1, 15),
    }


def test_a_draft_is_shown_as_not_reviewed_and_without_its_impact(conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Plain words", "draft")

    assert stored(conn)["generated"] == {
        "reviewed": False,
        "plain_summary": "Plain words",
        "impact": None,
        "source_action_desc": "Introduced in House",
        "source_action_on": date(2025, 1, 15),
    }


def test_a_rejected_summary_is_never_shown(conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Plain words", "rejected")

    assert stored(conn)["generated"] is None


def test_an_approved_summary_wins_over_a_newer_draft(conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Approved words", prompt_version="prompt-1")
    add_generated(conn, "Draft words", "draft", prompt_version="prompt-2", minute=1)

    assert generated_text(conn) == "Approved words"
    assert stored(conn)["generated"]["reviewed"] is True


def test_the_newest_draft_shows_when_none_is_approved(conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Older draft", "draft", prompt_version="prompt-1")
    add_generated(conn, "Newer draft", "draft", prompt_version="prompt-2", minute=1)

    assert generated_text(conn) == "Newer draft"


def test_a_newer_rejected_summary_leaves_the_draft_before_it_showing(conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Draft words", "draft", prompt_version="prompt-1")
    add_generated(conn, "Rejected", "rejected", prompt_version="prompt-2", minute=1)

    assert generated_text(conn) == "Draft words"


def test_an_approved_revision_replaces_the_row_it_revises(conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    original = add_generated(conn, "First words")
    add_generated(conn, "Revised words", revised_from=original, minute=1)

    assert generated_text(conn) == "Revised words"


@pytest.mark.parametrize("status", ["draft", "rejected"])
def test_a_revision_not_approved_leaves_the_row_it_revises_showing(conn, status):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    original = add_generated(conn, "First words")
    add_generated(conn, "Revised words", status, revised_from=original, minute=1)

    assert generated_text(conn) == "First words"


def test_the_end_of_a_longer_chain_is_shown(conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    first = add_generated(conn, "First words")
    second = add_generated(conn, "Second words", revised_from=first, minute=1)
    add_generated(conn, "Third words", revised_from=second, minute=2)

    assert generated_text(conn) == "Third words"


def test_the_newest_approved_summary_wins_across_prompts(conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Older prompt", prompt_version="prompt-1")
    add_generated(conn, "Newer prompt", prompt_version="prompt-2", minute=1)

    assert generated_text(conn) == "Newer prompt"


def test_two_written_at_the_same_moment_show_the_later_row(conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "Stored first", prompt_version="prompt-1")
    add_generated(conn, "Stored second", prompt_version="prompt-2")

    assert generated_text(conn) == "Stored second"


def test_a_summary_whose_official_summary_is_gone_is_hidden(conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED])
    add_generated(conn, "From a stage not stored", version_code="36")

    assert stored(conn)["generated"] is None


def test_a_summary_names_the_stage_it_came_from_not_the_newest(conn):
    add_members(conn)
    add_bill(conn, summaries=[INTRODUCED, LAW])
    add_generated(conn, "Plain words", version_code="00")

    generated = stored(conn)["generated"]

    assert generated["source_action_desc"] == "Introduced in House"
    assert stored(conn)["summaries"][0]["action_desc"] == "Public Law"


def test_only_the_bill_asked_for_brings_its_generated_summary(conn):
    add_members(conn)
    add_bill(conn, 1, summaries=[INTRODUCED])
    add_bill(conn, 2, summaries=[INTRODUCED])
    add_generated(conn, "For bill one", bill_number=1)

    assert stored(conn, 2)["generated"] is None
    assert stored(conn, 1)["generated"]["plain_summary"] == "For bill one"


# How each party voted. Pat Example is a Republican and Sam Sample a Democrat
# here; anyone not named in parties counts as an independent.
PAT, SAM = "T000001", "T000002"
PARTIES = {PAT: "R", SAM: "D"}


def tallies(conn) -> list[tuple]:
    """Return each vote's question and its party counts, in the order shown."""
    return [
        (
            v["question"],
            v["r_yes"],
            v["r_no"],
            v["d_yes"],
            v["d_no"],
            v["i_yes"],
            v["i_no"],
        )
        for v in stored(conn)["votes"]
    ]


def test_a_vote_on_the_bill_comes_with_each_party_s_yes_and_no(conn):
    add_members(conn)
    add_bill(conn)
    add_vote(conn, 7, day=5, positions={PAT: "Yea", SAM: "Nay"}, parties=PARTIES)

    vote = stored(conn)["votes"][0]

    assert vote == {
        "chamber": "house",
        "roll_number": 7,
        "voted_at": vote["voted_at"],
        "question": "On Passage",
        "result": "Passed",
        "r_yes": 1,
        "r_no": 0,
        "d_yes": 0,
        "d_no": 1,
        "i_yes": 0,
        "i_no": 0,
    }
    assert vote["voted_at"].day == 5


def test_aye_and_no_count_the_same_as_yea_and_nay(conn):
    add_members(conn)
    add_bill(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Aye", SAM: "No"}, parties=PARTIES)

    assert tallies(conn) == [("On Passage", 1, 0, 0, 1, 0, 0)]


@pytest.mark.parametrize("position", ["Not Voting", "Present"])
def test_a_member_who_did_not_vote_yes_or_no_is_not_counted(conn, position):
    add_members(conn)
    add_bill(conn)
    add_vote(conn, 1, day=5, positions={PAT: position, SAM: "Yea"}, parties=PARTIES)

    assert tallies(conn) == [("On Passage", 0, 0, 1, 0, 0, 0)]


def test_independents_are_counted_on_their_own(conn):
    add_members(conn)
    add_bill(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea", SAM: "Nay"})

    assert tallies(conn) == [("On Passage", 0, 0, 0, 0, 1, 1)]


def test_votes_come_newest_first_so_the_top_one_is_where_it_stands(conn):
    add_members(conn)
    add_bill(conn)
    add_vote(conn, 9, day=20, positions={PAT: "Yea"}, question="On Passage")
    add_vote(conn, 3, day=6, positions={PAT: "Yea"}, question="On Motion to Recommit")

    assert [v["question"] for v in stored(conn)["votes"]] == [
        "On Passage",
        "On Motion to Recommit",
    ]


@pytest.mark.parametrize(
    "question",
    ["On Agreeing to the Amendment", "On Agreeing to the Amendment, as Modified"],
)
def test_votes_on_amendments_are_left_out(conn, question):
    add_members(conn)
    add_bill(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, question=question)

    assert stored(conn)["votes"] == []


def test_a_vote_to_agree_to_the_other_chamber_s_amendment_is_kept(conn):
    add_members(conn)
    add_bill(conn)
    question = "On Motion to Concur in the Senate Amendment"
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, question=question)

    assert [v["question"] for v in stored(conn)["votes"]] == [question]


def test_only_votes_on_the_bill_asked_for_are_returned(conn):
    add_members(conn)
    add_bill(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 7777")
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, issue="S 9999")

    assert stored(conn)["votes"] == []


# A bill's major steps. The Library of Congress writes them in plain form;
# the chambers' own records of the same steps are left out.
INTRODUCED_STEP = action(0, date(2025, 1, 15), "Introduced in House", code="Intro-H")
SAME_STEP_AGAIN = action(1, date(2025, 1, 15), "Introduced in House", code="1000")
REFERRED = action(2, date(2025, 1, 15), "Referred to committee.", source="House")
VOICE_VOTE = action(3, date(2025, 3, 2), "Passed/agreed to in House: By voice vote.")


def test_a_bill_with_no_stored_actions_has_none(conn):
    add_members(conn)
    add_bill(conn, actions=[])

    assert stored(conn)["actions"] == []


def test_major_steps_come_oldest_first_with_their_day_and_words(conn):
    add_members(conn)
    add_bill(conn, actions=[INTRODUCED_STEP, VOICE_VOTE])

    assert stored(conn)["actions"] == [
        {"acted_on": date(2025, 1, 15), "action_text": "Introduced in House"},
        {
            "acted_on": date(2025, 3, 2),
            "action_text": "Passed/agreed to in House: By voice vote.",
        },
    ]


def test_a_chamber_s_own_record_of_a_step_is_left_out(conn):
    add_members(conn)
    add_bill(conn, actions=[INTRODUCED_STEP, REFERRED, VOICE_VOTE])

    texts = [a["action_text"] for a in stored(conn)["actions"]]

    assert "Referred to committee." not in texts


def test_a_step_recorded_twice_under_two_codes_is_shown_once(conn):
    add_members(conn)
    add_bill(conn, actions=[INTRODUCED_STEP, SAME_STEP_AGAIN, VOICE_VOTE])

    texts = [a["action_text"] for a in stored(conn)["actions"]]

    assert texts == ["Introduced in House", "Passed/agreed to in House: By voice vote."]


def test_the_same_words_on_another_day_are_a_separate_step(conn):
    add_members(conn)
    later = action(1, date(2025, 2, 1), "Introduced in House")
    add_bill(conn, actions=[INTRODUCED_STEP, later])

    assert len(stored(conn)["actions"]) == 2


def test_order_follows_position_not_the_words(conn):
    # 'Became' sorts before 'Introduced'; the step that came first still leads.
    add_members(conn)
    law = action(1, date(2025, 1, 15), "Became Public Law No: 119-1.")
    add_bill(conn, actions=[INTRODUCED_STEP, law])

    texts = [a["action_text"] for a in stored(conn)["actions"]]

    assert texts == ["Introduced in House", "Became Public Law No: 119-1."]


def test_only_the_bill_asked_for_brings_its_actions(conn):
    add_members(conn)
    add_bill(conn, actions=[INTRODUCED_STEP])
    add_bill(conn, bill_number=7777, actions=[VOICE_VOTE])

    texts = [a["action_text"] for a in stored(conn)["actions"]]

    assert texts == ["Introduced in House"]


# The newest laws, listed under Bill Search before anything is searched.


def signed(on: date, source: str = "Library of Congress") -> dict:
    """Build a BecameLaw action on the given day."""
    return action(1, on, "Became Public Law.", source=source, action_type="BecameLaw")


def test_recent_laws_are_newest_first_and_leave_out_bills_not_law(conn):
    add_members(conn)
    add_bill(
        conn, 1, title="Older Act", actions=[introduced(), signed(date(2025, 3, 1))]
    )
    add_bill(
        conn, 2, title="Newer Act", actions=[introduced(), signed(date(2026, 9, 1))]
    )
    add_bill(conn, 3, title="Not Law Act")

    laws = find_recent_laws(conn, 5)

    assert [law["title"] for law in laws] == ["Newer Act", "Older Act"]
    assert laws[0]["became_law_on"] == date(2026, 9, 1)


def test_a_law_recorded_by_two_sources_is_listed_once(conn):
    add_members(conn)
    both = [
        introduced(),
        signed(date(2026, 9, 1)),
        {**signed(date(2026, 9, 1), source="House floor actions"), "position": 2},
    ]
    add_bill(conn, 1, title="Twice Act", actions=both)

    assert [law["title"] for law in find_recent_laws(conn, 5)] == ["Twice Act"]


def test_recent_laws_stop_at_the_limit_and_carry_the_better_known_name(conn):
    add_members(conn)
    for number in (1, 2, 3):
        add_bill(
            conn,
            number,
            title=f"Act {number}",
            actions=[introduced(), signed(date(2026, 9, number))],
        )
    add_titles(conn, 3, [("The Popular Name Act", "popular")])

    laws = find_recent_laws(conn, 2)

    assert [law["bill_number"] for law in laws] == [3, 2]
    assert laws[0]["known_as"] == "The Popular Name Act"
