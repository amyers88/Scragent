"""Thin wrapper around the Anthropic SDK: budget check, cost logging, refusals."""
from __future__ import annotations

from typing import Any, TypeVar

import anthropic
from pydantic import BaseModel

from ..config import Config
from ..storage.db import DB, today

T = TypeVar("T", bound=BaseModel)

# Server-side refusal fallback for Sonnet 5.5: on a policy decline the API re-runs
# the request on Anthropic's recommended fallback model inside the same call.
FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = {"claude-sonnet-5-5", "claude-opus-5-5", "claude-opus-5"}


class BudgetExceeded(RuntimeError):
    pass


class LLMError(RuntimeError):
    pass


def usage_dict(usage: Any) -> dict[str, int]:
    return {
        "input_tokens": getattr(usage, "input_tokens", 0) or 0,
        "output_tokens": getattr(usage, "output_tokens", 0) or 0,
        "cache_read_tokens": getattr(usage, "cache_read_input_tokens", 0) or 0,
        "cache_write_tokens": getattr(usage, "cache_creation_input_tokens", 0) or 0,
        "web_searches": getattr(getattr(usage, "server_tool_use", None),
                                "web_search_requests", 0) or 0,
    }


def cost_of(cfg: Config, model: str, u: dict[str, int]) -> float:
    p = cfg.price(model)
    return (u["input_tokens"] * p["input"] + u["output_tokens"] * p["output"]
            + u["cache_read_tokens"] * p.get("cache_read", p["input"])
            + u["cache_write_tokens"] * p.get("cache_write", p["input"])) / 1_000_000 \
        + u.get("web_searches", 0) * float(cfg.get("pricing.web_search_per_1k", 10)) / 1000


class LLM:
    def __init__(self, cfg: Config, db: DB, client: anthropic.Anthropic | None = None):
        self.cfg = cfg
        self.db = db
        self._client = client

    @property
    def client(self) -> anthropic.Anthropic:
        if self._client is None:
            self._client = anthropic.Anthropic()  # ANTHROPIC_API_KEY or `ant auth login`
        return self._client

    def budget_left(self) -> float:
        return float(self.cfg.require("budget.daily_usd")) - self.db.cost_on(today())

    def check_budget(self) -> None:
        if self.budget_left() <= 0:
            raise BudgetExceeded(
                f"Daily budget of ${self.cfg.require('budget.daily_usd'):.2f} reached")

    def record(self, response: Any, stage: str, reel_id: int | None) -> float:
        model = getattr(response, "model", None) or "default"
        u = usage_dict(response.usage)
        cost = cost_of(self.cfg, model, u)
        self.db.log_call(reel_id=reel_id, stage=stage, model=model, usage=u, cost=cost)
        return cost

    def parse(self, *, stage: str, model: str, system: str, content: list[dict] | str,
              output_format: type[T], effort: str, max_tokens: int,
              reel_id: int | None = None) -> T:
        """One structured-output call. Raises BudgetExceeded / LLMError."""
        self.check_budget()
        kwargs: dict[str, Any] = dict(
            model=model,
            max_tokens=max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": content}],
            output_format=output_format,
            output_config={"effort": effort},
        )
        try:
            if model in FALLBACK_MODELS:
                resp = self.client.beta.messages.parse(
                    betas=[FALLBACK_BETA], fallbacks="default", **kwargs)
            else:
                resp = self.client.messages.parse(**kwargs)
        except anthropic.APIStatusError as e:
            raise LLMError(f"{stage}: API error {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise LLMError(f"{stage}: network error: {e}") from e
        self.record(resp, stage, reel_id)
        if resp.stop_reason == "refusal":
            cat = getattr(getattr(resp, "stop_details", None), "category", None)
            raise LLMError(f"{stage}: model declined (category={cat})")
        if resp.stop_reason == "max_tokens" or resp.parsed_output is None:
            raise LLMError(f"{stage}: no parsed output (stop_reason={resp.stop_reason})")
        return resp.parsed_output
