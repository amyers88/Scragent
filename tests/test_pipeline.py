"""End-to-end Phase 0 test with a fake Anthropic client (no API key, no network)."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from scroll_agent.config import load_config
from scroll_agent.digest.build import build_digest, day_stats, digest_items
from scroll_agent.digest.web import create_app
from scroll_agent.ingest.manual import add_manual
from scroll_agent.pipeline import run
from scroll_agent.score.llm import LLM
from scroll_agent.score.scorer import ScoreResult
from scroll_agent.score.triage import TriageResult
from scroll_agent.storage.db import DB, today

ROOT = Path(__file__).resolve().parent.parent


class FakeMessages:
    def __init__(self, log):
        self.log = log

    def parse(self, **kw):
        self.log.append(kw)
        fmt = kw["output_format"]
        text = str(kw["messages"][0]["content"])
        if fmt is TriageResult:
            label = "slop" if "SLOP" in text else "possibly_valuable"
            out = TriageResult(label=label, reason="test")
        else:
            out = ScoreResult(score=8, headline="A useful thing", summary="It says X.",
                              why_matched="You like X.", next_step="Try X.",
                              is_opportunity=True)
        usage = SimpleNamespace(input_tokens=1000, output_tokens=200,
                                cache_read_input_tokens=0, cache_creation_input_tokens=0)
        return SimpleNamespace(model=kw["model"], usage=usage, stop_reason="end_turn",
                               parsed_output=out)


class FakeClient:
    def __init__(self):
        self.calls = []
        self.messages = FakeMessages(self.calls)
        self.beta = SimpleNamespace(messages=FakeMessages(self.calls))


@pytest.fixture
def env(tmp_path):
    raw = yaml.safe_load((ROOT / "config.yaml").read_text())
    raw["data_dir"] = str(tmp_path / "data")
    raw["process"]["transcription"]["enabled"] = False  # no model download in tests
    (tmp_path / "config.yaml").write_text(yaml.safe_dump(raw))
    shutil.copy(ROOT / "preferences.md", tmp_path / "preferences.md")
    cfg = load_config(tmp_path / "config.yaml")
    db = DB(cfg.db_path)
    client = FakeClient()
    return cfg, db, LLM(cfg, db, client=client), client, tmp_path


def make_video(path: Path) -> Path:
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc=duration=4:size=320x568:rate=15", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=4", "-shortest", str(path)], check=True)
    return path


def test_end_to_end(env):
    cfg, db, llm, client, tmp = env
    video = make_video(tmp / "clip.mp4")

    # manual file: skips triage, gets frames, scored
    rid, created = add_manual(db, cfg, file=str(video), caption="How I use #ai tools")
    assert created

    # feed reels: one slop (filtered), one valuable (scored)
    db.add_reel("https://www.instagram.com/reel/AAA", "feed", caption="SLOP lol", creator="x",
                media_path=str(video))
    db.add_reel("https://www.instagram.com/reel/BBB", "feed", caption="Pricing tactic",
                creator="y", media_path=str(video))
    assert db.add_reel("https://www.instagram.com/reel/BBB", "feed")[1] is False  # dedupe

    res = run(db, cfg, llm)
    assert res.failed == 0, db.q("SELECT error FROM reels")
    assert res.filtered == 1

    # manual item: no triage call; frames sent as images on the score call
    score_calls = [c for c in client.calls if c["output_format"] is ScoreResult]
    triage_calls = [c for c in client.calls if c["output_format"] is TriageResult]
    assert len(triage_calls) == 2 and len(score_calls) >= 2
    imgs = [b for b in score_calls[0]["messages"][0]["content"] if b["type"] == "image"]
    assert len(imgs) == cfg.get("process.frames_per_reel")
    assert all(c["model"] == "claude-haiku-5-5" for c in triage_calls)
    assert all(isinstance(c["messages"][0]["content"], str) for c in triage_calls)  # no images

    did = build_digest(db, cfg)
    items = digest_items(db, did)
    assert {i["reel_id"] for i in items} >= {rid}
    assert all(i["score"] >= cfg.get("digest.min_score") for i in items)

    stats = day_stats(db, today())
    assert stats["slop_pct"] == 50 and stats["cost"] > 0

    # web: page renders, opening is recorded, rating stored
    app = create_app(cfg, db).test_client()
    page = app.get(f"/digest/{today()}")
    assert page.status_code == 200 and b"A useful thing" in page.data
    assert db.one("SELECT opened_at FROM digests WHERE id = ?", (did,))["opened_at"]
    r = app.post("/rate", data={"reel_id": rid, "rating": "useful", "note": "nice",
                                "day": today()})
    assert r.status_code == 302
    assert db.one("SELECT rating, note FROM ratings")["note"] == "nice"
    r = app.post("/inbox", data={"url": "https://www.instagram.com/reel/CCC/?igsh=abc"})
    assert db.one("SELECT url FROM reels WHERE url LIKE '%CCC'")["url"].endswith("/reel/CCC")


def test_budget_stops_processing(env):
    cfg, db, llm, client, tmp = env
    cfg.raw["budget"]["daily_usd"] = 0.000001
    video = make_video(tmp / "clip.mp4")
    for i in range(3):
        db.add_reel(f"https://www.instagram.com/reel/{i}", "feed", caption="ok",
                    media_path=str(video))
    res = run(db, cfg, llm)
    assert res.budget_hit
    assert len(client.calls) == 1  # first call spends the budget, then we stop
    assert len(db.pending_reels()) >= 2


def test_feed_reel_uses_screenshots_when_no_download(env):
    cfg, db, llm, client, tmp = env
    cfg.raw["ingest"]["download_feed_media"] = False
    rid, _ = db.add_reel("https://www.instagram.com/reel/SHOTS", "feed", caption="Pricing tip")
    work = cfg.media_dir / f"{rid}_work"
    work.mkdir(parents=True)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x64",
                    "-frames:v", "1", str(work / "shot_0.jpg")], check=True)
    res = run(db, cfg, llm)
    assert res.processed == 1
    score_call = [c for c in client.calls if c["output_format"] is ScoreResult][0]
    assert sum(b["type"] == "image" for b in score_call["messages"][0]["content"]) == 1


def test_triage_before_download_skips_slop(env, monkeypatch):
    """Feed reels with a real caption are triaged first; slop is never downloaded."""
    from scroll_agent import pipeline
    from scroll_agent.ingest.download import Fetched

    cfg, db, llm, client, tmp = env
    video = make_video(tmp / "clip.mp4")
    fetched = []

    def fake_fetch(url, rid, cfg_):
        fetched.append(url)
        return Fetched(media_path=str(video), caption=None, creator=None)

    monkeypatch.setattr(pipeline.download, "fetch", fake_fetch)
    db.add_reel("https://www.instagram.com/reel/SLOP1", "feed",
                caption="SLOP thirst trap with a long enough caption", creator="a")
    db.add_reel("https://www.instagram.com/reel/GOOD1", "feed",
                caption="New AI tool that drafts commercial lease abstracts", creator="b")
    db.add_reel("https://www.instagram.com/reel/SHORT", "feed", caption="lol", creator="c")
    res = run(db, cfg, llm)
    assert res.failed == 0, db.q("SELECT error FROM reels")
    assert res.filtered == 1 and res.processed == 2
    # slop was never downloaded; the good one and the short-caption one were
    assert not any("SLOP1" in u for u in fetched)
    assert any("GOOD1" in u for u in fetched) and any("SHORT" in u for u in fetched)
    triage_calls = [c for c in client.calls if c["output_format"] is TriageResult]
    assert len(triage_calls) == 3                      # exactly one triage per reel
    early = [c for c in triage_calls if "not fetched yet" in c["messages"][0]["content"]]
    assert len(early) == 2                             # SHORT used the old order instead


def test_triage_before_download_can_be_turned_off(env, monkeypatch):
    from scroll_agent import pipeline
    from scroll_agent.ingest.download import Fetched

    cfg, db, llm, client, tmp = env
    cfg.raw["process"]["triage_before_download"] = False
    video = make_video(tmp / "clip.mp4")
    fetched = []
    monkeypatch.setattr(pipeline.download, "fetch", lambda url, rid, c: (
        fetched.append(url), Fetched(media_path=str(video)))[1])
    db.add_reel("https://www.instagram.com/reel/SLOP2", "feed",
                caption="SLOP thirst trap with a long enough caption", creator="a")
    res = run(db, cfg, llm)
    assert res.filtered == 1 and len(fetched) == 1     # downloaded first, then filtered
