# DoPolitics

[![CI](https://github.com/jrwiegsDev/do-politics/actions/workflows/ci.yml/badge.svg)](https://github.com/jrwiegsDev/do-politics/actions/workflows/ci.yml)

People say "I don't do politics." Politics does all of us.

DoPolitics takes a street address and returns everyone elected to hold power over it: two U.S. senators and one U.S. representative, with their votes and the bills behind them, and the state's officials, from the legislature and the governor to the courts, utility commissions and elected boards most people never hear about, with what each office does and when voters get a say. There's no signup, no account and no donation ask.

**Status:** live at **[dopolitics.org](https://dopolitics.org)** since November 15, 2026; state officials for all 50 states (v1.5) since December 2026. Enter a street address and see your two senators and your representative, how often each one shows up to vote and what they're paid, their recent roll call votes, and the bill behind each vote with its official summary; then your state legislators, statewide officials, courts, commissions and boards, each with an office tile on what the job does and when you vote on it. It runs on Render: a FastAPI web service, a managed Postgres database with PostGIS, and seven cron jobs that pull new votes, bills, members and state offices on a schedule.

![DoPolitics in dark mode showing the Illinois State Capitol's members of Congress and state legislators, and Senator Tammy Duckworth's attendance, pay and recent votes](docs/screenshot.png)

**Stance:** This is a project to illustrate how politics affects all of us, and that conservative representation often creates or exacerbates problems rather than solving them. It may be labeled a progressive project, but the reality is that the GOP has controlled all three branches of government from January 20, 2025 until the 2026 midterms, and no one's life has gotten better. Its data comes from official government sources, and every summary links to the record it summarizes.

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

Addresses are never stored. An address is sent once to the Census Geocoder, resolved to districts and discarded. It isn't cached, it isn't logged, and it never goes into a URL. The site sets no cookies, uses no analytics service and loads nothing from other sites. It does keep a few daily totals of its own, such as lookups per state and views per bill, with nothing about any visitor attached (see [Usage counts](#usage-counts)). The full policy, including how IP addresses are handled (held in memory for about a minute by the rate limiter, and kept for 14 days in Render's request logs), is the site's [Privacy Policy](app/templates/privacy.html) at `/privacy`, alongside the [Terms of Use](app/templates/terms.html) at `/terms`.

## Summaries

Every bill shows its official summary: the Congressional Research Service summary, as published on Congress.gov, with the stage of the bill it describes, its date, and a link to the bill's page. A bill with no official summary says so.

Plain-language summaries, and a short "How this does you" callout, are written by Claude from that official summary and follow the published [editorial policy](docs/editorial-policy.md). Each is labeled as generated beside the official summary it came from. A draft nobody has reviewed yet is marked "Not yet reviewed by human eyes" and holds back its "How this does you" callout until a person approves it; a rejected one is never shown. See [Generated summaries](#generated-summaries).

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

   The web app is then at `http://127.0.0.1:8000/` and the API's interactive documentation at `http://127.0.0.1:8000/docs`.

The database listens on `127.0.0.1:5433` by default, so it doesn't collide with a Postgres already running on 5432. Change `POSTGRES_PORT` in `.env` to use another port.

The image is built from `db/Dockerfile`: the official `postgres:18` image plus the PostGIS packages. The official `postgis/postgis` image has no arm64 build, so building our own keeps it native on Apple silicon.

To refresh the screenshot at the top of this README, run `uv run python scripts/screenshot.py` while the dev server is up (or add `https://dopolitics.org` to shoot the live site). It drives a real Chromium in dark mode through a lookup for the Illinois State Capitol, opens Senator Tammy Duckworth's tile and saves the whole page, title to footer, as `docs/screenshot.png`.

To stop the database, run `docker compose down`. Data is kept in a named volume. To delete the data as well, run `docker compose down -v`.

## Deploying

The site runs on [Render](https://render.com), described in `render.yaml` (a Render Blueprint), so every infrastructure change is reviewed in a pull request like code. One project, `dopolitics`, in the Ohio region:

| Resource | What it does |
|---|---|
| `dopolitics` (web, Starter) | The app. Built with `uv sync --frozen --no-dev` (exactly the versions in `uv.lock`, without test tools), Python from `.python-version`. Each deploy runs `alembic upgrade head` first, then starts one uvicorn worker. Deploys automatically when a commit to `main` passes CI; the cron jobs rebuild on the same rule. Serves `dopolitics.org`. |
| `dopolitics-db` (Postgres 18, 1 GB RAM, 5 GB disk) | Reachable only from Render's private network: its IP allow list is empty. |
| `load-votes`, `load-bills` | Daily new roll calls, then every bill of the 119th Congress onward that is new or changed (at most 8,000 a run), starting with any bill a new vote names. The Senate's votes load even when the House's fail, and the run is still marked failed if either chamber failed. |
| `draft-new-summaries`, `revise-summaries` | Daily drafts for new bills and bills that moved to a newer stage (at most 20; only bills with a roll call or that became law), and rewrites: approved summaries whose note asks for a change, and rejected ones. Each within $5 of worst-case cost, sending what fits. |
| `load-members-and-officials` | Daily, an hour before `load-votes`, so a member sworn in midweek is stored before their first vote. A vote naming someone not in `members` can't be saved. Then a photo of any sitting member who has none yet (`ingest.photos --missing-only`). |
| `load-photos` | Monthly: every sitting member's photo checked again, to pick up a changed one. |
| `load-state-officials` | Daily: each state's offices from state-officeholders, then the court and commission maps built from its county lists, then the legislators and statewide officials from Open States. Each step runs even if an earlier one failed for a state, and the job fails if any step did. |

Each service gets only the secrets it uses: the web app has only the database URL, and the Congress.gov and Claude API keys sit in two environment groups attached only to the jobs that call those APIs. Their values are entered in the Render Dashboard and never appear in the file. Cron schedules are in UTC, at hours that are overnight in every US time zone.

The routines for running it, [docs/operations.md](docs/operations.md): reviewing summaries over `render ssh` (the database accepts no connections from the internet, so review runs inside Render), the monthly backup and the check that it restores (automated by `scripts/backup.py`, run on the Mac by launchd on the 4th of each month), recovering the database, and fixing a summary job whose Anthropic key is rejected.

## Schema migrations

The schema is managed with [Alembic](https://alembic.sqlalchemy.org/). Each change is a numbered file in `migrations/versions/`, written as plain SQL. Alembic records the latest revision applied in an `alembic_version` table and runs only the files after it, so the same command builds an empty database or brings an existing one up to date:

```
uv run --env-file .env alembic upgrade head
```

Each migration runs in a transaction, so a failure leaves the schema unchanged. Alembic connects through the same `ingest/db.py` function as the ingestion jobs, so no database URL or password is kept in `alembic.ini`.

To add a change, create the next file with `uv run alembic revision -m "describe the change" --rev-id 0011`, write the SQL in `upgrade()` and its reverse in `downgrade()`. A migration that has been pushed is never edited. A correction goes in a new one.

The only SQL outside the migrations is `db/init/001_extensions.sql`, which enables PostGIS when the local container is first created so its health check can pass.

## District lookup

The `districts` table (`migrations/versions/0001_baseline.py`) holds one row per district, with its boundary as a PostGIS `MultiPolygon` in NAD83 (SRID 4269), the coordinate system the Census publishes in. Each row has `effective_from` and `effective_to` dates so a redrawn map can sit alongside the one it replaces.

Finding the district for a point is one query. Longitude comes first.

```sql
SELECT state_fips, code, name
FROM districts
WHERE ST_Contains(boundary, ST_Point(:longitude, :latitude, 4269))
  AND effective_from <= :on_date
  AND (effective_to IS NULL OR effective_to > :on_date);
```

The query lives in `find_district` in `app/districts.py`. It takes the date as a parameter, which defaults to today, so the tests can check the date filter against a fixed day.

The two date conditions keep the lookup on the map in force on that date. A redrawn map can be loaded ahead of time with a future `effective_from`, and the lookup switches to it on that date with no code change or deploy.

A GiST index on `boundary` keeps this fast. The index compares the point against each district's bounding box first, so the exact geometry check only runs on the one or two districts that could match. With all 441 districts loaded, the lookup still runs in about a millisecond.

### Loading boundaries

`ingest/congressional_districts.py` downloads a state's TIGER/Line file, reads the shapefile in Python and upserts each district. It takes a state's FIPS code, or `all` for the 50 states, DC and the five territories:

```
uv run --env-file .env python -m ingest.congressional_districts --state 17
uv run --env-file .env python -m ingest.congressional_districts --state all
```

The download itself is shared by every kind of map in `ingest/tiger.py`: it builds the address from the TIGER release and folder (`CD` for congressional maps), sends the same User-Agent as the other loaders, tries again on a failed download, and keeps the file in `data/tiger/` so a second run does not download it again. It waits a second after each download, so a run over every state asks the Census for at most one file a second, and it refuses to save anything that is not a zip file: when the Census refuses requests, it answers with a web page and a success status instead of the file. The same module holds the insert and the statement that closes an older map.

The load is idempotent. A unique constraint on `(level, chamber, geoid, effective_from)` identifies a district on a given map, and the insert uses `ON CONFLICT ... DO UPDATE`, so a second run updates the same rows instead of adding duplicates. A check constraint (`migrations/versions/0017_district_levels.py`) allows only `federal`, `state` and `county` as a district's level, and the lookup reads only federal House rows, so other maps can share the table. Add `--dry-run` to read the file and print the rows without writing anything.

The loader connects with `DATABASE_URL` if it's set, and otherwise with the `POSTGRES_*` values from `.env`.

Every load is recorded in the `ingestion_runs` table: the job, the source file, start and finish times, the number of rows written, and the error if it failed. For a failed run, the number is the rows committed before the failure, which the failure cannot undo: a bills run that dies partway keeps and reports every bill it had saved, and an all-or-nothing load such as the districts reports 0. The run is committed as `running` before any data is touched, so a crash still leaves a record. The district rows and the `succeeded` mark are committed together, and on an error the district rows are rolled back and the run is marked `failed`. With `--state all`, each state is its own run and its own transaction, so one failed download doesn't stop or undo the others.

```sql
SELECT source, status, rows_loaded, finished_at, error
FROM ingestion_runs
ORDER BY started_at DESC;
```

Each map's `effective_from` is the date the first Congress elected under it was seated: 2023-01-03 for most states, and 2025-01-03 for the five that redrew before the 2024 election (Alabama, Georgia, Louisiana, New York, North Carolina). The loader looks this up by state.

Any other map needs its Congress, TIGER/Line release and start date given. The maps for the 120th Congress, seated 2027-01-03, load ahead of time:

```
uv run --env-file .env python -m ingest.congressional_districts --state all --vintage 2026 --congress 120 --effective-from 2027-01-03
```

Loading a newer map closes the state's older one in the same transaction: the older rows get an `effective_to` equal to the new `effective_from`. Because `effective_to` is exclusive, the old map answers through 2027-01-02 and the new one from 2027-01-03, with no day on which a point falls in two districts or in none. A state that did not redraw still gets new rows, identical to the old ones, so every state switches on the same day.

The Census publishes the map a legislature enacted, even when the courts kept it from being used, so each redrawn state's file is checked against the map its election actually used. `WRONG_MAP_FILES` lists the files that fail that check, and the loader skips them, leaving the state's older map in effect. Missouri's file for the 120th Congress holds its 2025 map, which a referendum petition suspended; the U.S. Supreme Court ordered the 2022 map used for the 2026 election.

### State legislative districts

`ingest/state_legislative_districts.py` loads each state's senate and house maps from the Census TIGER/Line state legislative district files (`SLDU` and `SLDL`) into the same `districts` table, with `level` set to `state` and `chamber` set to `upper` or `lower`. It skips the water areas the Census marks as no district, and Nebraska's house file, because Nebraska's legislature has one chamber (stored as `upper`). DC and the territories are not loaded yet.

```
uv run --env-file .env python -m ingest.state_legislative_districts --state 17
uv run --env-file .env python -m ingest.state_legislative_districts --state all
```

The site answers state districts from 2025-01-01 (`FIRST_DATE`) on; older maps were never loaded. A chamber whose newest map differs from the one before it switches maps on the day the first legislature elected under the new map takes office: its older map is loaded from `FIRST_DATE` with `--vintage 2025`, and the newest one from its date in `SEATING_DATES`, closing the older one as the congressional maps do. The Census names three states with new plans in its 2026 files, and each date comes from that state's law or record:

| Chamber | New map from |
|---|---|
| Michigan Senate | 2027-01-01 |
| Minnesota Senate and House | 2027-01-04 |
| Mississippi Senate and House (court-ordered, after the 2025 special elections) | 2026-01-06 |

```
uv run --env-file .env python -m ingest.state_legislative_districts --state 26 --chamber upper --vintage 2025
uv run --env-file .env python -m ingest.state_legislative_districts --state 27 --vintage 2025
uv run --env-file .env python -m ingest.state_legislative_districts --state 28 --vintage 2025
uv run --env-file .env python -m ingest.state_legislative_districts --state all
```

`--compare 2025 2026` reports which districts differ between two releases, without writing anything: for each district it measures the area that moved in or out (`ST_SymDifference`, on a read-only connection) as a share of the district. The Census redraws lines slightly differently from one release to the next even when no map changed, so a district counts as changed only when more than 0.1% of its area moved. Small differences in other states are those geography updates, not new plans; the Census's own list of changed plans decides which chambers switch. One chamber's failure, such as a refused download, is reported and the run goes on to the rest.

```
uv run --env-file .env python -m ingest.state_legislative_districts --state all --compare 2025 2026
```

### County maps

Some courts and commissions are elected by districts made of whole counties, such as Illinois's five Judicial Districts. The Census publishes no map of those districts, so DoPolitics builds them from county shapes and the county lists in state-officeholders. `ingest/counties.py` loads the county shapes from the Census's national TIGER/Line county file (`COUNTY`, about 83 MB) into the same `districts` table, with `level` and `chamber` both set to `county`, `code` the 3-digit county code and `geoid` the 5-digit state-and-county code that state-officeholders lists. It keeps the 50 states' 3,143 counties, from the same 2026 release state-officeholders checks its codes against, in effect from the same first date as the state legislative maps. Rows go to the database 200 at a time, so the whole file is never held in memory (about 180 MB at most on 2026-12-06). The address lookup reads only `federal` and `state` rows, so a county is never offered as a district anyone is elected from.

```
uv run --env-file .env python -m ingest.counties
```

`ingest/built_districts.py` builds those maps, nightly in the `load-state-officials` job, between loading the state files and placing the legislators. For each district in `state_district_parts` it joins its parts' shapes into one (`ST_Union`): the county rows for a district made of counties, the state house districts for one made of them (Montana's Public Service Commission), or the state senate districts (Kansas's State Board of Education). The result is stored in `districts` with `level` `state`, `chamber` the map's name (`supreme-court`), `code` as holders write it (`1`), `name` the state's own name for the district or else "District 1", and a made-up `geoid` (`17-supreme-court-1`) that cannot be mistaken for a Census code. A district gets one row for each stretch of days its parts stay the same: a new stretch starts on each list's first day, and for a district made of house or senate districts, on each day that chamber's map changes. A list from before 2025-01-01 starts on that day, since DoPolitics has no maps before it. The address lookup then finds these districts like any other state district.

Each state is rebuilt in its own transaction and recorded as its own run: the rows this job wrote for it (their `source` starts with `state-officeholders@`, then the commit) are deleted and built again, so a list taken out of the file takes its map with it, and a map loaded from a state's own shapefile is never touched. A district is inserted only if every part it names was found (`HAVING count(*)`), so a missing part can never leave a smaller map: the state fails alone, keeps the maps it had, and its run names the missing codes. Joining Illinois's 102 counties into one shape took 0.2 seconds on 2026-12-06.

```
uv run --env-file .env python -m ingest.built_districts
```

### State court and commission maps

Some maps split counties or parishes by precinct, so they cannot be built from counties. For each, state-officeholders lists the official file the state itself publishes (`district_maps`: the file's address, the field holding each district's number, the day it takes effect, the state's own names for districts where the law gives them, and the page that offers the file as the map). `ingest/curated_offices.py` stores that list in `state_district_maps` (`migrations/versions/0028_state_district_maps.py`), and `ingest/state_maps.py` loads each file from there. These four are loaded today:

| Map | Published by | The law |
|---|---|---|
| Louisiana Public Service Commission (5 districts) | Louisiana Legislature, `HB2_PSC_221ES.zip` | Act 2 of the 2022 First Extraordinary Session; R.S. 45:1161.4 |
| Louisiana Supreme Court (7) | Louisiana Legislature, `Act_7_-__RS_(2024)_-_LASC.zip` | Act 7 of the 2024 Regular Session; R.S. 13:101.2 |
| Nebraska Public Service Commission (5) | Nebraska Secretary of State, `PSC21-39001.zip` | Neb. Rev. Stat. 75-101.01: the districts "are designated and established by maps identified and labeled as maps PSC21-39001" |
| Nebraska Supreme Court (6) | Nebraska Secretary of State, `SUP21-39001.zip` | Neb. Rev. Stat. 24-201.02: likewise, maps SUP21-39001 |

Each file is the law's own map, and DoPolitics uses it only to answer which district an address is in; the files themselves are not republished. Each is downloaded only where robots.txt allows, at the pace it asks, and read in memory, never unpacked to disk. A zip holding more than one map must name the one to read (`layer`). Its projection must be NAD83 longitude and latitude, the same as the Census maps, or it is refused rather than stored in the wrong place; its districts are numbered as holders write them (`2`, `2.0` and `02` are all `2`), a district listed twice is refused, and so is a shape PostGIS calls invalid. Each map is replaced whole as one recorded run (`source` `state-shapefile:<file's address>`, which the builder never touches), and a map state-officeholders lists county parts for is refused, since the builder owns it. A file with no start day starts on 2025-01-01, as the other maps do; when a state redraws a map, the new file is listed with its first day, and the old file's districts apply until then.

The nightly `load-state-officials` job runs this after the offices load. A map already stored from the same files and days is not downloaded again (only its district names are brought up to date), so a night's run asks the states for nothing unless a listed file changed; `--force` downloads every file anyway. A map no longer listed loses the districts this job stored for it. Rows stored before the list moved to state-officeholders (2026-12-08) carry the file's name instead of its address; they stay until their map is listed and loaded again, so the order the two repositories merge in doesn't matter. On 2026-12-06 each of the four covered its whole state with no overlap, and Nebraska's Chief Justice, a seat the whole state elects, shows beside each district's justice.

```
uv run --env-file .env python -m ingest.state_maps
uv run --env-file .env python -m ingest.state_maps --map LA/supreme-court
uv run --env-file .env python -m ingest.state_maps --force
```

## Officials

The `officials` table (`migrations/versions/0003_officials.py`) holds one row per sitting member of Congress: name, party, chamber, state, term dates and DC office contacts (phone, address, website, and a contact form where one is published). `leadership_titles` (`migrations/versions/0010_leadership_titles.py`) lists the party and chamber leadership roles a member holds today, such as "Speaker of the House", read from the same file; most members have none. A vacant seat has no row, so the app can say a seat is vacant instead of showing a placeholder.

`official_terms` (`migrations/versions/0014_official_terms.py`) holds every term each sitting member has served, oldest first, as the same file lists it: chamber, state, district (House only, `0` for at-large), party, start and end dates, and `how` (`appointment` or `special-election`, when the file says). A term has no identifier of its own, so a row is keyed by the member and its position in the list, and it is removed with its member (`ON DELETE CASCADE`).

`ingest/officials.py` loads both from [unitedstates/congress-legislators](https://github.com/unitedstates/congress-legislators):

```
uv run --env-file .env python -m ingest.officials
```

The source and the Census describe a seat differently, and the loader translates once at load time so a district joins to its representative on a plain equality match. `IL` becomes FIPS `17`, and district `13` becomes the text `13`. The source uses district `0` for two cases, which become `00` for a state with a single at-large seat and `98` for the six non-voting seats, matching the Census codes.

The load is idempotent, keyed on the member's Bioguide ID, which stays the same if a member moves from the House to the Senate. Members who are no longer in the file are removed in the same transaction, and each loaded member's terms are replaced as a set, so the officials and their terms never disagree. A download with fewer than 500 members is treated as broken and refused, since loading it would remove everyone it leaves out. Each run is recorded in `ingestion_runs`. Add `--dry-run` to print the rows without writing anything.

### Looking up a seat

`find_officials` in `app/officials.py` returns the sitting members for a state and district: the senators first, then the representative. It filters on term dates the same way the district lookup filters on map dates, so a member whose term has ended is left out even if the data hasn't been refreshed. The end date is exclusive, so a term ending on January 3 and its successor starting that day never both match.

## State offices

Each state's elected offices come from [state-officeholders](https://github.com/jrwiegsDev/state-officeholders), a public, hand-sourced dataset built alongside DoPolitics: one YAML file per state listing every elected office (title, category, seats, statewide or by district, the kind of ballot, contested or retention, term length, official action links, sources), the people holding the offices that Open States does not cover or lets lapse, and official contacts that take the place of Open States' (a governor's contact page, a legislator's government email). `migrations/versions/0018_state_offices.py` adds three tables: `state_offices`, `state_officials` and `state_action_links`. `0019_state_official_districts_and_contacts.py` lets one holder cover several districts (`district_codes`, a list, for a New Hampshire floterial district drawn over several base districts), adds contact fields (phone, office address, email, website, contact form), lets `started_on` be empty for a holder whose source gives no start date, and adds `state_district_names`. `0020_state_ballots_terms_and_contacts.py` turns `partisan` into `ballot` (party-nominated, top-two as in California, top-four as in Alaska, or nonpartisan), `started_on` into `took_office_on` (shown as "In office since"), and `term_ends_on` into `terms`, a `datemultirange` with one range per term, so a holder-elect is stored ahead of their first day and a re-elected holder keeps one row through both terms; and it adds `state_contacts`, one row per office (for whoever holds it) or per person, unique even when the person is empty (`UNIQUE NULLS NOT DISTINCT`). `0021_majority_top_two_ballot.py` adds `majority-top-two` to the ballots, for Louisiana: every candidate runs in one open primary, a majority wins outright, and only otherwise do the top two meet in a runoff. `0023_state_district_parts.py` adds `state_district_parts`: for each map of a court or commission elected by district, what each district is made of from a given day, either whole counties (by the 5-digit codes in the county maps) or, for Montana's Public Service Commission, state House districts, with the state's name for the district when the file gives one. A redrawn district keeps its older list beside the new one. `0026_state_openstates_overrides.py` adds `state_openstates_overrides`: legislature seats where Open States lags or is wrong, as state-officeholders lists them, each for a span of days (`applies`, a `daterange` from its first day up to, not including, the day it stops). A seat is either vacant or held by a named person, with any contacts an official roster prints; CHECK constraints keep a vacant seat from naming anyone. `0027_board_districts_and_other_members.py` adds `upper_districts` to `state_district_parts` (exactly one of counties, house districts and senate districts is filled) and `state_other_members`: the seats on an elected body that voters don't fill (appointed, ex officio, student or other), one row per kind of seat, with who fills them in words ready to show ("the Governor"), whether they vote, and their sources.

`ingest/curated_offices.py` loads it:

```
uv run --env-file .env python -m ingest.curated_offices
```

1. GitHub's API names the newest commit on the repository's `main` (or `--commit <sha>` names one, to check a pull request on a local database before it merges), and the archive of exactly that commit is downloaded (with our User-Agent, a pause, and a check that the answer is a `.tar.gz`, not an error page).
2. Only `data/<state>.yaml` files are read, in memory; the archive is never unpacked to disk.
3. Each file is checked with the repository's own rules: the `state-officeholders` package is a dependency, installed from GitHub at the commit pinned in `[tool.uv.sources]`, so both projects check a file the same way.
4. Each state is loaded in its own transaction and recorded as its own run, with the commit in its source (`bb4a74f9325f/il.yaml`). Offices are upserted, offices no longer in the file are deleted along with their holders and links, links are replaced, and holders from the file are upserted (each with its terms and the day they took office) while a (person, office) pair no longer listed is removed; one person can hold rows in two offices whose terms follow one another. Holders Open States loaded are left alone, except in an office the file now curates: those rows are removed, since the Open States step no longer looks at that office. Official contacts replace the state's rows in `state_contacts`. The file's district names (how Open States writes a district that is not a plain number, such as Massachusetts's "First Essex") replace the state's rows in `state_district_names`, for the next step. Its district parts replace the state's rows in `state_district_parts`; a list with no start day was in effect before any day the file tracks, and is stored from the first day DoPolitics has maps for (2025-01-01). Each district's map is built from them. Its district maps (official map files) replace the state's rows in `state_district_maps`, dated the same way, for `ingest/state_maps.py`. A body's seats voters don't fill replace its rows in `state_other_members`. A seat elected from the state's U.S. House districts (`districts: congressional`, such as Colorado's State Board of Education) is written `1` in the file and stored as `01`, the code the congressional map uses. Its Open States overrides replace the state's rows in `state_openstates_overrides`, each with the seat's map codes worked out the same way the Open States step places a legislator (`seat_codes`: from the file's district names, else the number padded to three characters), so the address lookup can find a vacant seat; a page quoted twice in an override's sources is cited once.

The download code is shared with the Open States loader in `ingest/github_archive.py`.

### Legislators and statewide officials from Open States

`ingest/openstates_people.py` fills the offices that state-officeholders marks `holders_from: openstates` (legislators, governors, and in most states the lieutenant governor and attorney general) from [Open States](https://github.com/openstates/people), a public-domain dataset with one YAML file per person:

```
uv run --env-file .env python -m ingest.openstates_people
```

1. The archive of the newest commit of `openstates/people` is downloaded the same way, and only `data/<state>/legislature/` and `data/<state>/executive/` are read, in memory. Former members (`retired/`) and committees are left out.
2. Each person's file is checked with a Pydantic model of the fields used; fields Open States adds later are ignored.
3. A role is current from its `start_date` until (not on) its `end_date`. Each current role is matched to an office: `upper`, `lower` and Nebraska's `legislature` to the state's legislature offices, and `governor`, `lt_governor`, `attorney general`, `secretary of state`, `auditor` and `treasurer` to the office of that name. A role with no elected office in the state's file, such as Texas's appointed Secretary of State, is skipped and counted.
4. A legislator's district is placed on today's map: a name listed in `state_district_names` takes the codes listed there (a list empty but for a note is a seat with no district, such as Maine's nonvoting tribal seats, and is left out); any other district is a number padded to the map's three characters (`7` is `007`, `4A` is `04A`).
5. Party names follow the federal data ("Democratic" is stored as "Democrat"), except where a state has its own name for the party: in Minnesota "Democratic" becomes "Democratic-Farmer-Labor", the name Open States already gives its legislators, and in North Dakota "Democratic-NPL", for the Democratic-Nonpartisan League (`STATE_PARTY_NAMES`); a nonpartisan office stores none (a top-two or top-four ballot prints a party, so it keeps one). A role's start date becomes the holder's `took_office_on` and its dates their one term. Contacts prefer the capitol office. Website and contact form links are kept only if they start with `https://` or `http://`, since they are shown as links and anyone can propose changes to Open States.
6. Each state is loaded in its own transaction and recorded as its own run (`aaaaaaaaaaaa/il`). Its Open States holders are upserted and the ones no longer listed are removed; curated holders are never touched. Each holder's sources start with the Open States file at that commit.
7. A person curated in another office has left their Open States office by the day the two overlap: a state senator elected lieutenant governor keeps an open senate role in Open States until someone ends it, and the curated holder reuses their Open States id. So after the upserts, `END_AT_CURATED_OFFICE_SQL` ends each such Open States role on the first day it overlaps the person's curated terms: `terms * datemultirange(daterange(NULL, lower(terms * curated)))`, a cut rather than a subtraction, so the old office does not come back when the curated term ends. The run prints the names (`SC: Open States roles ended where a curated office begins: Mike Reichenbach`).
8. Where Open States lags, as after California's legislators were sworn in on 2026-12-07 while Open States still listed the members who left, state-officeholders lists overrides, and each one in force on the load day replaces every Open States role in its seat (the office and the district as Open States writes it, `apply_overrides`). A vacant seat is left empty, and the address lookup says "This seat is vacant." A holder seat gets the person named, written like any Open States holder (source `openstates`, so tomorrow's run replaces it the same way) with the override's day as `took_office_on`, its span as their term, its party in the site's words, the roster's contacts, and the roster's pages as sources. Overrides are applied before the seat count, so a seat Open States lists twice is settled by its override. A person an override seats who still holds an Open States role in a seat with no override fails the state (`Damon Connolly: an override seats them in state-senate district '2', but Open States still lists them in state-house district '12', which has no override`): every seat a person left needs its own override, rather than quietly showing nobody in a seat nobody checked. An override applies from the first nightly run on or after its first day. When Open States lists the override's own person in its seat again, the run says so (`CA: state-house district '12': Open States now lists Jackie N. Elward; the override may no longer be needed`), so state-officeholders can end it.

An office keeps the holders it had, while the rest of its state and the other states load, when one of its districts is not on today's map, when it is marked `openstates` and Open States lists nobody in it (the fix is to mark it `curated` in state-officeholders and list the holder there), when a district or the office has more holders today than seats (`over_seats`: Open States still lists someone who left beside their successor; a legislature office's seats are counted per district by the name Open States writes, from `seats_by_district` or else `seats`, and a person in a curated office today is not counted), or when Open States would leave it with fewer than half the holders it stores today (`sharp_drops`, for an office of 4 or more: a cut-off source is likelier than an election). An override that seats someone who is still listed in another seat holds back both offices. The run is still recorded as failed, with the rows it saved and every problem listed in its error, so the nightly job reports it. A person's file that breaks the model can touch any seat, so it holds back the whole state. When Open States lists someone in a seat from a day after its override began, the run prints a note that the override may be out of date.

A state whose file breaks a rule keeps the rows it had, the other states still load, and the run fails naming the field (`ValueError: offices.0.seats: Input should be greater than or equal to 1`). New data reaches the site with the next run and needs no deploy. A change to the file format reaches DoPolitics only when the pinned commit is moved forward in a pull request here; until then a state whose newest file needs the newer rules loads from the pinned commit instead (the commit comes from the installed package's `direct_url.json`), and a state that exists only under the newer rules is skipped, so a format change in state-officeholders can merge on its own. [docs/operations.md](docs/operations.md) has the steps for each.

### Official source pages for office copy

An office tile will explain what the office does and how it reaches you, in a few sentences Claude drafts and Joe reviews, the way bill summaries are made. Claude may write them only from the official pages the office cites in state-officeholders, so `ingest/office_sources.py` downloads those pages first and keeps their words. `migrations/versions/0022_office_source_pages_and_copy.py` adds `state_source_pages` (one row per address, since several offices can cite one constitution) and `state_office_copy` (the drafted sections, filled by a later step).

```
uv run --env-file .env python -m ingest.office_sources
```

1. Every page cited by a statewide office, a legislative chamber, a commission or a court is fetched when it is new, could not be used last time, or is over 30 days old (`--all` fetches every page again).
2. Every `robots.txt` the run needs is read first, once per site, and a page it closes is never downloaded (status `robots`, with the reason). The words go to Claude, so a page is closed when `robots.txt` disallows it for DoPolitics, `Claude-User` or `Claude-Web`, or blocks `ChatGPT-User` or `Perplexity-User` from the whole site, the rule the research session follows. A `robots.txt` answering 401 or 403 closes its host (as Python's own `robotparser` takes it). When a group naming one of those AI agents bars the whole site, every host run by the same organization is closed too; any other refusal (a 401 or 403, `User-agent: *`) closes only its own host. The same organization means hosts under the same domain (`criminalcourt.knoxcounty.org` when `www.knoxcounty.org` is closed), or, on a state's shared portal domain such as `texas.gov`, `ca.gov` or `state.ia.us`, hosts under the same agency's name (`lrl.texas.gov` closes `www.lrl.texas.gov` but not `sos.texas.gov`). So each cited host's organization is checked too, even when nothing there is cited. A redirect is followed only after the new address passes the same check and waits its site's turn, so a closed host is never asked, even by a redirect, and the page is stored as `robots` naming where it redirects. A site whose `robots.txt` can't be read (no answer, a server error, a certificate that doesn't verify) is treated as disallowing everything, but its pages are stored as `failed` with the reason and tried again next run. Each site is asked as far apart as its `robots.txt` asks (`Crawl-delay`, or `Request-rate`), counted from the `robots.txt` request itself, before every try (a retry after a failure included), and never closer than one second; pages are taken one site at a time in turn, so a site asking for 120 seconds (`www.azleg.gov`) waits while the others are asked. A site asking for more than 300 seconds is not fetched (status `robots`, naming the delay). Until 2026-12-07 the job paused a flat second and ignored `Crawl-delay`, which 17 of the 290 sites DoPolitics fetches from set (3 to 120 seconds). Requests wait 20 seconds and get two tries, so one site that never answers costs under a minute.
3. The body says what it is: a PDF starts with `%PDF-`. PDFs are read with [pypdf](https://pypdf.readthedocs.io/) (about a fifth of the links are PDFs, often a constitution or a code section), web pages with BeautifulSoup, keeping the page's words and dropping its scripts, menus, header and footer, and XML, such as Utah's statutes, with the standard library's ElementTree, one element to a line. A page inside one big `<form>`, as ASP.NET sites build them, keeps its words; only the form's controls are dropped.
4. Each page is stored with a status (`ok`, `robots`, `failed`, `unsupported` or `empty`) and, when it can't be used, the reason. Under 200 characters is `empty`: a scanned PDF or a page built by JavaScript. The run ends with a list of those pages and the offices citing them, which goes to the research session to find a better official page. One bad page never fails the run.

The job is not scheduled yet; it runs by hand.

### Office copy

`ingest/office_copy.py` has Claude write the two sections of each statewide office, legislative chamber, commission, court and elected board, "What this office does" and "How this reaches you", from those stored pages, and stores them in `state_office_copy` for review, the way bill summaries are made:

```
uv run --env-file .env python -m ingest.office_copy estimate
uv run --env-file .env python -m ingest.office_copy sample --office IL/comptroller --budget 1
uv run --env-file .env python -m ingest.office_copy submit --budget 15
uv run --env-file .env python -m ingest.office_copy collect msgbatch_...
uv run --env-file .env python -m ingest.office_copy review
uv run --env-file .env python -m ingest.office_copy revise --budget 1
```

1. Each office's text is built from its readable pages: a page of up to 8,000 characters goes in whole, and from a longer one, such as a whole constitution, only the lines that name the office (its title, what the title is of, its slug as words, and for a chamber words like "House of Representatives"; "lieutenant-governor" matches too), with two lines before and six after, `[...]` marking what was left out. Short pages are taken first, so they always fit, and an office gets at most 40,000 characters; what fits is then given in the order the office cites its pages, so the law that sets its powers leads. `sources_hash` is the SHA-256 of that text.
2. An office is due when nothing has been written from its current text by this prompt and model, and it has no approved description; named with `--office`, it is written again on purpose. New page text makes an office without approved text due again. The text changes when a page is added, when a page becomes readable or stops being readable, or when a page fetched again reads differently, so an office with approved text is not written again when its text changes: the approved text stays, and the run lists the office as changed since approval.
3. The instructions (`ingest/office_prompt.py`) are a task plus the "How we write about an office" section of the [editorial policy](docs/editorial-policy.md), word for word; editing that section gives a new prompt version without touching the bill prompt. For a body with more than one member, the message also gives its size, counted from DoPolitics' own district data (named districts when they cover the map, as New Hampshire's 400 seats need, else the map in force today) and used only when the people serving today fit it, with the members each share of the body takes (a majority, three-fifths, two-thirds, three-fourths) worked out in code, so Claude never does the arithmetic. The answer is JSON with each section as a list of sentences, stored joined into one text. Structured outputs can't cap a list's or a string's length, so the code checks: an answer with more than three sentences or 110 words in a section, or with a semicolon, is not stored, and the next run writes that office again. The prompt asks for at most 100 words; the check allows ten more, so an answer a few words long isn't thrown away and paid for again, which is why the editorial policy promises about 100 words. A revision may be as long as the approved text it changes, since it keeps the sentences the note doesn't touch.
4. `estimate` counts tokens (free) and prints the most a run could cost; `sample` sends one at a time and prints each answer; `submit` sends a batch at half price and `collect` stores it, skipping any office whose text changed since it was sent. Both refuse to send when the most it could cost is over `--budget`. Prices, the model (Claude Opus 5.5) and the budget code are the bill summaries'.
5. A new draft supersedes the office's older drafts that nobody has reviewed, marking them `superseded` (`migrations/versions/0029_superseded_office_copy.py`), so `review` shows one draft per office. Approved and rejected rows keep their decision, and a rewrite (below) supersedes nothing.
6. `review` shows each draft with the pages it came from (`v` prints the text it was written from) to approve or reject, each with an optional note, rewrites first with their changes marked `[-removed-] {+added+}`.
7. `revise` rewrites to those notes, one request at a time and within `--budget`, as the bill summaries' `revise` does: an approved description with a note gets a revision that changes only what the note asks (the approved text stays live until the revision is approved); a rejected draft, when nothing else stands for the office, is redrafted from its pages with the rejected text and its note; a rejected revision with a note gets another try at revising the approved text, and without a note the approved text stays. Each rewrite points back to the row it answers, which is rewritten once, and each kind has its own prompt version.

The office tile shows an approved office's two sections, and a draft's "What this office does" marked as not yet reviewed; "How this reaches you" appears only once approved, and a rejected or superseded draft never appears.

## Photos

The `member_photos` table (`migrations/versions/0008_member_photos.py`) holds one photo per member, as the image itself. A Render server's disk is replaced on every deploy, so a folder of downloaded files would vanish; rows in Postgres do not, and a new photo needs no deploy. Each row also keeps the image's SHA-256, where it was downloaded from, and the credit line its source asks for, if any.

`ingest/photos.py` loads a photo for every sitting member:

```
uv run --env-file .env python -m ingest.photos
```

`--missing-only` looks only for sitting members with no photo stored yet. The nightly members job runs it, so a member sworn in today has a photo tomorrow instead of on the 1st of next month, and most nights it asks about nobody. A member no source has a photo of is asked about again each night until one does.

[unitedstates/images](https://github.com/unitedstates/images) is asked first: its photos are public domain, 225 by 275 pixels, and named by Bioguide ID. When it has none, usually for a member who arrived in a special election, the member's record on the Congress.gov API supplies one, with a credit such as "Courtesy U.S. Senate Historical Office" that the member tile shows under the photo. A member neither source has gets a plain silhouette. Every download must start like a JPEG and be under 1 MB, and the table checks the size again.

The load is idempotent, keyed on the Bioguide ID. A photo whose image and credit are unchanged is not written again, so `updated_at` says when a photo last changed and the run reports how many did. A photo belongs to a row in `members`, so run `ingest.members` and `ingest.officials` first. Each run is recorded in `ingestion_runs`; add `--limit` to stop after a few members.

### State officials' photos

A state official's photo comes from the state's own site when the site's terms allow a public website to show it, and otherwise from Wikimedia Commons when the match is certain.

`state_photos` (`migrations/versions/0024_state_photos.py`, extended in `0025_state_official_photos.py`) holds one photo per state official, kept in the database and served from this site like members' photos, so a visitor's browser still asks no other site for anything. Each row keeps what proves the photo may be shown: the image's own page, its license and license address, whom to credit, and how it was matched to the person.

`ingest/state_photos.py` finds them on [Wikimedia Commons](https://commons.wikimedia.org/) through [Wikidata](https://www.wikidata.org/), which records who holds each state's legislative seats ("member of the Illinois House of Representatives", any position below "state legislator of the United States", Q106088317, begun since 2008) and, for many, a photo. A legislator gets a photo only when the match is certain, since a wrong face on the wrong person is the one mistake this must never make:

1. A Wikidata person currently holds a seat in the same state and chamber.
2. With the same name, compared as first name, last name and suffix, with accents, initials, quoted nicknames and punctuation left out (`P. Scott Neville, Jr.` is `scott neville jr`); a different suffix is no match, since a father and son can share a name and a chamber.
3. Nobody else in that state and chamber shares the name, on either side.
4. Where Wikidata names the district, it is the legislator's own (compared by number; not in Massachusetts, New Hampshire and Vermont, whose districts are named for places and can't be compared with map codes).
5. Wikidata gives exactly one photo, and its file name carries the legislator's last name, so a crowd or event picture, where the face shown may be someone else's, is never used.
6. Its Commons page gives a Creative Commons Attribution license (with or without ShareAlike, any version), CC0 or public domain, and names someone to credit when the license asks for credit. Anything else is left out rather than guessed.
7. Public domain counts only with a reason that can be trusted. On Commons it is a claim, and the category the file's license tag adds says why. A photo is kept when the photographer released it (`PD-author`, `PD-self`, `PD-author-FlickrPDM`) or a named federal agency took it (`PD US Military`, `PD US National Guard`, `PD NASA` and others, listed in `PUBLIC_DOMAIN_REASONS`). Left out: a state government's claim (`PD California`, `PD-MAGov`, `PD Florida`), which official pages have contradicted; the general `PD US Government` and `PD US Congress`, found on state legislatures' own headshots; and a generic or missing reason. A state's own photos come back where the state's published terms prove they are free to use.

Statewide officials, justices, commissioners and board members are matched by the same rules 2, 3, 5, 6 and 7, from every state office Wikidata shows a person holding (a position that applies to the state and isn't a legislative seat), with one rule more: Wikidata must show them in this very office. Its name for the position, without the state's name and the words "of", "the", "and", "state", "associate" and "member", must be the office's title word for word: "Governor of Montana" is "Governor", "Illinois Attorney General" is "Attorney General", "Associate Justice of the Colorado Supreme Court" is "Justice of the Supreme Court". So a Lieutenant Governor never matches a Governor's record, and someone found only through an old legislative seat Wikidata never closed gets no photo, even when it is the right person. Measured on 2026-12-09, this takes statewide executives from 14 photos of 285 to about 116. For seats and offices alike, a term Wikidata already gives an end date counts as held until that date has passed: Wikidata often records a term's end before it comes, and on 2026-12-09 that left out 21 matched officials, among them Tim Walz, Governor of Minnesota until January 4, 2027. Wikidata rarely records a justice's seat, so most justices get their photos from state sites (below), not from here.

Anything less leaves the plain silhouette. Under each photo, the office tile shows a small "Photo credit" button whose tooltip (on hover or keyboard focus, a tap on a phone, built like the member tile's pay tooltip) gives the credit line, the license (linked to the license's text) and a link to its Commons page, which the licenses require, without taking room from the tile. A run keeps a photo whose image is unchanged without downloading it again, removes the photo of anyone no longer matched or no longer serving, and keeps what a person had when one download fails. On 2026-12-06, 1,887 of 7,320 serving legislators matched; the rest were left out because Wikidata had nobody with that name and seat (3,044), had no photo (2,251), named another district (64, mostly districts redrawn since), gave a photo not named for them (63) or gave several (11). Of the 1,887, 1,271 photos passed the license rules and are shown (283 public domain, 988 Creative Commons); 471 were public domain without a provable reason, 140 had no free license, 2 asked for credit and named nobody, 2 were missing from Commons and 1 was over 1 MB. Official photos are stored and committed before Wikimedia is asked anything, since they need nothing from it; Wikidata is asked one state at a time (each state found by its English name), with a one-second pause between states and three tries a minute apart for each: from Render's network the single all-states answer (4 MB) stalled and was cut off after 93 seconds, while one state's (about 100 KB) came whole in 7 seconds, and quick retries drew a 502 and then `429 Too Many Requests` (2026-12-07; compared back to back, the 50 answers hold exactly the rows of the single query); if Wikidata or Commons still can't be read after the retries, the run is recorded as failed, the official photos stay, and every Commons photo is left as it was, so nobody loses a photo because Wikimedia was busy. `--dry-run` reports the matching and stores nothing; when Wikidata can't be read it still reports the official photos and ends with that error. Statewide officials and justices come next, then the states' own official photos where a state's terms make them free to use.

```
uv run --env-file .env python -m ingest.state_photos --dry-run
uv run --env-file .env python -m ingest.state_photos
```

#### Photos from state sites

[state-officeholders](https://github.com/jrwiegsDev/state-officeholders) records, state by state, the official sites whose own terms let a public website show their photos (`photo_terms`: the hosts, the offices covered, public domain, an open license or permission with conditions, the terms page and the sentence that grants reuse), and the official portraits on them (`Holder.photo` for curated holders, `photos` for people whose office comes from Open States). The nightly state offices job stores them in `state_photo_terms` (one row per office the terms cover) and `state_official_photos`, and the Open States step keeps each person's `image` in `state_officials.image_url`.

`ingest/state_photos.py` chooses each serving official's photo in this order:

1. An official portrait listed in state-officeholders, when the image file's own host is listed in that office's terms. A covered page showing an image from somewhere else doesn't count.
2. The image Open States lists, only on a host whose terms cover every photo there (`covers_all_photos`), such as the New York Senate and the North Carolina General Assembly.
3. A Commons photo, matched as above.

Each official file passes the same robots.txt rules as the office source pages (`ingest/office_sources.py`), may redirect only to a host its terms list (a redirect anywhere else is refused and the person may get a Commons photo instead), and each site is asked as far apart as its `Crawl-delay` asks, never closer than a second, one site at a time in turn (`le.utah.gov` asks for 10 seconds, so its roughly 100 legislators' photos take about 17 minutes). Official sites serve their originals, some over 10 MB, so each file is decoded with [Pillow](https://python-pillow.org/) first: a damaged file, anything but a JPEG or PNG, or a picture claiming more than 50 million pixels (a "decompression bomb") is refused. A photo larger than 1 MB or wider than 450 pixels is scaled to 450 pixels wide, unless its terms forbid altering it (`no_alterations`): such a photo is stored byte for byte, only if it is already under 1 MB, and shown whole, scaled to fit the frame but never cropped. A person whose official photo is refused falls back to Commons.

The tooltip under an official photo says "from the official site, shown under its terms", linking both, and adds the email address the terms ask reusers to show, if any (`notice_email`). A few sites allow only noncommercial or non-profit use (Michigan House, North Dakota's Insurance Department). DoPolitics shows those photos because it is free, shows no ads and sells nothing; if that ever changed, those photos would have to come down.

## Members

`officials` answers "who holds this seat today", and it drops a member the day they leave office. Votes are cast by people, and a member's votes outlast their seat. The `members` table (`migrations/versions/0004_members.py`) is the record of the people: one row for everyone who has ever served in Congress, back to 1789, and nobody is ever removed from it.

`ingest/members.py` loads it from the same project, reading both the current and the historical file:

```
uv run --env-file .env python -m ingest.members
```

Each row holds the member's Bioguide ID, their name, and their Senate LIS ID if they have served there. The House publishes its votes by Bioguide ID and the Senate by LIS ID, so this table is what lets a Senate vote be tied to the same person as everything else. The LIS ID is unique, so two people can never share one.

The table holds everyone, not only the current Congress, because a chamber's roll can name someone with no term in it: the opening roll call of the 119th Congress lists a member-elect who never took his seat. Loading the whole history means a vote can always be tied to a known person, and it is the groundwork for looking up any past member's record.

The load is idempotent, keyed on the Bioguide ID. When a member leaves office the source moves them from the current file to the historical one, and the next run updates their row to match. A read with fewer than 12,000 people is treated as broken and refused. Each run is recorded in `ingestion_runs`. Add `--dry-run` to print the rows without writing anything.

## Votes

Two tables (`migrations/versions/0005_votes.py`) hold the roll calls. `votes` has one row per roll call: chamber, Congress, session, roll number, when it happened, the question, the bill or nomination it concerned, and the result. `vote_positions` has one row per member per roll call, with the member's position and their party and state as recorded that day.

`ingest/votes.py` loads them from the chambers' own records, the [House Clerk](https://clerk.house.gov/) and [Senate.gov](https://www.senate.gov/), which publish one XML file per roll call:

```
uv run --env-file .env python -m ingest.votes --chamber house
uv run --env-file .env python -m ingest.votes --chamber senate --congress 119 --session 1
```

The Congress and session are not written into the loader. `ingest/congress.py` works them out from the date: a Congress lasts two years and is seated on January 3 of an odd year, so January 1 and 2 still belong to the year before. Run without `--congress` and `--session`, the loader takes today's date, loads the session in progress, and also checks the one before it, because a vote cast in a session's last days can be published after the next has begun. When a new Congress is seated the loader moves to it without a code change.

Every roll call is loaded, including quorum calls and procedural votes, and each position is stored exactly as the chamber spells it. That is `Yea` and `Nay` on some votes, `Aye` and `No` on others, `Present`, `Not Voting`, and in the election of the Speaker a candidate's name.

Neither chamber says which votes are final and which are steps along the way, so the loader gives each vote a category, stored in a column added by `migrations/versions/0006_vote_category.py`:

| Category | What it covers |
|---|---|
| `legislation` | Final votes on a bill or resolution: passage, accepting the other chamber's version, a veto override |
| `nomination` | Senate confirmations |
| `procedural` | Everything else: amendments, cloture, motions to proceed, recommit or table, quorum calls |

The rule is `categorize` in `ingest/categories.py`. It reads the vote's question, and for two questions that cover both kinds of vote it reads the title too: a House resolution is `legislation` unless it is a rule setting the terms for debating a bill, and the Senate's catch-all "On the Motion" is `legislation` only for a motion to accept the House's version. A question wording the rule has never seen counts as `procedural`, so nothing is shown as a final vote by mistake, and the loader reports it. When a rule changes, this re-labels the stored votes without downloading anything:

```
uv run --env-file .env python -m ingest.votes --recategorize
```

The loader also records which bill a vote concerns, in two columns added by `migrations/versions/0007_bills.py`. The House writes a bill as `H R 5103` and the Senate as `H.R. 5103`; `bill_for` in `ingest/bills.py` turns both into the type and number Congress.gov files the bill under, `hr` and `5103`. A vote that names no bill, such as a nomination or a quorum call, leaves both columns empty, and a check constraint keeps them filled or empty together. The same `--recategorize` command fills these columns for stored votes.

The same migration creates the `bills` and `bill_summaries` tables, described under [Bills and summaries](#bills-and-summaries).

The two chambers publish different formats, so each has its own parser, and both produce the same rows. The differences they absorb:

- **Member IDs.** The House identifies members by Bioguide ID and the Senate by its own LIS ID. Senate positions are translated through the `members` table, and an ID that can't be translated fails the run instead of dropping a senator's vote.
- **Times.** Both publish Eastern time in different layouts. Each is converted and stored as an exact moment.
- **Finding new votes.** The Senate publishes a list of each session's votes. The House does not publish one a program can rely on, so the loader asks for the roll call after the last one it has, then the next, until one is missing. The Clerk answers a missing roll call with a normal success status and a short error document, so the loader checks the document itself, not the status.
- **A vote held but not posted yet.** Either chamber can be slow to post a vote's page: the Senate sometimes lists a vote before its page is up. A vote held in the last three days (`POSTING_DAYS`, so a Friday vote has until Monday) ends the run quietly, with a line in the log, and the next run starts from it. Once it is older, the run fails with `VoteNotPosted` so the email goes out, since a stuck vote would otherwise hold back every vote after it without a word. The Senate's list gives each vote's date. The House has no list, so when a roll call is missing the loader also asks for the next number: if that one is up, the missing one was held and not posted, and the next one's date decides. The Senate's list gives a day and month and the session's year once, and a date earlier than the vote before it is read as the next January, as when the 116th Congress voted on January 1, 2021.

A session is filed under the year it starts in, and a vote cast in the first days of the following January still belongs to it.

Each position must belong to a row in `members` and each belongs to a row in `votes`, enforced by foreign keys, so run `ingest.members` first. A vote and its positions are committed together as soon as they are saved. A run that fails partway is recorded as failed in `ingestion_runs` and keeps what it had saved, and the next run carries on from there. The loader pauses between requests and identifies itself to the source.

## Bills and summaries

Two tables (`migrations/versions/0007_bills.py`) hold the bills. `bills` has one row per bill: its Congress, type and number, title, policy area, sponsor, the date it was introduced, its latest action, and a link to its page on Congress.gov. `bill_summaries` has one row per version of a bill's official summary. The Congressional Research Service writes a summary at each stage a bill reaches, such as "Introduced in House" or "Passed Senate", so a bill can have several, and each row records the stage and its date. `bills.title_search` (`migrations/versions/0011_bill_title_search.py`) holds the title as searchable words, a `tsvector` that Postgres computes itself whenever a title is stored (a generated column), with a GIN index so a search can find every bill containing a word without reading each title. `bill_summaries.summary_search` (`migrations/versions/0016_bill_summary_search.py`) does the same for each version of a bill's official summary.

`ingest/bills.py` loads them from the [Congress.gov API](https://api.congress.gov/):

```
uv run --env-file .env python -m ingest.bills
```

The loader stores every bill of the 119th Congress onward, so a bill can be found whether or not it ever reached a vote: about 20,000 for the 119th, where only a few hundred get a roll call. Each run lists every bill of each Congress from the 119th to the current one, 250 to a request, and downloads only the ones that are new or have changed. The list gives only the day a bill last changed, so a stored bill is downloaded again when it changed on or after the day before its last download: once or twice per change, then not again until it changes. A bill some vote names is downloaded first if it is not stored yet. The 120th Congress is picked up on January 3, 2027 with no code change (`congresses_since` in `ingest/congress.py`).

`--limit` caps how many bills a run downloads, the most recently changed first, and the nightly job uses `--limit 8000`: the roughly 19,500 bills not yet stored when this began are worked through over three nights, and after that a night has a few hundred. A pause after every request keeps a run under 14,400 requests an hour, inside the API's limit of 20,000. A bill whose sponsor is not in `members` yet (a new member's first bill before the daily members run picks them up) is skipped and reported, and tried again the next night; a record that cannot be read is skipped so it cannot block the bills after it, and the run is then marked failed, naming it. A bill whose list of actions or summaries is shorter than its own record counts is never stored. If it changed in the last 24 hours, Congress.gov's list may only be behind its record, so it is left for the next night and reported, and the run still succeeds; if it changed longer ago, it counts as unreadable.

A vote is tied to its bill by Congress, type and number, the same three values on both tables, so the votes loader never has to wait for this one. A vote on a bill that has not been loaded yet simply has no bill attached.

The API key is read from `CONGRESS_API_KEY` and sent in a request header, never in the address, so it cannot end up in a logged URL or in a recorded error.

Summaries are published as HTML. `html_to_text` in `ingest/plain_text.py` converts each one to plain text with [Beautiful Soup](https://www.crummy.com/software/BeautifulSoup/) at load time: a paragraph becomes a block set apart by a blank line, a list item becomes a line starting with a dash, and bold, italics and link addresses are dropped. The API serves only that text, so the web app never has to display markup written by another site. The original HTML is stored beside it and never served, so the conversion can be improved and re-applied later without downloading anything again.

Some bills have no official summary, and some never get one. That is stored as a bill with no summary rows, and the API returns an empty list for it.

**Actions.** `bill_actions` (`migrations/versions/0012_bill_actions.py`) holds every step a bill has taken: introduced, referred to committee, passed by a recorded vote or by voice vote or unanimous consent, sent to the President, signed. This is the only place a bill passed without a roll call shows that it passed, since no vote record names it. The loader asks for a bill's actions alongside its summaries, 250 to a request (the API sends 20 at a time unless asked for more), page by page for the rare bill with more, and refuses the bill if fewer arrive than its record says it has, rather than store part of a bill's history as all of it. A bill whose record lists no actions costs no request for them.

**Titles.** `bill_titles` (`migrations/versions/0015_bill_titles.py`) holds every distinct title a bill has gone by: its official title, its short titles (as introduced, as passed, as enacted), short titles for parts of it, and a popular title for the best known, such as "One Big Beautiful Bill Act" for H.R. 1, whose stored title is "An act to provide for reconciliation pursuant to title II of H. Con. Res. 14." Congress.gov lists a title once for each type it holds, so a row keeps the most telling `kind` it is listed under (popular, short, portion, official, display), and a generated `title_search` column with a GIN index makes its words searchable, as `bills.title_search` does for the stored title. The loader reads a bill's titles with it, one more request, and replaces its stored set; they are a supplement, so if they cannot be read the bill is still saved, its stored titles are kept and a warning is logged. Every bill has at least one title, so a bill with none stored has never had them read: after the new and changed bills, each run reads the titles of up to `TITLES_PER_RUN` (4,000) such bills, most recently active first, as its own recorded run (`bill_titles` in `ingestion_runs`). That caught up the roughly 20,000 bills stored before titles were kept over about five nights, and the run's output says how many are left while there are any.

An action has no identifier of its own, and two can be identical: a bill sent to two committees gets one referral row for each. With nothing to match on, an upsert cannot tell a changed action from a new one, so each run replaces the set: it deletes the bill's stored actions and inserts the list just read, in the same transaction that saves the bill. A reader sees the old list or the new one, never a mix or an empty list. Rows are keyed on the bill and their position, oldest step first.

Congress.gov records most steps twice: once in the chamber's own words ("House floor actions", "Senate") and once by the Library of Congress in plain form, such as "Passed/agreed to in House: On motion to suspend the rules and pass the bill Agreed to by voice vote." Every action is stored except one with no words: the Library of Congress sometimes sends a copy of a step without its text (S. 3347's introduction came as both "Intro-S" with no text and "Introduced in Senate"), and that copy is left out, as it has nothing to show. The bill tile and the API show only the Library of Congress steps, and a step it recorded twice under two codes (as with "Introduced in House") is shown once.

The load is idempotent: a bill is keyed on its Congress, type and number, a summary on its bill and version, and a bill's actions are replaced as a set. Each bill is committed with its summaries and actions as soon as it is saved, so a run that fails partway keeps what it had. A bill Congress.gov does not have is reported and skipped; any other failure, such as a refused key, fails the run. Each run is recorded in `ingestion_runs`. Every sponsor must be a row in `members`, so run `ingest.members` first.

### Generated summaries

`ingest/summaries.py` asks Claude for two texts per bill, written from its newest CRS summary: a plain-language summary and a one-to-three-sentence "How this does you" callout. Only bills that a stored roll call names, or that became law, are written up; any other bill is written only when named with `--bill`. Of the thousands of bills introduced in a Congress, those are the ones that reached a recorded vote or changed the law, and the limit keeps the nightly job from drafting bills that never moved. The instructions are in `ingest/prompt.py`, followed by the "How we write about a bill" section of `docs/editorial-policy.md`, so the writing rules readers see are the rules the model follows. The policy's other sections are about the site, not the writing, and are not sent. Each answer is stored in `generated_summaries` (`migrations/versions/0009_generated_summaries.py`) as a draft, with the prompt version, the model, its token counts and what it cost.

The API key is read from `ANTHROPIC_API_KEY` in `.env`. Only these commands send requests, and only when run by hand or on a schedule; the web app never imports the Anthropic SDK, and a test checks that.

```
uv run --env-file .env python -m ingest.summaries estimate --limit 10
uv run --env-file .env python -m ingest.summaries sample --bill 119/hr/498
uv run --env-file .env python -m ingest.summaries submit --budget 6
uv run --env-file .env python -m ingest.summaries sample --new-only --limit 20 --budget 5 --fit-budget
uv run --env-file .env python -m ingest.summaries collect msgbatch_...
uv run --env-file .env python -m ingest.summaries review
uv run --env-file .env python -m ingest.summaries review --previous
uv run --env-file .env python -m ingest.summaries revise
```

- `estimate` counts tokens, which is free, and prints the most the requests could cost.
- `sample` sends requests one at a time and prints each answer, for tuning the prompt.
- `submit` sends them through the Batch API at half price, and `collect` stores the answers once the batch has ended.
- `sample`, `submit` and `revise` refuse to send anything when the most it could cost is over `--budget` dollars. The most is a worst case: every answer counted at its full token allowance, about 2.5 times what a typical summary really costs.
- `--fit-budget` (on `sample` and `revise`, which the nightly jobs use) sends what fits instead: requests in order, each counted at its worst case, skipping one that would cross the budget and still taking smaller ones after it. What is left waits for the next run, and the log names it. An unattended job that refused everything would refuse the same list again every night; this way a busy night spreads over the nights after it. Manual runs keep all-or-nothing, to know before spending.
- `--new-only` keeps only bills with nothing written from their newest CRS summary: bills with no generated summary at all, and bills whose approved text or draft came from an older stage (written from Introduced when the newest is Public Law, say). It is what the nightly job runs, so new bills get a draft the next morning and a bill that moved forward gets one from its new stage, without an older prompt's drafts being written again. The site keeps showing approved text until the newer draft is approved. A rejected bill is redrafted by `revise` (see Rejections below).

**The prompt version.** It is a 12-character fingerprint of the full instructions, so any edit to the prompt or to the policy's writing rules gives a new version (an edit to another section of the policy does not), and every stored answer names the exact instructions it was written under. A new version makes every bill due again, except a bill whose summary is already approved. Naming a bill with `--bill` writes it again anyway.

**Review.** `review` shows each draft beside the CRS summary it came from, one at a time, to approve, reject or skip, with an optional note. Each decision is saved as it is made. `review --previous` first walks the decisions of the last 7 days, newest first, so a mistake can be sent back to the drafts. Times are shown in the local time zone.

**Revisions.** An approval with no note means the text is final. An approval with a note means the text goes live as it is, but the note asks for a change. `revise` sends the approved text and the note back to Claude, with instructions to make that change and keep every other sentence word for word, and stores the result as a new draft that points back to the row it revises. The next `review` shows revisions first, with the date and the note, and the changed words marked `[-removed-] {+added+}`. Approving a revision puts it on the site in place of the original; rejecting it keeps the original. Each row is rewritten only once, so a rejected revision is not tried again on every run unless its rejection asks for that (see below).

**Rejections.** A rejection asks for a rewrite too, so no bill is left with nothing to show. When nothing approved stands for the bill and no draft is waiting, `revise` redrafts it from its newest CRS summary, given the rejected text and the note on it, if any, with instructions to follow the note and not repeat what it names (or, with no note, to write fresh instead of rewording). When the rejected row was a revision of approved text, a note asks for another try: `revise` sends the approved text, its note, the rejected try and the new note; no note means keep the approved text as it is. Either rewrite is stored as a draft that points back to the rejection, and the next `review` shows it first with the date and the note: a redraft in full, another try with its changes from the approved text marked. A redraft shows on the site as not yet reviewed. Only a bill's newest rejection counts, each is rewritten once, and a rejected rewrite is itself a rejection, so every try follows a decision someone made. The nightly `revise-summaries` job runs all of this.

## API

The API is a FastAPI app in `app/main.py`.

Every response carries security headers (`app/security.py`). A strict Content-Security-Policy lets the browser run scripts and styles and load images only from this site; the site can afford one because HTMX and the stylesheet are served from `/static` and no page has inline code. `/docs` and `/redoc` get a looser policy that allows the CDN and inline code FastAPI's interactive docs need. The others: `Strict-Transport-Security` (HTTPS only, for a year), `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `X-Frame-Options: DENY` and a `Permissions-Policy` refusing location, camera and microphone. Browser tests walk the whole tile flow, the policy pages and both docs pages and fail on any policy violation the browser reports.
The web app writes one log line per request to standard output (`app/logs.py`), such as `INFO request=00ad2fc528744211 app.requests: GET /health 200 in 3 ms`: method, path, status and time, never the query string or body, so search words and addresses stay out. Every line, from any logger, is tagged with the request's ID: on Render, the ID Render gives the request (the `Rndr-Id` header, also shown in Render's own request logs); elsewhere, a made-up one. An ID from a header is used only if it is 1 to 64 letters, digits or hyphens, so nobody can forge a log line through it. The ID is sent back in an `X-Request-ID` header, and a request that crashes is logged at ERROR with its ID before the 500 goes out. Render checks `/health` every few seconds, so a health check is logged only when it fails. `/` and `/health` answer `HEAD` as well as `GET`, since Render and uptime monitors probe with either. On Render, uvicorn's own access log is switched off (`--no-access-log`), since this line replaces it.

Address lookups are rate-limited (`app/ratelimit.py`): each visitor gets 10 lookups in any 60 seconds, on `POST /lookup` and `POST /tiles/officials`. Past that, the API answers `429 Too Many Requests` with a `Retry-After` header, the page shows a short message in the officials tile, and the Census Geocoder is not asked. The limit is a sliding window: each visitor's recent lookup times sit in a list, times older than a minute drop off, and a lookup is refused while 10 remain, so there is no fixed minute to game. A lock keeps two simultaneous requests from both slipping under the limit. Only a lookup with a valid address counts. Visitors are told apart by IP address: Cloudflare's `CF-Connecting-IP` header, which Cloudflare (in front of every Render service) sets to the connecting address and won't let a visitor send, rather than `X-Forwarded-For`, where Render keeps whatever a visitor wrote at the start of the list, so its first entry could be faked to dodge the limit. Without that header (on a laptop, in tests), the connection's own address is used. The address is held only in the app's memory and forgotten about a minute after their last lookup by a timer that runs every 10 seconds; it is never written to the database or logs. The counts reset when the app restarts, which is fine for one process.

The web app borrows database connections from a pool (`app/deps.py`, using `psycopg_pool`) instead of opening one per request. The pool opens when the app starts, keeping 2 to 10 connections, and closes when it stops; each request borrows one and gives it back, committed if the request succeeded and rolled back if it failed. Opening a connection costs a network round trip and a password check, which adds up once the database is on another server, and Postgres caps how many connections it accepts, so the pool keeps requests fast and the total bounded. The pool reads the database settings at startup, not at import, so the tests can point it at their own database. The loaders and migrations still open a single connection each with `ingest/db.py`'s `connect()`.

An address lookup is the exception to one connection per request. It asks the Census first and borrows a connection only once it has an answer, for the lookup and its count (`get_borrow` in `app/deps.py`). The Census can take several seconds, and a lookup that held a connection while it waited would hold one it wasn't using: ten slow lookups would take the whole pool, and every other page, and `/health`, would wait behind them. `tests/test_pool.py` holds twenty lookups at the Census at once and checks that `/health` still answers.

Every pooled connection also has a time limit: Postgres cancels any one query from the web app that runs longer than 10 seconds (`statement_timeout`, set when the connection opens), so a runaway query can't hold a connection, or a visitor, without end. Pooled connections also never prepare statements (`prepare_threshold=None`). psycopg prepares a query once it has run five times on one connection, and after five more runs Postgres may switch a prepared query to one generic plan for every value. Measured in production (2026-12-17), under that plan a Bill Search for "veterans" took 1.3 s instead of 0.5 s, and one for "the" 7.8 s instead of 0.02 s. Unprepared, each query is planned for its own values. The slowest query measured in production, a Bill Search run under a reusable plan, took about 7.8 seconds. The limit belongs to the pool, so the loaders, which open their own connections, are not affected.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Confirms the API is up and can reach the database |
| `POST` | `/lookup` | Takes a street address in four fields, returns the district and its members of Congress |
| `GET` | `/members/{bioguide_id}/votes` | Returns a member's most recent votes, newest first |
| `GET` | `/bills/{congress}/{bill_type}/{bill_number}` | Returns a bill and its official summaries |
| `GET` | `/photos/{bioguide_id}.jpg` | Returns a member's photo |
| `GET` | `/photos/state/{person_id}` | Returns a state official's photo, a JPEG or PNG; its license and credit are on the office tile |

```
curl -X POST http://127.0.0.1:8000/lookup \
  -H 'Content-Type: application/json' \
  -d '{"street": "401 S 2nd St", "city": "Springfield", "state": "IL", "zip_code": "62701"}'
```

The address is four fields, not one line, so nobody has to guess where the commas go. `Address` in `app/address.py` holds the rules, and the API and the web app both use it: a street is required, with either a ZIP code or a city and state. The state is its two-letter abbreviation and the ZIP code is five digits.

```json
{
  "district": {"state_fips": "17", "code": "13", "name": "Congressional District 13"},
  "senators": [{"name": "...", "party": "...", "phone": "...", "website": "..."}],
  "representative": {"name": "...", "party": "...", "phone": "...", "website": "..."},
  "updating": {"senators": 0, "representative": false},
  "state_districts": [
    {"chamber": "upper", "code": "048", "name": "State Senate District 48", "geoid": "17048"},
    {"chamber": "lower", "code": "096", "name": "State House District 96", "geoid": "17096"}
  ],
  "state_officials": {
    "legislature": [
      {"category": "legislature", "title": "State Senator", "ballot": "party-nominated", "person_id": "...", "name": "...", "party": "...", "seat_label": null, "photo_path": "/photos/state/...", "photo_whole": false, "vacant": false, "updating": false}
    ],
    "statewide": [
      {"category": "statewide", "title": "Governor", "ballot": "party-nominated", "person_id": "...", "name": "...", "party": "...", "seat_label": null, "photo_path": null, "photo_whole": false, "vacant": false, "updating": false}
    ],
    "courts_and_commissions": [
      {"name": "Supreme Court", "category": "court", "holders": [
        {"category": "court", "title": "Justice of the Supreme Court", "ballot": "nonpartisan", "person_id": "...", "name": "...", "party": null, "seat_label": "Seat A", "photo_path": null, "photo_whole": false, "vacant": false, "updating": false}
      ], "district": null, "updating": false}
    ]
  }
}
```

Each senator and the representative also carry `has_photo` and `photo_credit`. When `has_photo` is true, the photo is at `/photos/{bioguide_id}.jpg`.

`state_districts` lists the state districts that contain the address: state senate (`upper`) first, then state house (`lower`), then any court or commission district built from counties, by its map's name (such as `supreme-court`). It is a list rather than one entry per chamber because a state house can place one address in two districts (New Hampshire's floterial districts overlap its other districts), and Nebraska's single chamber gives only an `upper` entry.

`state_officials` holds who sits in those districts (`legislature`, state senate first) and who holds the offices elected statewide (`statewide`: governor, lieutenant governor, attorney general and secretary of state first, then the rest by title). `courts_and_commissions` lists each commission, court and elected board, commissions first (they set utility rates), then the highest court and the rest of the courts, then boards (education, universities), each with its `name` (from its slug: "Court of Criminal Appeals"), `category`, `holders` and `district`. A body elected statewide has `district` `null`. One elected by district (Illinois's Supreme Court, or Colorado's State Board of Education, elected by the state's U.S. House districts, so its district is the address's congressional district) lists only the members from the address's district on its map, plus any seat the whole state elects (Nebraska's Chief Justice), and `district` names that district ("First Judicial District"). Until its map is loaded (built from county lists, or from a state's own shapefile), such a body is left out entirely, never shown with every district's members as a stand-in. It is `null` while the address's state has no offices loaded yet. Only holders serving that day are listed (a holder-elect from the day their term begins). An office whose holder hasn't been loaded yet is left out rather than shown as vacant; a legislature seat state-officeholders shows is vacant (an override) is listed after its chamber's holders with `vacant` `true` and `person_id`, `name` and `party` `null` (every other row has `vacant` `false`). `person_id` is the person's id in Open States or state-officeholders (the office tile's address uses it), `photo_path` is the address of their photo when one is stored (see [State officials' photos](#state-officials-photos)); `photo_whole` is `true` when the photo's terms forbid altering it, so it must be shown whole, never cropped, else `null`, `ballot` says how the seat is filled (party-nominated, top-two, top-four, majority-top-two or nonpartisan), `party` is `null` on a nonpartisan office and also when a partisan office's holder has no party on record (a curated holder whose official page names none; `ballot` tells the two apart, and the page shows "Party not listed" for the second), and `seat_label` names the seat when a district has more than one, as in North Dakota's subdistricts.

When a term ends before its new holder is loaded, the answer says so instead of calling the seat vacant. `updating` counts the state's senators whose term has ended (`senators`) and says whether the House seat's has (`representative`), as on January 3 of an odd year, before the new members are loaded. An office elected statewide with nobody serving and a stored term that has ended is listed with `"updating": true` and no name, and a commission, court or board with `"updating": true` and no `holders`. The page shows each as "A new term has begun; we're updating this seat."

A request runs five steps: `geocode` in `app/geocoder.py` asks the Census Geocoder for the address's coordinates, `find_district` finds the congressional district containing that point, `find_officials` returns who holds its seats, `find_state_districts` (also in `app/districts.py`) finds the state districts, and `find_state_officials` in `app/state_officials.py` returns who holds those seats and the statewide offices. `lookup` in `app/lookup.py` joins the last four.

| Outcome | Response |
|---|---|
| Address resolved | `200` with the district, senators, representative, state districts and state officials |
| House seat is vacant | `200` with `"representative": null` |
| A new term has begun and its members are not loaded yet | `200`, with the empty seats marked in `updating` |
| DC or a territory | `200` with an empty `senators` list |
| Address not found, or outside every district | `404` |
| Street missing or too short, no ZIP code and no city with a state, or a malformed state or ZIP code | `422` |
| Census Geocoder unreachable | `503` |

The lookup is a `POST` with the address in the request body on purpose. A `GET` would put the address in the URL, and URLs are written to access logs by web servers and proxies. The HTTP client's own request logging is turned down for the same reason, and a geocoder failure is reported by its type only, because the full error message contains the request URL.

### A member's photo

```
curl -i http://127.0.0.1:8000/photos/D000563.jpg
```

The answer is the JPEG, with two headers that let a browser skip asking for it again. `Cache-Control: public, max-age=86400` lets it reuse the photo for a day without asking. After that it asks again and sends the `ETag` it was given in an `If-None-Match` header. The ETag is the photo's SHA-256, so when it still matches, the answer is `304 Not Modified` with no body, and the image is not sent twice. A member with no stored photo gets `404`, and an ID that is not a Bioguide ID gets `422`.

### A member's votes

```
curl "http://127.0.0.1:8000/members/B001315/votes?limit=2"
```

```json
{
  "member": {"bioguide_id": "B001315", "name": "Nikki Budzinski"},
  "votes": [
    {
      "chamber": "house", "congress": 119, "session": 2, "roll_number": 314,
      "voted_at": "2026-09-16T23:05:00Z",
      "question": "On Motion to Suspend the Rules and Pass",
      "issue": "S 2403", "title": "Retire through Ownership Act",
      "result": "Passed", "category": "legislation",
      "source_url": "https://clerk.house.gov/evs/2026/roll314.xml",
      "position": "Yea",
      "bill": {
        "congress": 119, "bill_type": "s", "bill_number": 2403,
        "title": "Retire through Ownership Act",
        "policy_area": "...",
        "source_url": "https://www.congress.gov/bill/119th-congress/senate-bill/2403"
      }
    }
  ]
}
```

`find_recent_votes` in `app/votes.py` joins `vote_positions` to `votes` for one member. The member's ID comes from the `/lookup` response. It is a public identifier, unlike an address, so it is part of the URL.

Each vote carries the bill it concerns, joined from `bills` with a `LEFT JOIN` so a vote with no bill is still returned. `bill` is `null` for a vote that names no bill, such as a confirmation, and for a bill that has not been loaded yet. The three values in it are the address of the bill's own endpoint.

| Parameter | Default | Meaning |
|---|---|---|
| `limit` | `20` | How many votes to return, from 1 to 100 |
| `show` | `final` | `final` returns final votes on legislation and Senate confirmations. `all` adds procedural votes |

| Outcome | Response |
|---|---|
| Member found | `200` with the member and a list of votes, which is empty if they have none |
| No member has that ID | `404` |
| Malformed ID, `limit` out of range, or unknown `show` | `422` |

Times are exact moments in UTC. Each vote links to the chamber's own record of it.

### A bill and its summaries

```
curl http://127.0.0.1:8000/bills/119/hjres/20
```

```json
{
  "congress": 119, "bill_type": "hjres", "bill_number": 20,
  "title": "Providing for congressional disapproval under chapter 8 of title 5, ...",
  "policy_area": "Energy",
  "sponsor_bioguide_id": "P000609", "sponsor_name": "...",
  "introduced_on": "2025-01-15",
  "latest_action_on": "2025-05-09", "latest_action": "Became Public Law No: 119-6.",
  "source_url": "https://www.congress.gov/bill/119th-congress/house-joint-resolution/20",
  "summaries": [
    {"version_code": "49", "action_on": "2025-05-09", "action_desc": "Public Law", "summary_text": "..."},
    {"version_code": "00", "action_on": "2025-01-15", "action_desc": "Introduced in House", "summary_text": "..."}
  ],
  "actions": [
    {"acted_on": "2025-01-15", "action_text": "Introduced in House"},
    {"acted_on": "2025-05-09", "action_text": "Became Public Law No: 119-6."}
  ]
}
```

`find_bill` in `app/bills.py` reads the bill, then its summaries, newest stage first, then its major steps, oldest first (see [Actions](#bills-and-summaries)). A summary describes the bill at the stage it names, not at the moment of any one vote, so each carries its stage and date and the page can say which version it is showing.

The list of votes carries only a bill's title and link, and the summaries are fetched here when a bill is opened. One summary can run past 170,000 characters, so sending them with every vote in a list would make each response large for text that is mostly never read.

The summary's original HTML is never sent, and three things keep it that way: the query names its columns and leaves that one out, the endpoint declares the shape of its response so anything not named in it is dropped, and a test hands the endpoint the HTML on purpose and checks it does not come out.

| Outcome | Response |
|---|---|
| Bill found | `200` with the bill, a list of summaries and a list of major steps, each empty if it has none |
| Bill is not stored | `404` |
| Unknown bill type, or a Congress or number below 1 | `422` |

## Web app

The pages are built on the server by the same FastAPI app that serves the API, so there is one service to run and deploy. `app/pages.py` holds the routes, `app/templates/` the [Jinja2](https://jinja.palletsprojects.com/) templates, and `app/static/` the stylesheet and a pinned copy of [HTMX](https://htmx.org/) 4.0.0. While it swaps a tile, HTMX 4 copies each old element's attributes onto the new element with the same id, then puts the new ones back; a `<meta name="htmx-config">` tag in `base.html` adds `style` to its `morphIgnore` list, so a style left on an input (by a browser extension, say) is never copied with `setAttribute`, which the Content-Security-Policy refuses. `tests/e2e/test_csp_in_browser.py` checks it.

| Method | Path | Returns |
|---|---|---|
| `GET` | `/` | The whole page: a greeting and the address form |
| `GET` | `/privacy` | The privacy policy |
| `GET` | `/terms` | The terms of use |
| `POST` | `/tiles/officials` | The officials tile for an address, as a piece of HTML: In Congress, then Your state legislature (with the state district names), Statewide, and Courts and commissions, or "Courts, commissions and boards" when a board is shown (each body folded to one line, such as "Supreme Court, 7 justices", or for a body elected by district, its count for the reader's district: "Supreme Court, First Judicial District: 3 justices", "State Board of Education, Congressional District 1: 2 members"), each section left out when nobody is in it |
| `GET` | `/tiles/clear` | Empty officials, member and bill tiles, for the address form's Clear button |
| `GET` | `/tiles/bills/clear` | An empty Bill Search results list and bill tile, for Bill Search's Clear button |
| `GET` | `/tiles/members/{bioguide_id}` | The member tile: contact details, attendance, a search box, a topic filter and the member's recent votes |
| `GET` | `/tiles/state-officials/{person_id}` | The office tile for a state official (their Open States or state-officeholders id): title, district, party, time in office, contact details, "What this office does" and "How this reaches you", "When you get a say", "How you can Do Politics" (the office's action links) and sources; it empties the bill slot |
| `GET` | `/tiles/members/{bioguide_id}/votes?topic=&q=&offset=` | More vote rows, for "show more", a chosen topic or a search |
| `GET` | `/tiles/bills/search?q=&topic=&offset=` | Bill Search result rows: the bills a search and topic find, twenty at a time, laws first, then bills with a roll call, then the best title matches, then bills found only by their summary; a topic alone lists that topic's bills, and with neither nothing is returned |
| `GET` | `/tiles/bills/{congress}/{bill_type}/{bill_number}` | The bill tile: sponsor, dates, latest action, how the member it was opened from voted (`?member=`; `?from=recent` marks an open from the newest-laws list, for the daily totals only), how each party voted, how the bill moved, the approved plain-language summary if there is one, the official summaries and a link to Congress.gov |

The page is made of tiles. Submitting the address does not load a new page: HTMX posts the form, the server answers with the HTML for one tile, and HTMX puts it into the page. The page routes call the same functions as the JSON endpoints (`geocode`, then `lookup`), so the API and the page cannot disagree. When an address can't be resolved, the tile holds a plain message and the response carries the same status code `/lookup` would give.

The form has separate fields for street, city, state and ZIP code. Each one names what it holds with a standard `autocomplete` value, so a browser can fill all four from an address it has saved, with no outside suggestion service involved. A service that suggests addresses as you type would have to be sent each keystroke, which is why v1 does not use one.

The privacy rules hold here too. The address travels in the body of a `POST` and is never sent back in the HTML or written to a log. The form also declares `method="post"`, because a form sends with `GET` by default and that would put the address in the URL if the script ever failed to load. The stylesheet and the script are served from this app, so opening the page asks no other site for anything. Every link to another site (an official's website or contact form, Congress.gov, a source, GitHub) opens in a new tab (`target="_blank"`), so DoPolitics stays open in its own; each carries `rel="noopener"`, so the opened page can't reach back into this one, and hidden text "(opens in a new tab)" for screen readers. A test checks every outside link on the pages and tiles.

Each official is shown with a photo, which the app serves from its own database (see [Photos](#photos)), so the page still asks no other site for anything.

Choosing an official opens the member tile beside the officials tile. It shows how to reach them, their attendance and pay for each year, and their recent final votes. The photo, name, attendance and pay, contact line and the vote search stay pinned to the top of the tile while the votes scroll beneath, so it is always clear whose votes these are and a search is always in reach. Under the member's role, a line per chamber says how long they have served, the current chamber first, such as "Senate: 5th term (since 1997)" and "House: 7 terms (1983–1997)" (`app/service.py`). The file lists a partial term (filling a vacancy, by appointment or special election) as its own row and does not always say so, so a term a month or more shorter than its chamber's two or six years counts as partial: it sets the "since" year but is not counted, and the count then says "full" ("Senate: 2nd full term (since 2013)"); someone serving only a partial term is "filling a vacant seat". A gap of a year or more in one chamber splits the service into stretches ("House: 6th term (since 2019; also 2003–2007)"); shorter gaps, such as a Congress convening on January 15, are not breaks. Attendance and pay show one year at a time: a pill for each year (newest chosen first) picks the year; a member who changed chambers during a year gets a pill for each chamber that year, such as "2026 Senate" and "2026 House", with the chamber they voted in last chosen first. A year's two lines read "Attendance: 98.9%" and "Pay: $1,506 per day voted". Each number has a tooltip, on hover or keyboard focus (a tap on a phone): the votes behind the percentage ("259 of 262 votes, so far"), and the salary behind the pay, linked to its source. The pills are radio buttons drawn as pills, so the browser keeps one chosen and arrow keys move between them, and the stylesheet alone shows the chosen year's numbers: no script, no extra request. Past four years they are meant to become a dropdown. A hidden tooltip is `display: none`, so it takes no room and can never widen the page on a phone. Votes come twenty at a time, with a search box and a dropdown of the policy areas their votes touched. The search box takes a bill number as Congress writes it (`H.R. 2102`, `HR 2102` or `hr2102`), a number alone (`2102`, any bill type), either with at most five digits (`MAX_BILL_DIGITS`; the highest stored is H.R. 11466), or words; a longer number, or digits other than 0 to 9 such as `²`, is searched as words to find in a bill's titles or its official summary. Words are matched with Postgres full-text search (`websearch_to_tsquery`), so `veteran` also finds "Veterans", every word must appear, a minus sign leaves a word out (`water -tax`) and quotes keep a phrase together. Each word also matches any word that starts with it (`WORDS_QUERY` in `app/search.py` adds `:*` to every word of the query), so `richar` finds "Major Richard Star Act" while the visitor is still typing, or when they aren't sure how a word is spelled past its start. A bill matches on any title it has gone by (`TITLE_MATCH`) or any stored version of its official summary (`SUMMARY_MATCH`), the same rules as Bill Search, and a bill found only by its summary says "Found in the official summary" under its title, so it is clear why it is in the list. Results update as the visitor types, once typing pauses, and the search and the topic narrow the list together. Attendance counts every roll call that listed the member, and every position except `Not Voting` counts as taking part. Pay sets the member's salary beside the days they voted: $174,000 a year, or more for the Speaker, the President pro tempore and the four party leaders, from the Congressional Research Service's report on member pay (`app/pay.py`). A finished year counts in full; the current year counts up to the last day the chamber held a vote, and a member sworn in mid-year is paid from that day. Each year is paid from the member's terms in that chamber that covered it (`official_terms`), so a re-elected member's earlier years keep their pay after the next term begins, and a member who moved from the House to the Senate is paid by each chamber for its own days. The result is the pay for each day they voted, and the salary in its tooltip links to the CRS report it comes from. (`app/pay.py` also holds the federal minimum wage's daily and yearly pay, kept for a planned page that compares pay.) The chosen topic, the search and how far down the list a visitor has read travel with each request, so the server keeps nothing between one request and the next. A vote's date is the day in Washington, where Congress sits.

Choosing a state official opens their office tile in the same place (`app/templates/_office.html`, from `find_state_official` in `app/state_officials.py`). A state office has no votes on record here, so the tile says instead who holds it (title, district or "Statewide", party, or "Nonpartisan" for a nonpartisan office (a partisan office's holder with no party on record shows "Party not listed", so they don't read as nonpartisan), how long they have held it, and their phone, email, website, contact form and office address, each only when the source has it, an official contact from state-officeholders coming first: the person's, then the office's, then Open States'; the email shows as "Email <name>", a `mailto:` link that opens the visitor's own email app) and **When you get a say**: the term and how the seat is filled ("A 4-year term, filled in a partisan election"; for a top-two ballot "filled in a top-two election: every candidate runs in one primary, and the top two face off"; for top-four "filled in a top-four primary, then a ranked-choice general election"; for Louisiana's majority-top-two "filled in an open primary: a majority wins outright, otherwise the top two meet in a runoff"; or a yes-or-no retention vote for some judges), when the term serving today ends, and the next election, each only when a source states it, then one sentence for each kind of seat on the same body that voters don't fill ("The board also has 3 members appointed by the Governor.", "The Lieutenant Governor also sits on the board, without a vote."), whose sources join the Sources line. Nothing is worked out from a formula: staggered senates would make a guess wrong. **How you can Do Politics** lists the office's own pages where a resident can act, such as "File a complaint with the Attorney General" or "Search ICash for unclaimed money" (a Secretary of State's office can have several), and is left out when there are none. A Sources line links the Open States file for the person and the official pages for the office. Opening it empties the bill slot, as opening a member does, so a bill left open from a member of Congress never sits beside a state office. **What this office does in <State>** leads the tile once Claude has written it (see "Office copy"): the newest approved description, or else the newest draft, marked "Not yet reviewed by human eyes", never a rejected one, as the bill tile picks its summary. **How this reaches you** appears only once a description is approved. A label under them says they were written by Claude from the official pages under Sources (and reviewed by DoPolitics, once approved) and links the editorial policy. An office with no description yet has neither section.

Choosing a vote on a stored bill opens the bill tile across the full width underneath. It shows the bill as Congress writes it (`H.R. 1`), its sponsor, when it was introduced, its topic and its latest action, then how each party voted on every roll call on the bill, newest first, then how the bill moved (its major steps, oldest first, which is where a passage by voice vote shows), then the plain-language summary, then the official CRS summaries, newest stage first. An approved summary comes with its "How this does you" callout; a draft nobody has reviewed yet is marked "Not yet reviewed by human eyes" and holds the callout back until it is approved. The party counts come straight from the stored votes, so they are never out of date, the way a sentence written about a bill's chances would be. Each roll call shows the chamber, date, question and result, and how many Republicans, Democrats and independents voted yes and no; votes on amendments are left out, since they decide a change someone offered rather than the bill. The plain-language summary is labeled as written by Claude (and, once approved, as reviewed by DoPolitics), names the stage and date of the official summary it was written from, and links to the editorial policy. An approved summary always wins over a newer draft, and a rejected one is never shown. When a summary has been revised, the newest approved version is shown; a revision still waiting for review, or rejected, leaves the version before it showing. A generated summary whose official summary is no longer stored is not shown. The party votes, the bill's steps and every official summary start folded away under their headings, using the browser's own `<details>` element, so the plain-language text leads. A bill with no official summary says so, and the tile always names the Congressional Research Service as the summaries' author and links to the bill on Congress.gov. A bill opened from a member's votes also says how that member voted on each of its roll calls, in a fold that starts closed. A nomination, or a bill not loaded yet, is shown as plain text and opens nothing.

Bill Search needs no address. The front page has two views. Before a lookup or a search, the greeting and the two tiles sit in the middle of the screen, the address form and Bill Search side by side on a wide screen (stacked on a phone). Looking up an address shows the address view, which hides Bill Search behind a "Search Congressional Bills" button left of the title; the first search results show the Bill Search view, which hides the address form behind an "Address Lookup" button. In either view a "Home Page" link right of the title goes back to the front page as it first loads; the title itself is plain text. Each button is a reset button for the form it leaves (through the HTML `form` attribute), so the words typed there are cleared, and it asks `/tiles/view/bills` or `/tiles/view/address` for the tiles of that view emptied out of band and the other view's button; the request carries nothing typed. The officials answers and the search results carry the button for their view the same way. The stylesheet reads which view is showing from the button's `data-current-view` (`_view_switch.html`), and while the switch's slot is empty it lays the two tiles out side by side. `tests/e2e/test_views.py` checks the switch. Until something is searched, Bill Search lists the five bills that most recently became law (`find_recent_laws` in `app/bills.py`: each bill's latest `BecameLaw` action, taken once, since Congress.gov records a law from more than one source), one line each, the name it is best known by and the day it became law; the results take their place once the list holds anything. Beside the address form the list fills what is left of the tile and scrolls inside it: `contain: size` sizes the tile as if it were empty, so the address form sets the row's height. Opening one of those laws, like any bill opened from Bill Search, switches to the Bill Search view. The query scans `bill_actions`, which has no index on `action_type`; it took about 12 ms over 85,000 actions in production (December 2026). Typing a bill as Congress writes it (`H.R. 2102`), a number alone, or words from a title or official summary (or their first letters) lists the matching bills, using the same `read_search` and matching rules as the member's vote search. The query starts from the full-text indexes on titles and summaries (`title_hits` and `matched` in `SEARCH_BILLS_SQL`) and reads only the bills they find. Testing every bill's titles and summaries in turn took 0.5 to 0.7 s a search in production; starting from the indexes takes about 0.1 to 0.25 s (December 2026). A word in most titles, such as `act`, still takes about half a second, most of it spent ranking some 16,000 bills. A search or topic holding a null character is refused with 422, since Postgres can't compare text that holds one, and so is an offset past 100,000 (`MAX_OFFSET` in `app/pages.py`), more than any list holds. A dropdown of the stored bills' topics narrows the list, or lists one topic's bills on its own; the front page reads those topics from the database, so it is the one page that needs the database to load. `search_bills` in `app/bills.py` puts laws first, then bills that got a roll call, then the closest title matches, then bills found only by their summary, since those are the ones most likely to have touched someone's life; the last sort keys fix the order so "Show more bills" never repeats a row. It leaves out bills with no actions: every real bill has at least its introduction, and the only ones without are the numbers the House reserves for the Speaker and the Minority Leader ("Reserved for the Speaker."), which Congress.gov lists until they are used. A direct link to one still opens it. Choosing a bill opens the same bill tile, with no member, so it has no "How they voted" section. A bill appears next to where it was opened: one opened from a member's votes sits under the member, and one opened from Bill Search sits under the search. The bill tile carries `data-opened-from` (`votes` when the link has `?member=`, otherwise `search`), and the stylesheet gives a search bill `order: 1`, which moves it after every other tile. The tiles are placed in the page's own order with no named grid slots, since an empty named slot would still add a gap; on a wide screen the officials and member share a row and every other tile runs the full width. The move is only visual: in the HTML, and so for keyboard and screen reader order, the bill tile stays before Bill Search. `tests/e2e/test_tile_order.py` checks the order on a phone and a wide screen. A bill matches on its stored title or on any title in `bill_titles`, so "big beautiful bill" finds H.R. 1, and ranks by its best-scoring title. Every title is scored, matching or not, and Postgres scores a title by the words it shares with the search, even one the search leaves out, so for `water -tax` a title holding "tax" still lifts its bill. When a bill has a popular title, or a short title for the whole bill, that differs from its stored title, the result row and the bill tile add "Also known as: One Big Beautiful Bill Act"; a title for one part of a bill is searched but never shown that way. Every stored version of a bill's official summary is searched too, since the bill tile shows them all; a bill whose summary has the words but none of its titles does says "Found in the official summary" under its title. The JSON API's vote list takes no words, so it leaves that flag off.

A tile never outlives what it was opened for. A new member tile empties the bill tile, and every answer for the officials tile, including an error message, empties the member and bill tiles. The server does this by adding empty copies of those tiles to its answer, marked `hx-swap-oob`, which HTMX swaps into the page alongside the tile it asked for. The Clear button starts over. It is an HTML `type="reset"` button, so the browser itself empties the four address fields, and HTMX also asks `GET /tiles/clear` for empty tiles, so the page returns to how it first loaded. That request carries no address. It leaves Bill Search alone, since someone starting over with an address may still want their search. Bill Search has a Clear button of its own, built the same way: its reset empties the search box and sets the topic back to "All topics", and `GET /tiles/bills/clear` empties the results list and the bill tile, leaving the officials and member tiles open. With two buttons showing "Clear", the search one is named "Clear bill search" for screen readers (`aria-label`), which also lets the browser tests tell them apart.

The stylesheet is written mobile first: its plain rules are for a phone, and `@media (min-width: 50rem)` blocks add the wide layout on top, with 50rem (800px) as the one breakpoint. On a wide screen, after a lookup the address view runs the page's full width: the address form folds into one row, and the officials tile is as tall as what it holds up to about three quarters of the screen, then scrolls inside itself, so Congress plus a state's officials never run the page long; once a member is chosen the officials and member tiles share that fixed height and scroll inside themselves, and the member's details stay pinned while the votes scroll under them. In the Bill Search view the search and its bill run the page's full width too, so a bill opened from a search is as wide as one opened from a member's votes (`tests/e2e/test_tile_order.py` checks it). The bill tile gets most of a screen of its own. Each name and bill button asks HTMX for `show:top` in its `hx-swap`, which the browser carries out with `scrollIntoView`, and that respects each tile's CSS `scroll-margin-top`. On a phone the margin is 0, so the page scrolls to the new tile. On a wide screen a member, and a bill from Bill Search, open where the reader is already looking, so their margin is a whole screen and the page stays where it is; a bill from a member's votes opens under the two tall tiles, so its margin of 55% of the screen moves the page just far enough to show its top, with the votes still in view. On a phone the member tile starts with a "Back to elected officials" link, a plain link to `#officials-tile`, so a reader who has scrolled down to one member can go back up and choose another without reaching for the browser's back button; on a wide screen the officials sit beside the member, so the link is hidden. On a phone the tiles stack, each as tall as what it holds, and the page itself scrolls, with the officials list in a box at most 70% of the screen tall; fixed heights there had left empty space under the officials and let the pinned details, taller than the tile on a narrow screen, cover the votes. `tests/e2e/test_phone_layout.py` checks both sides of the breakpoint at the iPhone SE's size and at 1280 pixels: no sideways scrolling even with the longest topic in the dropdown, no empty space in a tile, the votes never covered, opening a member scrolls to their tile on a phone, and a long officials tile scrolls while a short one keeps its own height.

The colors follow the visitor's system setting: a light palette (sage page, deep teal links and buttons) by default, and a dark slate palette when the system prefers dark (`@media (prefers-color-scheme: dark)` in `app/static/style.css`). Every color is a `:root` variable, `color-scheme: light dark` lets the browser draw scrollbars and form controls to match, and every pair of text and background colors meets WCAG AA (4.5:1) in both. There is no switch on the page, since remembering a choice would mean storing something in the visitor's browser. The photo placeholder (`app/static/no-photo.svg`) and the icon switch the same way, with a `<style>` inside each SVG.

The site's icon is a capitol drawn as an SVG (`app/static/favicon.svg`): blue on a white tile, or white on a navy tile in dark mode, with a red flag and steps either way. Safari does not reliably use SVG favicons and iPhones use a separate Home Screen icon, so `scripts/favicon_pngs.py` renders the SVG (its light version, since a PNG cannot switch) to a 32-pixel PNG and a solid 180-pixel Apple touch icon (`uv run python scripts/favicon_pngs.py` after changing the drawing). `/favicon.ico`, `/apple-touch-icon.png` and `/apple-touch-icon-precomposed.png` answer too, since browsers ask for those paths without reading the page.

Search engines and link previews read a few things the visitor never sees. `/robots.txt` lets every crawler read the pages, asks them to stay out of `/tiles/` (a piece of a page, and a crawler opening a bill tile would be counted as a reader) and the JSON API, and says where the sitemap is. `/sitemap.xml` lists the three full pages, `/`, `/privacy` and `/terms`, in the [sitemaps.org](https://www.sitemaps.org/protocol.html) format Google and Bing read; it has no `<lastmod>`, since the pages have no honest last-changed date. Each page's `<head>` (`base.html`) carries a `<meta name="description">`, the line a search engine shows under the title, and a `<link rel="canonical">` naming its public address, `https://dopolitics.org` plus the path with no query string (`SITE_URL` in `app/pages.py`, the same on a laptop), so `www.`, tracking parameters and local copies all count as one page. [Open Graph](https://ogp.me/) tags and `twitter:card` give LinkedIn, Facebook, Slack, iMessage and X a title, description and picture for a shared link: `app/static/social-card.png`, 1200 by 630 pixels, drawn by `scripts/social_card.py` the same way as the icons (`uv run python scripts/social_card.py` after changing it). The site is registered in Google Search Console, which is where the sitemap is submitted and indexing is checked.

Jinja2 escapes every value it prints, so text from a source, such as a name or a bill summary, is shown as text and can never run as HTML.

Static files are linked by a fingerprint of their contents (`app/assets.py`): templates write `{{ "style.css" | static_url }}`, which becomes `/static/style.css?v=7ec990c92b4c`, the first 12 hex digits of the file's SHA-256. A request with the current fingerprint is answered with `Cache-Control: public, max-age=31536000, immutable`, so a browser keeps the file for a year without asking again; a changed file gets a new fingerprint and so a new address, which no browser has kept. Any other request for a static file (no fingerprint, or an old one) gets `no-cache`: the browser may keep it but must check first, and an unchanged file costs a `304 Not Modified`. Without a `Cache-Control` header, browsers guess how long a copy stays fresh (typically a tenth of the time since the file last changed), and after a deploy a returning visitor could get the new page with the old stylesheet. The fingerprint's cache key includes the file's modified time and size, so editing the stylesheet on a laptop changes the address at once, with no restart, while unchanged files are read only once. The filter is registered with Jinja's `@pass_context` (`static_url_filter` in `app/pages.py`) though it never uses the context: Jinja otherwise works out a filter given fixed text once, when it first compiles a template, and reuses that answer until the template file changes, so an edited stylesheet kept its old address until the server restarted. A test fails if any template links `/static/` without a fingerprint.

## Usage counts

The site keeps running daily totals of how it is used, to measure its reach and reliability and to practice analytics on real data. They are added up as they happen, so no row ever describes one visit: there is nothing to delete later because nothing about a visitor is written in the first place. The privacy policy says the same in plain words.

| Table | One row per | Counts |
|---|---|---|
| `lookup_counts` | day, outcome, state | Address lookups. The outcome is `found`, `not_found` (the Census couldn't place the address), `no_district`, `unavailable` (the Census was down), `rate_limited` or `invalid` (the form was incomplete). Only a found lookup has a state; a database rule refuses a state on any other outcome. |
| `bill_view_counts` | day, bill, where it was opened from | Bill tiles opened, from Bill Search's results (`search`), from its list of the newest laws (`recent`, the link carries `?from=recent`), or from a member's votes (`votes`, the link carries `?member=`). Counts before 2026-12-12 have no `recent`: opens from that list were counted as `search`. |
| `search_counts` | day | Bill Search requests, and how many found nothing. |
| `states` | state | The 56 places with a seat in Congress, with the Census Bureau's region and division (the five territories are labeled `Territories`), so counts roll up to regions in SQL. |

Each count is one statement, `INSERT ... ON CONFLICT DO UPDATE SET lookups = lookup_counts.lookups + 1`, which Postgres runs atomically, so two visitors at the same moment can't lose an increment. `lookup_counts` keys on `UNIQUE NULLS NOT DISTINCT (day, outcome, state_fips)`, so the failed lookups of a day, which have no state, share one row instead of one each. A day ends at midnight Central time (`today()` in `app/usage.py`); the day the clocks change is 23 or 25 hours long.

A count can never change what a visitor gets back. It runs in a savepoint inside the request's transaction, and if it fails, only the count is undone and the error is logged. The JSON `/lookup` commits its count before raising a 404, since the exception rolls back the request's transaction.

Bill Search shows results as you type, so `search_counts` counts requests, not searches: typing "veterans" can be several requests. A "Show more bills" page continues a request already counted and is left out. Bill views from search are the cleaner measure of a search that found what someone wanted. The search words themselves are never stored.

Lookups by region this month, as an example of reading them:

```sql
SELECT s.region, sum(c.lookups) AS lookups
FROM lookup_counts c
JOIN states s ON s.fips = c.state_fips
WHERE c.outcome = 'found' AND c.day >= date_trunc('month', current_date)
GROUP BY ROLLUP (s.region)
ORDER BY s.region NULLS LAST;
```

`ROLLUP` adds a final row, with a NULL region, holding the total.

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

CI runs the browser tests as their own job, `e2e`, next to the lint and test jobs.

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

## Data sources

| Source | Used for |
|---|---|
| [Census Geocoder](https://geocoding.geo.census.gov/) | Address to coordinates |
| [Census TIGER/Line](https://www.census.gov/geographies/mapping-files/time-series/geo/tiger-line-file.html) | District and county boundaries |
| [Louisiana Legislature redistricting](https://redist.legis.la.gov/) | Louisiana's Public Service Commission and Supreme Court district maps, as adopted by Act 2 (2022) and Act 7 (2024) |
| [Nebraska Secretary of State district maps](https://sos.nebraska.gov/elections/district-subdivision-maps) | Nebraska's Public Service Commission and Supreme Court district maps, PSC21-39001 and SUP21-39001, named in statute as the maps that establish the districts |
| [unitedstates/congress-legislators](https://github.com/unitedstates/congress-legislators) | Current and former members, IDs, office contacts |
| [Congress.gov API](https://api.congress.gov/) | Bills, actions, official summaries, photos the project below lacks |
| [unitedstates/images](https://github.com/unitedstates/images) | Members' photos (public domain) |
| [Wikidata](https://www.wikidata.org/) (CC0) | Which state legislators have a photo on Wikimedia Commons |
| [Wikimedia Commons](https://commons.wikimedia.org/) | State legislators' photos, each under the free license its page states, credited on the office tile |
| Official state sites, through state-officeholders' `photo_terms` | State officials' official photos, each shown under the terms the site publishes, linked on the office tile |
| [House Clerk](https://clerk.house.gov/) / [Senate.gov](https://www.senate.gov/) | Roll-call votes |
| [state-officeholders](https://github.com/jrwiegsDev/state-officeholders) | Each state's elected offices, and the people in the ones Open States does not cover (public domain, hand-sourced) |
| [Open States](https://github.com/openstates/people) | Sitting state legislators, governors and other statewide officials, with contacts (public domain) |
| Official state pages each office cites (constitutions, statutes, office sites) | The words office copy is drafted from, downloaded only where `robots.txt` allows |

The loaders download every source through `read_url()` in `ingest/fetch.py`, which tries a request up to four times when the failure is likely to pass: a dropped connection, a timeout, `429 Too Many Requests`, a `5xx` server error, or `403`, which Senate.gov sometimes returns for a file it serves a minute later. One attempt is the whole download: connecting, the status and headers, and reading the body to the end. A server that stalls or hangs up halfway through the body is tried again like one that never answered; on 2026-11-18 a Congress.gov answer stalled after its headers, when the body was still read outside the retry, and stopped the nightly bills run. It waits about 1, 2, then 4 seconds between tries, plus up to a second of random jitter, or longer when a `429` or `503` says how long in a `Retry-After` header (Wikimedia asks automated clients to honor it), up to two minutes. Any other status, such as `404`, fails at once. A caller can ask for fewer tries (`attempts`): the office source pages job asks for two, since a page it misses waits for the next run. A caller can cap a download's size (`max_bytes`, which the photo loader sets to 1 MB): only one byte past the cap is read, and a larger body is refused without retrying. A caller can also say what a whole answer looks like (`complete`): the photo loader passes "it parses as JSON", because on 2026-12-06 Wikidata's query service, which announces no length, twice stopped partway through a 4 MB answer from Render with status 200 and a clean close, so nothing at the network level noticed; an answer the check rejects is tried again like one cut short. A caller can also pass `before_attempt`, run before every try, retries included: the state-site fetchers pass their `robots.txt` wait, so a retry after a failure waits out the site's `Crawl-delay` too, not only the backoff. And `before_redirect` runs with the new address before each redirect is followed (Python's `urllib` otherwise follows redirects inside one request, unseen); it may wait, or refuse with `RedirectRefused` before anything is sent there. Every download trusts the same root certificates, Mozilla's list as [certifi](https://github.com/certifi/python-certifi) ships it, rather than the machine's own file: on 2026-12-05 the Mac's `/etc/ssl/cert.pem` lacked a root that Missouri's and Washington's legislature sites use, so the same page could load on one machine and not another. Hostnames and certificates are still checked. Some state sites (house.mi.gov, ilga.gov, cga.ct.gov, ltgov.alaska.gov, psc.mt.gov) send only their own certificate and leave out the intermediate that links it to a root; browsers fill it in from the address the certificate names, and so does `read_url()` since 2026-12-07 (`Intermediates`, using [cryptography](https://cryptography.io/), Joe's choice): the server's certificate is read only to find that address, and the certificate fetched from it is used only if it is a CA certificate, not self-signed, signed by one of certifi's roots, and the issuer of the server's certificate. It goes into a second TLS context that refuses partial chains (Python 3.13's default context accepts them, which would let any certificate in the trust list count as trusted on its own), so the chain must still end at a root and every other check runs as usual. Each missing intermediate is fetched once a run and logged. A certificate that fails for any other reason still fails rather than being read unchecked. Each retry writes one warning line, so a run that recovered from failures can be told apart from one that was only slow:

```
WARNING ingest.fetch: https://clerk.house.gov/evs/2026/roll249.xml failed with HTTP 503; trying again in 1.4 s (attempt 1 of 4)
```

The line holds the address and never the request's headers, where the Congress.gov API key travels. `ingest/fetch.py` only logs; each loader's `main()` calls `configure_logging()` (`ingest/logs.py`) to send the lines to standard output, where Render collects them. The web app's call to the Census Geocoder is not retried: a visitor is waiting, so it fails fast and says so.

## License

[MIT](LICENSE). The data comes from public sources listed above; official CRS summaries, roll-call records and the Census files are works of the U.S. government.
