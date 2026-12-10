"""Creator watchlist: check the newest reels of creators you picked.

Works from day one, without waiting for the Reels feed to learn your taste. Same rules as
the feed scroller: read only (it opens pages, reads, takes screenshots, never clicks),
human pacing, and it stops at once on any challenge or warning.

The list lives in a plain text file (`ingest.watchlist_file`, default watchlist.txt):
one username per line, `#` starts a comment.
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
from ..notify import is_halted, notify
from ..storage.db import DB, now_iso, today
from . import browser
from . import selectors as S
from .feed import cookies_path, detect_challenge, stop_for_challenge, watch
from .manual import extract_hashtags

log = logging.getLogger("scroll_agent")


@dataclass
class WatchlistResult:
    collected: int = 0          # new reels saved
    creators_checked: int = 0
    stopped_reason: str = ""
    halted: bool = False
    warnings: list[str] = field(default_factory=list)


# ---- the list file ---------------------------------------------------------

def watchlist_path(cfg: Config) -> Path:
    return cfg.root / cfg.get("ingest.watchlist_file", "watchlist.txt")


def clean_username(name: str) -> str:
    """Accept '@name', 'name' or a profile URL; return the bare username."""
    name = name.strip().split("?", 1)[0].rstrip("/")
    if "instagram.com/" in name:
        name = name.split("instagram.com/", 1)[1].split("/", 1)[0]
    name = name.lstrip("@").lower()
    if not S.USERNAME_RE.match(name):
        raise ValueError(f"Not an Instagram username: {name!r}")
    return name


def load_watchlist(cfg: Config) -> list[str]:
    p = watchlist_path(cfg)
    if not p.exists():
        return []
    names: list[str] = []
    for line in p.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if not line:
            continue
        try:
            name = clean_username(line)
        except ValueError:
            log.warning("watchlist: skipping %r (not a username)", line)
            continue
        if name not in names:
            names.append(name)
    return names


def add_creators(cfg: Config, names: list[str]) -> list[str]:
    """Append usernames to the list file. Returns the ones actually added."""
    current = load_watchlist(cfg)
    added = [n for n in dict.fromkeys(clean_username(x) for x in names) if n not in current]
    if added:
        p = watchlist_path(cfg)
        text = p.read_text() if p.exists() else ""
        if text and not text.endswith("\n"):
            text += "\n"
        p.write_text(text + "".join(f"{n}\n" for n in added))
    return added


def remove_creators(cfg: Config, names: list[str]) -> list[str]:
    """Delete usernames from the list file, keeping comments. Returns the ones removed."""
    p = watchlist_path(cfg)
    if not p.exists():
        return []
    drop = {clean_username(x) for x in names}
    kept, removed = [], []
    for line in p.read_text().splitlines():
        bare = line.split("#", 1)[0].strip()
        try:
            name = clean_username(bare) if bare else None
        except ValueError:
            name = None
        if name in drop:
            removed.append(name)
        else:
            kept.append(line)
    p.write_text("\n".join(kept) + ("\n" if kept else ""))
    return removed


# ---- checking creators -----------------------------------------------------

def collected_today(db: DB) -> int:
    return db.one("SELECT COUNT(*) n FROM reels WHERE via = 'watchlist' "
                  "AND substr(collected_at, 1, 10) = ?", (today(),))["n"]


def grid_shortcodes(page) -> list[str]:
    """Reel shortcodes on a profile's Reels grid, in page order, without duplicates."""
    codes: list[str] = []
    for href in page.evaluate(S.READ_PROFILE_GRID_JS) or []:
        m = S.GRID_LINK_RE.search(href or "")
        if m and m.group(1) not in codes:
            codes.append(m.group(1))
    return codes


def check_watchlist(db: DB, cfg: Config, *, debug: bool = False,
                    sleep: Callable[[float], None] = time.sleep,
                    rng: random.Random | None = None) -> WatchlistResult:
    from playwright.sync_api import sync_playwright

    rng = rng or random.Random()
    res = WatchlistResult()
    creators = load_watchlist(cfg)
    if not creators:
        res.stopped_reason = f"watchlist is empty ({watchlist_path(cfg).name})"
        return res
    reason = is_halted(cfg)
    if reason:
        res.halted, res.stopped_reason = True, f"halted earlier: {reason}"
        log.warning("Not checking creators: %s. Run `resume` once you've checked your "
                    "account.", reason)
        return res
    cap = int(cfg.get("ingest.watchlist_daily_cap", 30))
    remaining = cap - collected_today(db)
    if remaining <= 0:
        res.stopped_reason = f"watchlist daily cap of {cap} already reached"
        return res

    per_creator = int(cfg.get("ingest.watchlist_reels_per_creator", 3))
    dwell_lo, dwell_hi = cfg.get("ingest.dwell_seconds", [4, 18])
    gap_lo, gap_hi = cfg.get("ingest.watchlist_pause_seconds", [3, 10])
    max_secs = float(cfg.get("ingest.max_session_minutes", 45)) * 60
    nav_wait = int(cfg.get("ingest.navigation_wait_ms", 1500))
    mute = bool(cfg.get("ingest.mute", True))
    debug_dir = cfg.data_dir / "debug" / date.today().isoformat() / "watchlist"

    rng.shuffle(creators)  # a different order every day
    run_id = db.x("INSERT INTO runs (started_at) VALUES (?)", (now_iso(),))
    started = time.time()
    seen = 0

    def open_page(page, url: str) -> bool:
        """Go to `url`; on a challenge, stop everything. Returns False if halted."""
        page.goto(url, wait_until="domcontentloaded")
        page.wait_for_timeout(nav_wait)
        page.keyboard.press(S.DISMISS_KEY)
        problem = detect_challenge(page)
        if problem:
            res.halted = True
            res.stopped_reason = stop_for_challenge(page, cfg, problem)
            return False
        return True

    with sync_playwright() as p:
        ctx = browser.launch(p, cfg)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            if not browser.is_logged_in(ctx):
                res.stopped_reason = "not logged in"
                notify(cfg, "Scroll Agent needs you",
                       "Not logged in to Instagram. Run `python -m scroll_agent login`.")
                return res
            for n, user in enumerate(creators):
                if res.collected >= remaining:
                    res.stopped_reason = f"watchlist daily cap of {cap} reached"
                    break
                if time.time() - started > max_secs:
                    res.stopped_reason = "session time limit reached"
                    break
                if n:
                    sleep(rng.uniform(gap_lo, gap_hi))
                if not open_page(page, S.profile_reels_url(user)):
                    break
                res.creators_checked += 1
                codes = grid_shortcodes(page)
                if not codes:
                    msg = f"@{user}: no reels found (private, renamed, or no reels)"
                    res.warnings.append(msg)
                    log.warning("watchlist %s", msg)
                    continue
                # Up to 3 pinned reels sit at the top of the grid; after the first day they
                # are already collected, so look a little further for the newest ones.
                new = [c for c in codes[:per_creator + 3]
                       if not db.has_reel(S.canonical_reel_url(c))][:per_creator]
                for code in new:
                    if res.collected >= remaining:
                        break
                    if not open_page(page, S.canonical_reel_url(code)):
                        break
                    seen += 1
                    info = page.evaluate(S.READ_ACTIVE_REEL_JS, mute) or {}
                    if debug:
                        debug_dir.mkdir(parents=True, exist_ok=True)
                        stem = debug_dir / f"{seen:03d}_{user}_{code}"
                        page.screenshot(path=f"{stem}.png")
                        Path(f"{stem}.json").write_text(json.dumps(info))
                    caption = info.get("caption")
                    rid, created = db.add_reel(
                        S.canonical_reel_url(code), "feed", caption=caption,
                        creator=info.get("creator") or user,
                        hashtags=extract_hashtags(caption), via="watchlist")
                    if not created:
                        continue
                    res.collected += 1
                    dwell = rng.uniform(dwell_lo, dwell_hi)
                    duration = info.get("duration")
                    if duration and duration > 0:
                        dwell = min(dwell, max(dwell_lo, duration * 1.5))
                    watch(page, cfg, rid, dwell, info.get("box"), sleep)
                    log.info("watchlist: collected #%s %s (@%s) dwell %.1fs [%d/%d]", rid,
                             code, user, dwell, res.collected, remaining)
                if res.halted:
                    break
            else:
                res.stopped_reason = (f"watchlist daily cap of {cap} reached"
                                      if res.collected >= remaining else "all creators checked")

            if cfg.get("ingest.download_feed_media", True) and not res.halted:
                browser.export_cookies(ctx, cookies_path(cfg))
        finally:
            ctx.close()
            db.x("UPDATE runs SET ended_at = ?, reels_scanned = ?, warnings = ? WHERE id = ?",
                 (now_iso(), seen, json.dumps(res.warnings + (
                     [res.stopped_reason] if res.halted else [])), run_id))
    log.info("watchlist done: %d new from %d creators, stopped: %s", res.collected,
             res.creators_checked, res.stopped_reason)
    return res
