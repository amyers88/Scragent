"""SQLite storage. Schema follows PRD section 8, plus a per-call cost log."""
from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS reels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    url TEXT UNIQUE,                 -- dedupe key
    creator TEXT,
    caption TEXT,
    hashtags TEXT,                   -- JSON list
    collected_at TEXT NOT NULL,
    source TEXT NOT NULL CHECK (source IN ('feed', 'manual')),
    media_path TEXT,
    status TEXT NOT NULL DEFAULT 'pending',  -- pending | processed | filtered | failed
    error TEXT
);

CREATE TABLE IF NOT EXISTS analyses (
    reel_id INTEGER PRIMARY KEY REFERENCES reels(id),
    transcript TEXT,
    frame_paths TEXT,                -- JSON list
    triage_label TEXT,               -- slop | entertainment | possibly_valuable | manual
    triage_reason TEXT,
    score INTEGER,
    headline TEXT,
    summary TEXT,
    why_matched TEXT,
    next_step TEXT,
    is_opportunity INTEGER,
    model_costs REAL NOT NULL DEFAULT 0,
    analyzed_at TEXT
);

CREATE TABLE IF NOT EXISTS digests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT UNIQUE NOT NULL,
    opened_at TEXT,
    note TEXT                        -- e.g. "budget hit, processing stopped"
);

CREATE TABLE IF NOT EXISTS digest_items (
    digest_id INTEGER NOT NULL REFERENCES digests(id),
    reel_id INTEGER NOT NULL REFERENCES reels(id),
    rank INTEGER NOT NULL,
    PRIMARY KEY (digest_id, reel_id)
);

CREATE TABLE IF NOT EXISTS ratings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reel_id INTEGER NOT NULL REFERENCES reels(id),
    rating TEXT NOT NULL CHECK (rating IN ('useful', 'not_useful', 'go_deeper')),
    note TEXT,
    rated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    reels_scanned INTEGER NOT NULL DEFAULT 0,
    warnings TEXT,
    total_cost REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS api_calls (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    called_at TEXT NOT NULL,
    day TEXT NOT NULL,
    reel_id INTEGER,
    stage TEXT NOT NULL,             -- triage | score | research | profile
    model TEXT NOT NULL,
    input_tokens INTEGER, output_tokens INTEGER,
    cache_read_tokens INTEGER, cache_write_tokens INTEGER,
    cost REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_api_calls_day ON api_calls(day);

-- Phase 2 ---------------------------------------------------------------
CREATE TABLE IF NOT EXISTS briefs (            -- "go deeper" research
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reel_id INTEGER UNIQUE NOT NULL REFERENCES reels(id),
    status TEXT NOT NULL DEFAULT 'queued',     -- queued | running | done | failed
    brief TEXT,                                -- markdown
    sources TEXT,                              -- JSON [{url, title}]
    searches INTEGER NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    error TEXT,
    created_at TEXT NOT NULL,
    done_at TEXT
);

CREATE TABLE IF NOT EXISTS actions (           -- "I actually did something with this"
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    reel_id INTEGER NOT NULL REFERENCES reels(id),
    note TEXT,
    acted_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS screen_time (       -- manual Instagram minutes per day
    date TEXT PRIMARY KEY,
    minutes INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS profile_updates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    ratings_used INTEGER NOT NULL,
    last_rating_id INTEGER NOT NULL DEFAULT 0, -- ratings after this id are "new"
    applied INTEGER NOT NULL,                  -- 1 = written to preferences.md
    changes TEXT,                              -- JSON list of bullet points
    backup_path TEXT,
    cost REAL NOT NULL DEFAULT 0
);
"""


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def today() -> str:
    return date.today().isoformat()


class DB:
    def __init__(self, path: str | Path):
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.commit()

    def _migrate(self) -> None:
        """Add columns introduced after a database was first created."""
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(reels)")}
        if "via" not in cols:  # how a feed reel was found: 'feed' or 'watchlist'
            self.conn.execute("ALTER TABLE reels ADD COLUMN via TEXT")

    # ---- generic helpers -------------------------------------------------
    def q(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        return self.conn.execute(sql, tuple(params)).fetchall()

    def one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        return self.conn.execute(sql, tuple(params)).fetchone()

    def x(self, sql: str, params: Iterable[Any] = ()) -> int:
        cur = self.conn.execute(sql, tuple(params))
        self.conn.commit()
        return cur.lastrowid

    # ---- reels -----------------------------------------------------------
    def add_reel(self, url: str, source: str, caption: str | None = None,
                 creator: str | None = None, hashtags: list[str] | None = None,
                 media_path: str | None = None, via: str | None = None) -> tuple[int, bool]:
        """Insert a reel. Returns (id, created). Dedupes by URL.

        `via` says how a 'feed' reel was found: 'feed' (Reels tab) or 'watchlist'."""
        existing = self.one("SELECT id FROM reels WHERE url = ?", (url,))
        if existing:
            return existing["id"], False
        rid = self.x(
            "INSERT INTO reels (url, creator, caption, hashtags, collected_at, source, media_path,"
            " via) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (url, creator, caption, json.dumps(hashtags or []), now_iso(), source, media_path,
             via),
        )
        return rid, True

    def has_reel(self, url: str) -> bool:
        return self.one("SELECT 1 FROM reels WHERE url = ?", (url,)) is not None

    def update_reel(self, reel_id: int, **fields: Any) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.x(f"UPDATE reels SET {cols} WHERE id = ?", (*fields.values(), reel_id))

    def pending_reels(self) -> list[sqlite3.Row]:
        # Manual items first: they always get processed.
        return self.q("SELECT * FROM reels WHERE status = 'pending' "
                      "ORDER BY source = 'manual' DESC, id")

    # ---- analyses --------------------------------------------------------
    def upsert_analysis(self, reel_id: int, **fields: Any) -> None:
        if not self.one("SELECT 1 FROM analyses WHERE reel_id = ?", (reel_id,)):
            self.x("INSERT INTO analyses (reel_id) VALUES (?)", (reel_id,))
        fields["analyzed_at"] = now_iso()
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.x(f"UPDATE analyses SET {cols} WHERE reel_id = ?", (*fields.values(), reel_id))

    # ---- costs -----------------------------------------------------------
    def log_call(self, *, reel_id: int | None, stage: str, model: str, usage: dict[str, int],
                 cost: float) -> None:
        self.x(
            "INSERT INTO api_calls (called_at, day, reel_id, stage, model, input_tokens,"
            " output_tokens, cache_read_tokens, cache_write_tokens, cost)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (now_iso(), today(), reel_id, stage, model, usage.get("input_tokens", 0),
             usage.get("output_tokens", 0), usage.get("cache_read_tokens", 0),
             usage.get("cache_write_tokens", 0), cost),
        )
        if reel_id is not None:
            self.x("UPDATE analyses SET model_costs = model_costs + ? WHERE reel_id = ?",
                   (cost, reel_id))

    def cost_on(self, day: str) -> float:
        row = self.one("SELECT COALESCE(SUM(cost), 0) AS c FROM api_calls WHERE day = ?", (day,))
        return float(row["c"])
