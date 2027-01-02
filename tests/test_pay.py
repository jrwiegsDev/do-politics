"""Tests for what a member is paid, set beside the days they voted."""

from datetime import date

import pytest

from app.pay import (
    BASE_SALARY,
    paid_through,
    pay_for_session,
    salary,
    salary_on,
    session_year,
)

TODAY = date(2026, 10, 21)


def term(starts_on, ends_on, chamber="senate"):
    """Build a term as find_terms returns one; ends_on is the day the next term begins."""
    return {"chamber": chamber, "starts_on": starts_on, "ends_on": ends_on}


SENATE_TERM = term(date(2025, 1, 3), date(2031, 1, 3))
HOUSE_TERMS = [
    term(date(2025, 1, 3), date(2027, 1, 3), "house"),
    term(date(2027, 1, 3), date(2029, 1, 3), "house"),
]


def role(title, starts_on, ends_on=None):
    """Build a leadership role as find_roles returns one; no ends_on means still held."""
    return {"title": title, "starts_on": starts_on, "ends_on": ends_on}


NO_ROLES = []
SPEAKER_THEN_LEADER = [
    role("Speaker of the House", date(2025, 1, 3), date(2027, 1, 3)),
    role("House Minority Leader", date(2027, 1, 3)),
]


def test_a_member_with_no_leadership_role_is_paid_the_base():
    assert salary([]) == 174_000 == BASE_SALARY


def test_a_whip_is_paid_the_base():
    assert salary(["Senate Minority Whip"]) == 174_000


@pytest.mark.parametrize(
    ("title", "pay"),
    [
        ("Speaker of the House", 223_500),
        ("President Pro Tempore of the Senate", 193_400),
        ("Senate Majority Leader", 193_400),
        ("Senate Minority Leader", 193_400),
        ("House Majority Leader", 193_400),
        ("House Minority Leader", 193_400),
    ],
)
def test_leaders_are_paid_more(title, pay):
    assert salary([title]) == pay


def test_the_best_paid_role_wins():
    assert salary(["Senate Democratic Conference Chair", "Senate Minority Leader"]) == (
        193_400
    )


def test_a_role_pays_from_its_first_day_up_to_the_day_it_ends():
    speaker = [role("Speaker of the House", date(2026, 3, 1), date(2026, 9, 1))]

    days = [date(2026, 2, 28), date(2026, 3, 1), date(2026, 8, 31), date(2026, 9, 1)]

    assert [salary_on(day, speaker) for day in days] == [
        174_000,
        223_500,
        223_500,
        174_000,
    ]


def test_a_role_still_held_has_no_last_day():
    speaker = [role("Speaker of the House", date(2025, 1, 3))]

    assert salary_on(date(2026, 12, 31), speaker) == 223_500


def test_a_role_changed_during_the_year_pays_each_part_at_its_own_rate():
    # January 1 through June 30, 2026 is 181 days; the other 184 pay the base.
    speaker = [role("Speaker of the House", date(2025, 1, 3), date(2026, 7, 1))]

    assert paid_through(speaker, HOUSE_TERMS, date(2026, 12, 31)) == round(
        (223_500 * 181 + 174_000 * 184) / 365
    )


def test_a_role_that_begins_with_the_congress_pays_the_whole_year():
    # Like the term it comes with, it counts from January 1, and the role
    # before it, which ends that day, does not.
    assert paid_through(SPEAKER_THEN_LEADER, HOUSE_TERMS, date(2027, 12, 31)) == 193_400


@pytest.mark.parametrize(
    ("congress", "session", "year"), [(119, 1, 2025), (119, 2, 2026), (120, 1, 2027)]
)
def test_each_session_sits_in_its_own_year(congress, session, year):
    assert session_year(congress, session) == year


def test_a_whole_year_pays_the_whole_salary():
    assert paid_through(NO_ROLES, [SENATE_TERM], date(2025, 12, 31)) == 174_000


def test_a_term_that_began_years_ago_pays_the_whole_year():
    terms = [term(date(2021, 1, 3), date(2027, 1, 3))]

    assert paid_through(NO_ROLES, terms, date(2025, 12, 31)) == 174_000


def test_part_of_a_year_pays_its_share_by_the_day():
    # January 1 through March 31, 2026: 90 of 365 days.
    assert paid_through(NO_ROLES, [SENATE_TERM], date(2026, 3, 31)) == round(
        174_000 * 90 / 365
    )


def test_a_member_sworn_in_mid_year_is_paid_from_that_day():
    # June 1 through December 31, 2025: 214 of 365 days.
    terms = [term(date(2025, 6, 1), date(2027, 1, 3))]

    assert paid_through(NO_ROLES, terms, date(2025, 12, 31)) == round(
        174_000 * 214 / 365
    )


def test_a_leap_year_divides_by_366_days():
    terms = [term(date(2027, 1, 3), date(2033, 1, 3))]

    assert paid_through(NO_ROLES, terms, date(2028, 12, 31)) == 174_000
    assert paid_through(NO_ROLES, terms, date(2028, 1, 1)) == round(174_000 / 366)


def test_a_re_elected_member_is_still_paid_for_the_years_before_the_new_term():
    # On January 3, 2027 the new term begins; 2025 and 2026 were the last term.
    terms = [
        term(date(2025, 1, 3), date(2027, 1, 3), "house"),
        term(date(2027, 1, 3), date(2029, 1, 3), "house"),
    ]

    assert paid_through(NO_ROLES, terms, date(2025, 12, 31)) == 174_000
    assert paid_through(NO_ROLES, terms, date(2026, 12, 31)) == 174_000


def test_a_term_that_ends_early_pays_up_to_the_day_before_it_ends():
    # A representative who left the House on November 30, 2026 for the
    # Senate: January 1 through November 29 is 333 of 365 days.
    terms = [term(date(2025, 1, 3), date(2026, 11, 30), "house")]

    assert paid_through(NO_ROLES, terms, date(2026, 12, 31)) == round(
        174_000 * 333 / 365
    )


def test_a_year_no_term_reaches_pays_nothing():
    terms = [term(date(2027, 1, 3), date(2029, 1, 3), "house")]

    assert paid_through(NO_ROLES, terms, date(2025, 12, 31)) == 0


def row(session=2, days_voted=90, last_vote_on=date(2026, 3, 31), chamber="senate"):
    """Build an attendance row as find_attendance returns one."""
    return {
        "congress": 119,
        "session": session,
        "chamber": chamber,
        "roll_calls": 120,
        "votes_cast": 118,
        "days_voted": days_voted,
        "chamber_days": 95,
        "last_vote_on": last_vote_on,
    }


def test_a_finished_year_counts_in_full():
    pay = pay_for_session(
        row(session=1, days_voted=150, last_vote_on=date(2025, 12, 19)),
        NO_ROLES,
        [SENATE_TERM],
        TODAY,
    )

    assert pay["year"] == 2025
    assert pay["finished"] is True
    assert pay["per_day"] == 1_160  # $174,000 over 150 days


def test_the_current_year_counts_up_to_the_last_vote():
    pay = pay_for_session(row(), NO_ROLES, [SENATE_TERM], TODAY)

    assert pay["year"] == 2026
    assert pay["finished"] is False
    # Paid for January 1 through March 31, the last vote: 90 of 365 days.
    assert pay["per_day"] == round(round(174_000 * 90 / 365) / 90)


def test_each_chamber_s_year_is_paid_only_for_that_chamber_s_terms():
    # Sworn into the Senate on November 30, 2026, straight from the House.
    terms = [
        term(date(2025, 1, 3), date(2026, 11, 30), "house"),
        term(date(2026, 11, 30), date(2027, 1, 3), "senate"),
    ]
    december = date(2026, 12, 31)
    later = date(2027, 2, 1)

    house = pay_for_session(
        row(days_voted=100, last_vote_on=december, chamber="house"),
        NO_ROLES,
        terms,
        later,
    )
    senate = pay_for_session(
        row(days_voted=8, last_vote_on=december, chamber="senate"),
        NO_ROLES,
        terms,
        later,
    )

    # House: January 1 through November 29, 333 days. Senate: November 30
    # through December 31, 32 days. Together, one year's salary.
    assert house["per_day"] == round(round(174_000 * 333 / 365) / 100)
    assert senate["per_day"] == round(round(174_000 * 32 / 365) / 8)


@pytest.mark.parametrize(
    ("congress", "session", "yearly"),
    [(119, 1, 223_500), (119, 2, 223_500), (120, 1, 193_400)],
)
def test_each_year_is_paid_by_the_role_held_then(congress, session, yearly):
    # Speaker through the 119th, then Minority Leader.
    attendance = row(days_voted=100, last_vote_on=date(2027, 12, 20), chamber="house")
    attendance |= {"congress": congress, "session": session}

    pay = pay_for_session(
        attendance, SPEAKER_THEN_LEADER, HOUSE_TERMS, date(2028, 2, 1)
    )

    assert (pay["salary"], pay["per_day"]) == (yearly, yearly // 100)


def test_the_salary_shown_is_the_one_on_the_last_day_paid():
    # A Speaker who left the House on November 30, 2026.
    speaker = [role("Speaker of the House", date(2025, 1, 3), date(2026, 11, 30))]
    terms = [term(date(2025, 1, 3), date(2026, 11, 30), "house")]
    attendance = row(last_vote_on=date(2026, 11, 20), chamber="house")

    assert pay_for_session(attendance, speaker, terms, date(2027, 2, 1))["salary"] == (
        223_500
    )


def test_the_attendance_counts_are_kept():
    pay = pay_for_session(row(), NO_ROLES, [SENATE_TERM], TODAY)

    assert (pay["roll_calls"], pay["votes_cast"], pay["chamber_days"]) == (120, 118, 95)


def test_no_day_voted_gives_no_pay_per_day():
    pay = pay_for_session(row(days_voted=0), NO_ROLES, [SENATE_TERM], TODAY)

    assert pay["per_day"] is None
