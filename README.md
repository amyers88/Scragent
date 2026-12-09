# Scroll Agent (personal prototype)

Watches reels for you, throws out the slop, and gives you a short daily digest to rate.
See `PRD.md` for the full plan. This repo is **Phase 0**: the whole pipeline, run on URLs
and files you submit by hand. Browser automation (Phase 1) comes later.

```
add URL/file ─► download (yt-dlp) ─► ffmpeg audio + frames ─► faster-whisper transcript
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

They run the whole pipeline (real ffmpeg, fake Claude client) with no key and no network.

## Layout

```
scroll_agent/
  ingest/    manual inbox, yt-dlp download      (Phase 1: playwright feed scroller)
  process/   ffmpeg + faster-whisper
  score/     LLM wrapper (budget, cost), triage, scoring
  digest/    digest builder + Flask page
  feedback/  ratings                            (Phase 2: profile updates, go-deeper briefs)
  storage/   SQLite schema + helpers
```

## Not built yet

- **Phase 1:** Playwright persistent-profile login (you log in by hand), Reels scrolling with
  human pacing and the daily cap, stop-and-notify on any challenge/captcha/warning, all
  selectors in one module.
- **Phase 2:** weekly `preferences.md` update from ratings, "go deeper" research briefs
  (Sonnet + web search), a 21-day stats page against the success criteria, optional email.
