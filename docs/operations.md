# Operations

The routines for running DoPolitics in production: deploying, reviewing generated summaries, the monthly backup and its restore check, recovering the database, fixing failed jobs, and the day a new Congress is sworn in. Each command says which folder to run it from and why.

The production database, `dopolitics-db`, has an empty IP allow list: nothing on the internet can connect to it, a laptop included. Anything that reads or writes it runs inside Render, which is why review happens over SSH into the web service.

## Deploying

The site runs on [Render](https://render.com), described in `render.yaml` (a Render Blueprint), so every infrastructure change is reviewed in a pull request like code. One project, `dopolitics`, in the Ohio region:

| Resource | What it does |
|---|---|
| `dopolitics` (web, Starter) | The app. Built with `uv sync --frozen --no-dev` (exactly the versions in `uv.lock`, without test tools), Python from `.python-version`. Each deploy runs `alembic upgrade head` first, then starts one uvicorn worker. Deploys automatically when a commit to `main` passes CI; the cron jobs rebuild on the same rule. Serves `dopolitics.org`. |
| `dopolitics-db` (Postgres 18, 1 GB RAM, 5 GB disk) | Reachable only from Render's private network: its IP allow list is empty. |
| `load-votes`, `load-bills` | Daily new roll calls, then every bill of the 119th Congress onward that is new or changed (at most 8,000 a run), starting with any bill a new vote names. The Senate's votes load even when the House's fail, and the run is still marked failed if either chamber failed. |
| `draft-new-summaries`, `revise-summaries` | Daily drafts for new bills and bills that moved to a newer stage (only bills with a roll call or that became law), and rewrites: approved summaries whose note asks for a change, and rejected ones. Each within $5 of worst-case cost, sending what fits. |
| `load-members-and-officials` | Daily, an hour before `load-votes`, so a member sworn in midweek is stored before their first vote. A vote naming someone not in `members` can't be saved. Then a photo of any sitting member who has none yet (`ingest.photos --missing-only`). |
| `load-photos` | Weekly, on Mondays: every sitting member's photo checked again, to pick up a changed one, or unitedstates/images' photo of a member who so far has only Congress.gov's. |
| `load-state-officials` | Daily: each state's offices from state-officeholders, then the court and commission maps built from its county lists, then the legislators and statewide officials from Open States. Each step runs even if an earlier one failed for a state, and the job fails if any step did. |

Each service gets only the secrets it uses: the web app has only the database URL, and the Congress.gov and Claude API keys sit in two environment groups attached only to the jobs that call those APIs. Their values are entered in the Render Dashboard and never appear in the file. Cron schedules are in UTC, at hours that are overnight in every US time zone.

The routines for running it, [docs/operations.md](operations.md): reviewing summaries over `render ssh` (the database accepts no connections from the internet, so review runs inside Render), the monthly backup and the check that it restores (automated by `scripts/backup.py`, run on the Mac by launchd on the 4th of each month), recovering the database, and fixing a summary job whose Anthropic key is rejected.

## Reviewing summaries on Render

The nightly jobs write drafts (new bills) and rewrites (approved summaries whose note asks for a change, and rejected ones). They show on the site marked "Not yet reviewed by human eyes" until approved. `review` runs on the web service, which already has the code, the installed packages and `DATABASE_URL`.

### One-time setup: an SSH key

An SSH key is a pair of files. The private key (`~/.ssh/id_ed25519`) never leaves the Mac; Render keeps only the public key (`.pub`) and uses it to check a signature only the private key can make, so no password crosses the network. The key belongs to the computer, not to Render: the same public key can be given to any service.

Run these in the Terminal app, not through an assistant's shell, since they ask for a passphrase. Any folder works: every path starts with `~`.

1. `ssh-keygen -t ed25519 -C "joe-macbook"`: press Enter for the default location, then type a passphrase twice (nothing shows while typing).
2. Let macOS remember the passphrase. Create `~/.ssh/config`:
   ```
   Host *
     AddKeysToAgent yes
     UseKeychain yes
     IdentityFile ~/.ssh/id_ed25519
   ```
   then `chmod 600 ~/.ssh/config` and `ssh-add --apple-use-keychain ~/.ssh/id_ed25519`.
3. `pbcopy < ~/.ssh/id_ed25519.pub`, then in the Render Dashboard: Account settings, **SSH Public Keys**, **Add SSH Public Key**, paste.

The first connection shows the server's fingerprint. Compare it with the Ohio line on [Render's SSH page](https://render.com/docs/ssh) before typing `yes` (on 2026-11-16 it was `SHA256:kRDsLlrHqOyqso58sEKyO6ZFMPj7p24zfNxYJ42yXGI`). Every connection then prints `client_global_hostkeys_prove_confirm: server gave bad signature for ED25519 key 0`: it comes from an optional OpenSSH feature that offers more host keys after login, is ignored by the Mac, and happens after the fingerprint check that matters. It is harmless.

### Each session

1. In Terminal, from any folder (the Render CLI finds the service by name through your login, not through files in the folder):
   ```
   render ssh dopolitics
   ```
   The prompt changes to `render@srv-...:~/project/src$`. Everything typed now runs on production.
2. On the server, in the folder you land in, `/opt/render/project/src`, the project's code. It has to be this folder, since `uv` looks there for `pyproject.toml` and `python -m ingest.summaries` for the `ingest` package:
   ```
   TZ=America/Chicago uv run --no-sync python -m ingest.summaries review
   ```
   - `TZ=America/Chicago` shows times in Central; Render runs on UTC.
   - `--no-sync` uses the packages Render installed. Without it, `uv` would try to install the development tools (pytest, Playwright) on the server.
   - Add `--previous` to first walk the last 7 days of decisions and undo any.
3. `exit` to return to the Mac.

Rewrites come first, then drafts, with `[1 of N]` showing how many are waiting. `a` approves, `r` rejects, `s` skips, `q` stops; after `a` or `r`, a note or Enter for none. Each decision is saved as it is made.

| Decision | What happens |
|---|---|
| Approve | Live at once, with its "How this does you" callout. |
| Approve with a note | Live at once; the 12:45 UTC `revise-summaries` job rewrites it to address the note, and the rewrite comes first in the next review with its changes marked. |
| Reject a draft | Never shown. When nothing approved stands for the bill, the next `revise-summaries` run redrafts it, given the rejected text and the note, if any. |
| Reject a revision | The approved text stays. With a note, the next run tries the revision again; with no note, nothing more happens. |

A deploy (any merged pull request) closes every SSH session. If a session drops, wait for the deploy to finish, connect again and run `review` again: it picks up with whatever is still a draft, and at most the draft on screen was undecided.

`render ssh dopolitics --ephemeral` starts a separate copy of the service from the latest build instead: it serves no traffic, is deleted on `exit`, and is billed for the connection time at the service's rate. It talks to the same database, so decisions made there go live too. Use it if deploys keep closing sessions, and for long jobs (such as loading every state's maps), so the live instance keeps serving visitors on its own.

An ephemeral copy has the code but not the installed packages: its `.venv` holds only `pip` (found 2026-12-03), so `uv run --no-sync python -m ...` fails with `ModuleNotFoundError: No module named 'psycopg'`. In the copy, first run

```
uv sync --frozen --no-dev
```

which installs exactly the versions in `uv.lock`, without test tools, in about a minute, and is deleted with the copy on `exit`. Then run commands as `python -m ...`.

Use the shell only for what is planned. It can run anything the app can, including the loaders and migrations.

## Monthly backup

Two layers, chosen on 2026-11-14:

- **Render's point-in-time recovery**, 7 days on the Pro workspace plan: Render backs up continuously and can restore the database as it was at any minute in that window, into a new database (see [Recovering the database](#recovering-the-database)).
- **A monthly export to the Mac**, kept outside iCloud: a full logical copy (the schema and every row, as `pg_dump` writes them) on a second machine, for a problem nobody notices for longer than 7 days, or a problem with Render itself.

The review decisions are the one thing in the database that cannot be rebuilt from public sources, which is what the export protects.

Done first by hand on 2026-11-16 (`2026-11-16T21_10Z.dir.tar.gz`, 132 MB). `scripts/backup.py` made December's on 2026-12-01 (`2026-12-01T22_49Z.dir.tar.gz`, 143 MB; every table matched production). From then on it runs by itself on the 4th of each month at 10:00, the day after the 3rd, when a new Congress is sworn in every other January.

### The automatic monthly backup

`scripts/backup.py` does everything below in one run, started by launchd (macOS's scheduler for background jobs) from `ops/launchd/org.dopolitics.backup.plist`:

1. Asks the Render API to export `dopolitics-db`, and waits for it (a few minutes).
2. Downloads it into `~/Backups/dopolitics`.
3. Starts Docker Desktop if it isn't running, restores the export into a scratch database, and compares every table's row count with production over `render ssh`, as in [Check that it restores](#check-that-it-restores).
4. Drops the scratch database and shows a notification: saved and matching, saved with counts that differ, or failed (keeping the export if it was downloaded).

Everything it prints goes to `~/Library/Logs/dopolitics-backup.log`. If the Mac is asleep at 10:00 on the 4th, launchd runs it when the Mac wakes; if the Mac was shut down, that month is skipped, so run it by hand (below).

**One-time setup.** The Render API key never goes in a file or in this repo: it lives in the Mac's login Keychain.

1. Render Dashboard: **Account Settings**, **API Keys**, **Create API key** for **My Workspace**, named for this Mac, such as "dopolitics backup (MacBook)". Turn on **Postgres** only, and inside it set **Postgres instances** to **Read** (to find `dopolitics-db` by name), leave **Postgres credentials and connection details** at **—** (the script never connects to the database), and set **Postgres exports and backups** to **Read & write** (write starts an export, read lists and downloads it). Leave every other permission off.
2. In Terminal (it asks for the key, so it needs a real terminal), from any folder:

   ```
   security add-generic-password -s dopolitics-render-api -a "$USER" -w
   ```

   Paste the key at both prompts. Nothing is shown as you paste.
3. From `~/Projects/do-politics`, since the paths are the project's:

   ```
   cp ops/launchd/org.dopolitics.backup.plist ~/Library/LaunchAgents/
   launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/org.dopolitics.backup.plist
   launchctl print gui/$(id -u)/org.dopolitics.backup | head -20
   ```

   The last line shows the job loaded, with its next run under "calendar interval". After changing the plist, run `launchctl bootout gui/$(id -u)/org.dopolitics.backup` and copy and bootstrap it again.

**Run it now** (the first time, or a month the Mac was off): `launchctl kickstart gui/$(id -u)/org.dopolitics.backup` runs it exactly as the schedule does, and `tail -f ~/Library/Logs/dopolitics-backup.log` follows it (Ctrl+C stops following; the backup carries on). Or run it in the foreground from the project folder: `uv run --env-file .env python -m scripts.backup`.

**When it reports counts that differ:** rows written between the export and the count, such as a review decision made while it ran, explain a small difference in `generated_summaries` or `ingestion_runs`. Anything else means the export or the restore is wrong: make one by hand (below) and check it.

The steps below are what the script automates, for doing it by hand.

### Make the export

1. Render Dashboard: project **dopolitics**, **production**, database **dopolitics-db**, **Recovery** in its menu.
2. **Create export**. It takes a few minutes and appears in the exports table; Render keeps it for 7 days. Only one export runs at a time.
3. Download it (a file named like `2026-11-16T21_10Z.dir.tar.gz`) to Downloads.

### Store it

Any folder works for these three: every path starts with `~`.

```
mkdir -p ~/Backups/dopolitics
mv ~/Downloads/*.dir.tar.gz ~/Backups/dopolitics/
ls -lh ~/Backups/dopolitics
```

`~/Backups` is used because Finder syncs Desktop and Documents to iCloud on this Mac, and the export is meant to be a copy outside it. A backup copy on an external drive as well would complete the 3-2-1 rule (three copies, on two kinds of storage, one somewhere else).

Every export is kept, for the project's whole history, until it is shut down. Each is a full copy of the database, about 130 MB in November 2026 and growing as votes and bills accumulate, so five years of monthly exports is roughly 8 GB or more. When moving to a new Mac, carry `~/Backups` across with the rest of the home folder and check that the newest export is there.

### Check that it restores

A backup that has never been restored is not known to be a backup. The check restores the export into an empty scratch database in the local Docker Postgres, which runs the same versions as Render (Postgres 18.6, PostGIS 3.6), then compares every table's row count with production. Homebrew's `pg_restore` is version 17 and cannot read a version 18 export, so the restore runs inside the container.

Run these from `~/Projects/do-politics` with Docker running: `docker compose` finds the database container through the project's `docker-compose.yml`, and `uv` and `python -m scripts.table_counts` need the project's files. Put the export's name in the `tar` line.

```
mkdir -p /tmp/dopolitics-restore
tar -xzf ~/Backups/dopolitics/2026-11-16T21_10Z.dir.tar.gz -C /tmp/dopolitics-restore
docker compose cp /tmp/dopolitics-restore/*/dopolitics db:/tmp/restore_check
docker compose exec db sh -c 'createdb -U "$POSTGRES_USER" dopolitics_restore_check'
docker compose exec db sh -c 'pg_restore -U "$POSTGRES_USER" --no-owner --no-acl --exit-on-error -d dopolitics_restore_check /tmp/restore_check'
```

- The archive holds a folder named for the export's time (with a colon, such as `2026-11-16T21:10Z`), and inside it `dopolitics`, the dump in `pg_dump`'s directory format: a table of contents, `toc.dat`, and one compressed data file per table.
- The single quotes around each `sh -c` keep `$POSTGRES_USER` from being filled in on the Mac; the container fills it in from its own settings.
- `--no-owner --no-acl` skips Render's database user and permissions, which do not exist locally. `--exit-on-error` stops at the first error instead of carrying on and printing a count of errors at the end, so exit code 0 means everything restored. On 2026-11-16 it took 3 seconds.

Then count both sides and compare:

```
POSTGRES_DB=dopolitics_restore_check uv run --env-file .env python -m scripts.table_counts > /tmp/dopolitics-restore/restored.txt
render ssh dopolitics --output text -- 'cd /opt/render/project/src && uv run --no-sync python -m scripts.table_counts' > /tmp/dopolitics-restore/production.txt
diff /tmp/dopolitics-restore/restored.txt /tmp/dopolitics-restore/production.txt
```

`POSTGRES_DB=...` in front of the command wins over the value in `.env`, so the first line counts the scratch database, not the development one. The SSH warning goes to the screen, not into the file.

The only expected difference is the last line, `postgis`: an export records that the database uses PostGIS, not PostGIS itself, so the restored copy has the version installed in the Docker image. Any other difference should be rows written after the export, such as a nightly job's run or a review decision. Do the check soon after the export, before reviewing more, so there are none. On 2026-11-16 every table matched (540 generated summaries: 212 approved, 285 drafts, 43 rejected), and PostGIS was 3.6.4 restored against 3.6.2 on Render.

The restored maps can be checked too. The Illinois State Capitol should fall in Illinois's 13th district (state code 17), once per stored Congress:

```
docker compose exec db sh -c 'psql -U "$POSTGRES_USER" -d dopolitics_restore_check -c "SELECT state_fips, name FROM districts WHERE ST_Contains(boundary, ST_SetSRID(ST_MakePoint(-89.6550, 39.7983), 4269))"'
```

Clean up. This drops only the scratch database; the development database and the export in `~/Backups` are untouched:

```
docker compose exec db sh -c 'dropdb -U "$POSTGRES_USER" dopolitics_restore_check && rm -rf /tmp/restore_check'
rm -rf /tmp/dopolitics-restore
```

## Recovering the database

When production data is wrong or lost (a bad loader run, a mistaken migration), point-in-time recovery is the first choice, because it can return to any minute of the last 7 days. It never overwrites the database: it creates a new one.

1. Render Dashboard: **dopolitics-db**, **Recovery**, **Point-in-Time Recovery**, **Restore Database**.
2. Give the new database a name and choose the moment to return to (not within the last ten minutes). Copying the existing settings keeps the empty IP allow list.
3. Check the new database before switching anything to it.
4. Point the web service and the cron jobs at the new database. They get `DATABASE_URL` from `render.yaml` (`fromDatabase: dopolitics-db`), so this is a change to the Blueprint and to environment settings, made deliberately and reviewed like any other.
5. Then suspend or delete the old database.

For anything older than 7 days, the newest monthly export is the source: restore it into a new, empty database. Render's restore commands drop and recreate what they restore, so never restore an export into a database that holds data you want to keep.

## When a summary job fails with `401 invalid x-api-key`

`draft-new-summaries` and `revise-summaries` show **Failed run** in the Render Dashboard, and the job's **Logs** end with:

```
anthropic.AuthenticationError: Error code: 401 - {'type': 'error', 'error': {'type': 'authentication_error', 'message': 'invalid x-api-key'}, ...}
```

Anthropic did not recognize the key. The variable is set (a missing one fails earlier, with "Could not resolve authentication method"), and it is not billing (an empty balance is a 400 saying the credit balance is too low). The first call a job makes is a free token count, so nothing was spent and nothing was written; the same bills are picked up on the next good run.

A job only uses the key on a night with work to send, so a bad key can sit unnoticed until then: on 2026-11-16 both jobs succeeded with nothing to do, and the first night with work failed. The cause that time was a cut-off paste of the right key.

1. Render Dashboard: the **dopolitics** project, **production**, **Env Groups**, **anthropic-api**.
2. Compare the end of `ANTHROPIC_API_KEY` with the key's hint on the [API keys](https://platform.claude.com/settings/keys) page of the Claude Console. If it is cut short or has a space or quote around it, paste the whole key again. If the key was deleted or disabled there, create a new one and paste that. Don't print the key in a terminal or a log to compare it.
3. Save with the option that deploys, so both jobs pick up the new value.
4. Open each job and click **Trigger Run**, `draft-new-summaries` first. Each stops at its $5 budget.
5. Check each run's **Logs** for the bills drafted and a `Spent $` line.

## When a loader fails with a timeout or a dropped connection

A loader job shows **Failed run**, and its **Logs** end with a traceback through `ingest/fetch.py` and one of:

```
TimeoutError: The read operation timed out
urllib.error.URLError: <urlopen error ...>
ConnectionResetError: [Errno 104] Connection reset by peer
http.client.IncompleteRead: IncompleteRead(... bytes read, ... more expected)
```

The source stopped answering. `read_url()` tries every download four times over about 8 seconds, so this means it failed all four: the source was down or overloaded for a while, not for one request. Above the traceback are three `WARNING ingest.fetch: ... trying again` lines for the same address. If they are missing, the failure escaped the retry, which is a bug in `ingest/fetch.py` to fix before anything else: on 2026-11-18 a Congress.gov answer stalled after its headers, the body was read outside the retry, and the bills run stopped after 2,119 bills with no warning lines.

Nothing saved is lost. The bills, votes and photo loaders commit each record as soon as it is saved, and the next run carries on from where this one stopped. The members and officials loaders write all or nothing, so they changed nothing.

1. Check the source is back: [Congress.gov API status](https://api.congress.gov/), clerk.house.gov or senate.gov in a browser.
2. Query how far the run got. In the **dopolitics** web service's **Shell**:

   ```
   uv run --no-sync python - <<'EOF'
   import os
   import psycopg

   with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
       conn.read_only = True
       for row in conn.execute(
           "SELECT job, status, rows_loaded, started_at, finished_at, error"
           " FROM ingestion_runs ORDER BY started_at DESC LIMIT 5"
       ):
           print(row)
   EOF
   ```

   `rows_loaded` on a failed run is the rows it kept.
3. Leave it for the next scheduled run, or open the job and click **Trigger Run** to catch up now. A rerun does not repeat the work already saved.

## When load-bills fails with "the bill lists N actions, but Congress.gov sent M"

`load-bills` shows **Failed run**, and its **Logs** end with:

```
ValueError: Could not read 2 bills: H.R. 2785 (119th Congress): ValueError: the bill lists 8 actions, but Congress.gov sent 5; ...
```

The run went to the end first: every other bill was saved. A bill's record counts its actions and summaries, and a list shorter than the count is never stored, so part of a history can't pass for all of it.

Right after a bill changes, Congress.gov can update the record before its lists catch up. The loader allows for that: a bill that changed less than 24 hours before it was read (`SETTLING_TIME` in `ingest/bills.py`) is not a failure. It is listed at the end of the logs under a heading such as `1 bill skipped until the next run (changed on Congress.gov in the last 24 hours, still being updated there):`, and the run succeeds. On 2026-11-20, before this was added, H.R. 2785 and H.R. 8276 failed a run this way 25 minutes after a committee markup.

So this failure means a bill that changed more than a day ago still disagrees with itself, or the loader's paging cut a list short.

1. Fetch the bill and its list from your Mac, read-only, from the project folder:

   ```
   set -a; source .env; set +a
   uv run --no-sync python - <<'EOF'
   from ingest.bills import fetch_json

   path = "bill/119/hr/2785"
   bill = fetch_json(path)["bill"]
   actions = fetch_json(f"{path}/actions", {"limit": 250})
   print(bill["updateDate"], bill["actions"]["count"], len(actions["actions"]), actions["pagination"])
   EOF
   ```

2. If the count and the list now agree, Congress.gov caught up; the next run saves the bill. If the list's own `pagination` count is higher than what was sent, the paging in `read_actions` is at fault: fix that first. If they still disagree a day or more after `updateDate`, it is Congress.gov's data: leave it, and it is named in every run's failure until they fix it.

## When load-votes fails on a member who isn't stored yet

`load-votes` shows **Failed run**, and its **Logs** end with one of:

```
psycopg.errors.ForeignKeyViolation: insert or update on table "vote_positions" violates foreign key constraint "vote_positions_bioguide_id_fkey"
DETAIL:  Key (bioguide_id)=(T000493) is not present in table "members".
```

```
ValueError: Senate ID S433 is not in members yet; load-members-and-officials adds it once congress-legislators lists it
```

A member voted before the `members` table had them: they were sworn in after that night's members run, or congress-legislators had not listed them, or their Senate ID, yet. On 2026-12-01 Rep. Mark Tedford (`T000493`) voted on the day he was sworn in, when the members job still ran only on Sundays.

Nothing is lost. The vote that failed was rolled back, the votes saved before it are kept, and the next run carries on from it. The other chamber still loads.

1. Check whether congress-legislators lists the member now, with the ID from the error (`T000493` here, or the Senate ID as `"lis": "S433"`). From any folder:

   ```
   curl -s https://unitedstates.github.io/congress-legislators/legislators-current.json | grep -o '"bioguide": *"T000493"'
   ```

   It prints the ID if they are listed, and nothing if not.
2. If they are listed, leave it for the next night (the members job runs at 08:00 UTC, an hour before `load-votes`), or catch up now: open `load-members-and-officials` and click **Trigger Run**, wait for it to finish, then do the same for `load-votes`.
3. If they are not listed yet, wait. Each night's run fails the same way, with the email, until the [project's commits](https://github.com/unitedstates/congress-legislators/commits/main) add them, usually within a day.

## When load-votes fails on a vote that is still not posted

`load-votes` shows **Failed run**, and its **Logs** end with one of:

```
ingest.votes.VoteNotPosted: Senate vote 284, held 2026-12-02, is still not posted: https://www.senate.gov/legislative/LIS/roll_call_votes/vote1192/vote_119_2_00284.xml
```

```
ingest.votes.VoteNotPosted: House roll call 334, held 2026-12-02, is still not posted: https://clerk.house.gov/evs/2026/roll334.xml
```

A chamber held the vote more than three days ago and its page is still not up. A vote that is only late gets three days, and ends each run quietly with a line such as `Senate vote 284, held 2026-12-02, is not posted yet; the next run tries again`. So this is rare, and the loader cannot get past it on its own: it loads votes in order, and every vote after this one waits behind it.

Nothing is lost. The votes saved before it are kept, the other chamber still loads, and each night tries again.

1. Open the address from the error in a browser. The Senate redirects a missing vote to a "roll call vote not available" page; the House Clerk shows `The vote file could not be read`.
2. If the page is up now, leave it for the next night, or open `load-votes` and click **Trigger Run** to catch up now.
3. If it is still missing, check the chamber's own list of votes ([Senate](https://www.senate.gov/legislative/votes_new.htm), [House](https://clerk.house.gov/evslegacy/2026/index.asp), with the year in the address) to see whether the vote is shown there. Each night fails the same way, with the email, until the chamber posts it. If it stays missing for a week, write to the chamber's webmaster with the address.

## When load-votes fails on the House Clerk's list

`load-votes` shows **Failed run**, and its **Logs** hold:

```
ValueError: https://clerk.house.gov/evslegacy/2026/index.asp lists no votes, though roll call 383 is already loaded: the page has moved or changed its layout
```

The House loader reads that page to learn which roll calls exist. The Clerk calls it the "Legacy View", so it may be replaced one day. Nothing is lost and the Senate still loads, but no new House votes load until this is fixed.

1. Open the address in a browser. If the page is gone, look for its replacement from the [Clerk's votes page](https://clerk.house.gov/Votes).
2. If it is there with votes on it, its layout changed.
3. Either way, `house_list` in `ingest/votes.py` needs the new address or layout.

## Deploy order: cron jobs can get new code before the migration runs

A merge to `main` reaches the services in two ways. When `render.yaml` changed, Render's Blueprint sync deploys the changed cron jobs at once. The web service deploys after CI passes, and its pre-deploy step runs `alembic upgrade head`. So for a few minutes a cron job can have code that expects a migration the database does not have yet. On 2026-12-03 (#100), `load-state-officials` had the new code at 01:54 UTC and migration 0019 ran at 01:57.

Nothing is scheduled close to a merge, so the nightly runs are not at risk. After a merge that adds a migration, wait until the `dopolitics` deploy is **Live** (its pre-deploy log shows `Running upgrade ...`) before clicking **Trigger Run** on any job. A run started too early fails and rolls back; run it again once the deploy is live.

## State offices: keeping state-officeholders and DoPolitics in step

DoPolitics loads each state's offices every night from the newest commit of [state-officeholders](https://github.com/jrwiegsDev/state-officeholders) (`ingest/curated_offices.py`), and checks each file with the rules from the `state-officeholders` package, which is pinned to one commit in `pyproject.toml` (`[tool.uv.sources]`) and `uv.lock`. The same job (`load-state-officials`) then loads the legislators and statewide officials Open States lists for the offices marked `holders_from: openstates` (`ingest/openstates_people.py`). The site only ever reads DoPolitics's own database, so nothing in either repository can stop a lookup.

### Changing data (a new officeholder, a fixed date, a new state)

1. Change the YAML on a branch in state-officeholders and open a pull request; its CI runs the validator and tests. Merge when it passes.
2. DoPolitics loads it with the next nightly run. To load it now, open the state offices cron job in the Render Dashboard and click **Trigger Run**.

No DoPolitics pull request or deploy is needed.

### Checking a state-officeholders pull request before it merges

Load the pull request's commit into the local database, then look at the site:

```
uv run --env-file .env python -m ingest.curated_offices --commit <full 40-character commit>
uv run --env-file .env python -m ingest.openstates_people
```

`gh pr view <number> --json headRefOid -q .headRefOid` (from `~/Projects/state-officeholders`) prints the commit. Run the loader again without `--commit` afterwards, so the local database matches `main`.

### Changing the format (a new field or rule in `models.py`)

The research session proposes the change before writing it, and Joe decides with DoPolitics's cost in hand. The two repositories need not merge together: when a newest state file fails the rules DoPolitics has pinned, the nightly job loads that state from the pinned commit instead and logs `il.yaml: fails the rules pinned at <commit> (...); loading it from that commit`. A state that exists only under the newer rules is skipped (`SKIPPED`), not failed. So:

1. Merge the state-officeholders change whenever it is ready. The site keeps every state, as of the pinned commit, until step 2.
2. In DoPolitics, move the pinned commit forward on a branch, together with any loader or table change the field needs:

   ```
   uv add "state-officeholders @ git+https://github.com/jrwiegsDev/state-officeholders@<new commit>"
   ```

   Run the tests, open a pull request, merge; Render deploys, and the next run loads the newest files again.

### Loading state legislative maps in production

The Open States step places each legislator on the state senate and house maps in the `districts` table, so a state's maps must be loaded before its legislators can be. They were first loaded in production on 2026-12-03, for every state except Missouri's house, whose file the Census refused that day. Load a missing map, or a new Census release, from an ephemeral copy (see [Reviewing summaries on Render](#reviewing-summaries-on-render)):

1. `render ssh dopolitics --ephemeral`
2. `uv sync --frozen --no-dev`
3. One state and chamber, such as Missouri's house:

   ```
   python -m ingest.state_legislative_districts --state 29 --chamber lower
   ```

   or every state with `--state all` (a few minutes; one line per file, and a refused file fails alone while the rest load). [State legislative districts](districts.md#state-legislative-districts) lists the extra steps for a chamber whose map changes on a seating day.
4. `exit`

Loading the same map again updates its rows in place (an upsert on level, chamber, GEOID and start date) rather than adding new ones.

When the Census keeps refusing one file of the newest release but serves the release before it, and that chamber's map did not change between them, load the older release with `--vintage 2025`: it takes effect from the same first date, so loading the newest file later replaces its rows. Missouri's house is loaded this way (the Census still refused `tl_2026_29_sldl.zip` on 2026-12-04 while serving every other file). Once that file serves again, check it with `--state 29 --chamber lower --compare 2025 2026`, then load it.

### Loading county maps in production

Courts and commissions elected by districts of whole counties are built from county shapes ([County maps](districts.md#county-maps)). Load them once, and again only for a new Census release, from an ephemeral copy:

1. `render ssh dopolitics --ephemeral`
2. `cd /opt/render/project/src`
3. `uv sync --frozen --no-dev`
4. `python -m ingest.counties` (one 83 MB download, under a minute; it ends with "3143 counties loaded from tl_2026_us_county")
5. `exit`

Loading again updates the same rows in place.

### Loading state court and commission maps in production

Maps that split counties come from the states' own shapefiles, listed in state-officeholders ([State court and commission maps](districts.md#state-court-and-commission-maps)). The nightly `load-state-officials` job loads them after the offices, downloading a map only when its listed files change, so nothing needs doing by hand. To load one again anyway (a state replaced a file at the same address, say), after the offices job has stored the current list:

1. `render ssh dopolitics --ephemeral`
2. `cd /opt/render/project/src`
3. `uv sync --frozen --no-dev`
4. `python -m ingest.state_maps --force --map LA/supreme-court` (one small download; prints "LA/supreme-court: 7 districts loaded"; a failed map keeps the rows it had). Without `--force`, a map already stored prints "unchanged, 0 renamed".
5. `exit`

### Loading state officials' photos in production

State officials' photos come from official state sites whose terms allow it, then from Wikimedia Commons through Wikidata ([State officials' photos](officials.md#state-officials-photos)). No job runs this yet, so load them by hand from an ephemeral copy. The photo terms, official portraits and Open States images reach the database only through the state offices job, so `load-state-officials` must have run on the current code first: after a deploy that changes them, wait for the nightly run (07:30 UTC) or use **Trigger Run** on that job.

1. `render ssh dopolitics --ephemeral`
2. `cd /opt/render/project/src`
3. `uv sync --frozen --no-dev`
4. `python -m ingest.state_photos --dry-run` (about five minutes, most of it asking Wikidata one state at a time, twice: once for legislators, once for every other state office; reports how many legislators and other officials matched on Commons, why the rest did not (the other officials' lines start "other officials:"), and how many official photos there are to fetch; stores nothing. On 2026-12-07 locally: 423 official photos to fetch. On 2026-12-09 locally: 143 other officials matched before the license check. If Wikidata can't be read, it still prints the tally, with a line `Wikidata could not be read (...)`, and ends with that error; the official photos need nothing from Wikidata, so go on to step 5.)
5. `python -m ingest.state_photos` (official photos first, each site as far apart as its robots.txt `Crawl-delay` asks and never closer than a second, then Commons; the first run that stores official photos takes about 20 minutes, mostly waiting on `le.utah.gov`'s 10-second delay, and a later run only minutes, since unchanged photos aren't downloaded again. It ends with a tally: on 2026-12-07 locally, 365 official photos (363 unchanged, 2 stored), 1,189 Commons photos kept, and lines such as "official photo skipped: robots.txt answered HTTP 403" (the New York Senate refuses robots.txt to Render's network, so those senators keep a Commons photo) and "photo that may not be altered is over 1 MB". Michigan House's server leaves out its intermediate certificate; since 2026-12-07 the downloader fetches and checks it (a `WARNING ingest.fetch: www.house.mi.gov sends no intermediate; using ...` line), so its photos load. A later run downloads only changed photos.)
6. `exit`

A failed download keeps whatever photo that person had; run it again to retry. A person whose official photo can't be stored gets a Commons photo instead, when there is one.

If the run ends with `WikimediaUnreadable: Wikidata could not be read (...)` (or `Commons`), Wikimedia stayed busy or cut its answers short through every retry, as it did from Render on 2026-12-06. The `WARNING ingest.fetch` lines above it show each try. Nothing is lost: the official photos were committed first (the error says how many), and no Commons photo was removed. The run shows as failed in `ingestion_runs`. Wait a while and run step 5 again; Wikidata's query service limits how much each client may ask per minute, so it is asked one state at a time, each state with three tries a minute apart, longer when a `Retry-After` asks (up to two minutes).

### When the state offices job fails on a state file

The job shows **Failed run**, and its **Logs** have a line such as:

```
FAILED tx.yaml: offices.0.seats: Input should be greater than or equal to 1
```

That state kept the rows it had, and every other state loaded. Nothing on the site broke.

- A file that fails only because the format moved ahead is not a failure: it loads from the pinned commit (see above). A run fails when the file fails at the pinned commit too.
- Otherwise the file breaks a rule. Fix it in a state-officeholders pull request; its CI shows the same error. The next run loads it.

### When the Open States step fails on a state

The second step runs even if the first one failed on a state, and the job shows **Failed run** if either step failed. The Open States step's lines in **Logs** look like:

```
FAILED IL: kept the stored holders of governor, state-senate and loaded the rest: governor: Open States lists nobody in this office; Sam Senator: upper district '60' is not on the map (060)
```

The offices named after "kept the stored holders of" kept the holders they had; the rest of that state and every other state loaded. In January, a statewide office kept this way shows "A new term has begun; we're updating this seat." on the site once the stored term ends. Every problem in the state is listed, so one run shows them all. A line with no "kept the stored holders of" means a person's file could not be read, and the whole state kept what it had. By kind:

- **`Open States lists nobody in this office`:** Open States has no current holder (it lists no Illinois Secretary of State, and a governor's role can end on inauguration day before the new term is added). If it is a gap that will last, mark the office `holders_from: curated` in state-officeholders and list the holder there; otherwise the next night's run usually loads it.
- **`... is not on the map`:** the district is not on today's map in the `districts` table. Either that state's map is not loaded (load it with `ingest.state_legislative_districts`; see [State legislative districts](districts.md#state-legislative-districts)), or Open States writes the district as a name: add it to the state's `district_names` in state-officeholders.
- **`<name>: an override seats them in <office> district '<A>', but Open States still lists them in <office> district '<B>', where no override replaces them`:** state-officeholders moved the person to a new seat with an override, but the seat they left has none, so nothing says who holds it now. Add an override for that seat (the successor, or vacant; in a district with several seats, with the person's id as `replaces`) in state-officeholders; the next run loads it. Both offices wait until then. A line `<office> district '<A>': Open States now lists <name>; the override may no longer be needed`, or `Open States lists <name> from <day>, after the override's <day>; check whether the override is out of date` (such as the member elected to a seat an override holds vacant), is not a failure: Open States has caught up, so the override can be given an `until` or taken out.
- **`starting tomorrow (<day>), ...`:** not a failure yet. The rest of the line is what tomorrow's run will say about the seats that change then. If it names a problem, such as more holders than seats, fix it in state-officeholders today and tomorrow's run won't fail. The run uses the day in Washington, so one started by hand in the evening still loads today.
- **`... N holders for M seats (names)`:** Open States lists more people in that district, or statewide office, than it has seats, usually someone who resigned or lost beside their successor. A one-person seat is settled by itself when one of them started later than the rest (the run prints `showing <name>, who started last`, which is not a failure but should be checked), so this means the starts are equal or unknown, or the district has several seats. Check the names against the state's official roster. Then either fix the person's role upstream in Open States (an `end_date`), or, if Open States lags, curate the seat in state-officeholders. If the seat count itself is wrong (a multi-seat district), fix `seats_by_district` in state-officeholders. Until then the state keeps its rows.
- **`<office>: Open States lists N holders, down from M stored`:** Open States would leave the office with fewer than half its holders. Look at the state's folder in openstates/people: a broken or half-merged change upstream is the usual cause, and the next run loads it once fixed. If the drop is real, the next run after state-officeholders curates the office loads it.
- **A file path and a field (`il/legislature/x.yml: id: ...`):** a person's file in Open States does not have a field the loader needs. It is usually fixed upstream within days; until then the whole state keeps its rows.
- **`<slug> is missing from the file but has reviewed descriptions` (the curated step, `FAILED <st>.yaml`):** state-officeholders took an office out of its file, or renamed its slug, and the office has descriptions Joe approved or rejected. Deleting it would delete those too, so that state keeps its rows. For a rename, move the descriptions to the new slug's office by hand in a transaction, then the next run removes the old one.

## Writing office copy on Render

An office tile's "What this office does" and "How this reaches you" are written by Claude from the official pages the office cites, then reviewed like bill summaries ([Office copy](officials.md#office-copy)). Nothing is scheduled: each step is run by hand, and only `sample` and `submit` spend money, never more than `--budget`.

Only the summary cron jobs hold `ANTHROPIC_API_KEY` (the **anthropic-api** env group); the web service does not, so the key is never in the process that serves visitors. The steps run in an **ephemeral shell**, a temporary copy of the web service that the live site never sees, and the key is typed into that shell for that session only: it is not saved, not in the shell's history, and gone when the shell exits. (One-off jobs on `revise-summaries` were tried on 2026-12-05 and do not work here: the Render CLI's `render jobs create` refuses a cron job's `crn-` ID, and Render's API needs a key with `services.read_write`, which the backup's key is scoped not to have.)

Before step 1, load the newest state files so the offices cite today's sources: in the Render Dashboard, open `load-state-officials` and click **Trigger Run**, or wait for the 07:30 UTC run.

1. In Terminal, from any folder: `render ssh dopolitics --ephemeral`. Starting takes about a minute; the prompt changes to `render@...`, and everything typed now runs on the temporary copy.
2. `uv sync --frozen --no-dev` installs the packages (about a minute).
3. Fetch the pages (no key needed; about 20 to 25 minutes, one request a second; keep the window open, and the Mac awake):
   ```
   uv run --no-sync python -m ingest.office_sources
   ```
   It ends listing the pages it couldn't use and any office left with none. Send that list to the research session; it adds readable official pages in state-officeholders, and the next run fetches them. A dropped connection loses nothing: each page is saved as it is fetched, and running it again picks up the rest.
4. `read -rs ANTHROPIC_API_KEY`, paste the key (nothing shows), and press Enter. Copy it from the Render Dashboard (**Env Groups**, **anthropic-api**) or the Claude Console; never into a chat or a file.
5. `export ANTHROPIC_API_KEY`
6. See what writing them could cost (counting tokens is free):
   ```
   uv run --no-sync python -m ingest.office_copy estimate
   ```
   On 2026-12-05: 384 offices, 3.0 million input tokens, at most $13.76 through the Batch API.
7. Send them as one batch at half price, with a budget a little over the estimate's Batch API line:
   ```
   uv run --no-sync python -m ingest.office_copy submit --budget 15
   ```
   It prints the batch ID (`msgbatch_...`) and the command to collect it. Keep the ID.
8. `exit` ends the temporary copy, and the key with it.

A batch usually ends within an hour (at most 24). Collecting takes seconds, so a normal `render ssh dopolitics` session is enough (no ephemeral copy, no `uv sync`); the key typed into that shell is still never seen by the running site. Review can follow in the same session:
1. `render ssh dopolitics`
2. `read -rs ANTHROPIC_API_KEY`, paste the key, Enter; then `export ANTHROPIC_API_KEY`
3. `uv run --no-sync python -m ingest.office_copy collect msgbatch_...` (before the batch ends, it says it is still running; try again later; running it twice stores nothing twice)
4. `unset ANTHROPIC_API_KEY`, since review needs no key

Review needs no key, so it runs in a normal SSH session on the web service, like the summaries (see [Each session](#each-session)), in `/opt/render/project/src`:
```
TZ=America/Chicago uv run --no-sync python -m ingest.office_copy review
```
`a` approves, `r` rejects, `v` prints the text the draft was written from, `s` skips, `q` stops; after `a` or `r`, a note or Enter for none. Each decision is saved as it is made.

Notes are acted on by `revise`, which needs the key: in a `render ssh dopolitics` session, `read -rs ANTHROPIC_API_KEY`, `export ANTHROPIC_API_KEY`, then

```
uv run --no-sync python -m ingest.office_copy revise --budget 1
```

It rewrites each approved description that has a note, and each rejected one with nothing else standing for its office, printing each with its changes marked; review them the same way. `unset ANTHROPIC_API_KEY` afterwards.

Run steps 1 to 8 again after the research session adds or changes sources: only offices whose text changed are written again.

## January 3, 2027: a new Congress

The 119th Congress ends and the 120th is sworn in at noon Eastern. Most of it happens by itself:

- The loaders work out the Congress and session from the date: `load-votes` moves to the 120th's first session and still checks the 119th's last, and `load-bills` adds the 120th's bills.
- The district lookup switches to the 120th's maps, already loaded, which take effect that day.
- Members whose terms end that day drop out of the officials tile, where each of their seats says "A new term has begun; we're updating this seat." instead of "vacant", and the members job deletes them once congress-legislators moves them to its historical file.
- Re-elected members keep their pay for 2025 and 2026, worked out from their past terms and the leadership roles they held then. New leaders are paid as leaders once congress-legislators lists their roles, which can be later than it lists the new members.

New members appear only once congress-legislators lists them and the members job has run. That job runs at 08:00 UTC (2 a.m. Central), so without a hand run their seats can carry that message for most of a day. The House's first roll calls, the quorum call and the vote for Speaker, name every new member.

On the day, once the swearing-in is done:

1. Check the [congress-legislators commits](https://github.com/unitedstates/congress-legislators/commits/main) for one adding the new members.
2. Open `load-members-and-officials` and click **Trigger Run**. It loads members, then officials, then a photo of each new member (`--missing-only`). Its **Logs** end with how many photos were saved and which members no source has a photo of yet; those are tried again each night.
3. When it finishes, open `load-votes` and click **Trigger Run**. If it fails on a member who isn't stored yet, see the section above. Its **Logs** should show the House's first roll calls. If a line says one "is up but not on the Clerk's list", the year's list (`https://clerk.house.gov/evslegacy/2027/index.asp`) has not caught up, and the votes load without it. While that page still shows 2026, each run says so (`shows Congress 119, session 2, not Congress 120, session 1; asking for each roll call instead`), which is not a failure. If the page is gone instead, the next run fails. The Senate's list does the same until its first vote (`there are no votes to load yet`).
4. On dopolitics.org, look up an address whose representative is new and open their tile, then open a re-elected member's tile and check it shows attendance and pay for 2025 and 2026.
