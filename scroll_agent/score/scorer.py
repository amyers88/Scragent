"""Strong pass (PRD 7.5): full bundle including frames, scored against preferences.md."""
from __future__ import annotations

import base64
from pathlib import Path

from pydantic import BaseModel, Field

from ..config import Config
from .llm import LLM


class ScoreResult(BaseModel):
    score: int = Field(description="1 to 10: value of this reel to this specific person.")
    headline: str = Field(description="One line, plain, no clickbait.")
    summary: str = Field(description="2 to 3 sentences with the actual insight, not a teaser.")
    why_matched: str = Field(description="One sentence tying it to the preference profile.")
    next_step: str = Field(description="A concrete next step: something to look up, try, or "
                                       "someone to follow.")
    is_opportunity: bool = Field(description="True if it features a product, tool, company, "
                                             "or opportunity the person could act on.")


SYSTEM_TEMPLATE = """You pick the few Instagram Reels worth one person's time and write \
them up for a daily digest. Below is that person's preference profile, written and edited \
by them. Score against it, not against general popularity.

<preference_profile>
{preferences}
</preference_profile>

Scoring guide:
- 9-10: directly useful to them and actionable this week, or a genuinely new idea in an \
area they care about.
- 6-8: solid, relevant, worth 30 seconds of their attention.
- 3-5: loosely relevant or shallow.
- 1-2: not for them, or slop that slipped through triage.

Write the summary so they get the value without watching the reel. If the reel makes a \
factual claim you doubt, say so in the summary. The frames are a few stills sampled \
from the video; use them for on-screen text and visual context."""


def _image_block(path: str) -> dict:
    data = base64.standard_b64encode(Path(path).read_bytes()).decode()
    return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": data}}


def score(llm: LLM, cfg: Config, reel_id: int, *, caption: str | None, creator: str | None,
          transcript: str | None, frames: list[str], source: str) -> ScoreResult:
    preferences = cfg.preferences_path.read_text() if cfg.preferences_path.exists() else ""
    content: list[dict] = [_image_block(p) for p in frames if Path(p).exists()]
    note = (" I submitted this one myself, so I already thought it might be worth a look."
            if source == "manual" else "")
    content.append({"type": "text", "text": (
        f"Creator: @{creator or 'unknown'}\n"
        f"Caption:\n{caption or '(none)'}\n\n"
        f"Transcript:\n{transcript or '(no speech)'}\n\n"
        f"Score and write up this reel.{note}")})
    result = llm.parse(stage="score", model=cfg.require("models.score"),
                       system=SYSTEM_TEMPLATE.format(preferences=preferences.strip()),
                       content=content, output_format=ScoreResult,
                       effort=cfg.get("models.score_effort", "medium"), max_tokens=8000,
                       reel_id=reel_id)
    result.score = max(1, min(10, result.score))
    return result
