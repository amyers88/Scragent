"""Load config.yaml and .env. Every limit the agent uses comes from here."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    raw: dict[str, Any]
    root: Path

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.raw
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def require(self, dotted: str) -> Any:
        value = self.get(dotted)
        if value is None:
            raise KeyError(f"Missing config value: {dotted}")
        return value

    @property
    def data_dir(self) -> Path:
        p = self.root / self.get("data_dir", "data")
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def media_dir(self) -> Path:
        p = self.data_dir / "media"
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def db_path(self) -> Path:
        return self.data_dir / "scroll_agent.db"

    @property
    def preferences_path(self) -> Path:
        return self.root / self.get("preferences_file", "preferences.md")

    def price(self, model: str) -> dict[str, float]:
        pricing = self.require("pricing")
        return pricing.get(model) or pricing["default"]


def load_config(path: str | Path | None = None) -> Config:
    path = Path(path) if path else PROJECT_ROOT / "config.yaml"
    load_dotenv(path.parent / ".env")
    with open(path) as f:
        raw = yaml.safe_load(f) or {}
    return Config(raw=raw, root=path.parent)
