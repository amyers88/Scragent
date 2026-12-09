"""CLI: python -m scroll_agent <command>"""
from __future__ import annotations

import argparse
import logging
import sys

from .config import load_config
from .digest.build import build_digest, day_stats, digest_items
from .feedback.ratings import rate
from .ingest.manual import add_manual
from .pipeline import cleanup_media, run
from .storage.db import DB, today


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="scroll_agent")
    p.add_argument("--config", help="path to config.yaml")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("add", help="queue a reel/post URL or a local video (manual inbox)")
    a.add_argument("url", nargs="?")
    a.add_argument("--file", help="local video file")
    a.add_argument("--caption", help="caption text (used if download fails)")
    a.add_argument("--creator")

    sub.add_parser("process", help="process pending reels (transcribe, triage, score)")
    d = sub.add_parser("digest", help="build/print a day's digest")
    d.add_argument("--date", default=None)
    sub.add_parser("run", help="cleanup + process + digest (what cron runs)")
    sub.add_parser("serve", help="start the local digest page")
    sub.add_parser("cleanup", help="delete media older than the retention window")
    r = sub.add_parser("rate", help="rate a reel from the terminal")
    r.add_argument("reel_id", type=int)
    r.add_argument("rating", choices=["useful", "not_useful", "go_deeper"])
    r.add_argument("--note")
    sub.add_parser("status", help="queue and today's numbers")

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config(args.config)
    db = DB(cfg.db_path)

    if args.cmd == "add":
        rid, created = add_manual(db, cfg, args.url, file=args.file, caption=args.caption,
                                  creator=args.creator)
        print(f"{'Queued' if created else 'Already queued'}: reel #{rid}")
    elif args.cmd in ("process", "run"):
        if args.cmd == "run":
            cleanup_media(db, cfg)
        res = run(db, cfg)
        print(f"processed={res.processed} filtered={res.filtered} failed={res.failed}"
              f" cost_today=${db.cost_on(today()):.4f}")
        if args.cmd == "run":
            note = ("Daily budget reached; processing stopped early. Remaining reels stay "
                    "queued for the next run." if res.budget_hit else None)
            build_digest(db, cfg, note=note)
            print(f"Digest ready: http://{cfg.get('digest.host')}:{cfg.get('digest.port')}/")
        if res.budget_hit:
            print("WARNING: daily budget reached, stopped early.", file=sys.stderr)
    elif args.cmd == "digest":
        day = args.date or today()
        did = build_digest(db, cfg, day)
        for it in digest_items(db, did):
            print(f"{it['rank']}. [{it['score']}/10] {it['headline']}\n   {it['summary']}\n"
                  f"   next: {it['next_step']}\n   {it['url']}  (reel #{it['reel_id']})\n")
        s = day_stats(db, day)
        print(f"scanned={s['scanned']} slop={s['slop_pct']}% cost=${s['cost']:.4f}")
    elif args.cmd == "serve":
        from .digest.web import create_app
        create_app(cfg, db).run(host=cfg.get("digest.host", "127.0.0.1"),
                                port=int(cfg.get("digest.port", 5050)))
    elif args.cmd == "cleanup":
        print(f"removed {cleanup_media(db, cfg)} media items")
    elif args.cmd == "rate":
        rate(db, args.reel_id, args.rating, args.note)
        print("saved")
    elif args.cmd == "status":
        for row in db.q("SELECT status, COUNT(*) n FROM reels GROUP BY status"):
            print(f"{row['status']}: {row['n']}")
        for row in db.q("SELECT id, url, error FROM reels WHERE status='failed' "
                        "ORDER BY id DESC LIMIT 5"):
            print(f"  failed #{row['id']} {row['url']}: {row['error']}")
        s = day_stats(db, today())
        print(f"today: scanned={s['scanned']} slop={s['slop_pct']}% cost=${s['cost']:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
