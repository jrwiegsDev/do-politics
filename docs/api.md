# API

Part of the DoPolitics documentation; the [README](../README.md) has the overview and an index of every page.

The API is a FastAPI app in `app/main.py`.

Every response carries security headers (`app/security.py`). A strict Content-Security-Policy lets the browser run scripts and styles and load images only from this site; the site can afford one because HTMX and the stylesheet are served from `/static` and no page has inline code. `/docs` and `/redoc`, FastAPI's interactive docs, get a looser policy that allows the CDN and inline code they need. They are served only off Render, on a laptop and in CI: on Render (`RENDER=true`, which Render sets) the app turns them off, since they load files from a CDN and the privacy policy says the site loads nothing from other sites. `/openapi.json`, the API's description as plain JSON, is served everywhere. The others: `Strict-Transport-Security` (HTTPS only, for a year), `X-Content-Type-Options: nosniff`, `Referrer-Policy: same-origin`, `X-Frame-Options: DENY` and a `Permissions-Policy` refusing location, camera and microphone. Browser tests walk the whole tile flow, the policy pages and both docs pages and fail on any policy violation the browser reports.
The web app writes one log line per request to standard output (`app/logs.py`), such as `INFO request=00ad2fc528744211 app.requests: GET /health 200 in 3 ms`: method, path, status and time, never the query string or body, so search words and addresses stay out. Every line, from any logger, is tagged with the request's ID: on Render, the ID Render gives the request (the `Rndr-Id` header, also shown in Render's own request logs); elsewhere, a made-up one. An ID from a header is used only if it is 1 to 64 letters, digits or hyphens, so nobody can forge a log line through it. The ID is sent back in an `X-Request-ID` header, and a request that crashes is logged at ERROR with its ID before the 500 goes out. Starlette answers a crash in its outermost layer, outside the middleware that adds the security headers and the ID, so `server_error` in `app/errors.py` sends the plain `Internal Server Error` with both added (`tests/test_security_headers.py`). Render checks `/health` every few seconds, so a health check is logged only when it fails. `/` and `/health` answer `HEAD` as well as `GET`, since Render and uptime monitors probe with either. On Render, uvicorn's own access log is switched off (`--no-access-log`), since this line replaces it.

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

`state_officials` holds who sits in those districts (`legislature`, state senate first) and who holds the offices elected statewide (`statewide`: governor, lieutenant governor, attorney general and secretary of state first, then the rest by title). `courts_and_commissions` lists each commission, court and elected board, commissions first (they set utility rates), then the highest court and the rest of the courts, then boards (education, universities), each with its `name` (from its slug: "Court of Criminal Appeals"), `category`, `holders` and `district`. A body elected statewide has `district` `null`. One elected by district (Illinois's Supreme Court, or Colorado's State Board of Education, elected by the state's U.S. House districts, so its district is the address's congressional district) lists only the members from the address's district on its map, plus any seat the whole state elects (Nebraska's Chief Justice), and `district` names that district ("First Judicial District"). Until its map is loaded (built from county lists, or from a state's own shapefile), such a body is left out entirely, never shown with every district's members as a stand-in. It is `null` while the address's state has no offices loaded yet. Only holders serving that day are listed (a holder-elect from the day their term begins). A statewide office, commission, court or board whose holder has never been loaded is left out rather than shown as vacant; a legislature seat state-officeholders shows is vacant (an override) is listed after its chamber's holders with `vacant` `true` and `person_id`, `name` and `party` `null` (every other row has `vacant` `false`). `person_id` is the person's id in Open States or state-officeholders (the office tile's address uses it), `photo_path` is the address of their photo when one is stored (see [State officials' photos](officials.md#state-officials-photos)); `photo_whole` is `true` when the photo's terms forbid altering it, so it must be shown whole, never cropped, else `null`, `ballot` says how the seat is filled (party-nominated, top-two, top-four, majority-top-two or nonpartisan), `party` is `null` on a nonpartisan office and also when a partisan office's holder has no party on record (a curated holder whose official page names none; `ballot` tells the two apart, and the page shows "Party not listed" for the second), and `seat_label` names the seat when a district has more than one, as in North Dakota's subdistricts.

When a term ends before its new holder is loaded, the answer says so instead of calling the seat vacant. `updating` counts the state's senators whose term has ended (`senators`) and says whether the House seat's has (`representative`), as on January 3 of an odd year, before the new members are loaded. An office elected statewide with nobody serving and a stored term that has ended is listed with `"updating": true` and no name, and a commission, court or board with `"updating": true` and no `holders`. The page shows each as "A new term has begun; we're updating this seat." A legislature seat in the address's districts with nobody listed, and no override calling it vacant, is listed the same way (`"updating": true`, no name), one row for each empty seat; the page shows it as "We're updating this seat.", since the seat may be vacant rather than between terms. Where a chamber's districts differ in seats (Maryland, New Hampshire, North Dakota, South Dakota, Vermont), that row appears only when the district has nobody listed at all.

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

## A member's photo

```
curl -i http://127.0.0.1:8000/photos/D000563.jpg
```

The answer is the JPEG, with two headers that let a browser skip asking for it again. `Cache-Control: public, max-age=86400` lets it reuse the photo for a day without asking. After that it asks again and sends the `ETag` it was given in an `If-None-Match` header. The ETag is the photo's SHA-256, so when it still matches, the answer is `304 Not Modified` with no body, and the image is not sent twice. A member with no stored photo gets `404`, and an ID that is not a Bioguide ID gets `422`.

## A member's votes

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

## A bill and its summaries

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

`find_bill` in `app/bills.py` reads the bill, then its summaries, newest stage first, then its major steps, oldest first (see [Actions](votes-and-bills.md#bills-and-summaries)). A summary describes the bill at the stage it names, not at the moment of any one vote, so each carries its stage and date and the page can say which version it is showing.

The list of votes carries only a bill's title and link, and the summaries are fetched here when a bill is opened. One summary can run past 170,000 characters, so sending them with every vote in a list would make each response large for text that is mostly never read.

The summary's original HTML is never sent, and three things keep it that way: the query names its columns and leaves that one out, the endpoint declares the shape of its response so anything not named in it is dropped, and a test hands the endpoint the HTML on purpose and checks it does not come out.

| Outcome | Response |
|---|---|
| Bill found | `200` with the bill, a list of summaries and a list of major steps, each empty if it has none |
| Bill is not stored | `404` |
| Unknown bill type, or a Congress or number below 1 | `422` |
