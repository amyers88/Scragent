# PRD: Scroll Agent (working name), Personal Prototype

## 1. Summary

A personal agent that scrolls my Instagram Reels feed for me, watches and understands each reel, throws out the slop, and delivers a short daily digest of the few items actually worth my time. I rate what I see, and the agent uses those ratings to get better at picking.

This is a **personal prototype**, not a product. It runs on my own account, for me only. The point is to answer one question cheaply before anyone thinks about a company.

## 2. The Hypothesis We Are Testing

> If an agent hands me the 5 to 10 most valuable reels from my feed each day, I will actually read that digest every day, get real value from it, and scroll less.

The biggest risk to the idea is not technical. It is that the digest piles up unread, like saved posts or a read later app. This prototype exists to find that out.

## 3. Success Criteria (21 day test)

The test passes if, over 21 consecutive days:

* I open the digest on at least 17 of 21 days
* I rate at least 70% of digest items (useful / not useful)
* At least 1 item per week makes me take a real action (look something up, sign up, share it, save it to notes)
* My "useful" rate trends upward over the 3 weeks (the feedback loop is working)
* My own manual scrolling time goes down (check Screen Time before and during)
* Running cost stays under a budget I set (target: under $1 per day)

If it fails, that is a successful experiment too. Record why.

## 4. Non Goals

* No other users, no accounts, no signup, no hosting for anyone else
* No posting, liking, commenting, following, or DMing. The agent is strictly read only
* No TikTok or X in the MVP (Phase 3 at the earliest)
* No polished UI. Functional beats pretty
* No storing my Instagram password anywhere

## 5. User

Me. Heavy short form video user who learns a lot from the feed but hates how much time it eats. Wants the signal without the scroll.

## 6. Core User Flow

1. Once, I log into Instagram myself in a browser window the agent controls. The session is saved locally.
2. On a schedule (once or twice a day), the agent opens Reels and scrolls at a human pace, collecting reels.
3. For each reel, the agent captures the caption, creator, audio transcript, and a few frames.
4. A cheap model triages each reel: slop vs. possibly valuable.
5. A stronger model scores the survivors against my preference profile and writes a short summary for each.
6. The top 5 to 10 go into a daily digest.
7. I open the digest, rate each item (useful / not useful / go deeper), and optionally add a note.
8. Ratings update my preference profile, which shapes the next day's scoring.

## 7. Functional Requirements

### 7.1 Ingestion (Instagram Reels)

* Use Playwright with a persistent browser profile stored locally. I log in by hand the first time; the agent never handles credentials.
* Scroll the Reels tab with randomized, human like timing (vary dwell time per reel, occasional pauses).
* Configurable daily cap. **Default 150 reels per day**, not 1,000. Start low; raise only if the account shows no warnings.
* For each reel, capture: reel URL, creator handle, caption text, hashtags, timestamp collected, and the media itself (or the media URL) for processing.
* Dedupe by reel URL so the same reel is never processed twice.
* If Instagram shows a login challenge, captcha, or "suspicious activity" warning, **stop immediately**, log it, and notify me. Never try to bypass it.

### 7.2 Manual Inbox (fallback input)

* A simple way for me to submit a reel or post URL by hand (CLI command or a tiny local web form).
* Manually submitted items skip triage and always get processed.
* This also tests the "share to app" version of the idea for free.

### 7.3 Understanding Each Reel

* Extract audio and transcribe locally (faster whisper or similar) to keep cost down.
* Sample 3 to 5 frames with ffmpeg for on screen text and visual context.
* Bundle caption + transcript + frames into one record per reel.

### 7.4 Triage (cheap pass)

* Use `claude-haiku-5-5` on caption + transcript only (no images) to label each reel: `slop`, `entertainment`, or `possibly_valuable`.
* Only `possibly_valuable` moves on. Log the counts so I can see the slop ratio of my feed.

### 7.5 Scoring and Summaries (strong pass)

* Use `claude-sonnet-5-5` on the full bundle (including frames) for survivors.
* Score 1 to 10 for value to me, using the current preference profile in the prompt.
* For each, produce: a one line headline, a 2 to 3 sentence summary of the actual insight, why it matched my interests, and a suggested next step (link to look up, thing to try, person to follow).
* Flag anything that looks like a product, tool, company, or opportunity, since those are the items most likely to trigger action.

### 7.6 Daily Digest

* A local web page (simple Flask or FastAPI app) showing today's top 5 to 10 items, ranked.
* Each item shows: headline, summary, creator, link to the original reel, suggested next step, and rating buttons.
* Optional: also send the digest to my email as a plain summary with a link back to the local page.
* Show a small stats bar: reels scanned today, % slop, cost today.

### 7.7 Feedback and Preference Learning

* Rating options per item: **Useful**, **Not useful**, **Go deeper**, plus an optional free text note.
* "Go deeper" triggers a follow up: the agent researches the topic (web search via the Claude API) and writes a short brief.
* Maintain a preference profile as a plain text document (`preferences.md`) that a model updates weekly from my ratings and notes. Plain text so I can read and edit it myself.
* Keep every rating in the database so the profile can be rebuilt at any time.

### 7.8 Metrics and Logging

* Track per day: reels scanned, triage counts, items in digest, digest opened (y/n), items rated, ratings breakdown, "go deeper" count, API cost.
* A `stats` command or page that shows the 21 day trend against the success criteria in Section 3.

## 8. Technical Approach

| Area | Choice |
|---|---|
| Language | Python 3.11+ |
| Browser automation | Playwright, persistent context |
| Media | ffmpeg for audio and frames |
| Transcription | faster whisper (local) |
| LLM | Anthropic API: `claude-haiku-5-5` for triage, `claude-sonnet-5-5` for scoring, summaries, and research |
| Storage | SQLite |
| Digest UI | Flask or FastAPI, single local page |
| Scheduling | cron or a simple scheduler loop on my machine |
| Config | `.env` for API key; `config.yaml` for caps, schedule, budgets |

### Suggested Data Model

* `reels`: id, url, creator, caption, hashtags, collected_at, source (`feed` or `manual`), media_path
* `analyses`: reel_id, transcript, triage_label, score, headline, summary, why_matched, next_step, is_opportunity, model_costs
* `digests`: id, date, opened_at
* `digest_items`: digest_id, reel_id, rank
* `ratings`: reel_id, rating, note, rated_at
* `runs`: id, started_at, ended_at, reels_scanned, warnings, total_cost

## 9. Cost Controls

* Hard daily budget in config. If the running cost for the day hits it, stop processing and say so in the digest.
* Transcribe locally; send images only on the strong pass; never send full video to the API.
* Log the cost per reel so I can project what this would cost per user if it ever became a product (this number matters a lot for the business question later).

## 10. Risks and Guardrails

* **Account risk.** Automating a logged in Instagram account breaks Instagram's terms and could get my account flagged or banned. Mitigations: low daily cap, human pacing, read only, stop on any warning. I accept this risk for a personal test.
* **The agent changes my feed.** Watch time is a signal, so the agent's scrolling will influence what Instagram shows me. Keep dwell times roughly natural and note any drift in the digest quality.
* **Fragile selectors.** Instagram's page structure changes often. Keep all selectors in one module so fixes are quick.
* **Privacy.** Everything stays local except API calls. No credentials stored. Media files auto delete after 7 days; keep only text records.

## 11. Milestones

**Phase 0: Skeleton (day 1 to 2)**
Project setup, config, SQLite schema, manual inbox, and the full pipeline (transcribe, triage, score, digest) working on manually submitted URLs only.

**Phase 1: Automated ingestion (day 3 to 5)**
Playwright login flow, Reels scrolling with caps and pacing, warning detection and stop behavior, dedupe.

**Phase 2: Feedback loop and test (day 6 onward)**
Ratings, preference profile updates, "go deeper" briefs, stats page. Then run the 21 day test.

**Phase 3: Only if the test passes**
Add TikTok, try a share sheet input from my phone, and give it to 3 to 5 friends to see if they'd use it too.

## 12. Open Questions

* What is the right digest size: 5, 7, or 10?
* Once a day or twice a day?
* Does the "go deeper" research become the most valuable part?
* What does it really cost per day at 150 reels? At 1,000?
* Do manual inbox items get rated higher than feed items? (If yes, that points toward the share to app product.)

## 13. Notes for Claude Code

* Build Phase 0 first and get the whole pipeline working end to end on manual URLs before touching browser automation.
* Keep modules separate: `ingest/`, `process/`, `score/`, `digest/`, `feedback/`, `storage/`.
* Never write code that stores or types my Instagram password, solves captchas, or bypasses login challenges. On any challenge, stop and notify.
* Make every limit (daily reel cap, budget, digest size, schedule) a config value, not a hardcoded number.
* Write a short README with setup steps and how to run each phase.
