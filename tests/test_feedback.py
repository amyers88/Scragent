"""Phase 2: go-deeper briefs, profile updates, stats. Fake Claude client, no network."""
from __future__ import annotations

import json
import shutil
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as NS

import pytest
import yaml

from scroll_agent.config import load_config
from scroll_agent.digest.build import build_digest
from scroll_agent.digest.stats import compute
from scroll_agent.digest.web import create_app
from scroll_agent.feedback import profile as profile_mod
from scroll_agent.feedback.profile import ProfileUpdate, is_due, update_profile
from scroll_agent.feedback.ratings import rate, record_action, set_screen_time
from scroll_agent.feedback.research import _echo, process_briefs
from scroll_agent.score.llm import LLM
from scroll_agent.storage.db import DB, today

ROOT = Path(__file__).resolve().parent.parent


def usage(searches=0):
    return NS(input_tokens=2000, output_tokens=500, cache_read_input_tokens=0,
              cache_creation_input_tokens=0, server_tool_use=NS(web_search_requests=searches))


class FakeBeta:
    """Research: first response pauses mid-search, second finishes with a cited brief."""
    def __init__(self, brief_text="## What it is\nA tool. <script>alert(1)</script>"):
        self.calls, self.brief_text = [], brief_text

    def create(self, **kw):
        self.calls.append(kw)
        if len(self.calls) == 1:
            return NS(model=kw["model"], usage=usage(2), stop_reason="pause_turn",
                      container=NS(id="cont_1"), content=[
                          NS(type="text", text="Let me look this up.", citations=None),
                          NS(type="server_tool_use", id="srv_1", name="web_search", input={}),
                          NS(type="web_search_tool_result", tool_use_id="srv_1", content=[
                              NS(type="web_search_result", url="https://a.example", title="A")]),
                      ])
        return NS(model=kw["model"], usage=usage(1), stop_reason="end_turn", container=None,
                  content=[
                      NS(type="server_tool_use", id="srv_2", name="web_search", input={}),
                      NS(type="web_search_tool_result", tool_use_id="srv_2", content=[
                          NS(type="web_search_result", url="https://b.example", title="B")]),
                      NS(type="text", text=self.brief_text, citations=[
                          NS(type="web_search_result_location", url="https://b.example",
                             title="B", cited_text="x")]),
                  ])


class FakeMessages:
    def __init__(self):
        self.calls = []

    def parse(self, **kw):
        self.calls.append(kw)
        out = ProfileUpdate(updated_profile="# My preference profile\n- More pricing tactics\n",
                            changes=["Added pricing tactics (3 useful ratings)"])
        return NS(model=kw["model"], usage=usage(), stop_reason="end_turn", parsed_output=out)


@pytest.fixture
def env(tmp_path):
    raw = yaml.safe_load((ROOT / "config.yaml").read_text())
    raw["data_dir"] = str(tmp_path / "data")
    raw["feedback"]["research_on_click"] = False
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(raw))
    shutil.copy(ROOT / "preferences.md", tmp_path / "preferences.md")
    cfg = load_config(tmp_path / "config.yaml")
    db = DB(cfg.db_path)
    beta, msgs = FakeBeta(), FakeMessages()
    beta.parse = msgs.parse        # Sonnet structured calls go through the beta endpoint
    client = NS(beta=NS(messages=beta), messages=msgs)
    return cfg, db, LLM(cfg, db, client=client), client


def scored_reel(db, n, source="feed", score=8):
    rid, _ = db.add_reel(f"https://www.instagram.com/reel/R{n}", source, caption=f"cap {n}")
    db.upsert_analysis(rid, headline=f"Headline {n}", summary="sum", score=score,
                       triage_label="possibly_valuable" if source == "feed" else "manual",
                       why_matched="w", next_step="n", is_opportunity=0)
    db.update_reel(rid, status="processed")
    return rid


def test_go_deeper_brief(env):
    cfg, db, llm, client = env
    rid = scored_reel(db, 1)
    rate(db, rid, "go_deeper", "is this legit?")
    rate(db, rid, "go_deeper")                          # second click doesn't double-queue
    assert db.one("SELECT COUNT(*) n FROM briefs")["n"] == 1

    assert process_briefs(db, cfg, llm) == {"done": 1, "failed": 0, "busy": False}
    b = db.one("SELECT * FROM briefs WHERE reel_id = ?", (rid,))
    assert b["status"] == "done" and b["brief"].startswith("## What it is")
    assert "Let me look this up" not in b["brief"]      # only text after the last search
    assert [s["url"] for s in json.loads(b["sources"])] == ["https://b.example",
                                                           "https://a.example"]
    assert b["searches"] == 3
    # cost includes 3 searches at $10/1000 on top of tokens
    tokens = 2 * (2000 * 2.00 + 500 * 10.00) / 1e6
    assert b["cost"] == pytest.approx(tokens + 0.03)

    calls = client.beta.messages.calls
    assert len(calls) == 2
    assert "is this legit?" in calls[0]["messages"][0]["content"]
    assert calls[0]["tools"][0]["type"] == "web_search_20260318"
    assert calls[0]["fallbacks"] == "default"
    assert calls[1]["container"] == "cont_1"           # resumed in the same container
    assert calls[1]["messages"][-1]["role"] == "assistant"

    # page escapes HTML that came from the web
    page = create_app(cfg, db).test_client().get(f"/brief/{rid}")
    assert page.status_code == 200
    assert b"<script>" not in page.data and b"&lt;script&gt;" in page.data
    assert b"<h2>What it is</h2>" in page.data


def test_brief_budget_keeps_it_queued(env):
    cfg, db, llm, client = env
    cfg.raw["budget"]["daily_usd"] = 0
    rid = scored_reel(db, 2)
    rate(db, rid, "go_deeper")
    process_briefs(db, cfg, llm)
    assert db.one("SELECT status FROM briefs")["status"] == "queued"
    assert client.beta.messages.calls == []


def test_echo_drops_pre_fallback_blocks():
    content = [NS(type="thinking"), NS(type="server_tool_use", id="s1"),
               NS(type="text", text="a"), NS(type="fallback"),
               NS(type="thinking"), NS(type="server_tool_use", id="s2")]
    kept = [b.type for b in _echo(content)]
    assert kept == ["text", "fallback", "thinking", "server_tool_use"]
    plain = [NS(type="thinking"), NS(type="text")]
    assert _echo(plain) == plain


def test_profile_update(env):
    cfg, db, llm, client = env
    ids = [scored_reel(db, i) for i in range(5)]
    for i in ids[:4]:
        rate(db, i, "useful", "more like this" if i == ids[0] else None)
    assert not is_due(db, cfg)                          # 4 < profile_min_ratings (5)
    rate(db, ids[4], "not_useful")
    record_action(db, ids[0])
    assert is_due(db, cfg)

    original = cfg.preferences_path.read_text()
    up = update_profile(db, llm, cfg)
    assert up["applied"] and up["ratings_used"] == 5
    assert "pricing tactics" in cfg.preferences_path.read_text()
    assert Path(up["backup"]).read_text() == original
    prompt = client.messages.calls[0]["messages"][0]["content"]
    assert "ACTED ON" in prompt and "more like this" in prompt and "not_useful" in prompt
    assert not is_due(db, cfg)                          # just ran

    # propose mode leaves preferences.md alone
    rate(db, ids[1], "not_useful")
    before = cfg.preferences_path.read_text()
    up = update_profile(db, llm, cfg, apply=False)
    assert up["ratings_used"] == 1                      # only the new rating
    assert cfg.preferences_path.read_text() == before
    assert (cfg.root / "preferences.proposed.md").exists()


def test_stats(env, monkeypatch):
    cfg, db, llm, client = env
    start = date.today() - timedelta(days=9)            # day 10 of 21
    cfg.raw["test"]["start_date"] = start.isoformat()
    cfg.raw["test"]["baseline_screen_time_minutes"] = 90
    n = 0
    for d in range(10):
        day = (start + timedelta(days=d)).isoformat()
        did = db.x("INSERT INTO digests (date, opened_at) VALUES (?, ?)",
                   (day, f"{day}T08:00:00" if d != 3 else None))
        for k in range(2):
            n += 1
            rid = scored_reel(db, n, source="manual" if k == 0 else "feed")
            db.x("INSERT INTO digest_items VALUES (?, ?, ?)", (did, rid, k + 1))
            # week 1: mostly not useful; week 2: all useful
            good = d >= 7 or (k == 0 and d % 3 == 0)
            db.x("INSERT INTO ratings (reel_id, rating, rated_at) VALUES (?, ?, ?)",
                 (rid, "useful" if good else "not_useful", f"{day}T09:00:00"))
        set_screen_time(db, day, 60)
    db.x("INSERT INTO actions (reel_id, acted_at) VALUES (1, ?)", (f"{start}T10:00:00",))

    s = compute(db, cfg)
    c = {x["name"]: x for x in s["criteria"]}
    assert s["elapsed"] == 10
    assert c["Digest opened"]["value"].startswith("9 of 10")
    assert c["Digest opened"]["status"] == "in progress"
    assert c["Items rated"]["status"] == "pass"         # 100%
    assert c["Real actions"]["value"] == "wk1: 1 / wk2: 0"
    assert c["Real actions"]["status"] == "in progress"
    assert c["Useful rate trend"]["status"] == "trending up"
    assert c["Instagram screen time"]["status"] == "down"
    assert c["Running cost"]["status"] == "pass"
    assert s["extras"]["useful_pct_manual"] > s["extras"]["useful_pct_feed"]

    page = create_app(cfg, db).test_client().get("/stats")
    assert page.status_code == 200 and b"trending up" in page.data


def test_web_act_and_screentime(env):
    cfg, db, llm, client = env
    rid = scored_reel(db, 99)
    build_digest(db, cfg)
    app = create_app(cfg, db).test_client()
    assert app.post("/act", data={"reel_id": rid, "day": today()}).status_code == 302
    assert db.one("SELECT COUNT(*) n FROM actions")["n"] == 1
    assert b"Acted on it" in app.get(f"/digest/{today()}").data
    app.post("/screentime", data={"date": today(), "minutes": "45"})
    assert db.one("SELECT minutes FROM screen_time")["minutes"] == 45
    r = app.post("/screentime", data={"date": "nope", "minutes": "45"})
    assert r.status_code == 302 and "Not+saved" in r.headers["Location"]
