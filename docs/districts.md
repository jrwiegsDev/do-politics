# District lookup

Part of the DoPolitics documentation; the [README](../README.md) has the overview and an index of every page.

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

## Loading boundaries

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

## State legislative districts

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

## County maps

Some courts and commissions are elected by districts made of whole counties, such as Illinois's five Judicial Districts. The Census publishes no map of those districts, so DoPolitics builds them from county shapes and the county lists in state-officeholders. `ingest/counties.py` loads the county shapes from the Census's national TIGER/Line county file (`COUNTY`, about 83 MB) into the same `districts` table, with `level` and `chamber` both set to `county`, `code` the 3-digit county code and `geoid` the 5-digit state-and-county code that state-officeholders lists. It keeps the 50 states' 3,143 counties, from the same 2026 release state-officeholders checks its codes against, in effect from the same first date as the state legislative maps. Rows go to the database 200 at a time, so the whole file is never held in memory (about 180 MB at most on 2026-12-06). The address lookup reads only `federal` and `state` rows, so a county is never offered as a district anyone is elected from.

```
uv run --env-file .env python -m ingest.counties
```

`ingest/built_districts.py` builds those maps, nightly in the `load-state-officials` job, between loading the state files and placing the legislators. For each district in `state_district_parts` it joins its parts' shapes into one (`ST_Union`): the county rows for a district made of counties, the state house districts for one made of them (Montana's Public Service Commission), or the state senate districts (Kansas's State Board of Education). The result is stored in `districts` with `level` `state`, `chamber` the map's name (`supreme-court`), `code` as holders write it (`1`), `name` the state's own name for the district or else "District 1", and a made-up `geoid` (`17-supreme-court-1`) that cannot be mistaken for a Census code. A district gets one row for each stretch of days its parts stay the same: a new stretch starts on each list's first day, and for a district made of house or senate districts, on each day that chamber's map changes. A list from before 2025-01-01 starts on that day, since DoPolitics has no maps before it. The address lookup then finds these districts like any other state district.

Each state is rebuilt in its own transaction and recorded as its own run: the rows this job wrote for it (their `source` starts with `state-officeholders@`, then the commit) are deleted and built again, so a list taken out of the file takes its map with it, and a map loaded from a state's own shapefile is never touched. A district is inserted only if every part it names was found (`HAVING count(*)`), so a missing part can never leave a smaller map: the state fails alone, keeps the maps it had, and its run names the missing codes. Joining Illinois's 102 counties into one shape took 0.2 seconds on 2026-12-06.

```
uv run --env-file .env python -m ingest.built_districts
```

## State court and commission maps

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
