"""Tests for the state legislative district loader's command line.

No test here touches the database or the network. The functions main()
would call are replaced with stand-ins that write down how they were called.
"""

from contextlib import nullcontext
from datetime import date
from types import SimpleNamespace

import pytest

from ingest.state_legislative_districts import FIRST_DATE, STATES, main


@pytest.fixture
def loaded(monkeypatch):
    """Replace what main() would run, and return what it loaded or compared."""
    calls = []

    def fake_load_state(conn, state, chamber, vintage, effective_from):
        calls.append(("load", state, chamber, vintage, effective_from))
        return 1

    def fake_compare_state(conn, state, chamber, old, new):
        calls.append(("compare", state, chamber, old, new))
        return []

    # A stand-in connection: --compare sets read_only on it and rolls it back
    # after a failure; nothing else touches it, because the functions that
    # would use it are replaced too.
    monkeypatch.setattr(
        "ingest.state_legislative_districts.connect",
        lambda: nullcontext(SimpleNamespace(rollback=lambda: None)),
    )
    monkeypatch.setattr(
        "ingest.state_legislative_districts.load_state", fake_load_state
    )
    monkeypatch.setattr(
        "ingest.state_legislative_districts.compare_state", fake_compare_state
    )
    return calls


def run(monkeypatch, *arguments: str) -> None:
    """Call main() as if these arguments had been typed after the command."""
    monkeypatch.setattr("sys.argv", ["ingest.state_legislative_districts", *arguments])
    main()


def test_one_state_loads_both_chambers_from_the_first_date(loaded, monkeypatch):
    run(monkeypatch, "--state", "17")

    assert loaded == [
        ("load", "17", "upper", 2026, FIRST_DATE),
        ("load", "17", "lower", 2026, FIRST_DATE),
    ]


def test_nebraska_has_no_lower_chamber_to_load(loaded, monkeypatch, capsys):
    run(monkeypatch, "--state", "31")

    assert loaded == [("load", "31", "upper", 2026, FIRST_DATE)]
    assert "Nebraska" in capsys.readouterr().out


def test_every_state_loads_and_nebraska_only_once(loaded, monkeypatch):
    run(monkeypatch, "--state", "all", "--chamber", "lower")

    assert len(loaded) == len(STATES) - 1
    assert ("load", "31", "lower", 2026, FIRST_DATE) not in loaded


def test_the_three_redrawn_states_switch_on_their_seating_dates(loaded, monkeypatch):
    run(monkeypatch, "--state", "26")
    run(monkeypatch, "--state", "27")
    run(monkeypatch, "--state", "28")

    assert loaded == [
        ("load", "26", "upper", 2026, date(2027, 1, 1)),
        ("load", "26", "lower", 2026, FIRST_DATE),
        ("load", "27", "upper", 2026, date(2027, 1, 4)),
        ("load", "27", "lower", 2026, date(2027, 1, 4)),
        ("load", "28", "upper", 2026, date(2026, 1, 6)),
        ("load", "28", "lower", 2026, date(2026, 1, 6)),
    ]


def test_a_redrawn_chamber_switches_on_its_seating_date(loaded, monkeypatch):
    seated = date(2027, 1, 1)
    monkeypatch.setattr(
        "ingest.state_legislative_districts.SEATING_DATES", {("26", "upper"): seated}
    )

    run(monkeypatch, "--state", "26", "--chamber", "upper")

    assert loaded == [("load", "26", "upper", 2026, seated)]


def test_the_older_map_of_a_redrawn_chamber_starts_on_the_first_date(
    loaded, monkeypatch
):
    monkeypatch.setattr(
        "ingest.state_legislative_districts.SEATING_DATES",
        {("26", "upper"): date(2027, 1, 1)},
    )

    run(monkeypatch, "--state", "26", "--chamber", "upper", "--vintage", "2025")

    assert loaded == [("load", "26", "upper", 2025, FIRST_DATE)]


def test_compare_loads_nothing(loaded, monkeypatch):
    run(monkeypatch, "--state", "17", "--compare", "2025", "2026")

    assert loaded == [
        ("compare", "17", "upper", 2025, 2026),
        ("compare", "17", "lower", 2025, 2026),
    ]


def test_compare_keeps_going_after_one_chamber_fails(loaded, monkeypatch, capsys):
    def flaky_compare_state(conn, state, chamber, old, new):
        if chamber == "upper":
            raise ValueError("the Census may be refusing requests for now")
        loaded.append(("compare", state, chamber, old, new))
        return []

    monkeypatch.setattr(
        "ingest.state_legislative_districts.compare_state", flaky_compare_state
    )

    with pytest.raises(SystemExit, match="1 of 2 failed"):
        run(monkeypatch, "--state", "17", "--compare", "2025", "2026")

    assert loaded == [("compare", "17", "lower", 2025, 2026)]
    assert "FAILED 17 upper" in capsys.readouterr().out


def test_an_unknown_state_is_refused(loaded, monkeypatch):
    with pytest.raises(SystemExit):
        run(monkeypatch, "--state", "99")

    assert loaded == []
