# Development

Part of the DoPolitics documentation; the [README](../README.md) has the overview and an index of every page.

## Local development

Requires [Docker Desktop](https://www.docker.com/products/docker-desktop/) or another Docker runtime with Compose.

1. Copy the example environment file and set a password. Avoid `$` in the value, because Compose treats it as a variable reference.

   ```
   cp .env.example .env
   ```

2. Build the database image and start it in the background. The first build takes a few minutes.

   ```
   docker compose up -d --build
   ```

3. Confirm the container is healthy. The health check runs a PostGIS query, so `healthy` means the extension is enabled.

   ```
   docker compose ps
   ```

4. Create the tables. This needs [uv](https://docs.astral.sh/uv/), which installs the Python dependencies on first run.

   ```
   uv run --env-file .env alembic upgrade head
   ```

5. Load the district boundaries for every state. This downloads 56 files from the Census and takes a few minutes. Use a FIPS code such as `--state 17` to load one state.

   ```
   uv run --env-file .env python -m ingest.congressional_districts --state all
   ```

6. Load the current members of Congress. This is one small download and takes a few seconds.

   ```
   uv run --env-file .env python -m ingest.officials
   ```

7. Load everyone who has ever served in Congress. This downloads a larger file (about 13 MB) and takes a few seconds longer.

   ```
   uv run --env-file .env python -m ingest.members
   ```

8. Load the roll call votes, one chamber at a time. This is one download per vote with a short pause between them, so a full session takes several minutes. Add `--limit 3` to try it on a few votes first.

   ```
   uv run --env-file .env python -m ingest.votes --chamber house
   uv run --env-file .env python -m ingest.votes --chamber senate
   ```

   With no session named, the loader works out the current one from today's date. To load an earlier session, name it with `--congress 119 --session 1`.

9. Load the bills those votes name, with their official summaries. This needs a free key from [api.congress.gov/sign-up](https://api.congress.gov/sign-up), set as `CONGRESS_API_KEY` in `.env`. It is one or two requests per bill and takes several minutes. Add `--limit 3` to try it on a few bills first.

   ```
   uv run --env-file .env python -m ingest.bills
   ```

10. Start the API. `--reload` restarts it when a file changes.

   ```
   uv run --env-file .env uvicorn app.main:app --reload
   ```

   The web app is then at `http://127.0.0.1:8000/` and the API's interactive documentation at `http://127.0.0.1:8000/docs` (served on a laptop and in CI, and turned off on Render).

The database listens on `127.0.0.1:5433` by default, so it doesn't collide with a Postgres already running on 5432. Change `POSTGRES_PORT` in `.env` to use another port.

The image is built from `db/Dockerfile`: the official `postgres:18` image plus the PostGIS packages. The official `postgis/postgis` image has no arm64 build, so building our own keeps it native on Apple silicon.

To refresh the screenshot at the top of the [README](../README.md), run `uv run python scripts/screenshot.py` while the dev server is up (or add `https://dopolitics.org` to shoot the live site). It drives a real Chromium in dark mode through a lookup for the Illinois State Capitol, opens Senator Tammy Duckworth's tile and saves the whole page, title to footer, as `docs/screenshot.png`.

To stop the database, run `docker compose down`. Data is kept in a named volume. To delete the data as well, run `docker compose down -v`.

## Keeping the local database up to date

The nightly jobs on Render write only to the live database, on purpose: nothing done on a laptop can touch the site. So a local database is only as fresh as its last load, and falls behind a little every day. That never affects the tests, which build their own data, or reviews, which happen in the live database. It does affect what the site shows at `http://127.0.0.1:8000/`.

For whoever has access to the Render service (the Render CLI logged in, and an SSH key as in [docs/operations.md](operations.md)), this compares the two, table by table:

```
uv run --env-file .env python -m scripts.refresh_local
```

Adding `--apply` copies the live tables over the local ones. On 2026-12-30 it downloaded 28 MB and took 46 seconds.

- **What is copied:** everything but the maps and photos, which are five sixths of the database and rarely change, and each database's own records (load history, visit counts). If photos are behind, the loaders in `ingest/` bring them up to date.
- **Why a copy, not the loaders:** loading every bill again takes hours, and the summaries can't be loaded at all: they were written by Claude, at a cost, and approved by hand.
- **Why it is safe:** it only reads the live database, and writes only inside the Docker container. The tables are replaced in one transaction, so a failure leaves the local data as it was. It stops if the two databases are at different migrations, or if the download passes 100 MB.
- **What is lost:** rows that exist only in the local copies of those tables, such as test drafts.

Copying live data is reasonable here because it is all public record. A database holding private data should not be copied to a laptop; the usual answers are made-up sample data, or a copy with the private parts removed.

## Schema migrations

The schema is managed with [Alembic](https://alembic.sqlalchemy.org/). Each change is a numbered file in `migrations/versions/`, written as plain SQL. Alembic records the latest revision applied in an `alembic_version` table and runs only the files after it, so the same command builds an empty database or brings an existing one up to date:

```
uv run --env-file .env alembic upgrade head
```

Each migration runs in a transaction, so a failure leaves the schema unchanged. Alembic connects through the same `ingest/db.py` function as the ingestion jobs, so no database URL or password is kept in `alembic.ini`.

To add a change, create the next file with `uv run alembic revision -m "describe the change" --rev-id 0011`, write the SQL in `upgrade()` and its reverse in `downgrade()`. A migration that has been pushed is never edited. A correction goes in a new one.

The only SQL outside the migrations is `db/init/001_extensions.sql`, which enables PostGIS when the local container is first created so its health check can pass.

## Tests

```
uv run --env-file .env pytest
```

The tests need the database container running. They never touch the development database: the setup in `tests/conftest.py` creates a separate `dopolitics_test` database, builds its schema with the Alembic migrations, loads Illinois's districts with the real loader, and drops the database when the run finishes. Each run therefore also checks that the migrations build a working schema from nothing. The officials and members tests use made-up members rather than the live files, so they don't fail when a real member leaves office. The votes tests use made-up roll calls in each chamber's real layout, and the bills tests a made-up bill in the layout Congress.gov sends, so none needs an API key. The geocoder, API and page tests replace the call to the Census with canned answers, so no test depends on the network or sends an address anywhere. `tests/test_address_never_logged.py` crashes a lookup on purpose, right after the Census answers, and checks that no part of the address, as typed or URL-encoded, appears in the logs or in the traceback the server would print; it also checks that a Census error quoting its request URL is cut off before it can carry the address along.

GitHub Actions runs the same steps on every push and pull request (`.github/workflows/ci.yml`), using the same Docker image as local development. CI runs on UTC, as Render's servers do. Code never asks the server for today's date: `today_in_washington()` in `ingest/congress.py` gives the date in Washington, since UTC is already tomorrow there from 7 or 8 p.m. Eastern, and a test pins the clock at those hours.

To see which lines no test runs, add `--cov`:

```
uv run --env-file .env pytest --cov
```

This uses [pytest-cov](https://pytest-cov.readthedocs.io/) and prints, for each file in `app/` and `ingest/`, the share of lines the tests ran and the line numbers they missed. CI runs it this way and fails if the total drops below the floor set in `pyproject.toml`. The floor sits just under the measured figure, so coverage cannot slide unnoticed; it is not a target. What is left untested on purpose is the downloading itself and the command-line entry points of the districts, officials, members and bills loaders. The votes loader's entry point is tested, because it enforces rules about which arguments go together.

### Browser tests

The tests above call the app's routes directly and read the HTML they return. The browser tests in `tests/e2e/` go one step further: [Playwright](https://playwright.dev/python/), through [pytest-playwright](https://github.com/microsoft/playwright-pytest), drives a real Chromium through the page the way a visitor does. It types an address into the four fields, clicks the buttons, and checks what appears in each tile. They are the only tests that catch a fault between the server and the screen, such as an HTMX attribute aimed at the wrong tile.

Chromium is downloaded once per machine (about 550 MB):

```
uv run playwright install chromium
```

A plain `pytest` skips the browser tests, so the rest stay fast. Run them by choosing their marker:

```
uv run --env-file .env pytest -m "e2e and not census"
```

`tests/e2e/conftest.py` starts the app in a background thread on a free port, against the same throwaway test database, and seats made-up Illinois officials with a photo, a vote and a bill. The app runs in the test's own process, so the Census call is replaced exactly as it is in the other tests. Locators find elements by their label or role and name, as a visitor or a screen reader does, not by CSS class, and every check waits for the page to catch up instead of sleeping for a fixed time.

The tests cover finding an address, an address the Census cannot match, that the address never appears in any URL the browser requests, opening a member's votes and then a bill, a new member closing a stale bill, and the Clear button.

One test calls the real Census Geocoder with the Illinois State Capitol's address. It needs the internet, so it runs only when asked and not in CI:

```
uv run --env-file .env pytest -m census
```

To watch a test, add `--headed --slowmo 500`. To step through one line at a time with the Playwright Inspector, put `PWDEBUG=1` before the command. To record a trace and replay it afterwards, add `--tracing on`, then open it with `uv run playwright show-trace test-results/*/trace.zip`. Traces are written to `test-results/`, which git ignores.

CI runs the browser tests as their own job, `e2e`, next to the lint and test jobs. Both test jobs keep the Census map files the test database loads (`data/tiger/*.zip`) in GitHub's cache, and `ingest/tiger.py` reuses a zip it finds, so an outage at the Census can't fail CI while a run in the last 7 days saved them. Before installing Chromium's system libraries, the `e2e` job removes the Microsoft package source the runner image lists: it answered `403 Forbidden` on 2026-12-13 and failed #178's install, and nothing here uses it.

## Code checks

[Ruff](https://docs.astral.sh/ruff/) checks the code without running it. As a linter it flags likely mistakes, such as a function defined twice or an import that is never used. As a formatter it keeps the layout consistent, so a diff shows what changed and not how someone wrapped a line.

```
uv run ruff check .
uv run ruff format .
```

`ruff check --fix .` applies the fixes it can make by itself. Migrations that have been pushed are excluded, since they are never edited.

[ty](https://docs.astral.sh/ty/) is a type checker. It also reads the code without running it, and follows each value from where it is made to where it is used. Its commonest finding is a value that might be `None` being used as if it never were, such as an XML element a parser expects that a source file might not contain.

```
uv run ty check
```

ty is in beta, so its exact version is pinned in `uv.lock` and upgraded on purpose.

CI runs all three checks on every push and pull request, and fails if any of them finds something.

The same three checks can run before every commit, through [pre-commit](https://pre-commit.com/). Set it up once per clone:

```
uv run pre-commit install
```

After that, `git commit` runs the checks first and stops if one fails, so a mistake is caught in about a second and not after a push. The hooks are listed in `.pre-commit-config.yaml`. Each one calls the tool through uv, so the hook, CI and the terminal all use the version pinned in `uv.lock`. `uv run pre-commit run --all-files` runs them without committing.

## Dependency updates

[Dependabot](https://docs.github.com/en/code-security/dependabot) checks once a week for newer versions of the Python libraries, the GitHub Actions used in CI, and the Postgres base image, and opens a pull request for each update (`.github/dependabot.yml`). CI runs on those pull requests like any other. A release has to be a week old before it is proposed, so the project is never among the first to install a bad one.
