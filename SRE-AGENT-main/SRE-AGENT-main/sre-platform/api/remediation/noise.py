"""Noisy / misleading evidence for the hard benchmark (off by default).

Real logs are incomplete and sometimes point at the wrong thing. When enabled, `corrupt_run_logs` is applied to
the log entries that the diagnosis step is about to read:

  * each distinct WARN/ERROR evidence id is DROPPED with probability `drop_prob` (the line never arrived, was
    sampled away, or was rotated out);
  * with probability `decoy_prob` ONE misleading WARN/ERROR line from a different fault family is ADDED (for
    example a stray Redis timeout during a database outage).

The corruption is deterministic given a seed. The benchmark seeds it from (suite seed, scenario, repetition,
attempt), so every policy faces exactly the same noise draw for the same incident and comparisons stay paired.
The noise only touches what the agent can see; the real fault, the fix and the HTTP verification are untouched.
"""

from __future__ import annotations

import random
from typing import Any

NOISE_STATE: dict[str, Any] = {
    "enabled": False,
    "drop_prob": 0.30,
    "decoy_prob": 0.25,
    "rng": random.Random(0),
}

# Each decoy is a plausible, individually harmless-looking line from an unrelated fault family.
DECOY_LOGS: list[dict[str, str]] = [
    {
        "evidence_id": "log-cache-partial-degrade",
        "level": "WARN",
        "component": "cache",
        "route": "/api/summary",
        "message": "Redis socket timeout after 5002ms on cache:6379 (client retried once)",
    },
    {
        "evidence_id": "log-api-slow-route",
        "level": "WARN",
        "component": "api",
        "route": "/api/summary",
        "message": "GET /api/summary took 412ms (exceeds 180ms normal baseline)",
    },
    {
        "evidence_id": "log-db-conn-error",
        "level": "ERROR",
        "component": "database",
        "route": "/api/summary",
        "message": "psycopg.OperationalError: connection pool: could not obtain a connection within 3000ms",
    },
    {
        "evidence_id": "log-api-unhandled-500",
        "level": "ERROR",
        "component": "api",
        "route": "/api/summary",
        "message": "Unhandled exception in GET /api/summary: KeyError('session') (isolated request)",
    },
]


def configure_noise(enabled: bool, seed: int | None = None, drop_prob: float | None = None, decoy_prob: float | None = None) -> None:
    NOISE_STATE["enabled"] = bool(enabled)
    if drop_prob is not None:
        NOISE_STATE["drop_prob"] = float(drop_prob)
    if decoy_prob is not None:
        NOISE_STATE["decoy_prob"] = float(decoy_prob)
    if seed is not None:
        NOISE_STATE["rng"] = random.Random(seed)


def corrupt_log_entries(
    entries: list[dict[str, Any]],
    rng: random.Random,
    drop_prob: float,
    decoy_prob: float,
) -> list[dict[str, Any]]:
    """Pure function: returns a corrupted copy of `entries` (no global state)."""
    abnormal_ids = sorted({e["evidence_id"] for e in entries if e.get("level") in {"WARN", "ERROR"}})
    dropped = {ev_id for ev_id in abnormal_ids if rng.random() < drop_prob}
    kept = [e for e in entries if e.get("evidence_id") not in dropped]
    if rng.random() < decoy_prob:
        present = {e.get("evidence_id") for e in kept}
        choices = [d for d in DECOY_LOGS if d["evidence_id"] not in present]
        if choices:
            decoy: dict[str, Any] = dict(rng.choice(choices))
            template = entries[0] if entries else {}
            decoy["run_id"] = template.get("run_id")
            decoy["created_at"] = template.get("created_at", "")
            kept = [decoy] + kept
    return kept


def corrupt_run_logs(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Hook called by `diagnosis.loki.build_enriched_evidence`. A no-op unless noise is enabled."""
    if not NOISE_STATE["enabled"]:
        return entries
    return corrupt_log_entries(entries, NOISE_STATE["rng"], NOISE_STATE["drop_prob"], NOISE_STATE["decoy_prob"])
