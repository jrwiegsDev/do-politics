"""Tests for the monthly backup's own logic. Render, Docker and the Keychain are replaced."""

import urllib.error
from datetime import UTC, datetime
from email.message import Message

import pytest

from scripts import backup
from scripts.backup import (
    database_id,
    differences,
    export_file_name,
    make_export,
    newest_export_since,
)

SINCE = datetime(2026, 12, 4, 16, 0, tzinfo=UTC)


def export(created_at, url="https://example.test/export.tar.gz"):
    return {"id": f"exp-{created_at}", "createdAt": created_at, "url": url}


def test_the_newest_finished_export_since_the_request_is_chosen():
    exports = [
        export("2026-11-16T21:10:00Z"),
        export("2026-12-04T16:03:00Z"),
        export("2026-12-04T16:05:00Z"),
    ]

    assert newest_export_since(exports, SINCE) == exports[2]


def test_an_older_export_is_not_taken_for_this_one():
    assert newest_export_since([export("2026-11-16T21:10:00Z")], SINCE) is None


def test_an_export_with_no_download_url_yet_is_not_ready():
    assert (
        newest_export_since([export("2026-12-04T16:03:00Z", url=None)], SINCE) is None
    )


def test_an_export_is_named_as_the_dashboard_names_it():
    assert export_file_name("2026-11-16T21:10:42Z") == "2026-11-16T21_10Z.dir.tar.gz"


def test_matching_counts_have_no_differences_and_postgis_is_left_out():
    restored = "bills 20000\nvotes 900\n\npostgis 3.6.4 (may differ after a restore)\n"
    production = (
        "bills 20000\nvotes 900\n\npostgis 3.6.2 (may differ after a restore)\n"
    )

    assert differences(restored, production) == []


def test_each_count_that_differs_is_named():
    restored = "bills 20000\ngenerated_summaries.approved 212\n"
    production = "bills 20000\ngenerated_summaries.approved 213\nnew_table 4\n"

    assert differences(restored, production) == [
        "generated_summaries.approved: restored 212, production 213",
        "new_table: restored None, production 4",
    ]


def test_the_database_is_found_by_its_name(monkeypatch):
    asked = []

    def api(key, method, path):
        asked.append((method, path))
        return [{"postgres": {"id": "dpg-example"}, "cursor": "x"}]

    monkeypatch.setattr(backup, "render_api", api)

    assert database_id("key") == "dpg-example"
    assert asked == [("GET", "/postgres?name=dopolitics-db")]


def test_no_database_by_that_name_is_an_error(monkeypatch):
    monkeypatch.setattr(backup, "render_api", lambda key, method, path: [])

    with pytest.raises(RuntimeError, match="expected one database"):
        database_id("key")


@pytest.fixture
def no_waiting(monkeypatch):
    monkeypatch.setattr(backup.time, "sleep", lambda seconds: None)


def test_make_export_asks_for_one_then_waits_until_it_is_listed(
    monkeypatch, no_waiting
):
    finished = export(datetime.now(UTC).isoformat())
    answers = iter([[], [finished]])
    calls = []

    def api(key, method, path):
        calls.append(method)
        return None if method == "POST" else next(answers)

    monkeypatch.setattr(backup, "render_api", api)

    assert make_export("key", "dpg-example") == finished
    assert calls == ["POST", "GET", "GET"]


def test_an_export_already_running_is_waited_for(monkeypatch, no_waiting):
    finished = export(datetime.now(UTC).isoformat())

    def api(key, method, path):
        if method == "POST":
            raise urllib.error.HTTPError(path, 409, "Conflict", Message(), None)
        return [finished]

    monkeypatch.setattr(backup, "render_api", api)

    assert make_export("key", "dpg-example") == finished


def test_any_other_refusal_stops_the_backup(monkeypatch, no_waiting):
    def api(key, method, path):
        raise urllib.error.HTTPError(path, 401, "Unauthorized", Message(), None)

    monkeypatch.setattr(backup, "render_api", api)

    with pytest.raises(urllib.error.HTTPError):
        make_export("key", "dpg-example")
