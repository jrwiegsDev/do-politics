"""Tests for looking up a member's recent votes."""

from datetime import date

import pytest
from helpers import add_bill, add_members, add_titles, add_vote, summary

from app.votes import (
    ALL_CATEGORIES,
    find_attendance,
    find_policy_areas,
    find_recent_votes,
)

PAT = "T000001"
SAM = "T000002"


def rolls(votes):
    """Return just the roll numbers, in the order the lookup gave them."""
    return [vote["roll_number"] for vote in votes]


def test_votes_come_newest_first(conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})
    add_vote(conn, 3, day=20, positions={PAT: "Nay"})
    add_vote(conn, 2, day=10, positions={PAT: "Yea"})

    assert rolls(find_recent_votes(conn, PAT)) == [3, 2, 1]


def test_two_votes_at_the_same_moment_come_highest_roll_number_first(conn):
    add_members(conn)
    add_vote(conn, 7, day=5, positions={PAT: "Yea"})
    add_vote(conn, 8, day=5, positions={PAT: "Yea"})

    assert rolls(find_recent_votes(conn, PAT)) == [8, 7]


def test_limit_keeps_only_the_newest(conn):
    add_members(conn)
    for roll_number in (1, 2, 3):
        add_vote(conn, roll_number, day=roll_number, positions={PAT: "Yea"})

    assert rolls(find_recent_votes(conn, PAT, limit=2)) == [3, 2]


def test_each_vote_carries_the_members_own_position(conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea", SAM: "Nay"})

    assert [vote["position"] for vote in find_recent_votes(conn, PAT)] == ["Yea"]
    assert [vote["position"] for vote in find_recent_votes(conn, SAM)] == ["Nay"]


def test_a_vote_the_member_took_no_part_in_is_left_out(conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})
    add_vote(conn, 2, day=6, positions={SAM: "Yea"})

    assert rolls(find_recent_votes(conn, PAT)) == [1]


def test_procedural_votes_are_left_out_by_default(conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, question="On Motion to Recommit")

    assert rolls(find_recent_votes(conn, PAT)) == [1]


def test_confirmations_are_included_by_default(conn):
    add_members(conn)
    add_vote(
        conn,
        1,
        day=5,
        positions={PAT: "Yea"},
        question="On the Nomination",
        chamber="senate",
    )

    votes = find_recent_votes(conn, PAT)

    assert [vote["category"] for vote in votes] == ["nomination"]


def test_every_category_can_be_asked_for(conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, question="On Motion to Recommit")

    assert rolls(find_recent_votes(conn, PAT, categories=ALL_CATEGORIES)) == [2, 1]


def test_member_with_no_votes_gets_an_empty_list(conn):
    add_members(conn)

    assert find_recent_votes(conn, PAT) == []


def test_a_vote_on_a_stored_bill_carries_the_bill(conn):
    add_members(conn)
    add_bill(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})

    vote = find_recent_votes(conn, PAT)[0]

    assert vote["bill"] == {
        "congress": 119,
        "bill_type": "hr",
        "bill_number": 9999,
        "title": "Example Act",
        "policy_area": "Energy",
        "source_url": "https://example.test/bill/9999",
        "summary_only": False,
    }


def test_a_vote_on_a_bill_that_is_not_stored_has_no_bill(conn):
    add_members(conn)
    add_bill(conn, 1)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})

    vote = find_recent_votes(conn, PAT)[0]

    assert vote["bill"] is None


def test_the_bill_does_not_change_the_votes_own_title_or_link(conn):
    add_members(conn)
    add_bill(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, title="On passing it")

    vote = find_recent_votes(conn, PAT)[0]

    assert vote["title"] == "On passing it"
    assert vote["source_url"] == "https://example.test/house/1"
    assert not [key for key in vote if key.startswith("bill_")]


def test_a_stored_bill_does_not_repeat_or_drop_votes(conn):
    add_members(conn)
    add_bill(conn)
    add_bill(conn, 1)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})
    add_vote(conn, 2, day=6, positions={PAT: "Nay"})

    assert rolls(find_recent_votes(conn, PAT)) == [2, 1]


def test_offset_skips_the_newest_votes(conn):
    add_members(conn)
    for roll_number in (1, 2, 3, 4):
        add_vote(conn, roll_number, day=roll_number, positions={PAT: "Yea"})

    assert rolls(find_recent_votes(conn, PAT, limit=2, offset=2)) == [2, 1]


def test_offset_past_the_last_vote_gives_an_empty_list(conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})

    assert find_recent_votes(conn, PAT, offset=1) == []


def test_naming_a_policy_area_keeps_only_votes_on_bills_in_it(conn):
    add_members(conn)
    add_bill(conn, 9999, policy_area="Energy")
    add_bill(conn, 8888, policy_area="Health")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, issue="H R 8888")
    add_vote(conn, 3, day=7, positions={PAT: "Yea"}, issue="H R 9999")

    assert rolls(find_recent_votes(conn, PAT, policy_area="Energy")) == [3, 1]
    assert rolls(find_recent_votes(conn, PAT, policy_area="Health")) == [2]
    assert rolls(find_recent_votes(conn, PAT)) == [3, 2, 1]


def test_naming_a_policy_area_leaves_out_votes_with_no_stored_bill(conn):
    add_members(conn)
    add_bill(conn, 9999, policy_area="Energy")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, issue="H R 7777")

    assert rolls(find_recent_votes(conn, PAT, policy_area="Energy")) == [1]


def test_a_bill_type_and_number_keep_only_votes_on_that_bill(conn):
    add_members(conn)
    add_bill(conn, 9999)
    add_bill(conn, 9999, bill_type="s", title="Senate Example Act")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, issue="S 9999")

    found = find_recent_votes(conn, PAT, bill_type="hr", bill_number=9999)

    assert rolls(found) == [1]


def test_a_number_alone_matches_a_bill_of_any_type(conn):
    add_members(conn)
    add_bill(conn, 9999)
    add_bill(conn, 9999, bill_type="s", title="Senate Example Act")
    add_bill(conn, 8888)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, issue="S 9999")
    add_vote(conn, 3, day=7, positions={PAT: "Yea"}, issue="H R 8888")

    assert rolls(find_recent_votes(conn, PAT, bill_number=9999)) == [2, 1]


def test_words_find_bills_by_title_in_any_form_of_the_word(conn):
    add_members(conn)
    add_bill(conn, 9999, title="Veterans' Benefits Expansion Act")
    add_bill(conn, 8888, title="Energy Prices Act")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, issue="H R 8888")

    assert rolls(find_recent_votes(conn, PAT, words="veteran")) == [1]
    assert rolls(find_recent_votes(conn, PAT, words="BENEFIT")) == [1]
    assert rolls(find_recent_votes(conn, PAT, words="energy price")) == [2]


def test_a_word_finds_titles_with_a_word_that_starts_with_it(conn):
    add_members(conn)
    add_bill(conn, 2102, title="Major Richard Star Act")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 2102")

    assert rolls(find_recent_votes(conn, PAT, words="richar")) == [1]
    assert rolls(find_recent_votes(conn, PAT, words="maj sta")) == [1]
    assert rolls(find_recent_votes(conn, PAT, words="richardson")) == []


def test_every_word_must_be_in_the_title(conn):
    add_members(conn)
    add_bill(conn, 9999, title="Veterans Benefits Act")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})

    assert rolls(find_recent_votes(conn, PAT, words="veterans housing")) == []


def test_a_minus_sign_leaves_out_a_word_and_quotes_keep_a_phrase(conn):
    add_members(conn)
    add_bill(conn, 9999, title="Clean Water Act")
    add_bill(conn, 8888, title="Water Tax Act")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, issue="H R 8888")

    assert rolls(find_recent_votes(conn, PAT, words="water -tax")) == [1]
    assert rolls(find_recent_votes(conn, PAT, words='"water tax"')) == [2]


def test_words_find_bills_by_their_official_summary_and_say_so(conn):
    add_members(conn)
    add_bill(
        conn,
        9999,
        title="Example Act",
        summaries=[summary("00", date(2025, 1, 15), "Introduced", "About tariffs.")],
    )
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})

    votes = find_recent_votes(conn, PAT, words="tariffs")

    assert rolls(votes) == [1]
    assert votes[0]["bill"]["summary_only"] is True


def test_words_in_the_title_and_the_summary_are_a_title_match(conn):
    add_members(conn)
    add_bill(
        conn,
        9999,
        title="Steel Tariffs Act",
        summaries=[summary("00", date(2025, 1, 15), "Introduced", "About tariffs.")],
    )
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})

    votes = find_recent_votes(conn, PAT, words="tariffs")

    assert rolls(votes) == [1]
    assert votes[0]["bill"]["summary_only"] is False


def test_words_find_bills_by_any_title_they_have_gone_by(conn):
    # H.R. 1 is stored under its official title; people call it something else.
    add_members(conn)
    add_bill(conn, 1, title="An act to provide for reconciliation.")
    add_titles(conn, 1, [("One Big Beautiful Bill Act", "popular")])
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 1")

    votes = find_recent_votes(conn, PAT, words="big beautiful bill")

    assert rolls(votes) == [1]
    assert votes[0]["bill"]["summary_only"] is False


def test_words_leave_out_votes_with_no_stored_bill(conn):
    add_members(conn)
    add_bill(conn, 9999, title="Example Act")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, issue="H R 7777", title="Example")

    assert rolls(find_recent_votes(conn, PAT, words="example")) == [1]


def test_words_and_a_policy_area_must_both_match(conn):
    add_members(conn)
    add_bill(conn, 9999, policy_area="Health", title="Clean Water Act")
    add_bill(conn, 8888, policy_area="Energy", title="Clean Energy Act")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, issue="H R 8888")

    found = find_recent_votes(conn, PAT, words="clean", policy_area="Energy")

    assert rolls(found) == [2]


def test_words_that_are_only_common_words_match_nothing(conn):
    add_members(conn)
    add_bill(conn, 9999, title="The Example Act")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})

    assert rolls(find_recent_votes(conn, PAT, words="the")) == []


def test_policy_areas_come_once_each_in_alphabetical_order(conn):
    add_members(conn)
    add_bill(conn, 9999, policy_area="Health")
    add_bill(conn, 8888, policy_area="Energy")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 2, day=6, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 3, day=7, positions={PAT: "Yea"}, issue="H R 8888")

    assert find_policy_areas(conn, PAT) == ["Energy", "Health"]


def test_policy_areas_cover_only_the_members_own_final_votes(conn):
    add_members(conn)
    add_bill(conn, 9999, policy_area="Health")
    add_bill(conn, 8888, policy_area="Energy")
    add_bill(conn, 7777, policy_area="Taxation")
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, issue="H R 9999")
    add_vote(conn, 2, day=6, positions={SAM: "Yea"}, issue="H R 8888")
    add_vote(
        conn,
        3,
        day=7,
        positions={PAT: "Yea"},
        issue="H R 7777",
        question="On Motion to Recommit",
    )

    assert find_policy_areas(conn, PAT) == ["Health"]


def counts(rows):
    """Return each attendance row's session and counts, leaving out the dates."""
    keys = ("session", "roll_calls", "votes_cast", "days_voted", "chamber_days")
    return [tuple(row[key] for key in keys) for row in rows]


def test_attendance_counts_everything_but_not_voting_as_taking_part(conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})
    add_vote(conn, 2, day=6, positions={PAT: "Not Voting"})
    add_vote(conn, 3, day=7, positions={PAT: "Present"})
    add_vote(conn, 4, day=8, positions={PAT: "No"}, question="On Motion to Recommit")

    assert find_attendance(conn, PAT) == [
        {
            "congress": 119,
            "session": 2,
            "chamber": "house",
            "roll_calls": 4,
            "votes_cast": 3,
            "days_voted": 3,
            "chamber_days": 4,
            "last_vote_on": date(2026, 1, 8),
        }
    ]


def test_attendance_has_a_row_for_each_session_newest_first(conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"}, session=1)
    add_vote(conn, 1, day=6, positions={PAT: "Not Voting"}, session=2)
    add_vote(conn, 2, day=7, positions={PAT: "Yea"}, session=2)

    assert counts(find_attendance(conn, PAT)) == [(2, 2, 1, 1, 2), (1, 1, 1, 1, 1)]


def test_attendance_leaves_out_roll_calls_that_did_not_list_the_member(conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})
    add_vote(conn, 2, day=6, positions={SAM: "Yea"})

    assert counts(find_attendance(conn, PAT)) == [(2, 1, 1, 1, 2)]


def test_two_votes_on_one_day_count_as_one_day(conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})
    add_vote(conn, 2, day=5, positions={PAT: "Nay"})

    assert counts(find_attendance(conn, PAT)) == [(2, 2, 2, 1, 1)]


def test_a_day_the_member_missed_counts_for_the_chamber_only(conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})
    add_vote(conn, 2, day=6, positions={PAT: "Not Voting", SAM: "Yea"})

    assert counts(find_attendance(conn, PAT)) == [(2, 2, 1, 1, 2)]


def test_the_other_chamber_s_days_do_not_count(conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})
    add_vote(conn, 2, day=6, positions={SAM: "Yea"}, chamber="senate")

    rows = find_attendance(conn, PAT)

    assert counts(rows) == [(2, 1, 1, 1, 1)]
    assert rows[0]["last_vote_on"] == date(2026, 1, 5)


def test_a_vote_late_at_night_counts_on_washington_s_day(conn):
    add_members(conn)
    add_vote(conn, 1, day=5, positions={PAT: "Yea"})
    add_vote(conn, 2, day=6, positions={PAT: "Yea"})
    # Noon UTC on January 6 less 9 hours is 3am UTC on January 6, which is
    # 10pm on January 5 in Washington: the same day as the first vote.
    conn.execute(
        "UPDATE votes SET voted_at = voted_at - interval '9 hours' WHERE roll_number = 2"
    )

    assert counts(find_attendance(conn, PAT)) == [(2, 2, 2, 1, 1)]


@pytest.mark.parametrize(
    ("house_day", "senate_day", "order"),
    [(5, 6, ["senate", "house"]), (6, 5, ["house", "senate"])],
)
def test_attendance_in_both_chambers_in_a_session_puts_the_latest_first(
    conn, house_day, senate_day, order
):
    # A member who changed chambers partway through a session. The House
    # votes on without them after both, so only their own roll calls decide.
    add_members(conn)
    add_vote(conn, 1, day=house_day, positions={PAT: "Yea"})
    add_vote(conn, 1, day=senate_day, positions={PAT: "Yea"}, chamber="senate")
    add_vote(conn, 2, day=9, positions={SAM: "Yea"})

    assert [row["chamber"] for row in find_attendance(conn, PAT)] == order


def test_member_with_no_roll_calls_has_no_attendance_rows(conn):
    add_members(conn)

    assert find_attendance(conn, PAT) == []
