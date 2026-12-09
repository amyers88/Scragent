"""Fetch the media and metadata for a reel URL with yt-dlp.

Public reels usually download without login. If Instagram refuses, set
`ingest.cookies_file` in config.yaml to a cookies.txt exported from your own
browser (the agent never handles your password), or submit the video file
directly with `add --file`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..config import Config


@dataclass
class Fetched:
    media_path: str | None
    caption: str | None = None
    creator: str | None = None
    hashtags: list[str] = field(default_factory=list)


def fetch(url: str, reel_id: int, cfg: Config) -> Fetched:
    import yt_dlp  # imported lazily so tests don't need it

    out = cfg.media_dir / f"{reel_id}.%(ext)s"
    opts = {
        "outtmpl": str(out),
        "format": "mp4/best",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": cfg.get("ingest.download_timeout_seconds", 120),
    }
    cookies = cfg.get("ingest.cookies_file")
    auto = cfg.data_dir / "ig_cookies.txt"  # written by the feed scroller
    if not cookies and auto.exists():
        cookies = str(auto)
    if cookies:
        opts["cookiefile"] = str(Path(cookies).expanduser())
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        if info.get("_type") == "playlist" and info.get("entries"):
            info = info["entries"][0]
        path = info.get("requested_downloads", [{}])[0].get("filepath") or ydl.prepare_filename(info)
    return Fetched(
        media_path=path if path and Path(path).exists() else None,
        caption=info.get("description") or info.get("title"),
        creator=info.get("uploader_id") or info.get("channel") or info.get("uploader"),
        hashtags=list(info.get("tags") or []),
    )
