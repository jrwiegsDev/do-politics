"""Tests for the facts about states shared by the app and the jobs."""

from ingest.states import FIPS_BY_POSTAL, NAME_BY_FIPS


def test_every_state_with_a_fips_code_has_a_name():
    assert set(NAME_BY_FIPS) == set(FIPS_BY_POSTAL.values())
