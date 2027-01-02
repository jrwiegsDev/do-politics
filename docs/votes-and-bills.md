# Votes and bills

Part of the DoPolitics documentation; the [README](../README.md) has the overview and an index of every page.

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
- **Finding new votes.** Each chamber keeps a list of a session's votes. The loader reads it first, then downloads only the votes after the last one stored. The Senate's is an XML file made for programs. The House's is a web page, the "Legacy View" of the Clerk's votes page (`clerk.house.gov/evslegacy/2026/index.asp`). The House loader used to do without it, counting up until the Clerk said there was no such roll call, but on 2026-12-30 the site began answering that with HTTP 500, the same as when it is down, and the nightly run failed.
- **If the House list goes wrong.** The Clerk has moved this list before. If it is gone or unreadable for a session that has stored votes, the run fails. In case it only stops being updated, the loader also asks once for the number after the last one listed, and loads that vote if it is there. A session that has not held a vote yet has no list, and that is not an error.
- **A list that still shows the last session.** Both chambers put up a new session's address before its first vote, and until then it answers with the session before: on 2027-01-02 both addresses for the 120th's first session listed the 119th's second. So the loader checks the Congress and session each list names itself (`check_list`). The House loader then asks for each roll call in turn until the list moves. The Senate's has nothing to load yet; once the session has stored votes, another session's list fails the run, because Senate votes are only found through it.
- **A vote held but not posted yet.** Either chamber can be slow to post a vote's page: the Senate sometimes lists a vote before its page is up. A vote held in the last three days (`POSTING_DAYS`, so a Friday vote has until Monday) ends the run quietly, with a line in the log, and the next run starts from it. Once it is older, the run fails with `VoteNotPosted` so the email goes out, since a stuck vote would otherwise hold back every vote after it without a word. The chamber's list gives the date that decides. Both lists give a day and month without the year, and a session can run into the first two days of the next January, as when the 116th Congress voted on January 1, 2021, so each loader works the year out. The House's list shows only the latest votes; a missing vote older than those is dated by the oldest one shown.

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
uv run --env-file .env python -m ingest.summaries sample --new-only --budget 5 --fit-budget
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
