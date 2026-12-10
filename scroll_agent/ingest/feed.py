"""Scroll the Reels tab at a human pace and collect reels (PRD 7.1).

Read only: the agent only scrolls, reads, and takes screenshots. It never clicks like,
follow, comment, share, or anything else. On any login challenge, captcha, or warning it
stops at once, writes the HALT flag, and notifies you. It never tries to get past one.
"""
from __future__ import annotations

import json
import logging
import random
import time
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

from ..config import Config
from ..notify import halt, is_halted, notify
from ..storage.db import DB, now_iso, today
from . import browser
from . import selectors as S
from .manual import extract_hashtags

log = logging.getLogger("scroll_agent")


@dataclass
class ScrollResult:
    collected: int = 0          # new reels saved
    seen: int = 0               # reels shown, including ones already in the db
    stopped_reason: str = ""    # why the loop ended
    halted: bool = False        # a challenge/warning was detected
    warnings: list[str] = field(default_factory=list)


def collected_today(db: DB) -> int:
    """New reels from the Reels tab today (watchlist reels have their own cap)."""
    return db.one("SELECT COUNT(*) n FROM reels WHERE source = 'feed' "
                  "AND COALESCE(via, 'feed') = 'feed' "
                  "AND substr(collected_at, 1, 10) = ?", (today(),))["n"]


def stop_for_challenge(page, cfg: Config, problem: str) -> str:
    """Screenshot, write the HALT flag and notify. Never touches the challenge itself."""
    shot = cfg.data_dir / f"challenge_{int(time.time())}.png"
    try:
        page.screenshot(path=str(shot))
    except Exception:
        pass
    halt(cfg, f"Instagram showed a {problem} at {page.url} (screenshot: {shot.name}).")
    return f"Instagram showed a {problem}"


def detect_challenge(page) -> str | None:
    """Return a description if Instagram is showing a challenge or warning, else None."""
    url = page.url.lower()
    for part in S.CHALLENGE_URL_PARTS:
        if part in url:
            return f"challenge page ({part})"
    for sel in S.CHALLENGE_SELECTORS:
        if page.locator(sel).count():
            return f"challenge element ({sel})"
    # Text checks look only at dialogs (and at the whole page if no reel is on screen),
    # so a caption that happens to say "captcha" does not stop the run.
    texts = [t.lower() for t in page.locator("[role='dialog'], [role='alertdialog']")
             .all_inner_texts()]
    if not page.locator("video").count():
        texts.append(page.locator("body").inner_text().lower())
    for t in texts:
        for phrase in S.CHALLENGE_TEXT:
            if phrase in t:
                return f'warning text: "{phrase}"'
    return None


def current_shortcode(page) -> str | None:
    m = S.REEL_URL_RE.search(page.url)
    return m.group(1) if m else None


def go_next(page, previous: str | None, wait_ms: int) -> None:
    """Move to the next reel: arrow key first, mouse wheel as fallback."""
    for key in S.NEXT_REEL_KEYS:
        page.keyboard.press(key)
        page.wait_for_timeout(wait_ms)
        if current_shortcode(page) != previous:
            return
    vh = page.viewport_size["height"] if page.viewport_size else 900
    page.mouse.wheel(0, vh * S.WHEEL_DELTA_FRACTION)
    page.wait_for_timeout(wait_ms)


def watch(page, cfg: Config, reel_id: int | None, dwell: float, box: dict | None,
          sleep: Callable[[float], None]) -> list[str]:
    """Stay on the reel for `dwell` seconds, grabbing a few screenshots of the video."""
    n = int(cfg.get("process.frames_per_reel", 4)) if reel_id else 0
    shots: list[str] = []
    out = cfg.media_dir / f"{reel_id}_work" if reel_id else None
    if out:
        out.mkdir(parents=True, exist_ok=True)
    step = dwell / (n + 1) if n else dwell
    for i in range(n):
        sleep(step)
        p = out / f"shot_{i}.jpg"
        try:
            clip = box if box and box["width"] > 50 and box["height"] > 50 else None
            page.screenshot(path=str(p), type="jpeg", quality=70, clip=clip)
            shots.append(str(p))
        except Exception as e:  # screenshot failures shouldn't stop scrolling
            log.debug("screenshot failed: %s", e)
    sleep(step if n else dwell)
    return shots


def scroll_feed(db: DB, cfg: Config, *, debug: bool = False,
                sleep: Callable[[float], None] = time.sleep,
                rng: random.Random | None = None) -> ScrollResult:
    from playwright.sync_api import sync_playwright

    rng = rng or random.Random()
    res = ScrollResult()
    reason = is_halted(cfg)
    if reason:
        res.halted, res.stopped_reason = True, f"halted earlier: {reason}"
        log.warning("Not scrolling: %s. Run `resume` once you've checked your account.", reason)
        return res
    cap = int(cfg.get("ingest.daily_reel_cap", 150))
    remaining = cap - collected_today(db)
    if remaining <= 0:
        res.stopped_reason = f"daily cap of {cap} already reached"
        return res

    dwell_lo, dwell_hi = cfg.get("ingest.dwell_seconds", [4, 18])
    dup_lo, dup_hi = cfg.get("ingest.duplicate_dwell_seconds", [2, 5])
    pause_p = float(cfg.get("ingest.long_pause_chance", 0.08))
    pause_lo, pause_hi = cfg.get("ingest.long_pause_seconds", [20, 60])
    max_views = int(remaining * float(cfg.get("ingest.max_views_per_new_reel", 3)))
    max_secs = float(cfg.get("ingest.max_session_minutes", 45)) * 60
    max_stuck = int(cfg.get("ingest.max_stuck_scrolls", 4))
    nav_wait = int(cfg.get("ingest.navigation_wait_ms", 1500))
    mute = bool(cfg.get("ingest.mute", True))
    debug_dir = cfg.data_dir / "debug" / date.today().isoformat()

    run_id = db.x("INSERT INTO runs (started_at) VALUES (?)", (now_iso(),))
    started = time.time()
    with sync_playwright() as p:
        ctx = browser.launch(p, cfg)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            if not browser.is_logged_in(ctx):
                res.stopped_reason = "not logged in"
                notify(cfg, "Scroll Agent needs you",
                       "Not logged in to Instagram. Run `python -m scroll_agent login`.")
                return res
            page.goto(S.REELS_URL, wait_until="domcontentloaded")
            page.wait_for_timeout(nav_wait * 2)
            page.keyboard.press(S.DISMISS_KEY)  # closes "turn on notifications" etc.

            last, stuck = None, 0
            while True:
                problem = detect_challenge(page)
                if problem:
                    res.halted = True
                    res.stopped_reason = stop_for_challenge(page, cfg, problem)
                    break
                if res.collected >= remaining:
                    res.stopped_reason = f"daily cap of {cap} reached"
                    break
                if res.seen >= max_views:
                    res.stopped_reason = "view limit reached (mostly reels already seen)"
                    break
                if time.time() - started > max_secs:
                    res.stopped_reason = "session time limit reached"
                    break

                code = current_shortcode(page)
                if code is None or code == last:
                    stuck += 1
                    if stuck >= max_stuck:
                        res.stopped_reason = ("could not advance to a new reel; selectors may "
                                              "need updating (see ingest/selectors.py)")
                        res.warnings.append(res.stopped_reason)
                        notify(cfg, "Scroll Agent warning", res.stopped_reason)
                        break
                    go_next(page, last, nav_wait)
                    continue
                stuck, last = 0, code
                res.seen += 1

                info = page.evaluate(S.READ_ACTIVE_REEL_JS, mute) or {}
                if debug:
                    debug_dir.mkdir(parents=True, exist_ok=True)
                    page.screenshot(path=str(debug_dir / f"{res.seen:03d}_{code}.png"))
                    (debug_dir / f"{res.seen:03d}_{code}.json").write_text(json.dumps(info))
                caption = info.get("caption")
                rid, created = db.add_reel(S.canonical_reel_url(code), "feed",
                                           caption=caption, creator=info.get("creator"),
                                           hashtags=extract_hashtags(caption), via="feed")
                if created:
                    res.collected += 1
                    dwell = rng.uniform(dwell_lo, dwell_hi)
                    duration = info.get("duration")
                    if duration and duration > 0:  # a real viewer rarely outlasts the clip twice
                        dwell = min(dwell, max(dwell_lo, duration * 1.5))
                    watch(page, cfg, rid, dwell, info.get("box"), sleep)
                    log.info("collected #%s %s (@%s) dwell %.1fs [%d/%d]", rid, code,
                             info.get("creator"), dwell, res.collected, remaining)
                else:
                    watch(page, cfg, None, rng.uniform(dup_lo, dup_hi), None, sleep)
                if rng.random() < pause_p:
                    sleep(rng.uniform(pause_lo, pause_hi))
                go_next(page, last, nav_wait)

            if cfg.get("ingest.download_feed_media", True) and not res.halted:
                browser.export_cookies(ctx, cookies_path(cfg))
        finally:
            ctx.close()
            db.x("UPDATE runs SET ended_at = ?, reels_scanned = ?, warnings = ? WHERE id = ?",
                 (now_iso(), res.seen, json.dumps(res.warnings + (
                     [res.stopped_reason] if res.halted else [])), run_id))
    log.info("scroll done: %d new, %d seen, stopped: %s", res.collected, res.seen,
             res.stopped_reason)
    return res


def cookies_path(cfg: Config) -> Path:
    return cfg.data_dir / "ig_cookies.txt"
