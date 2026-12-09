"""Manual inbox (PRD 7.2): submit a reel/post URL or a local video file by hand.

Manual items skip triage and are always processed.
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from ..config import Config
from ..storage.db import DB

HASHTAG_RE = re.compile(r"#(\w+)")


def extract_hashtags(text: str | None) -> list[str]:
    return sorted(set(HASHTAG_RE.findall(text or "")))


def normalize_url(url: str) -> str:
    """Strip query strings/trailing slashes so the same reel dedupes."""
    url = url.strip()
    url = url.split("?", 1)[0].split("#", 1)[0]
    return url.rstrip("/")


def add_manual(db: DB, cfg: Config, url: str | None = None, *, file: str | None = None,
               caption: str | None = None, creator: str | None = None) -> tuple[int, bool]:
    """Queue a manual item. Returns (reel_id, created)."""
    if not url and not file:
        raise ValueError("Give a URL, a file, or both.")
    media_path = None
    if file:
        src = Path(file).expanduser().resolve()
        if not src.is_file():
            raise FileNotFoundError(src)
        if not url:
            url = f"file://{src}"
    key = normalize_url(url) if url.startswith("http") else url
    reel_id, created = db.add_reel(key, "manual", caption=caption, creator=creator,
                                   hashtags=extract_hashtags(caption))
    if created and file:
        dest = cfg.media_dir / f"{reel_id}{Path(file).suffix or '.mp4'}"
        shutil.copy2(Path(file).expanduser(), dest)
        media_path = str(dest)
        db.update_reel(reel_id, media_path=media_path)
    return reel_id, created
