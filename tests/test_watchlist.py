"""Creator watchlist tests against fake profile + reel pages (real Chromium, no Instagram)."""
from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
import yaml

from scroll_agent.config import load_config
from scroll_agent.ingest import browser, feed, watchlist as wl
from scroll_agent.notify import is_halted
from scroll_agent.storage.db import DB

ROOT = Path(__file__).resolve().parent.parent
CHROMIUM = os.environ.get("SCROLL_AGENT_TEST_CHROMIUM") or (
    "/opt/pw-browsers/chromium" if Path("/opt/pw-browsers/chromium").exists() else None)

pytest.importorskip("playwright")

PROFILE = """<!doctype html><html><body>
<a href="/reels/">Reels</a><a href="/explore/">Explore</a><a href="/%(user)s/">%(user)s</a>
%(links)s
</body></html>"""

REEL = """<!doctype html><html><body>
<div class="reel"><a href="/%(user)s/">%(user)s</a>
<video style="display:block;width:300px;height:500px;background:#36c"></video>
<span>%(user)s explains a new AI tool for commercial real estate leasing (%(code)s)</span></div>
</body></html>"""

CHALLENGE = "<html><body><h1>Help us confirm it's you</h1></body></html>"


@pytest.fixture
def env(tmp_path):
    raw = yaml.safe_load((ROOT / "config.yaml").read_text())
    raw["data_dir"] = str(tmp_path / "data")
    raw["ingest"].update({
        "browser_profile_dir": str(tmp_path / "profile"), "browser_executable": CHROMIUM,
        "headless": True, "dwell_seconds": [0.01, 0.02], "navigation_wait_ms": 50,
        "download_feed_media": False, "watchlist_reels_per_creator": 2,
        "watchlist_daily_cap": 30, "watchlist_pause_seconds": [0, 0],
    })
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(raw))
    cfg = load_config(tmp_path / "config.yaml")
    return cfg, DB(cfg.db_path)


def serve(monkeypatch, grids: dict[str, list[str]], challenge_user: str | None = None,
          logged_in: bool = True):
    """grids: username -> shortcodes on their Reels grid (newest first)."""
    owner = {c: u for u, codes in grids.items() for c in codes}
    real_launch = browser.launch

    def launch(p, cfg, **kw):
        ctx = real_launch(p, cfg, **kw)

        def handle(route):
            path = re.sub(r"^https://www\.instagram\.com", "", route.request.url)
            m_prof = re.match(r"^/([a-z0-9._]+)/reels/$", path)
            m_reel = re.match(r"^/reel/([A-Za-z0-9_-]+)/?$", path)
            if "/challenge" in path:
                body = CHALLENGE
            elif m_prof and m_prof.group(1) == challenge_user:
                route.fulfill(status=302, headers={"Location": "/challenge/xyz/"})
                return
            elif m_prof:
                user = m_prof.group(1)
                links = "".join(f'<a href="/{user}/reel/{c}/">r</a>'
                                for c in grids.get(user, []))
                body = PROFILE % {"user": user, "links": links}
            elif m_reel:
                code = m_reel.group(1)
                body = REEL % {"user": owner.get(code, "someone"), "code": code}
            else:
                body = "<html><body>home</body></html>"
            route.fulfill(status=200, content_type="text/html", body=body)
        ctx.route("https://www.instagram.com/**", handle)
        return ctx

    monkeypatch.setattr(browser, "launch", launch)
    monkeypatch.setattr(browser, "is_logged_in", lambda ctx: logged_in)


def test_list_file_add_remove(env):
    cfg, db = env
    assert wl.add_creators(cfg, ["@CREBroker", "https://www.instagram.com/ai.tools/?hl=en",
                                 "crebroker"]) == ["crebroker", "ai.tools"]
    assert wl.add_creators(cfg, ["crebroker"]) == []
    assert wl.load_watchlist(cfg) == ["crebroker", "ai.tools"]
    assert wl.remove_creators(cfg, ["@crebroker"]) == ["crebroker"]
    assert wl.load_watchlist(cfg) == ["ai.tools"]
    with pytest.raises(ValueError):
        wl.clean_username("not a name!")


def test_collects_newest_per_creator_and_dedupes(env, monkeypatch):
    cfg, db = env
    wl.add_creators(cfg, ["alpha", "beta", "ghost"])
    db.add_reel("https://www.instagram.com/reel/ALPHA1", "feed", via="watchlist")  # had it
    serve(monkeypatch, {"alpha": ["ALPHA1", "ALPHA2", "ALPHA3", "ALPHA4"],
                        "beta": ["BETA01", "BETA02", "BETA03"], "ghost": []})
    res = wl.check_watchlist(db, cfg, sleep=lambda s: None)
    assert not res.halted and res.creators_checked == 3
    urls = {r["url"].rsplit("/", 1)[1] for r in db.q("SELECT url FROM reels")}
    # 2 newest NEW reels per creator: alpha skips ALPHA1 (already had it)
    assert urls == {"ALPHA1", "ALPHA2", "ALPHA3", "BETA01", "BETA02"}
    assert res.collected == 4
    row = db.one("SELECT * FROM reels WHERE url LIKE '%BETA01'")
    assert row["via"] == "watchlist" and row["source"] == "feed"
    assert row["creator"] == "beta" and "commercial real estate" in row["caption"]
    shots = list((cfg.media_dir / f"{row['id']}_work").glob("shot_*.jpg"))
    assert len(shots) == cfg.get("process.frames_per_reel")
    assert any("ghost" in w for w in res.warnings)
    # watchlist reels don't use up the Reels feed's daily cap
    assert feed.collected_today(db) == 0
    # a second run finds nothing new and doesn't re-open known reels
    again = wl.check_watchlist(db, cfg, sleep=lambda s: None)
    assert again.collected == 2 and {r["url"].rsplit("/", 1)[1] for r in db.q(
        "SELECT url FROM reels")} >= {"ALPHA4", "BETA03"}


def test_daily_cap(env, monkeypatch):
    cfg, db = env
    cfg.raw["ingest"]["watchlist_daily_cap"] = 3
    wl.add_creators(cfg, ["alpha", "beta"])
    serve(monkeypatch, {"alpha": ["ALPHA1", "ALPHA2"], "beta": ["BETA01", "BETA02"]})
    res = wl.check_watchlist(db, cfg, sleep=lambda s: None)
    assert res.collected == 3 and "cap" in res.stopped_reason
    assert wl.check_watchlist(db, cfg, sleep=lambda s: None).collected == 0


def test_stops_on_challenge(env, monkeypatch):
    cfg, db = env
    wl.add_creators(cfg, ["trap"])
    serve(monkeypatch, {"trap": ["TRAP01"]}, challenge_user="trap")
    res = wl.check_watchlist(db, cfg, sleep=lambda s: None)
    assert res.halted and "challenge" in res.stopped_reason
    assert res.collected == 0 and is_halted(cfg)
    assert list(cfg.data_dir.glob("challenge_*.png"))
    assert wl.check_watchlist(db, cfg, sleep=lambda s: None).halted   # stays stopped


def test_empty_list_and_not_logged_in(env, monkeypatch):
    cfg, db = env
    assert "empty" in wl.check_watchlist(db, cfg).stopped_reason
    wl.add_creators(cfg, ["alpha"])
    serve(monkeypatch, {"alpha": ["ALPHA1"]}, logged_in=False)
    res = wl.check_watchlist(db, cfg, sleep=lambda s: None)
    assert res.stopped_reason == "not logged in" and res.collected == 0
