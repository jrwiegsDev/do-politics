# DoPolitics

[![CI](https://github.com/jrwiegsDev/do-politics/actions/workflows/ci.yml/badge.svg)](https://github.com/jrwiegsDev/do-politics/actions/workflows/ci.yml)

People say "I don't do politics." Politics does all of us.

DoPolitics takes a street address and returns everyone elected to hold power over it: two U.S. senators and one U.S. representative, with their votes and the bills behind them, and the state's officials, from the legislature and the governor to the courts, utility commissions and elected boards most people never hear about, with what each office does and when voters get a say. There's no signup, no account and no donation ask.

**Status:** live at **[dopolitics.org](https://dopolitics.org)** since November 15, 2026; state officials for all 50 states (v1.5) since December 2026. Enter a street address and see your two senators and your representative, how often each one shows up to vote and what they're paid, their recent roll call votes, and the bill behind each vote with its official summary; then your state legislators, statewide officials, courts, commissions and boards, each with an office tile on what the job does and when you vote on it. It runs on Render: a FastAPI web service, a managed Postgres database with PostGIS, and seven cron jobs that pull new votes, bills, members and state offices on a schedule.

![DoPolitics in dark mode showing the Illinois State Capitol's members of Congress and state legislators, and Senator Tammy Duckworth's attendance, pay and recent votes](docs/screenshot.png)

## How it works

```
[Government sources] -> [Scheduled ingestion jobs] -> [Postgres + PostGIS] -> [Read-only API] -> [Web app]
                                                                                     ^
                                     [Census Geocoder] ------------------------------+  (per request)
```

1. **Geo-resolution.** The address is geocoded to a point with the U.S. Census Geocoder. A point-in-polygon query against congressional district boundaries, loaded from Census TIGER/Line into PostGIS, then finds the district. Boundaries are stored in-house, so no third-party service decides who represents an address.
2. **Ingestion, not proxying.** Officials, contact info and votes come from government sources on a schedule. Each source has an adapter that fetches, normalizes and upserts the data, keyed on stable IDs so re-runs are safe, and every run is logged. User requests are answered from our own database. The geocoder is the only live call.
3. **Districts change.** Districts are modeled with effective dates, so a mid-decade redistricting doesn't quietly serve the wrong representative.

## What it covers (v1.5)

- Congress: U.S. Senate and U.S. House
- Contact: DC office phone and address, official website, and contact form where the office has one
- Attendance and pay for the current and previous year
- Recent roll call votes, each with the bill it concerns, how the parties voted, how the bill moved (including passage by voice vote), the official summary, and a plain-language summary once one has been reviewed
- Bill Search: any bill of the 119th Congress onward, by its number, words in its titles or official summary (or the start of a word) and its topic, with no address needed; laws come first, then bills that got a roll call. Before anything is searched it lists the five newest laws
- State officials in all 50 states: the address's state legislators, every official elected statewide, and the courts, commissions and boards elected statewide or by district, from Open States and [state-officeholders](https://github.com/jrwiegsDev/state-officeholders); each opens an office tile with when you get a say, what the office does in that state and how it reaches you (drafted from the office's official sources and labeled until reviewed), and official ways to act
- Photos: members of Congress from public-domain sources; state officials from official sites whose terms allow it, or freely licensed Wikimedia Commons photos with credit

## What's next

DoPolitics is live and growing. Known issues and planned work are tracked as GitHub issues:

- [Known issues](https://github.com/jrwiegsDev/do-politics/issues?q=is%3Aopen+label%3Aknown-issue): things you may notice today, and why
- [Planned for v2.0](https://github.com/jrwiegsDev/do-politics/milestone/1): work on the way, starting with a public usage and site-health page
- Data questions about state offices: [state-officeholders issues](https://github.com/jrwiegsDev/state-officeholders/issues)

Found something wrong? [Open an issue](https://github.com/jrwiegsDev/do-politics/issues/new).

## Privacy

Addresses are never stored. An address is sent once to the Census Geocoder, resolved to districts and discarded. It isn't cached, it isn't logged, and it never goes into a URL. The site sets no cookies, uses no analytics service and loads nothing from other sites. It does keep a few daily totals of its own, such as lookups per state and views per bill, with nothing about any visitor attached (see [Usage counts](docs/web-app.md#usage-counts)). The full policy, including how IP addresses are handled (held in memory for about a minute by the rate limiter, and kept for 14 days in Render's request logs), is the site's [Privacy Policy](app/templates/privacy.html) at `/privacy`, alongside the [Terms of Use](app/templates/terms.html) at `/terms`.

## Summaries

Every bill shows its official summary: the Congressional Research Service summary, as published on Congress.gov, with the stage of the bill it describes, its date, and a link to the bill's page. A bill with no official summary says so.

Plain-language summaries, and a short "How this does you" callout, are written by Claude from that official summary and follow the published [editorial policy](docs/editorial-policy.md). Each is labeled as generated beside the official summary it came from. A draft nobody has reviewed yet is marked "Not yet reviewed by human eyes" and holds back its "How this does you" callout until a person approves it; a rejected one is never shown. See [Generated summaries](docs/votes-and-bills.md#generated-summaries).

## Stack

| Layer | Choice |
|---|---|
| API | Python, FastAPI, Uvicorn, httpx2, psycopg with a psycopg_pool connection pool |
| Web app | Jinja2 templates served by the same FastAPI app, HTMX, a hand-written stylesheet |
| Database | PostgreSQL + PostGIS |
| Migrations | Alembic, written as plain SQL |
| Ingestion | Python, psycopg, pyshp, Beautiful Soup, pypdf, Pillow, certifi, cryptography |
| Dependencies | uv |
| Local dev | Docker Compose (Postgres 18 + PostGIS 3.6) |
| Testing | pytest, pytest-cov, Playwright (pytest-playwright) end-to-end in Chromium |
| CI | GitHub Actions |
| Hosting | Render |

## Quick start

Requires Docker with Compose and [uv](https://docs.astral.sh/uv/). From the repo root, after copying `.env.example` to `.env` and setting a password in it:

```
docker compose up -d --build
uv run --env-file .env alembic upgrade head
uv run --env-file .env python -m ingest.congressional_districts --state 17
uv run --env-file .env python -m ingest.officials
uv run --env-file .env uvicorn app.main:app --reload
```

That starts Postgres with PostGIS, builds the schema, loads Illinois's congressional districts and the current members of Congress, and serves the site at `http://127.0.0.1:8000/`. [Development](docs/development.md) has every loader (votes, bills, state officials, photos) and what each step does.

## Checks

```
uv run ruff check .
uv run ruff format --check .
uv run ty check
uv run --env-file .env pytest --cov
uv run --env-file .env pytest -m "e2e and not census"
```

Lint, format, types, the unit and integration tests with coverage, then the browser tests in Chromium (install it once with `uv run playwright install chromium`). CI runs the same on every push and pull request. [Development](docs/development.md#tests) explains each.

## Data sources

The Census Geocoder and TIGER/Line, the Congress.gov API, the House Clerk and Senate.gov, unitedstates/congress-legislators and unitedstates/images, Open States, [state-officeholders](https://github.com/jrwiegsDev/state-officeholders), Wikidata and Wikimedia Commons, the Louisiana Legislature's and Nebraska Secretary of State's district maps, and the official state pages each office cites. [Data sources](docs/data-sources.md) credits each one with what it is used for and how the loaders download it.

## Documentation

- [Development](docs/development.md): running it locally, schema migrations, tests and code checks
- [Operations](docs/operations.md): deploying, reviewing summaries, backups and restores, and fixing failed jobs
- [District lookup](docs/districts.md): how an address becomes districts, and loading the maps
- [Officials and state offices](docs/officials.md): members of Congress, state officials from Open States and state-officeholders, office copy and photos
- [Votes and bills](docs/votes-and-bills.md): roll call votes, bills, and official and generated summaries
- [API](docs/api.md): every endpoint, with examples
- [The web app and usage counts](docs/web-app.md): the pages and their layout, and the daily totals the site keeps
- [Data sources](docs/data-sources.md): every source, credited
- [Editorial policy](docs/editorial-policy.md): how plain-language summaries and office copy are written

**Stance:** This is a project to illustrate how politics affects all of us, and that conservative representation often creates or exacerbates problems rather than solving them. It may be labeled a progressive project, but the reality is that the GOP has controlled all three branches of government from January 20, 2025 until the 2026 midterms, and no one's life has gotten better. Its data comes from official government sources, and every summary links to the record it summarizes.

## License

[MIT](LICENSE). The data comes from public sources listed above; official CRS summaries, roll-call records and the Census files are works of the U.S. government.
