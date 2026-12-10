"""Cheap pass (PRD 7.4): caption + transcript only, no images."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from ..config import Config
from .llm import LLM

TriageLabel = Literal["slop", "entertainment", "possibly_valuable"]


class TriageResult(BaseModel):
    label: TriageLabel
    reason: str = Field(description="One short sentence explaining the label.")


SYSTEM = """You triage short-form videos (Instagram Reels) for a busy person who wants \
only the few reels worth their time.

Label each reel with exactly one of:
- slop: low-effort, engagement bait, recycled memes, AI spam, rage bait, empty motivation, \
ads with no substance.
- entertainment: genuinely funny or pleasant, but nothing to learn or act on.
- possibly_valuable: teaches something concrete, shares a tool, product, idea, technique, \
data point, or opportunity the viewer could use.

When unsure between entertainment and possibly_valuable, choose possibly_valuable; a \
stronger model reviews those next. You only see the caption and the audio transcript, \
not the video. Sometimes the transcript has not been fetched yet: then judge from the \
creator and caption alone, and only call a reel slop or entertainment when the caption \
makes that clear."""


def triage(llm: LLM, cfg: Config, reel_id: int, caption: str | None, creator: str | None,
           transcript: str | None) -> TriageResult:
    """`transcript=None` means not fetched yet (caption-first triage); "" means no speech."""
    if transcript is None:
        spoken = "(not fetched yet: judge from the creator and caption)"
    else:
        spoken = transcript or "(no speech)"
    text = (f"Creator: @{creator or 'unknown'}\n"
            f"Caption:\n{caption or '(none)'}\n\n"
            f"Transcript:\n{spoken}")
    return llm.parse(stage="triage", model=cfg.require("models.triage"), system=SYSTEM,
                     content=text, output_format=TriageResult,
                     effort=cfg.get("models.triage_effort", "low"), max_tokens=2000,
                     reel_id=reel_id)
