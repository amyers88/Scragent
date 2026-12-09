"""Daily digest (PRD 7.6): pick the top N scored reels not yet shown."""
from __future__ import annotations

from ..config import Config
from ..storage.db import DB, today


def get_or_create_digest(db: DB, day: str) -> int:
    row = db.one("SELECT id FROM digests WHERE date = ?", (day,))
    return row["id"] if row else db.x("INSERT INTO digests (date) VALUES (?)", (day,))


def build_digest(db: DB, cfg: Config, day: str | None = None, note: str | None = None) -> int:
    """Fill the day's digest up to digest.size. Safe to call more than once a day."""
    day = day or today()
    did = get_or_create_digest(db, day)
    if note:
        db.x("UPDATE digests SET note = ? WHERE id = ?", (note, did))
    size = int(cfg.get("digest.size", 7))
    have = db.one("SELECT COUNT(*) n, COALESCE(MAX(rank), 0) r FROM digest_items "
                  "WHERE digest_id = ?", (did,))
    room = size - have["n"]
    if room <= 0:
        return did
    candidates = db.q(
        "SELECT a.reel_id FROM analyses a JOIN reels r ON r.id = a.reel_id "
        "WHERE r.status = 'processed' AND a.score >= ? "
        "AND a.reel_id NOT IN (SELECT reel_id FROM digest_items) "
        "ORDER BY a.score DESC, a.is_opportunity DESC, r.source = 'manual' DESC, a.reel_id "
        "LIMIT ?", (int(cfg.get("digest.min_score", 5)), room))
    for i, c in enumerate(candidates, start=have["r"] + 1):
        db.x("INSERT INTO digest_items (digest_id, reel_id, rank) VALUES (?, ?, ?)",
             (did, c["reel_id"], i))
    return did


def digest_items(db: DB, digest_id: int) -> list[dict]:
    rows = db.q(
        "SELECT di.rank, r.id reel_id, r.url, r.creator, r.source, a.* , "
        " (SELECT rating FROM ratings WHERE reel_id = r.id ORDER BY id DESC LIMIT 1) rating, "
        " (SELECT note FROM ratings WHERE reel_id = r.id ORDER BY id DESC LIMIT 1) rating_note, "
        " (SELECT status FROM briefs WHERE reel_id = r.id) brief_status, "
        " (SELECT COUNT(*) FROM actions WHERE reel_id = r.id) acted "
        "FROM digest_items di JOIN reels r ON r.id = di.reel_id "
        "JOIN analyses a ON a.reel_id = r.id WHERE di.digest_id = ? ORDER BY di.rank",
        (digest_id,))
    return [dict(r) for r in rows]


def day_stats(db: DB, day: str) -> dict:
    counts = {r["triage_label"]: r["n"] for r in db.q(
        "SELECT triage_label, COUNT(*) n FROM analyses WHERE substr(analyzed_at, 1, 10) = ? "
        "GROUP BY triage_label", (day,))}
    scanned = sum(counts.values())
    feed = scanned - counts.get("manual", 0)
    return {
        "scanned": scanned,
        "triage": counts,
        "slop_pct": round(100 * counts.get("slop", 0) / feed) if feed else 0,
        "cost": db.cost_on(day),
        "failed": db.one("SELECT COUNT(*) n FROM reels WHERE status = 'failed' "
                         "AND substr(collected_at, 1, 10) = ?", (day,))["n"],
    }
