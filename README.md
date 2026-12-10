# Scroll Agent (personal prototype)

Watches reels for you, throws out the slop, and gives you a short daily digest to rate.
See `PRD.md` for the full plan. Built so far: **Phase 0** (the whole pipeline on URLs and files
you submit by hand), **Phase 1** (automatic collection from your Reels feed), and **Phase 2**
(feedback loop, "go deeper" briefs, and the 21-day test tracker), plus a **creator watchlist**
and **caption-first triage**. Next step: run the test.

```
Creator watchlist ─┐
Reels feed ────────┴► caption-first triage (claude-haiku-5-5; slop stops here, never downloaded)
add URL/file ──────────┐   │ possibly valuable
                       ▼   ▼
   download (yt-dlp) ─► ffmpeg audio + frames ─► faster-whisper transcript
   ─► score + write-up (claude-sonnet-5-5, with frames, against preferences.md)
   ─► daily digest page ─► your ratings (stored in SQLite)
```
Manual items skip triage. Feed reels with a missing or very short caption are downloaded and
transcribed first, then triaged on the transcript.

## Setup

You need Python 3.11+ and ffmpeg (`brew install ffmpeg` or `apt install ffmpeg`).

```bash
cd scroll-agent
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium     # browser for Phase 1
```

Credentials for Claude, either one:

```bash
ant auth login          # browser sign-in, no key to manage
```
or copy `.env.example` to `.env` and set `ANTHROPIC_API_KEY`.

The first transcription downloads the Whisper model (about 150 MB for `base`) from Hugging Face.

Then **edit `preferences.md`**. The scorer reads it on every reel, so it is the main
thing you tune.

## Using it (Phase 0)

```bash
python -m scroll_agent add https://www.instagram.com/reel/XXXX/      # queue a reel
python -m scroll_agent add --file ~/Downloads/clip.mp4 --caption "..." # or a local video
python -m scroll_agent run      # cleanup old media, process the queue, build today's digest
python -m scroll_agent serve    # open http://127.0.0.1:5050
```

Other commands: `process` (no digest), `digest [--date YYYY-MM-DD]` (prints it in the terminal),
`rate <reel_id> useful|not_useful|go_deeper [--note ...]`, `status`, `cleanup`.

The page also has a manual inbox form. It only queues the URL; processing happens on the
next `run`.

**If a download fails:** Instagram sometimes refuses logged-out downloads. Then:
- pass `--caption` so the item still runs, text only, or
- save the video and use `add --file`, or
- set `ingest.cookies_file` in `config.yaml` to a cookies.txt exported from your own browser.
  The agent never sees your password.

## Using it (Phase 1: your Reels feed)

**1. Log in once, by hand.**

```bash
python -m scroll_agent login
```

A browser window opens on instagram.com. Log in as normal, including 2FA. The window closes
once it sees you're logged in. The session lives in `browser_profile/` (git-ignored, chmod 700),
the same way any browser keeps you logged in. The agent never reads, stores, or types your
password.

**2. Try a small scroll and watch it.**

Set `ingest.daily_reel_cap: 10` in `config.yaml` for the first few days, then:

```bash
python -m scroll_agent scroll --debug
```

You'll see the window open the Reels tab and move through reels. Each new reel stays on screen
for a random 4–18 s (never more than 1.5× the clip's length), and there's an occasional longer pause.
Reels already collected get a short glance and are skipped. `--debug` saves a screenshot and
the extracted creator/caption for every reel to `data/debug/<date>/`, so you can check what it read.

**3. Then let `run` do everything:** cleanup, scroll, process, digest.

```bash
python -m scroll_agent run              # or: run --no-scroll
```

### What it does on the feed

- **Read-only.** It presses the down arrow (mouse wheel as a fallback) and Escape to close popups.
  It never clicks anything, so no likes, follows, comments, shares, or DMs.
- **For each new reel it saves** the URL (also the dedupe key), creator, caption, hashtags, and 4
  screenshots of the video taken while it watches.
- **During processing**, yt-dlp downloads the video with the session cookies (exported to
  `data/ig_cookies.txt`, chmod 600) so the reel gets a transcript. Downloads are spaced 2–6 s
  apart. If Instagram pushes back (login required, rate limit), downloads turn off for the rest
  of the run, you get a notification, and reels are scored on caption + screenshots.
  Set `download_feed_media: false` to never download feed media.
- **Limits:** `daily_reel_cap` (new reels per day), `max_session_minutes`, and a view limit in
  case the feed keeps showing reels it already has.

### When Instagram shows a challenge

If it sees a challenge or checkpoint URL, a login form, a captcha frame, or a warning dialog
("suspicious activity", "we suspect automated behavior", "action blocked", ...), it:

1. stops immediately, without touching the challenge,
2. saves a screenshot to `data/challenge_<time>.png`,
3. writes `data/HALT`, sends a desktop notification, and logs to `data/alerts.log`,
4. shows a banner on the digest page. Every later run skips the feed (manual items still process).

Deal with it yourself in a normal browser. Consider lowering the cap. Then:

```bash
python -m scroll_agent resume
```

If the URL stops changing (Instagram changed its layout), it stops after a few tries and warns
you. **All Instagram-specific selectors and phrases are in `scroll_agent/ingest/selectors.py`.**

## Creator watchlist

Pick creators whose reels you want, and each run checks the newest few reels on their profile.
It works from day one, so you don't have to wait for the Reels feed to learn your taste.

```bash
python -m scroll_agent creators add someuser @another https://www.instagram.com/third/
python -m scroll_agent creators list
python -m scroll_agent creators remove someuser
python -m scroll_agent creators --debug       # check now (run does this before the feed)
```

The list is `watchlist.txt`, one username per line, so you can also edit it by hand. Each run
opens every creator's Reels tab in a random order, takes the newest
`watchlist_reels_per_creator` (default 3) it hasn't seen (looking past pinned reels), and
watches each one like the feed does. It reads the caption and takes screenshots, and it never
clicks. Same safety rules as the feed: it stops on any challenge or warning and stays stopped
until `resume`. Limits: `watchlist_daily_cap` (default 30 new reels a day, separate from the
feed's `daily_reel_cap`) and a 3–10 s pause between creators. Turn it off with
`watchlist_enabled: false`. Watchlist reels go through triage like feed reels, so a creator's
off-topic posts are still filtered out.

## Caption-first triage

Feed and watchlist reels are triaged on creator + caption **before** anything is downloaded.
Only reels triage calls possibly valuable get downloaded, transcribed and scored. That means
far fewer requests to Instagram and much less local transcription time, and Haiku costs a
fraction of a cent per reel. Reels whose caption is shorter than
`process.early_triage_min_caption_chars` (20) use the old order: download, transcribe, then
triage on the transcript. To go back to the old order for everything, set
`process.triage_before_download: false`.

## Using it (Phase 2: feedback loop and the 21-day test)

**On each digest item**
- **Useful / Not useful / Go deeper**, plus an optional note. Notes are the strongest signal for
  the profile update, so use them ("more like this, but with prices", "already knew this").
- **Go deeper** starts a research brief in the background right away. Sonnet runs up to 5 web
  searches, checks the reel's claims, and writes a short brief: what it is, does it hold up, how
  to act on it, and anything else worth knowing, with sources. A "Brief in progress…" link
  appears and the brief page refreshes until it's ready (usually a minute or two, roughly
  $0.05–0.15 each). Briefs still queued are also written on the next `run`. To wait for `run`
  instead of starting right away, set `feedback.research_on_click: false`.
- **I acted on it** records a real action (looked it up, signed up, shared, saved to notes).
  This is the PRD's "at least one action per week" criterion. It's separate from the rating.

**Weekly profile update.** When `run` finds it's been 7+ days since the last update and there
are at least 5 new ratings, Sonnet rewrites `preferences.md` from your ratings, notes and
actions. It's told to keep your structure and wording. The old version is saved to
`data/preferences_history/` first, and the digest shows what changed. To review changes
before they apply, set `feedback.profile_auto_apply: false`; it then writes
`preferences.proposed.md` instead. Commands:

```bash
python -m scroll_agent profile              # update now from ratings since the last update
python -m scroll_agent profile --propose    # write preferences.proposed.md only
python -m scroll_agent profile --rebuild    # use every rating ever, not just new ones
```

**The 21-day test** (`/stats` page, or `python -m scroll_agent stats`):

1. Before starting, set `test.baseline_screen_time_minutes` in `config.yaml` to your
   average daily Instagram minutes from Screen Time. Set `test.start_date` to day 1, or leave
   it null to start on the first digest.
2. Each day, log Instagram minutes on the stats page (or `python -m scroll_agent screentime 62`).
3. The page tracks each success criterion (digest opened ≥17/21 days, ≥70% of items rated,
   ≥1 action per week, useful rate trending up, screen time below baseline, cost < $1/day),
   shows a by-day table, and has numbers for the open questions: cost per reel projected to 150 and
   1,000 reels, manual vs feed useful rate, go-deeper usage.

Other commands: `deeper` (write queued briefs now), `act <reel_id>`.

## Scheduling

Run it once a day with cron (`crontab -e`), for example at 7:10am:

```
10 7 * * * cd /path/to/scroll-agent && .venv/bin/python -m scroll_agent run >> data/cron.log 2>&1
```

Keep `serve` running in a terminal, or start it whenever you want to read.

## Config (`config.yaml`)

Every limit is a config value: daily reel cap, frames per reel, Whisper model size,
models and effort levels, per-model prices, **daily budget** (`budget.daily_usd`, default $1),
digest size and minimum score, media retention (7 days).

## Cost controls

- Transcription and frame sampling run locally. Only text goes to triage. Frames (4 small
  JPEGs) go only to the scoring pass. Full video is never sent.
- Every API call is logged in `api_calls` with tokens and cost, per reel and per day.
- Before each call the agent checks today's spend. Once it reaches the budget it stops,
  leaves the rest queued, and the digest says so.
- Sonnet calls use the server-side refusal fallback (`fallbacks: "default"`), so a
  rare policy decline is retried on another model, not lost. Haiku calls don't have it.

## Data

Everything is in `data/` (git-ignored): `scroll_agent.db` (SQLite) and `media/`.
Tables: `reels`, `analyses`, `digests`, `digest_items`, `ratings`, `runs`, `api_calls`.
Every rating is kept, so the preference profile can be rebuilt at any time.

## Tests

```bash
.venv/bin/python -m pytest -q
```

They run the whole pipeline with real ffmpeg and a fake Claude client, including caption-first
triage (slop never downloaded, short captions fall back). They also cover the Phase 2 feedback
loop (briefs with pause/resume and sources, web-HTML escaping, profile update and its weekly
trigger, stats math). The feed scroller runs in real Chromium against a fake Reels page (cap,
dedupe, screenshots, challenge page, warning dialog, stuck feed, not logged in), and the
creator watchlist against fake profile and reel pages (newest per creator, dedupe, separate
cap, challenge, list file). No key and no network needed. If Playwright's own Chromium isn't
installed, point `SCROLL_AGENT_TEST_CHROMIUM` at a Chrome/Chromium binary.

## Layout

```
scroll_agent/
  ingest/    manual inbox, yt-dlp download, browser login, feed scroller, creator watchlist,
             selectors.py
  process/   ffmpeg + faster-whisper
  score/     LLM wrapper (budget, cost), triage, scoring
  digest/    digest builder + Flask page
  feedback/  ratings, actions, screen time, profile updates, go-deeper research
  digest/    (also) stats.py: the 21-day test numbers
  storage/   SQLite schema + helpers
```

## Not built

- Emailing the digest (optional in the PRD). The digest page is local only.
- Phase 3 (TikTok, phone share sheet, friends). Only if the test passes.
