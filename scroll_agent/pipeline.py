"""Process every pending reel: fetch -> understand -> triage -> score."""
from __future__ import annotations

import json
import logging
import random
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config
from .ingest import download
from .ingest.manual import extract_hashtags
from .notify import notify
from .process import media
from .score import scorer, triage
from .score.llm import LLM, BudgetExceeded, LLMError
from .storage.db import DB, now_iso

log = logging.getLogger("scroll_agent")


@dataclass
class RunResult:
    processed: int = 0
    filtered: int = 0
    failed: int = 0
    budget_hit: bool = False
    warnings: list[str] = field(default_factory=list)


# yt-dlp errors that mean Instagram is pushing back: stop downloading for this run.
PUSHBACK_SIGNS = ("login required", "rate-limit", "rate limit", "checkpoint", "challenge",
                  "429", "401", "please wait a few minutes")


def process_reel(db: DB, cfg: Config, llm: LLM, reel, state: dict | None = None) -> str:
    """Process one reel. Returns its new status. `state` carries per-run flags."""
    state = state if state is not None else {}
    rid = reel["id"]
    caption, creator, media_path = reel["caption"], reel["creator"], reel["media_path"]
    is_feed = reel["source"] == "feed"

    # 1. Media (download if we only have a URL)
    want_download = (not media_path and reel["url"].startswith("http")
                     and not state.get("downloads_off")
                     and (not is_feed or cfg.get("ingest.download_feed_media", True)))

    # 0. Caption-first triage: when a feed reel would be downloaded and its caption says
    # enough, triage on creator + caption first and skip the download for slop. Saves
    # requests to Instagram and local transcription time. Short or missing captions fall
    # back to the old order (download, transcribe, then triage with the transcript).
    triaged = False
    min_chars = int(cfg.get("process.early_triage_min_caption_chars", 20))
    if (want_download and reel["source"] != "manual"
            and cfg.get("process.triage_before_download", True)
            and len((caption or "").strip()) >= min_chars):
        t = triage.triage(llm, cfg, rid, caption, creator, None)
        db.upsert_analysis(rid, triage_label=t.label, triage_reason=t.reason)
        if t.label != "possibly_valuable":
            return "filtered"
        triaged = True

    if want_download:
        if is_feed and state.get("downloaded_any"):
            lo, hi = cfg.get("ingest.download_delay_seconds", [2, 6])
            state.get("sleep", time.sleep)(random.uniform(lo, hi))
        try:
            got = download.fetch(reel["url"], rid, cfg)
            state["downloaded_any"] = True
            media_path = got.media_path
            caption = caption or got.caption
            creator = creator or got.creator
            tags = sorted(set(extract_hashtags(caption)) | set(got.hashtags))
            db.update_reel(rid, media_path=media_path, caption=caption, creator=creator,
                           hashtags=json.dumps(tags))
        except Exception as e:  # yt-dlp raises many types
            if any(sign in str(e).lower() for sign in PUSHBACK_SIGNS):
                state["downloads_off"] = True
                msg = (f"Instagram refused a media download ({str(e)[:120]}). Downloads are "
                       "off for the rest of this run; reels continue on caption + screenshots.")
                state.setdefault("warnings", []).append(msg)
                notify(cfg, "Scroll Agent warning", msg)
            log.warning("reel %s: download failed, continuing without video: %s", rid, e)

    # 2. Understand (local, free)
    transcript, frames = "", []
    if media_path and Path(media_path).exists():
        transcript, frames = media.understand(media_path, rid, cfg)
    if not frames:  # screenshots taken by the feed scroller while "watching"
        frames = sorted(str(p) for p in (cfg.media_dir / f"{rid}_work").glob("shot_*.jpg"))
    if not (caption or transcript or frames):
        raise RuntimeError("nothing to analyze: no video, caption, or screenshots")
    db.upsert_analysis(rid, transcript=transcript, frame_paths=json.dumps(frames))

    # 3. Triage (feed only; manual items skip it)
    if reel["source"] == "manual":
        db.upsert_analysis(rid, triage_label="manual", triage_reason="submitted by hand")
    elif not triaged:
        t = triage.triage(llm, cfg, rid, caption, creator, transcript)
        db.upsert_analysis(rid, triage_label=t.label, triage_reason=t.reason)
        if t.label != "possibly_valuable":
            return "filtered"

    # 4. Score + write-up
    s = scorer.score(llm, cfg, rid, caption=caption, creator=creator, transcript=transcript,
                     frames=frames, source=reel["source"])
    db.upsert_analysis(rid, score=s.score, headline=s.headline, summary=s.summary,
                       why_matched=s.why_matched, next_step=s.next_step,
                       is_opportunity=int(s.is_opportunity))
    return "processed"


def run(db: DB, cfg: Config, llm: LLM | None = None) -> RunResult:
    llm = llm or LLM(cfg, db)
    result = RunResult()
    run_id = db.x("INSERT INTO runs (started_at) VALUES (?)", (now_iso(),))
    pending = db.pending_reels()
    state: dict = {"warnings": result.warnings}
    for reel in pending:
        started = time.time()
        try:
            status = process_reel(db, cfg, llm, reel, state)
            db.update_reel(reel["id"], status=status, error=None)
            if status == "processed":
                result.processed += 1
            else:
                result.filtered += 1
            log.info("reel %s -> %s (%.1fs)", reel["id"], status, time.time() - started)
        except BudgetExceeded as e:
            result.budget_hit = True
            result.warnings.append(str(e))
            log.warning("%s; stopping. %d reels left pending.", e,
                        len(db.pending_reels()))
            break
        except (LLMError, Exception) as e:
            result.failed += 1
            db.update_reel(reel["id"], status="failed", error=str(e)[:500])
            log.error("reel %s failed: %s", reel["id"], e)
    run_cost = db.one("SELECT COALESCE(SUM(cost),0) c FROM api_calls WHERE called_at >= "
                      "(SELECT started_at FROM runs WHERE id = ?)", (run_id,))["c"]
    db.x("UPDATE runs SET ended_at = ?, reels_scanned = ?, warnings = ?, total_cost = ? "
         "WHERE id = ?", (now_iso(), result.processed + result.filtered + result.failed,
                          json.dumps(result.warnings), run_cost, run_id))
    return result


def cleanup_media(db: DB, cfg: Config) -> int:
    """Delete media older than media_retention_days; keep text records (PRD 10)."""
    days = float(cfg.get("process.media_retention_days", 7))
    cutoff = time.time() - days * 86400
    removed = 0
    for p in cfg.media_dir.iterdir():
        if p.stat().st_mtime < cutoff:
            shutil.rmtree(p) if p.is_dir() else p.unlink()
            removed += 1
    for r in db.q("SELECT id, media_path FROM reels WHERE media_path IS NOT NULL"):
        if not Path(r["media_path"]).exists():
            db.update_reel(r["id"], media_path=None)
    return removed
