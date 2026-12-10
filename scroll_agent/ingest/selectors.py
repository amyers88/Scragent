"""Everything that depends on Instagram's page structure lives here (PRD 10: fragile selectors).

When Instagram changes its markup, this is the only file that should need edits.
Run `python -m scroll_agent scroll --debug` to save a screenshot + HTML of each step.
"""
from __future__ import annotations

import re

HOME_URL = "https://www.instagram.com/"
REELS_URL = "https://www.instagram.com/reels/"
LOGIN_COOKIE = "sessionid"          # present only when logged in
COOKIE_DOMAIN = "instagram.com"

# The Reels tab updates the address bar as you move: /reels/<shortcode>/
REEL_URL_RE = re.compile(r"instagram\.com/(?:reels?|p)/([A-Za-z0-9_-]{5,})")


def canonical_reel_url(shortcode: str) -> str:
    return f"https://www.instagram.com/reel/{shortcode}"


# ---- Creator watchlist: a profile's Reels grid, newest first (pinned reels come first) ----
USERNAME_RE = re.compile(r"^[A-Za-z0-9._]{1,30}$")


def profile_reels_url(username: str) -> str:
    return f"https://www.instagram.com/{username}/reels/"


# Grid links look like /reel/<code>/ or /<username>/reel/<code>/ (also /p/ for posts).
GRID_LINK_RE = re.compile(r"/(?:reels?|p)/([A-Za-z0-9_-]{5,})/?$")
READ_PROFILE_GRID_JS = r"""
() => [...document.querySelectorAll('a[href]')].map(a => a.getAttribute('href'))
"""


# ---- Challenges / warnings: on ANY of these the agent stops (never bypasses) ----
CHALLENGE_URL_PARTS = (
    "/challenge", "/checkpoint", "/accounts/login", "/accounts/suspended",
    "/accounts/disabled", "/two_factor", "/auth_platform", "/accounts/onetap",
)
CHALLENGE_TEXT = (
    "suspicious activity", "unusual activity", "suspicious login", "confirm it's you",
    "confirm that it's you", "help us confirm", "we suspect automated", "automated behavior",
    "try again later", "we restrict certain activity", "temporarily blocked",
    "your account has been", "account suspended", "action blocked", "captcha",
    "verify your account", "enter the code", "security check", "log in to continue",
)
CHALLENGE_SELECTORS = (
    "iframe[src*='captcha']", "iframe[src*='recaptcha']", "iframe[src*='arkoselabs']",
    "input[name='password']",       # a login form appeared: session expired
)

# ---- Reading the reel currently on screen (best effort; yt-dlp fills gaps later) ----
# Runs in the page. Finds the <video> most centred in the viewport, mutes it if asked,
# then walks up the DOM to find the creator link and caption text near it.
READ_ACTIVE_REEL_JS = r"""
(mute) => {
  const vids = [...document.querySelectorAll('video')];
  if (!vids.length) return null;
  const mid = window.innerHeight / 2;
  const score = v => { const r = v.getBoundingClientRect();
    if (r.height === 0) return 1e9; return Math.abs((r.top + r.bottom) / 2 - mid); };
  const v = vids.sort((a, b) => score(a) - score(b))[0];
  if (mute) v.muted = true;
  let node = v, creator = null, caption = null;
  for (let i = 0; i < 12 && node; i++, node = node.parentElement) {
    if (!creator) {
      const a = [...node.querySelectorAll('a[href]')].find(a =>
        /^\/[A-Za-z0-9._]{1,30}\/(reels\/)?$/.test(a.getAttribute('href')) &&
        !/^\/(reels|explore|direct|accounts|stories)\//.test(a.getAttribute('href')));
      if (a) creator = a.getAttribute('href').split('/')[1];
    }
    if (!caption) {
      const spans = [...node.querySelectorAll('span, h1')]
        .map(s => s.innerText && s.innerText.trim()).filter(t => t && t.length > 15);
      if (spans.length) caption = spans.sort((a, b) => b.length - a.length)[0];
    }
    if (creator && caption) break;
  }
  const r = v.getBoundingClientRect();
  return { creator, caption, duration: v.duration || null,
           box: { x: r.x, y: r.y, width: r.width, height: r.height } };
}
"""

# How to move to the next reel. Tried in order; the first that changes the URL wins.
NEXT_REEL_KEYS = ("ArrowDown",)
WHEEL_DELTA_FRACTION = 0.9          # fallback: mouse wheel by 90% of viewport height

# Popups that block the feed. Escape closes them without clicking anything.
DISMISS_KEY = "Escape"
