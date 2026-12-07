import os
import asyncio
import random
from contextlib import asynccontextmanager

import psycopg
import redis
import json as _json
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import StreamingResponse
from fastapi.middleware.cors import CORSMiddleware
from alerts import install_alert_routes
from auth import build_auth_dependency, install_auth_routes
from llm_usage import summarize_usage
from telemetry import (
    active_faults,
    get_active_run_id,
    initialize_incident_tables,
    install_fault_routes,
)
from diagnosis import (
    initialize_diagnosis_tables,
    install_diagnosis_routes,
    record_app_log,
)
from remediation.predictor import ACTIVE_ML_MODEL
from remediation.tools import initialize_remediation_tables
from remediation.routes import install_remediation_routes
from bandit import install_evaluation_routes

DATABASE_URL = os.environ.get(
    "DATABASE_URL", "postgresql://sre:sre_local_only@localhost:5432/sre_demo"
)
REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
DEMO_API_TOKEN = os.environ.get("DEMO_API_TOKEN", "local-dev-token")
PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://localhost:9090")
LOKI_URL = os.environ.get("LOKI_URL", "http://localhost:3100")
PARTIAL_MSGS = [
    "Intermittent Redis socket timeout on cache:6379 (partial cache degradation)",
    "Redis read timed out on cache:6379 for some keys; other reads succeed",
    "Flaky cache: socket reset by peer on cache:6379, retry succeeded elsewhere",
]
DB_MSGS = [
    "OperationalError: connection to PostgreSQL server at db:5432 failed: timeout expired (HTTP 503)",
    "psycopg.OperationalError: could not connect to db:5432: connection refused (HTTP 503)",
    "PostgreSQL db:5432 not accepting connections: server closed the connection unexpectedly (HTTP 503)",
]
CACHE_MSGS = [
    "RedisError: Timeout reading from socket cache:6379 during key set/get sre-demo:last-read (HTTP 503)",
    "redis.exceptions.ConnectionError: Error connecting to cache:6379 (HTTP 503)",
    "Redis ping to cache:6379 timed out while writing sre-demo:last-read (HTTP 503)",
]
API500_MSGS = [
    "Unhandled RuntimeError in route handler GET /api/summary: worker serialization failure (HTTP 500)",
    "Unhandled KeyError in GET /api/summary handler: response builder crashed (HTTP 500)",
    "Unhandled ValueError in GET /api/summary: invalid payload while rendering (HTTP 500)",
]


def _partial_hit() -> bool:
    """Intermittent failure: roughly 20-40% of requests fail, drawn independently (not a fixed counter)."""
    return random.random() < random.uniform(0.2, 0.4)


@asynccontextmanager
async def lifespan(app: FastAPI):
    with psycopg.connect(DATABASE_URL) as connection:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS demo_items "
            "(id SERIAL PRIMARY KEY, name TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO demo_items (name) "
            "SELECT 'sample service is running' "
            "WHERE NOT EXISTS (SELECT 1 FROM demo_items)"
        )
    initialize_incident_tables(DATABASE_URL)
    initialize_diagnosis_tables(DATABASE_URL)
    initialize_remediation_tables(DATABASE_URL)
    yield


app = FastAPI(title="SRE Agent. Autonomous Operations API", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:8080", "http://127.0.0.1:8080"],
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["*"],
)
install_fault_routes(app, DATABASE_URL, DEMO_API_TOKEN, PROMETHEUS_URL)
install_diagnosis_routes(app, DATABASE_URL, DEMO_API_TOKEN, PROMETHEUS_URL, LOKI_URL)
install_remediation_routes(app, DATABASE_URL, DEMO_API_TOKEN, PROMETHEUS_URL, LOKI_URL)
install_evaluation_routes(
    app,
    DATABASE_URL,
    DEMO_API_TOKEN,
    lambda: ACTIVE_ML_MODEL["metrics"] if ACTIVE_ML_MODEL["trained"] else {},
)


require_demo_auth = build_auth_dependency(DEMO_API_TOKEN)
install_auth_routes(app, DEMO_API_TOKEN)
install_alert_routes(app, DATABASE_URL, PROMETHEUS_URL, LOKI_URL, require_demo_auth)


@app.get("/health")
def health():
    run_id = get_active_run_id()
    if "compound_db_latency" in active_faults:
        record_app_log(
            database_url=DATABASE_URL,
            loki_url=LOKI_URL,
            level="ERROR",
            component="database",
            evidence_id="log-db-health-fail",
            message=f"Health check failed: PostgreSQL connection timed out after {random.randint(1800, 2600)}ms on db:5432",
            route="/health",
            run_id=run_id,
        )
        raise HTTPException(status_code=503, detail="Database health check failed")
    if "partial_cache_degradation" in active_faults and _partial_hit():
        record_app_log(
            database_url=DATABASE_URL,
            loki_url=LOKI_URL,
            level="WARN",
            component="cache",
            evidence_id="log-cache-partial-degrade",
            message=random.choice(PARTIAL_MSGS),
            route="/health",
            run_id=run_id,
        )
        raise HTTPException(status_code=503, detail="Partial cache degradation health check failed")
    if "database_unavailable" in active_faults:
        record_app_log(
            database_url=DATABASE_URL,
            loki_url=LOKI_URL,
            level="ERROR",
            component="database",
            evidence_id="log-db-health-fail",
            message="Health check failed: PostgreSQL connection refused or timed out on db:5432",
            route="/health",
            run_id=run_id,
        )
        raise HTTPException(status_code=503, detail="Database health check failed")
    if "cache_unavailable" in active_faults:
        record_app_log(
            database_url=DATABASE_URL,
            loki_url=LOKI_URL,
            level="ERROR",
            component="cache",
            evidence_id="log-cache-health-fail",
            message="Health check failed: Redis ping timed out on cache:6379",
            route="/health",
            run_id=run_id,
        )
        raise HTTPException(status_code=503, detail="Cache health check failed")
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=2) as connection:
            connection.execute("SELECT 1")
        redis_client = redis.Redis.from_url(REDIS_URL, socket_connect_timeout=2)
        redis_client.ping()
        return {"status": "healthy", "database": "ok", "cache": "ok"}
    except (psycopg.Error, redis.RedisError, OSError, RuntimeError, ValueError) as error:
        record_app_log(
            database_url=DATABASE_URL,
            loki_url=LOKI_URL,
            level="ERROR",
            component="api",
            evidence_id="log-dependency-exception",
            message=f"Health check dependency failure: {error}",
            route="/health",
            run_id=run_id,
        )
        raise HTTPException(status_code=503, detail="A dependency is unavailable") from error


@app.get("/api/summary")
async def summary(
    fast_sim: bool = Query(default=False, description="Fast simulation mode for batch evaluation"),
    _user: str = Depends(require_demo_auth),
):
    run_id = get_active_run_id()
    try:
        if "compound_db_latency" in active_faults:
            # Held-out fault = two ordinary symptoms at once (slow handler + DB timeout). It emits the SAME
            # evidence ids as the single faults; there is no special "compound" marker for the agent to read.
            delay_sec = random.uniform(0.03, 0.08) if fast_sim else random.uniform(1.5, 2.5)
            await asyncio.sleep(delay_sec)
            record_app_log(
                database_url=DATABASE_URL,
                loki_url=LOKI_URL,
                level="WARN",
                component="api",
                evidence_id="log-api-slow-route",
                message=f"GET /api/summary took {int(delay_sec * 1000) + random.randint(5, 40)}ms (exceeds 180ms normal baseline)",
                route="/api/summary",
                run_id=run_id,
            )
            record_app_log(
                database_url=DATABASE_URL,
                loki_url=LOKI_URL,
                level="ERROR",
                component="database",
                evidence_id="log-db-conn-error",
                message=random.choice(DB_MSGS),
                route="/api/summary",
                run_id=run_id,
            )
            raise HTTPException(status_code=503, detail="Database dependency unavailable (503)")
        if "partial_cache_degradation" in active_faults and _partial_hit():
            record_app_log(
                database_url=DATABASE_URL,
                loki_url=LOKI_URL,
                level="WARN",
                component="cache",
                evidence_id="log-cache-partial-degrade",
                message=random.choice(PARTIAL_MSGS),
                route="/api/summary",
                run_id=run_id,
            )
            raise HTTPException(status_code=503, detail="Partial cache degradation intermittent failure (503)")
        if "api_worker_hang" in active_faults:
            # Novel fault of the hard benchmark: the worker pool is saturated, so requests queue up and a share of
            # them time out with a 504. Only restarting the workers (`restart_api_worker`) clears it.
            delay_sec = random.uniform(0.03, 0.08) if fast_sim else random.uniform(0.6, 1.0)
            await asyncio.sleep(delay_sec)
            record_app_log(
                database_url=DATABASE_URL,
                loki_url=LOKI_URL,
                level="ERROR",
                component="api",
                evidence_id="log-worker-hang",
                message=f"Worker pool saturated: request queued {int(delay_sec * 1000)}ms with 0 idle workers (worker {random.randint(1, 4)}/4 unresponsive)",
                route="/api/summary",
                run_id=run_id,
            )
            if random.random() < 0.6:
                raise HTTPException(status_code=504, detail="Upstream worker timeout (504)")
        if "api_latency" in active_faults:
            delay_sec = random.uniform(0.03, 0.08) if fast_sim else random.uniform(1.5, 2.5)
            await asyncio.sleep(delay_sec)
            record_app_log(
                database_url=DATABASE_URL,
                loki_url=LOKI_URL,
                level="WARN",
                component="api",
                evidence_id="log-api-slow-route",
                message=f"GET /api/summary took {int(delay_sec * 1000) + random.randint(2, 30)}ms (exceeds 180ms normal baseline; upstream DB/cache healthy)",
                route="/api/summary",
                run_id=run_id,
            )
        if "api_error_spike" in active_faults:
            record_app_log(
                database_url=DATABASE_URL,
                loki_url=LOKI_URL,
                level="ERROR",
                component="api",
                evidence_id="log-api-unhandled-500",
                message=random.choice(API500_MSGS),
                route="/api/summary",
                run_id=run_id,
            )
            if random.random() < random.uniform(0.85, 1.0):
                raise HTTPException(status_code=500, detail="Internal API handler error (500)")
        if "database_unavailable" in active_faults:
            record_app_log(
                database_url=DATABASE_URL,
                loki_url=LOKI_URL,
                level="ERROR",
                component="database",
                evidence_id="log-db-conn-error",
                message=random.choice(DB_MSGS),
                route="/api/summary",
                run_id=run_id,
            )
            raise HTTPException(status_code=503, detail="Database dependency unavailable (503)")
        if "cache_unavailable" in active_faults:
            record_app_log(
                database_url=DATABASE_URL,
                loki_url=LOKI_URL,
                level="ERROR",
                component="cache",
                evidence_id="log-cache-conn-error",
                message=random.choice(CACHE_MSGS),
                route="/api/summary",
                run_id=run_id,
            )
            raise HTTPException(status_code=503, detail="Cache dependency unavailable (503)")

        with psycopg.connect(DATABASE_URL, connect_timeout=2) as connection:
            # Real infrastructure chaos: when `pg_slow_query` is on, this really runs `SELECT pg_sleep(n)` on the DB.
            from remediation.chaos import apply_active_pg_chaos_if_enabled

            apply_active_pg_chaos_if_enabled(connection)
            row = connection.execute(
                "SELECT name FROM demo_items ORDER BY id LIMIT 1"
            ).fetchone()
        redis_client = redis.Redis.from_url(REDIS_URL, socket_connect_timeout=2)
        redis_client.set("sre-demo:last-read", row[0], ex=60)
        cached_value = redis_client.get("sre-demo:last-read")
        record_app_log(
            database_url=DATABASE_URL,
            loki_url=LOKI_URL,
            level="INFO",
            component="api",
            evidence_id="log-api-ok",
            message="GET /api/summary completed normally (DB read + Redis cache hit)",
            route="/api/summary",
            run_id=run_id,
        )
        return {"message": row[0], "cached": cached_value.decode("utf-8")}
    except HTTPException:
        raise
    except (psycopg.Error, redis.RedisError, OSError, RuntimeError, ValueError) as error:
        record_app_log(
            database_url=DATABASE_URL,
            loki_url=LOKI_URL,
            level="ERROR",
            component="api",
            evidence_id="log-unexpected-error",
            message=f"Unexpected error in /api/summary: {error}",
            route="/api/summary",
            run_id=run_id,
        )
        raise HTTPException(status_code=503, detail="A dependency is unavailable") from error


@app.get("/api/llm/usage", tags=["LLM cost and latency"])
def llm_usage(window_seconds: int = Query(default=3600, ge=60, le=86400), _user: str = Depends(require_demo_auth)):
    """Measured latency, tokens, errors and (when prices are configured) cost of Gemini calls."""
    return summarize_usage(window_seconds)


@app.get("/api/stream/telemetry", tags=["Telemetry & Streaming"])
async def stream_live_telemetry(_user: str = Depends(require_demo_auth)):
    """Real-time Server-Sent Events (SSE) stream pushing live health, fault state, and recent logs."""
    async def event_generator():
        from diagnosis.loki import RECENT_LOGS
        from telemetry import RECENT_REQUEST_SAMPLES
        for _ in range(30):
            # RECENT_REQUEST_SAMPLES is a deque of (timestamp, route, status, duration_sec) tuples.
            latencies = [float(s[3]) for s in list(RECENT_REQUEST_SAMPLES)[-20:]]
            p95 = sorted(latencies)[int(0.95 * (len(latencies) - 1))] if latencies else 0.0
            logs = list(RECENT_LOGS)
            payload = {
                "active_faults": sorted(active_faults),
                "healthy": not active_faults,
                "api_p95_latency_seconds": round(p95, 4),
                "recent_log_count": len(logs),
                "latest_log": logs[0] if logs else None,
            }
            yield f"data: {_json.dumps(payload)}\n\n"
            await asyncio.sleep(2.0)
    return StreamingResponse(event_generator(), media_type="text/event-stream")


@app.get("/api/chaos/status", tags=["Real Infrastructure Chaos"])
def get_real_chaos_status(_user: str = Depends(require_demo_auth)):
    from remediation.chaos import REAL_CHAOS_STATE
    return REAL_CHAOS_STATE


@app.post("/_test/chaos/pg_slow_query", tags=["Real Infrastructure Chaos"])
def inject_real_pg_slow_query(seconds: float = 1.5, _user: str = Depends(require_demo_auth)):
    from remediation.chaos import enable_pg_slow_query
    return enable_pg_slow_query(seconds)


@app.delete("/_test/chaos/pg_slow_query", tags=["Real Infrastructure Chaos"])
def clear_real_pg_slow_query(_user: str = Depends(require_demo_auth)):
    from remediation.chaos import clear_pg_slow_query
    return clear_pg_slow_query()


@app.post("/_test/chaos/redis_pause", tags=["Real Infrastructure Chaos"])
def inject_real_redis_pause(duration_ms: int = 1500, _user: str = Depends(require_demo_auth)):
    from remediation.chaos import trigger_redis_client_pause
    return trigger_redis_client_pause(REDIS_URL, duration_ms=duration_ms)
