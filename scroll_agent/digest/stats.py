"""21-day test tracking (PRD 3 and 7.8): daily metrics and each success criterion."""
from __future__ import annotations

from datetime import date, timedelta

from ..config import Config
from ..storage.db import DB


def test_window(db: DB, cfg: Config) -> tuple[date, int]:
    start = cfg.get("test.start_date")
    if start:
        start = date.fromisoformat(str(start))
    else:
        first = db.one("SELECT MIN(date) d FROM digests")["d"]
        start = date.fromisoformat(first) if first else date.today()
    return start, int(cfg.get("test.days", 21))


def _useful_rate(rows: list[dict]) -> float | None:
    rated = [r for r in rows if r["rating"]]
    if not rated:
        return None
    return sum(r["rating"] in ("useful", "go_deeper") for r in rated) / len(rated)


def daily_rows(db: DB, start: date, days: int) -> list[dict]:
    out = []
    for i in range(days):
        d = (start + timedelta(days=i)).isoformat()
        if date.fromisoformat(d) > date.today():
            break
        tri = {r["triage_label"]: r["n"] for r in db.q(
            "SELECT triage_label, COUNT(*) n FROM analyses WHERE substr(analyzed_at,1,10) = ? "
            "GROUP BY triage_label", (d,))}
        dg = db.one("SELECT id, opened_at FROM digests WHERE date = ?", (d,))
        items = []
        if dg:
            items = [dict(r) for r in db.q(
                "SELECT di.reel_id, r.source, (SELECT rating FROM ratings g WHERE g.reel_id = "
                "di.reel_id ORDER BY g.id DESC LIMIT 1) rating FROM digest_items di "
                "JOIN reels r ON r.id = di.reel_id WHERE di.digest_id = ?", (dg["id"],))]
        st = db.one("SELECT minutes FROM screen_time WHERE date = ?", (d,))
        out.append({
            "date": d,
            "scanned": sum(tri.values()),
            "slop": tri.get("slop", 0),
            "entertainment": tri.get("entertainment", 0),
            "valuable": tri.get("possibly_valuable", 0),
            "manual": tri.get("manual", 0),
            "digest_items": len(items),
            "opened": bool(dg and dg["opened_at"]),
            "rated": sum(1 for it in items if it["rating"]),
            "useful": sum(it["rating"] == "useful" for it in items),
            "not_useful": sum(it["rating"] == "not_useful" for it in items),
            "go_deeper": sum(it["rating"] == "go_deeper" for it in items),
            "actions": db.one("SELECT COUNT(*) n FROM actions WHERE substr(acted_at,1,10) = ?",
                              (d,))["n"],
            "cost": db.cost_on(d),
            "screen_time": st["minutes"] if st else None,
            "_items": items,
        })
    return out


def compute(db: DB, cfg: Config) -> dict:
    start, days = test_window(db, cfg)
    rows = daily_rows(db, start, days)
    elapsed = len(rows)
    t = cfg.get("test.targets", {}) or {}
    criteria = []

    def crit(name, value, target, status, detail=""):
        criteria.append({"name": name, "value": value, "target": target, "status": status,
                         "detail": detail})

    # 1. Opened the digest on >= 17 of 21 days
    need = int(t.get("open_days", 17))
    opened = sum(r["opened"] for r in rows)
    status = ("pass" if opened >= need else
              "fail" if opened + (days - elapsed) < need else "in progress")
    crit("Digest opened", f"{opened} of {elapsed} days so far", f">= {need} of {days} days",
         status)

    # 2. Rated >= 70% of digest items
    items = sum(r["digest_items"] for r in rows)
    rated = sum(r["rated"] for r in rows)
    pct = round(100 * rated / items) if items else None
    want = float(t.get("rated_pct", 70))
    crit("Items rated", f"{pct}% ({rated}/{items})" if items else "no items yet",
         f">= {want:g}%", "pending" if pct is None else "pass" if pct >= want else "below target")

    # 3. >= 1 real action per week
    per_week = int(t.get("actions_per_week", 1))
    weeks = [rows[i:i + 7] for i in range(0, len(rows), 7)]
    week_actions = [sum(r["actions"] for r in w) for w in weeks]
    full = [a for a, w in zip(week_actions, weeks) if len(w) == 7]
    status = ("pending" if not weeks else
              "below target" if any(a < per_week for a in full) else
              "pass" if len(full) == len(weeks) and full else "in progress")
    crit("Real actions", " / ".join(f"wk{i+1}: {a}" for i, a in enumerate(week_actions)) or "-",
         f">= {per_week} per week", status)

    # 4. Useful rate trends upward
    week_useful = [_useful_rate([it for r in w for it in r["_items"]]) for w in weeks]
    known = [u for u in week_useful if u is not None]
    if len(known) < 2:
        status = "pending"
    else:
        status = "trending up" if known[-1] > known[0] else "not improving"
    crit("Useful rate trend", " -> ".join("-" if u is None else f"{round(100*u)}%"
                                         for u in week_useful) or "-",
         "rises week over week", status, "useful + go deeper, out of rated items")

    # 5. Manual scrolling time goes down
    base = cfg.get("test.baseline_screen_time_minutes")
    logged = [r["screen_time"] for r in rows if r["screen_time"] is not None]
    avg = round(sum(logged) / len(logged)) if logged else None
    if base is None or avg is None:
        status = "pending"
        detail = ("set test.baseline_screen_time_minutes and log daily minutes "
                  "(`screentime` command or the stats page)")
    else:
        status, detail = ("down" if avg < float(base) else "not down"), ""
    crit("Instagram screen time", f"avg {avg} min/day" if avg is not None else "not logged",
         f"below baseline ({base} min)" if base is not None else "below baseline", status,
         detail)

    # 6. Cost under budget
    max_cost = float(t.get("daily_cost_usd", 1.0))
    costs = [r["cost"] for r in rows]
    avg_cost = sum(costs) / len(costs) if costs else 0
    status = "pending" if not costs else ("pass" if avg_cost <= max_cost else "over")
    crit("Running cost", f"avg ${avg_cost:.2f}/day, max ${max(costs, default=0):.2f}",
         f"< ${max_cost:.2f}/day", status)

    return {"start": start.isoformat(), "days": days, "elapsed": elapsed, "rows": rows,
            "criteria": criteria, "extras": extras(db)}


def extras(db: DB) -> dict:
    """Numbers for the PRD's open questions."""
    feed = db.one(
        "SELECT COUNT(DISTINCT a.reel_id) n, COALESCE(SUM(c.cost), 0) cost FROM analyses a "
        "JOIN reels r ON r.id = a.reel_id AND r.source = 'feed' "
        "LEFT JOIN api_calls c ON c.reel_id = a.reel_id AND c.stage IN ('triage', 'score')")
    per_reel = feed["cost"] / feed["n"] if feed["n"] else None

    def useful_by(source):
        rows = db.q("SELECT g.rating FROM ratings g JOIN reels r ON r.id = g.reel_id "
                    "WHERE r.source = ? AND g.id IN (SELECT MAX(id) FROM ratings "
                    "GROUP BY reel_id)", (source,))
        if not rows:
            return None
        return round(100 * sum(r["rating"] in ("useful", "go_deeper") for r in rows) / len(rows))

    briefs = db.one("SELECT COUNT(*) n, COALESCE(SUM(cost), 0) c FROM briefs "
                    "WHERE status = 'done'")
    return {
        "feed_reels_processed": feed["n"],
        "cost_per_feed_reel": per_reel,
        "projected_150": per_reel * 150 if per_reel is not None else None,
        "projected_1000": per_reel * 1000 if per_reel is not None else None,
        "useful_pct_manual": useful_by("manual"),
        "useful_pct_feed": useful_by("feed"),
        "briefs_done": briefs["n"],
        "brief_cost_avg": briefs["c"] / briefs["n"] if briefs["n"] else None,
        "go_deeper_total": db.one("SELECT COUNT(DISTINCT reel_id) n FROM ratings "
                                  "WHERE rating = 'go_deeper'")["n"],
    }
