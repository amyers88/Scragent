"""Ratings (PRD 7.7). Every rating is kept so the profile can be rebuilt any time.

Phase 2 adds: weekly preferences.md updates from these rows, and "go deeper" briefs.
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
