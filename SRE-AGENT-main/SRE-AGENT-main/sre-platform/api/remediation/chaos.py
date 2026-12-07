"""Real infrastructure chaos fault injection (PostgreSQL pg_sleep & Redis CLIENT PAUSE).

Provides genuine database and cache infrastructure faults alongside reversible local switches:
- `pg_slow_query`: executes a real PostgreSQL `SELECT pg_sleep(seconds)` query on `/api/summary`.
- `redis_client_pause`: sends a real Redis `CLIENT PAUSE <ms> ALL` protocol command to `cache:6379`.
"""

from typing import Any

import psycopg
import redis

REAL_CHAOS_STATE: dict[str, Any] = {
    "pg_slow_query_seconds": 0.0,
    "last_redis_pause_ms": 0,
    "history": [],
}


def enable_pg_slow_query(seconds: float = 1.5) -> dict[str, Any]:
    clamped = max(0.0, min(5.0, float(seconds)))
    REAL_CHAOS_STATE["pg_slow_query_seconds"] = clamped
    REAL_CHAOS_STATE["history"].append({"mode": "pg_slow_query", "seconds": clamped})
    return {"mode": "pg_slow_query", "active": clamped > 0, "seconds": clamped}


def clear_pg_slow_query() -> dict[str, Any]:
    REAL_CHAOS_STATE["pg_slow_query_seconds"] = 0.0
    return {"mode": "pg_slow_query", "active": False, "seconds": 0.0}


def trigger_redis_client_pause(redis_url: str, duration_ms: int = 1500) -> dict[str, Any]:
    """Send a real Redis `CLIENT PAUSE <ms> ALL` command over TCP to pause Redis processing."""
    clamped = max(100, min(5000, int(duration_ms)))
    try:
        client = redis.Redis.from_url(redis_url, socket_connect_timeout=2, socket_timeout=2)
        client.execute_command("CLIENT", "PAUSE", clamped, "ALL")
        REAL_CHAOS_STATE["last_redis_pause_ms"] = clamped
        REAL_CHAOS_STATE["history"].append({"mode": "redis_client_pause", "duration_ms": clamped, "applied": True})
        return {"mode": "redis_client_pause", "applied": True, "duration_ms": clamped}
    except (redis.RedisError, OSError, ValueError) as err:
        return {"mode": "redis_client_pause", "applied": False, "duration_ms": clamped, "error": str(err)}


def apply_active_pg_chaos_if_enabled(connection: Any) -> float:
    """If `pg_slow_query` is active, run an actual PostgreSQL `SELECT pg_sleep(%s)` on the DB connection."""
    delay = float(REAL_CHAOS_STATE.get("pg_slow_query_seconds", 0.0))
    if delay > 0.0:
        try:
            connection.execute("SELECT pg_sleep(%s)", (delay,))
        except (psycopg.Error, OSError, ValueError):
            pass
    return delay
