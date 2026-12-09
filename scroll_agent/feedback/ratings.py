"""Ratings (PRD 7.7). Every rating is kept so the profile can be rebuilt any time.

A "go deeper" rating queues a research brief. "I acted on it" is tracked separately in
`actions` (PRD success criterion: at least one real action per week).
"""
from __future__ import annotations

from ..storage.db import DB, now_iso

VALID = {"useful", "not_useful", "go_deeper"}


def rate(db: DB, reel_id: int, rating: str, note: str | None = None) -> None:
    if rating not in VALID:
        raise ValueError(f"rating must be one of {sorted(VALID)}")
    if not db.one("SELECT 1 FROM reels WHERE id = ?", (reel_id,)):
        raise KeyError(f"no reel {reel_id}")
    db.x("INSERT INTO ratings (reel_id, rating, note, rated_at) VALUES (?, ?, ?, ?)",
         (reel_id, rating, (note or "").strip() or None, now_iso()))
    if rating == "go_deeper":
        from .research import queue_brief
        queue_brief(db, reel_id)


def record_action(db: DB, reel_id: int, note: str | None = None) -> None:
    if not db.one("SELECT 1 FROM reels WHERE id = ?", (reel_id,)):
        raise KeyError(f"no reel {reel_id}")
    db.x("INSERT INTO actions (reel_id, note, acted_at) VALUES (?, ?, ?)",
         (reel_id, (note or "").strip() or None, now_iso()))


def set_screen_time(db: DB, day: str, minutes: int) -> None:
    from datetime import date
    date.fromisoformat(day)
    if minutes < 0:
        raise ValueError("minutes must be >= 0")
    db.x("INSERT INTO screen_time (date, minutes) VALUES (?, ?) "
         "ON CONFLICT(date) DO UPDATE SET minutes = excluded.minutes", (day, int(minutes)))
