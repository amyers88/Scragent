"""Persistent browser profile (PRD 7.1). You log in by hand once; the agent never sees,
stores, or types your password. The profile directory holds the session like any browser.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from ..config import Config
from . import selectors as S


def profile_dir(cfg: Config) -> Path:
    p = cfg.root / cfg.get("ingest.browser_profile_dir", "browser_profile")
    p.mkdir(parents=True, exist_ok=True)
    os.chmod(p, 0o700)
    return p


def launch(p, cfg: Config, *, headless: bool | None = None):
    """Open the persistent context. `p` is a sync_playwright() instance."""
    if headless is None:
        headless = bool(cfg.get("ingest.headless", False))
    kwargs = dict(
        user_data_dir=str(profile_dir(cfg)),
        headless=headless,
        viewport={"width": int(cfg.get("ingest.viewport_width", 1280)),
                  "height": int(cfg.get("ingest.viewport_height", 900))},
    )
    exe = cfg.get("ingest.browser_executable")
    if exe:
        kwargs["executable_path"] = str(Path(exe).expanduser())
    return p.chromium.launch_persistent_context(**kwargs)


def is_logged_in(ctx) -> bool:
    return any(c["name"] == S.LOGIN_COOKIE and S.COOKIE_DOMAIN in c["domain"]
               and c.get("value") for c in ctx.cookies())


def interactive_login(cfg: Config, timeout_minutes: float = 10) -> bool:
    """Open a visible browser on instagram.com and wait for YOU to log in."""
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        ctx = launch(p, cfg, headless=False)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if is_logged_in(ctx):
            print("Already logged in. Session is saved in", profile_dir(cfg))
            ctx.close()
            return True
        page.goto(S.HOME_URL)
        print("Log in to Instagram in the browser window (including any 2FA).\n"
              "This window closes by itself once you're in. Nothing you type is read or saved "
              "by the agent.")
        deadline = time.time() + timeout_minutes * 60
        ok = False
        while time.time() < deadline:
            try:
                if is_logged_in(ctx):
                    ok = True
                    break
                page.wait_for_timeout(2000)
            except Exception:  # window closed by the user
                break
        if ok:
            page.wait_for_timeout(3000)  # let IG finish writing the session
            print("Logged in. Session saved in", profile_dir(cfg))
        else:
            print("Didn't see a login. Run `python -m scroll_agent login` again.")
        try:
            ctx.close()
        except Exception:
            pass
        return ok


def export_cookies(ctx, path: Path) -> Path:
    """Write the session cookies in Netscape format so yt-dlp can fetch reel media.

    Only cookies, never a password. File is chmod 600 and lives in data/ (git-ignored).
    """
    lines = ["# Netscape HTTP Cookie File"]
    for c in ctx.cookies():
        if S.COOKIE_DOMAIN not in c["domain"]:
            continue
        domain = c["domain"]
        lines.append("\t".join([
            domain, "TRUE" if domain.startswith(".") else "FALSE", c.get("path", "/"),
            "TRUE" if c.get("secure") else "FALSE",
            str(int(c["expires"])) if c.get("expires", -1) > 0 else "0",
            c["name"], c["value"]]))
    path.write_text("\n".join(lines) + "\n")
    os.chmod(path, 0o600)
    return path
