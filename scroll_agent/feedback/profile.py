"""Weekly preference profile update (PRD 7.7).

A model reads my ratings, notes, and actions since the last update, plus the current
preferences.md, and rewrites it. The old file is backed up every time, and every rating
stays in the DB so the profile can be rebuilt from scratch (`profile --rebuild`).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta

from pydantic import BaseModel, Field

from ..config import Config
from ..score.llm import LLM
from ..storage.db import DB, now_iso


class ProfileUpdate(BaseModel):
    updated_profile: str = Field(description="The complete new preferences.md, in Markdown.")
    changes: list[str] = Field(description="Short bullet points: what changed and why.")


SYSTEM = """You maintain a plain-text preference profile for one person. An agent uses \
this profile to pick the Instagram Reels worth their time and write them up in a daily \
digest. You get the current profile and the person's recent ratings of digest items: \
useful, not useful, or go deeper (they wanted more), with optional notes and whether \
they acted on it.

Rewrite the profile so tomorrow's picks fit them better.
- The person reads and edits this file by hand. Keep their structure and wording, and \
never drop something they wrote unless their ratings clearly contradict it; then say so \
in changes.
- Prefer specific patterns ("tool demos with pricing", "skip generic productivity tips") \
over vague ones ("likes tech").
- Notes and actions are the strongest signal; "go deeper" is stronger than "useful".
- Don't overreact to one or two ratings. Keep the profile under about 400 words.
- If the ratings don't justify any change, return the profile unchanged and say so."""


def _ratings_since(db: DB, after_id: int) -> list[dict]:
    rows = db.q(
        "SELECT r.id reel_id, r.creator, r.source, a.headline, a.summary, a.score, "
        " g.id rating_id, g.rating, g.note, g.rated_at, "
        " EXISTS(SELECT 1 FROM actions x WHERE x.reel_id = r.id) acted "
        "FROM ratings g JOIN reels r ON r.id = g.reel_id "
        "LEFT JOIN analyses a ON a.reel_id = r.id "
        "WHERE g.id IN (SELECT MAX(id) FROM ratings GROUP BY reel_id) "  # latest per reel
        "AND g.id > ? ORDER BY g.id", (after_id,))
    return [dict(r) for r in rows]


def last_update(db: DB):
    return db.one("SELECT * FROM profile_updates ORDER BY id DESC LIMIT 1")


def is_due(db: DB, cfg: Config) -> bool:
    last = last_update(db)
    days = float(cfg.get("feedback.profile_update_days", 7))
    if last and datetime.fromisoformat(last["created_at"]) > datetime.now() - timedelta(days=days):
        return False
    new = _ratings_since(db, last["last_rating_id"] if last else 0)
    return len(new) >= int(cfg.get("feedback.profile_min_ratings", 5))


def update_profile(db: DB, llm: LLM, cfg: Config, *, rebuild: bool = False,
                   apply: bool | None = None) -> dict:
    """Run one update. rebuild=True uses every rating ever, not just new ones."""
    last = last_update(db)
    after = 0 if rebuild or not last else last["last_rating_id"]
    ratings = _ratings_since(db, after)
    if not ratings:
        return {"skipped": "no new ratings"}
    path = cfg.preferences_path
    current = path.read_text() if path.exists() else ""
    lines = []
    for r in ratings:
        lines.append(
            f"- [{r['rating']}{', ACTED ON' if r['acted'] else ''}] "
            f"{r['headline'] or '(no headline)'} (@{r['creator'] or '?'}, {r['source']}, "
            f"score {r['score']})\n  {r['summary'] or ''}"
            + (f"\n  My note: {r['note']}" if r["note"] else ""))
    content = (f"<current_profile>\n{current.strip()}\n</current_profile>\n\n"
               f"<ratings count=\"{len(ratings)}\">\n" + "\n".join(lines) + "\n</ratings>\n\n"
               "Return the updated profile and a list of changes.")
    before = llm.db.cost_on(now_iso()[:10])
    result = llm.parse(stage="profile", model=cfg.require("models.score"), system=SYSTEM,
                       content=content, output_format=ProfileUpdate,
                       effort=cfg.get("models.score_effort", "medium"), max_tokens=12000)
    cost = llm.db.cost_on(now_iso()[:10]) - before

    apply = cfg.get("feedback.profile_auto_apply", True) if apply is None else apply
    backups = cfg.data_dir / "preferences_history"
    backups.mkdir(exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    backup = backups / f"preferences_{stamp}.md"
    backup.write_text(current)
    new_text = result.updated_profile.strip() + "\n"
    if apply:
        path.write_text(new_text)
        target = path
    else:
        target = path.with_name("preferences.proposed.md")
        target.write_text(new_text)
    last_id = max(r["rating_id"] for r in ratings)  # ratings made during the call stay new
    db.x("INSERT INTO profile_updates (created_at, ratings_used, last_rating_id, applied, changes,"
         " backup_path, cost) VALUES (?, ?, ?, ?, ?, ?, ?)",
         (now_iso(), len(ratings), last_id, int(apply), json.dumps(result.changes),
          str(backup), cost))
    return {"ratings_used": len(ratings), "changes": result.changes, "written_to": str(target),
            "backup": str(backup), "applied": apply, "cost": cost}
