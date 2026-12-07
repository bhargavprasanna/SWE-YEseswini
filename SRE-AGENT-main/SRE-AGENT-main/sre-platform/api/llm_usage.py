"""LLM call metering: latency, tokens, errors, optional cost, and a per-hour call budget.

Every Gemini call (diagnosis and tool selection) is recorded here. `GET /api/llm/usage` summarises the recent window so
the cost and latency of the LLM path are measured instead of guessed. Prices are configuration, not code:
`GEMINI_PRICE_PER_1M_INPUT` and `GEMINI_PRICE_PER_1M_OUTPUT` (USD). With them unset, tokens and latency are reported and
`estimated_cost_usd` is null. `LLM_MAX_CALLS_PER_HOUR` (0 = unlimited) makes `check_budget` raise HTTP 429 so a loop or
an alert storm cannot run up an unbounded bill.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from typing import Any

from fastapi import HTTPException

_LOCK = threading.Lock()
_CALLS: deque[dict[str, Any]] = deque(maxlen=5000)


def record_llm_call(
    purpose: str,
    model: str | None,
    latency_seconds: float,
    prompt_tokens: int | None = None,
    completion_tokens: int | None = None,
    ok: bool = True,
    error: str | None = None,
    now: float | None = None,
) -> None:
    with _LOCK:
        _CALLS.append(
            {
                "ts": now if now is not None else time.time(),
                "purpose": purpose,
                "model": model,
                "latency_seconds": round(float(latency_seconds), 4),
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "ok": bool(ok),
                "error": (error or "")[:200] or None,
            }
        )


def reset_usage() -> None:
    with _LOCK:
        _CALLS.clear()


def tokens_from_usage_metadata(meta: Any) -> tuple[int | None, int | None]:
    """Accepts the REST `usageMetadata` dict or the SDK `usage_metadata` object."""
    if meta is None:
        return None, None
    if isinstance(meta, dict):
        return meta.get("promptTokenCount"), meta.get("candidatesTokenCount")
    return getattr(meta, "prompt_token_count", None), getattr(meta, "candidates_token_count", None)


def _percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, int(q * (len(ordered) - 1) + 0.5))], 4)


def summarize_usage(window_seconds: int = 3600, now: float | None = None) -> dict[str, Any]:
    moment = now if now is not None else time.time()
    with _LOCK:
        calls = [c for c in _CALLS if moment - c["ts"] <= window_seconds]
    ok_calls = [c for c in calls if c["ok"]]
    prompt = sum(c["prompt_tokens"] or 0 for c in calls)
    completion = sum(c["completion_tokens"] or 0 for c in calls)
    price_in = os.environ.get("GEMINI_PRICE_PER_1M_INPUT")
    price_out = os.environ.get("GEMINI_PRICE_PER_1M_OUTPUT")
    cost = None
    if price_in and price_out:
        cost = round(prompt / 1e6 * float(price_in) + completion / 1e6 * float(price_out), 6)
    by_model: dict[str, int] = {}
    for c in calls:
        by_model[c["model"] or "unknown"] = by_model.get(c["model"] or "unknown", 0) + 1
    return {
        "window_seconds": window_seconds,
        "calls": len(calls),
        "errors": len(calls) - len(ok_calls),
        "error_rate": round((len(calls) - len(ok_calls)) / len(calls), 4) if calls else None,
        "latency_p50_seconds": _percentile([c["latency_seconds"] for c in ok_calls], 0.5),
        "latency_p95_seconds": _percentile([c["latency_seconds"] for c in ok_calls], 0.95),
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "estimated_cost_usd": cost,
        "cost_note": None if cost is not None else "Set GEMINI_PRICE_PER_1M_INPUT and GEMINI_PRICE_PER_1M_OUTPUT to estimate cost.",
        "calls_by_model": by_model,
        "hourly_budget": int(os.environ.get("LLM_MAX_CALLS_PER_HOUR") or 0) or None,
    }


def check_budget(now: float | None = None) -> None:
    limit = int(os.environ.get("LLM_MAX_CALLS_PER_HOUR", "0") or 0)
    if limit and summarize_usage(3600, now)["calls"] >= limit:
        raise HTTPException(status_code=429, detail=f"LLM call budget of {limit} per hour is exhausted")
