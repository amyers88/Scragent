# Scroll Agent (personal prototype)

Watches reels for you, throws out the slop, and gives you a short daily digest to rate.
See `PRD.md` for the full plan. Built so far: **Phase 0** (the whole pipeline on URLs and files
you submit by hand) and **Phase 1** (automatic collection from your Reels feed).

```
Reels feed (Playwright) ─┐
add URL/file ────────────┴► download (yt-dlp) ─► ffmpeg audio + frames ─► faster-whisper transcript
   ─► triage (claude-haiku-5-5, text only; manual items skip it)
   ─► score + write-up (claude-sonnet-5-5, with frames, against preferences.md)
   ─► daily digest page ─► your ratings (stored in SQLite)
```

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
pytest -q
```

They run the whole pipeline (real ffmpeg, fake Claude client) and the feed scroller (real
Chromium against a fake Reels page: cap, dedupe, screenshots, challenge page, warning dialog,
stuck feed, not logged in) with no key and no network. If Playwright's own Chromium isn't
installed, point `SCROLL_AGENT_TEST_CHROMIUM` at a Chrome/Chromium binary.

## Layout

```
scroll_agent/
  ingest/    manual inbox, yt-dlp download, browser login, feed scroller, selectors.py
  process/   ffmpeg + faster-whisper
  score/     LLM wrapper (budget, cost), triage, scoring
  digest/    digest builder + Flask page
  feedback/  ratings                            (Phase 2: profile updates, go-deeper briefs)
  storage/   SQLite schema + helpers
```

## Not built yet

- **Phase 2:** weekly `preferences.md` update from ratings, "go deeper" research briefs
  (Sonnet + web search), a 21-day stats page against the success criteria, optional email.
