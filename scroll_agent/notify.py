"""Tell me when something needs attention, and keep the agent stopped until I say so."""
from __future__ import annotations

import logging
import platform
import shutil
import subprocess

from .config import Config
from .storage.db import now_iso

log = logging.getLogger("scroll_agent")


def notify(cfg: Config, title: str, message: str) -> None:
    """Desktop notification (best effort) + a line in data/alerts.log."""
    with open(cfg.data_dir / "alerts.log", "a") as f:
        f.write(f"{now_iso()}  {title}: {message}\n")
    log.warning("%s: %s", title, message)
    try:
        if platform.system() == "Darwin":
            msg = message.replace('"', "'")
            subprocess.run(["osascript", "-e",
                            f'display notification "{msg}" with title "{title}"'],
                           timeout=5, check=False)
        elif shutil.which("notify-send"):
            subprocess.run(["notify-send", "-u", "critical", title, message], timeout=5,
                           check=False)
    except Exception:  # never let a notification failure crash the run
        pass


# ---- Halt flag: set on any Instagram challenge; cleared only by `scroll_agent resume` ----

def halt_path(cfg: Config):
    return cfg.data_dir / "HALT"


def is_halted(cfg: Config) -> str | None:
    p = halt_path(cfg)
    return p.read_text().strip() if p.exists() else None


def halt(cfg: Config, reason: str) -> None:
    halt_path(cfg).write_text(f"{now_iso()}  {reason}\n")
    notify(cfg, "Scroll Agent stopped",
           f"{reason} Check your Instagram account yourself, then run "
           "`python -m scroll_agent resume`.")


def resume(cfg: Config) -> bool:
    p = halt_path(cfg)
    if p.exists():
        p.unlink()
        return True
    return False
