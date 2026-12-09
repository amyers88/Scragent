"""Single local page: today's digest, rating buttons, stats bar, manual inbox form."""
from __future__ import annotations

from datetime import date

from flask import Flask, abort, redirect, render_template, request, url_for

from ..config import Config
from ..feedback.ratings import rate
from ..ingest.manual import add_manual
from ..notify import is_halted
from ..storage.db import DB, now_iso, today
from .build import day_stats, digest_items


def create_app(cfg: Config, db: DB) -> Flask:
    app = Flask(__name__)

    @app.get("/")
    def index():
        return redirect(url_for("show_digest", day=today()))

    @app.get("/digest/<day>")
    def show_digest(day: str):
        try:
            date.fromisoformat(day)
        except ValueError:
            abort(404)
        d = db.one("SELECT * FROM digests WHERE date = ?", (day,))
        if d and not d["opened_at"] and day == today():
            db.x("UPDATE digests SET opened_at = ? WHERE id = ?", (now_iso(), d["id"]))
        items = digest_items(db, d["id"]) if d else []
        past = db.q("SELECT date, opened_at FROM digests ORDER BY date DESC LIMIT 14")
        pending = db.one("SELECT COUNT(*) n FROM reels WHERE status = 'pending'")["n"]
        return render_template("digest.html", day=day, digest=d, items=items,
                               stats=day_stats(db, day), past=past, pending=pending,
                               budget=cfg.get("budget.daily_usd"),
                               msg=request.args.get("msg"), halted=is_halted(cfg))

    @app.post("/rate")
    def post_rate():
        day = request.form.get("day") or today()
        try:
            rate(db, int(request.form["reel_id"]), request.form["rating"],
                 request.form.get("note"))
        except (KeyError, ValueError) as e:
            return redirect(url_for("show_digest", day=day, msg=f"Rating failed: {e}"))
        return redirect(url_for("show_digest", day=day) + f"#reel-{request.form['reel_id']}")

    @app.post("/inbox")
    def post_inbox():
        url = (request.form.get("url") or "").strip()
        if not url.startswith("http"):
            return redirect(url_for("show_digest", day=today(), msg="Paste a full URL."))
        rid, created = add_manual(db, cfg, url, caption=request.form.get("caption") or None)
        msg = (f"Queued #{rid}. Run `python -m scroll_agent run` to process it."
               if created else f"Already have that one (#{rid}).")
        return redirect(url_for("show_digest", day=today(), msg=msg))

    return app
