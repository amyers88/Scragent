"""CLI: python -m scroll_agent <command>"""
from __future__ import annotations

import argparse
import logging
import sys

from .config import load_config
from .digest.build import build_digest, day_stats, digest_items
from .feedback.ratings import rate
from .ingest.manual import add_manual
from .notify import resume
from .pipeline import cleanup_media, run
from .score.llm import LLM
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

    sub.add_parser("login", help="open a browser and log in to Instagram yourself (once)")
    sc = sub.add_parser("scroll", help="scroll the Reels feed and collect reels (no processing)")
    sc.add_argument("--debug", action="store_true", help="save a screenshot + JSON per reel")
    cr = sub.add_parser("creators", help="creator watchlist: check (default), list, add, remove")
    cr.add_argument("action", nargs="?", default="check",
                    choices=["check", "list", "add", "remove"])
    cr.add_argument("names", nargs="*", help="usernames, @names or profile URLs")
    cr.add_argument("--debug", action="store_true", help="save a screenshot + JSON per reel")
    sub.add_parser("resume", help="clear the stop flag after checking your account")
    sub.add_parser("process", help="process pending reels (transcribe, triage, score)")
    d = sub.add_parser("digest", help="build/print a day's digest")
    d.add_argument("--date", default=None)
    rn = sub.add_parser("run", help="cleanup + scroll + process + digest (what cron runs)")
    rn.add_argument("--no-scroll", action="store_true", help="skip the feed this time")
    sub.add_parser("serve", help="start the local digest page")
    sub.add_parser("cleanup", help="delete media older than the retention window")
    r = sub.add_parser("rate", help="rate a reel from the terminal")
    r.add_argument("reel_id", type=int)
    r.add_argument("rating", choices=["useful", "not_useful", "go_deeper"])
    r.add_argument("--note")
    sub.add_parser("status", help="queue and today's numbers")
    sub.add_parser("stats", help="21-day test progress against the success criteria")
    sub.add_parser("deeper", help="write queued 'go deeper' research briefs now")
    pf = sub.add_parser("profile", help="update preferences.md from your ratings now")
    pf.add_argument("--rebuild", action="store_true", help="use every rating, not just new ones")
    pf.add_argument("--propose", action="store_true",
                    help="write preferences.proposed.md instead of changing preferences.md")
    ac = sub.add_parser("act", help="record that you acted on a reel")
    ac.add_argument("reel_id", type=int)
    ac.add_argument("--note")
    stt = sub.add_parser("screentime", help="log Instagram minutes for a day")
    stt.add_argument("minutes", type=int)
    stt.add_argument("--date", default=None)

    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    cfg = load_config(args.config)
    db = DB(cfg.db_path)

    if args.cmd == "add":
        rid, created = add_manual(db, cfg, args.url, file=args.file, caption=args.caption,
                                  creator=args.creator)
        print(f"{'Queued' if created else 'Already queued'}: reel #{rid}")
    elif args.cmd == "login":
        from .ingest.browser import interactive_login
        return 0 if interactive_login(cfg) else 1
    elif args.cmd == "scroll":
        from .ingest.feed import scroll_feed
        res = scroll_feed(db, cfg, debug=args.debug)
        print(f"collected={res.collected} seen={res.seen} stopped: {res.stopped_reason}")
        return 2 if res.halted else 0
    elif args.cmd == "creators":
        from .ingest import watchlist as wl
        if args.action in ("add", "remove") and not args.names:
            print(f"Give one or more usernames to {args.action}.", file=sys.stderr)
            return 1
        if args.action == "add":
            added = wl.add_creators(cfg, args.names)
            print(f"Added: {', '.join(added) or 'nothing new'}")
        elif args.action == "remove":
            removed = wl.remove_creators(cfg, args.names)
            print(f"Removed: {', '.join(removed) or 'none of those were listed'}")
        elif args.action == "list":
            names = wl.load_watchlist(cfg)
            print(f"{len(names)} creators in {wl.watchlist_path(cfg).name}")
            for n in names:
                print(f"  @{n}")
        else:
            wres = wl.check_watchlist(db, cfg, debug=args.debug)
            print(f"collected={wres.collected} creators={wres.creators_checked} "
                  f"stopped: {wres.stopped_reason}")
            for w in wres.warnings:
                print(f"  {w}")
            return 2 if wres.halted else 0
    elif args.cmd == "resume":
        print("Stop flag cleared." if resume(cfg) else "Agent wasn't stopped.")
    elif args.cmd in ("process", "run"):
        notes: list[str] = []
        exit_code = 0
        if args.cmd == "run":
            cleanup_media(db, cfg)
            halted_now = False
            if cfg.get("ingest.watchlist_enabled", True) and not args.no_scroll:
                from .ingest.watchlist import check_watchlist, load_watchlist
                if load_watchlist(cfg):
                    wres = check_watchlist(db, cfg)
                    print(f"creators: collected={wres.collected} "
                          f"checked={wres.creators_checked} stopped: {wres.stopped_reason}")
                    if wres.halted:
                        halted_now = True
                        exit_code = 2
                        notes.append(f"Instagram checks are stopped: {wres.stopped_reason}. "
                                     "Check your Instagram account, then run "
                                     "`python -m scroll_agent resume`.")
                    elif wres.stopped_reason == "not logged in":
                        notes.append("Creators skipped: not logged in. Run "
                                     "`python -m scroll_agent login`.")
                    notes += wres.warnings
            if (cfg.get("ingest.feed_enabled", True) and not args.no_scroll
                    and not halted_now):
                from .ingest.feed import scroll_feed
                sres = scroll_feed(db, cfg)
                print(f"scroll: collected={sres.collected} seen={sres.seen} "
                      f"stopped: {sres.stopped_reason}")
                if sres.halted:
                    exit_code = 2
                    notes.append(f"Feed scrolling is stopped: {sres.stopped_reason}. Check your "
                                 "Instagram account, then run `python -m scroll_agent resume`.")
                elif sres.stopped_reason == "not logged in":
                    notes.append("Feed skipped: not logged in. Run `python -m scroll_agent login`.")
                notes += sres.warnings
        res = run(db, cfg)
        print(f"processed={res.processed} filtered={res.filtered} failed={res.failed}"
              f" cost_today=${db.cost_on(today()):.4f}")
        if res.budget_hit:
            notes.append("Daily budget reached; processing stopped early. Remaining reels stay "
                         "queued for the next run.")
            print("WARNING: daily budget reached, stopped early.", file=sys.stderr)
        notes += [w for w in res.warnings if "budget" not in w.lower()]
        if args.cmd == "run" and not res.budget_hit:
            from .feedback.profile import is_due, update_profile
            from .feedback.research import process_briefs
            b = process_briefs(db, cfg)
            if b["done"] or b["failed"]:
                print(f"briefs: done={b['done']} failed={b['failed']}")
            if is_due(db, cfg):
                try:
                    up = update_profile(db, LLM(cfg, db), cfg)
                    if "changes" in up:
                        where = ("preferences.md updated" if up["applied"] else
                                 "proposed changes in preferences.proposed.md")
                        notes.append(f"Weekly profile update from {up['ratings_used']} ratings "
                                     f"({where}): " + "; ".join(up["changes"][:5]))
                        print(notes[-1])
                except Exception as e:  # never lose the digest over this
                    print(f"profile update failed: {e}", file=sys.stderr)
        if args.cmd == "run":
            build_digest(db, cfg, note=" ".join(notes) or None)
            print(f"Digest ready: http://{cfg.get('digest.host')}:{cfg.get('digest.port')}/")
        return exit_code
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
        from .notify import is_halted
        h = is_halted(cfg)
        print(f"FEED STOPPED: {h}  (run `resume` after checking your account)" if h
              else "feed: ok")
        for row in db.q("SELECT status, COUNT(*) n FROM reels GROUP BY status"):
            print(f"{row['status']}: {row['n']}")
        for row in db.q("SELECT id, url, error FROM reels WHERE status='failed' "
                        "ORDER BY id DESC LIMIT 5"):
            print(f"  failed #{row['id']} {row['url']}: {row['error']}")
        s = day_stats(db, today())
        print(f"today: scanned={s['scanned']} slop={s['slop_pct']}% cost=${s['cost']:.4f}")
    elif args.cmd == "stats":
        from .digest.stats import compute
        st = compute(db, cfg)
        print(f"21-day test: started {st['start']}, day {st['elapsed']} of {st['days']}\n")
        for c in st["criteria"]:
            print(f"  [{c['status']:>13}] {c['name']}: {c['value']}  (target {c['target']})")
        e = st["extras"]
        if e["cost_per_feed_reel"] is not None:
            print(f"\n  cost per feed reel ${e['cost_per_feed_reel']:.4f} -> "
                  f"${e['projected_150']:.2f}/day at 150, ${e['projected_1000']:.2f}/day at 1000")
        print(f"  useful rate manual vs feed: {e['useful_pct_manual']}% vs {e['useful_pct_feed']}%")
        print(f"\nFull table: http://{cfg.get('digest.host')}:{cfg.get('digest.port')}/stats")
    elif args.cmd == "deeper":
        from .feedback.research import process_briefs
        print(process_briefs(db, cfg))
    elif args.cmd == "profile":
        from .feedback.profile import update_profile
        up = update_profile(db, LLM(cfg, db), cfg, rebuild=args.rebuild,
                            apply=False if args.propose else None)
        if "skipped" in up:
            print("Skipped:", up["skipped"])
        else:
            print(f"Used {up['ratings_used']} ratings. Wrote {up['written_to']} "
                  f"(backup: {up['backup']}). Cost ${up['cost']:.4f}")
            for c in up["changes"]:
                print("  -", c)
    elif args.cmd == "act":
        from .feedback.ratings import record_action
        record_action(db, args.reel_id, args.note)
        print("saved")
    elif args.cmd == "screentime":
        from .feedback.ratings import set_screen_time
        set_screen_time(db, args.date or today(), args.minutes)
        print("saved")
    return 0


if __name__ == "__main__":
    sys.exit(main())
