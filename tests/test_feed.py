"""Phase 1 scroller tests against a fake Reels page (real Chromium, no Instagram, no network)."""
from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
import yaml

from scroll_agent.config import load_config
from scroll_agent.ingest import browser, feed
from scroll_agent.notify import is_halted, resume
from scroll_agent.storage.db import DB

ROOT = Path(__file__).resolve().parent.parent
CHROMIUM = os.environ.get("SCROLL_AGENT_TEST_CHROMIUM") or (
    "/opt/pw-browsers/chromium" if Path("/opt/pw-browsers/chromium").exists() else None)

pytest.importorskip("playwright")

FAKE_REELS = """<!doctype html><html><body style="margin:0">
<div id="feed" style="height:900px"></div>
<script>
const CODES = %(codes)s, CHALLENGE_AT = %(challenge_at)d, DIALOG_AT = %(dialog_at)d;
let i = 0;
function render() {
  if (i === CHALLENGE_AT) { location.href = '/challenge/abc/'; return; }
  history.replaceState({}, '', '/reels/' + CODES[i] + '/');
  document.getElementById('feed').innerHTML =
    '<div class="reel"><a href="/creator' + i + '/">creator' + i + '</a>' +
    '<video style="display:block;width:300px;height:500px;background:#c33"></video>' +
    '<span>Caption number ' + i + ' about #tools and #pricing for founders %(extra)s</span></div>' +
    (i === DIALOG_AT ? '<div role="dialog">We suspect automated behavior on your account</div>' : '');
}
document.addEventListener('keydown', e => {
  if (e.key === 'ArrowDown' && i < CODES.length - 1) { i++; render(); }
});
render();
</script></body></html>"""

CHALLENGE_PAGE = "<html><body><h1>Help us confirm it's you</h1></body></html>"


@pytest.fixture
def env(tmp_path, monkeypatch):
    raw = yaml.safe_load((ROOT / "config.yaml").read_text())
    raw["data_dir"] = str(tmp_path / "data")
    raw["ingest"].update({
        "browser_profile_dir": str(tmp_path / "profile"), "browser_executable": CHROMIUM,
        "headless": True, "dwell_seconds": [0.01, 0.02], "duplicate_dwell_seconds": [0, 0.01],
        "long_pause_chance": 0, "navigation_wait_ms": 50, "max_stuck_scrolls": 3,
        "download_feed_media": False,
    })
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(raw))
    cfg = load_config(tmp_path / "config.yaml")
    return cfg, DB(cfg.db_path), monkeypatch


def serve(monkeypatch, codes, challenge_at=-1, dialog_at=-1, logged_in=True, extra=""):
    real_launch = browser.launch

    def launch(p, cfg, **kw):
        ctx = real_launch(p, cfg, **kw)

        def handle(route):
            url = route.request.url
            body = CHALLENGE_PAGE if "/challenge" in url else FAKE_REELS % {
                "codes": codes, "challenge_at": challenge_at, "dialog_at": dialog_at,
                "extra": extra}
            route.fulfill(status=200, content_type="text/html", body=body)
        ctx.route("https://www.instagram.com/**", handle)
        return ctx

    monkeypatch.setattr(browser, "launch", launch)
    monkeypatch.setattr(browser, "is_logged_in", lambda ctx: logged_in)


def test_collects_with_cap_and_dedupe(env):
    cfg, db, mp = env
    cfg.raw["ingest"]["daily_reel_cap"] = 4
    db.add_reel("https://www.instagram.com/reel/CODE01", "feed")  # already seen
    serve(mp, [f"CODE0{i}" for i in range(9)])
    res = feed.scroll_feed(db, cfg, sleep=lambda s: None)
    assert not res.halted
    assert res.collected == 3                    # cap 4, minus the one already collected today
    assert res.seen == 4                         # CODE01 was shown but skipped
    rows = db.q("SELECT * FROM reels WHERE url LIKE '%CODE0%' ORDER BY id")
    assert [r["url"].rsplit("/", 1)[1] for r in rows] == ["CODE01", "CODE00", "CODE02", "CODE03"]
    r = rows[1]
    assert r["creator"] == "creator0" and "#tools" in r["caption"]
    assert "tools" in r["hashtags"]
    shots = list((cfg.media_dir / f"{r['id']}_work").glob("shot_*.jpg"))
    assert len(shots) == cfg.get("process.frames_per_reel")
    # cap already reached: a second run collects nothing and never opens a browser
    assert feed.scroll_feed(db, cfg, sleep=lambda s: None).collected == 0


def test_stops_on_challenge_page_and_stays_stopped(env):
    cfg, db, mp = env
    serve(mp, [f"CODE{i}X" for i in range(9)], challenge_at=2)
    res = feed.scroll_feed(db, cfg, sleep=lambda s: None)
    assert res.halted and "challenge" in res.stopped_reason
    assert res.collected == 2
    assert is_halted(cfg)
    assert list(cfg.data_dir.glob("challenge_*.png"))
    assert "stopped" in (cfg.data_dir / "alerts.log").read_text()
    again = feed.scroll_feed(db, cfg, sleep=lambda s: None)
    assert again.halted and again.collected == 0   # refuses until `resume`
    assert resume(cfg) and not is_halted(cfg)


def test_stops_on_warning_dialog(env):
    cfg, db, mp = env
    serve(mp, [f"CODE{i}Y" for i in range(9)], dialog_at=1)
    res = feed.scroll_feed(db, cfg, sleep=lambda s: None)
    assert res.halted and "automated" in res.stopped_reason
    assert res.collected == 1


def test_stops_when_stuck(env):
    cfg, db, mp = env
    serve(mp, ["ONLYONE1"])                        # feed never advances
    res = feed.scroll_feed(db, cfg, sleep=lambda s: None)
    assert not res.halted and "selectors" in res.stopped_reason
    assert res.collected == 1


def test_not_logged_in(env):
    cfg, db, mp = env
    serve(mp, ["CODEZZ1"], logged_in=False)
    res = feed.scroll_feed(db, cfg, sleep=lambda s: None)
    assert res.stopped_reason == "not logged in" and res.collected == 0
    assert not is_halted(cfg)


def test_caption_mentioning_captcha_does_not_stop(env):
    cfg, db, mp = env
    cfg.raw["ingest"]["daily_reel_cap"] = 2
    serve(mp, ["CAPT01", "CAPT02", "CAPT03"],
          extra="how I beat every captcha and suspicious activity check")
    # the warning words appear in a caption, not in a dialog: keep going
    res = feed.scroll_feed(db, cfg, sleep=lambda s: None)
    assert not res.halted and res.collected == 2
