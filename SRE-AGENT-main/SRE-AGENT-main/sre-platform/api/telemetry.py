"""Observability, controlled fault injection, auditable auto-incident logging, and persistence routes."""
from urllib.error import HTTPError, URLError

import json
import math
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import urlencode
from urllib.request import urlopen

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Response
from auth import build_auth_dependency
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from psycopg.types.json import Jsonb

active_faults: set[str] = set()
active_scenario_runs: dict[str, str] = {}
SUPPORTED_FAULTS = {
    "api_latency",
    "database_unavailable",
    "cache_unavailable",
    "api_error_spike",
    "partial_cache_degradation",
    "compound_db_latency",
    "api_worker_hang",
}

SCENARIO_DESCRIPTIONS = {
    "api_latency": "Controlled 2000ms latency delay injected on GET /api/summary",
    "database_unavailable": "Controlled PostgreSQL dependency unavailability (HTTP 503)",
    "cache_unavailable": "Controlled Redis cache dependency unavailability (HTTP 503)",
    "api_error_spike": "Controlled internal server error spike (HTTP 500) on GET /api/summary",
    "partial_cache_degradation": "Hard scenario: intermittent Redis cache timeouts (30% HTTP 503 failures) unless fully restored",
    "compound_db_latency": "Held-out compound fault: PostgreSQL unavailability (503) combined with high API latency (+2000ms)",
    "api_worker_hang": "Novel fault (hard benchmark): the API worker pool hangs; slow responses and HTTP 504 timeouts until the workers are restarted",
}

# Rolling in-process request sample window (timestamp, route, status_code, duration_sec)
# Ensures /api/telemetry and /api/diagnosis/evidence immediately reflect traffic even before Prometheus 1m rate window warms up.
RECENT_REQUEST_SAMPLES: deque[tuple[float, str, int, float]] = deque(maxlen=500)

REQUESTS = Counter(
    "sre_http_requests_total",
    "HTTP requests received by the sample API",
    ["method", "route", "status_code"],
)
REQUEST_DURATION = Histogram(
    "sre_http_request_duration_seconds",
    "HTTP request duration in seconds",
    ["method", "route"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10),
)


def get_active_run_id() -> str | None:
    """Return the most recent active run_id if a fault scenario is currently active."""
    if not active_faults:
        return None
    for scenario in sorted(active_faults):
        if scenario in active_scenario_runs:
            return active_scenario_runs[scenario]
    return None


def record_synthetic_sample(route: str, status_code: int, duration_sec: float) -> None:
    """Record a request sample in both Prometheus metrics and rolling 60s window."""
    now = time.time()
    RECENT_REQUEST_SAMPLES.append((now, route, status_code, duration_sec))
    REQUESTS.labels("GET", route, str(status_code)).inc()
    REQUEST_DURATION.labels("GET", route).observe(duration_sec)


def compute_local_rolling_telemetry(window_sec: float = 60.0) -> dict[str, float | None]:
    """Compute fallback p95 latency, request rate, and 5xx rate from the rolling 60s window."""
    now = time.time()
    cutoff = now - window_sec
    recent = [s for s in RECENT_REQUEST_SAMPLES if s[0] >= cutoff]
    if not recent:
        return {
            "request_rate_per_second": None,
            "p95_latency_seconds": None,
            "http_5xx_per_second": None,
        }
    span = max(5.0, min(window_sec, now - recent[0][0] + 1.0))
    req_rate = round(len(recent) / span, 4)
    errors_5xx = sum(1 for s in recent if 500 <= s[2] < 600)
    err_rate = round(errors_5xx / span, 4)
    summary_durations = sorted(s[3] for s in recent if s[1] == "/api/summary")
    if not summary_durations:
        summary_durations = sorted(s[3] for s in recent)
    idx = min(len(summary_durations) - 1, max(0, math.ceil(0.95 * len(summary_durations)) - 1))
    p95 = round(summary_durations[idx], 4)
    return {
        "request_rate_per_second": req_rate,
        "p95_latency_seconds": p95,
        "http_5xx_per_second": err_rate,
    }


class IncidentCreate(BaseModel):
    scenario_id: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=2000)
    run_id: str | None = Field(default=None, max_length=120)
    actor: str = Field(default="operator", max_length=100)
    reason: str = Field(default="manual_incident_creation", max_length=500)


class IncidentUpdate(BaseModel):
    status: Literal["open", "acknowledged", "resolved"]


class ExperienceWrite(BaseModel):
    record: dict[str, Any]


def initialize_incident_tables(database_url: str) -> None:
    with psycopg.connect(database_url) as connection:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS incidents (
                id BIGSERIAL PRIMARY KEY,
                run_id TEXT,
                scenario_id TEXT NOT NULL,
                description TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'open'
                    CHECK (status IN ('open', 'acknowledged', 'resolved')),
                environment TEXT NOT NULL DEFAULT 'local-compose',
                actor TEXT NOT NULL DEFAULT 'local-demo-user',
                reason TEXT NOT NULL DEFAULT 'fault_injection',
                diagnosis_id TEXT,
                resolved_at TIMESTAMPTZ,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )"""
        )
        # Ensure -> columns exist if upgrading an existing DB volume
        for col_sql in [
            "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS run_id TEXT",
            "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS environment TEXT NOT NULL DEFAULT 'local-compose'",
            "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS actor TEXT NOT NULL DEFAULT 'local-demo-user'",
            "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS reason TEXT NOT NULL DEFAULT 'fault_injection'",
            "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS diagnosis_id TEXT",
            "ALTER TABLE incidents ADD COLUMN IF NOT EXISTS resolved_at TIMESTAMPTZ",
        ]:
            connection.execute(col_sql)

        connection.execute(
            """CREATE TABLE IF NOT EXISTS incident_events (
                id BIGSERIAL PRIMARY KEY,
                scenario_id TEXT NOT NULL,
                event_type TEXT NOT NULL CHECK (event_type IN ('injected', 'cleared')),
                details JSONB NOT NULL DEFAULT '{}'::jsonb,
                occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS experience_records (
                id BIGSERIAL PRIMARY KEY,
                run_id TEXT NOT NULL,
                scenario_id TEXT NOT NULL,
                record JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )"""
        )
        # Fault switches live in memory. If the API was restarted while a
        # switch was on, close its last persisted injection event and open incident.
        for scenario in SUPPORTED_FAULTS:
            last_event = connection.execute(
                "SELECT event_type FROM incident_events "
                "WHERE scenario_id = %s ORDER BY id DESC LIMIT 1",
                (scenario,),
            ).fetchone()
            if last_event and last_event[0] == "injected":
                connection.execute(
                    "INSERT INTO incident_events (scenario_id, event_type, details) "
                    "VALUES (%s, 'cleared', %s)",
                    (scenario, Jsonb({"source": "api_restart", "actor": "system_lifespan"})),
                )
            connection.execute(
                "UPDATE incidents SET status = 'resolved', resolved_at = NOW(), updated_at = NOW() "
                "WHERE scenario_id = %s AND status != 'resolved'",
                (scenario,),
            )


def query_prometheus_metric(prometheus_url: str, query: str) -> float | None:
    url = f"{prometheus_url.rstrip('/')}/api/v1/query?{urlencode({'query': query})}"
    try:
        with urlopen(url, timeout=2.5) as response:
            payload = json.loads(response.read().decode("utf-8"))
        results = payload.get("data", {}).get("result", [])
        if not results:
            return None
        value = float(results[0]["value"][1])
        return round(value, 4) if math.isfinite(value) else None
    except (URLError, HTTPError, TimeoutError, OSError, json.JSONDecodeError, ValueError, KeyError, TypeError):
        return None


def load_combined_telemetry(prometheus_url: str) -> dict[str, Any]:
    """Query Prometheus and seamlessly supplement missing/NaN windows with rolling in-process telemetry."""
    prom_up = query_prometheus_metric(prometheus_url, 'up{job="sre-agent-api"}')
    prom_req_rate = query_prometheus_metric(
        prometheus_url,
        'sum(rate(sre_http_requests_total{route!~"/metrics|/health|/api/telemetry"}[1m]))',
    )
    prom_p95 = query_prometheus_metric(
        prometheus_url,
        'histogram_quantile(0.95, sum(rate(sre_http_request_duration_seconds_bucket{route="/api/summary"}[1m])) by (le))',
    )
    prom_5xx = query_prometheus_metric(
        prometheus_url,
        'sum(rate(sre_http_requests_total{status_code=~"5..",route!~"/metrics|/health|/api/telemetry"}[1m]))',
    )
    local_metrics = compute_local_rolling_telemetry(60.0)

    # If a fault was just injected/cleared in the last 15s, prefer the fresh local rolling window
    # or the max of Prometheus and local so immediate dashboard checks are responsive.
    req_rate = prom_req_rate if prom_req_rate is not None and prom_req_rate > 0 else local_metrics["request_rate_per_second"]
    p95 = local_metrics["p95_latency_seconds"] if local_metrics["p95_latency_seconds"] is not None else prom_p95
    err_5xx = local_metrics["http_5xx_per_second"] if local_metrics["http_5xx_per_second"] is not None else prom_5xx

    return {
        "observed_at": datetime.now(timezone.utc).isoformat(),
        "api_up": prom_up if prom_up is not None else 1.0,
        "request_rate_per_second": req_rate,
        "p95_latency_seconds": p95,
        "http_5xx_per_second": err_5xx,
    }


def install_fault_routes(
    app: FastAPI, database_url: str, demo_token: str, prometheus_url: str
) -> None:
    verify_demo_token = build_auth_dependency(demo_token)

    @app.middleware("http")
    async def collect_request_metrics(request, call_next):
        started = time.perf_counter()
        status_code = "500"
        response = None
        try:
            response = await call_next(request)
            if (
                request.url.path == "/api/summary"
                and "api_error_spike" in active_faults
            ):
                response = JSONResponse(
                    status_code=500,
                    content={"detail": "Internal API handler error (500)"},
                )
            status_code = str(response.status_code)
            return response
        finally:
            elapsed = time.perf_counter() - started
            route_object = request.scope.get("route")
            route = getattr(route_object, "path", request.url.path)
            if route not in {"/metrics", "/health", "/api/telemetry", "/api/incidents/events", "/api/logs"}:
                REQUESTS.labels(request.method, route, status_code).inc()
                REQUEST_DURATION.labels(request.method, route).observe(elapsed)
                if route == "/api/summary":
                    RECENT_REQUEST_SAMPLES.append((time.time(), route, int(status_code), elapsed))

    @app.get("/metrics", include_in_schema=False)
    def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/api/telemetry")
    def telemetry(_user: str = Depends(verify_demo_token)):
        return load_combined_telemetry(prometheus_url)

    @app.get("/_test/faults", include_in_schema=False)
    def list_faults(_user: str = Depends(verify_demo_token)):
        return {
            "active_faults": sorted(active_faults),
            "active_runs": active_scenario_runs,
        }

    @app.put("/_test/faults/{scenario}")
    def inject_fault(scenario: str, user: str = Depends(verify_demo_token)):
        if scenario not in SUPPORTED_FAULTS:
            raise HTTPException(status_code=404, detail="Unknown local test scenario")
        if scenario in active_faults:
            return {
                "scenario": scenario,
                "active": True,
                "already_active": True,
                "run_id": active_scenario_runs.get(scenario),
            }
        # Reset recent samples so telemetry reflects the newly injected fault state cleanly
        RECENT_REQUEST_SAMPLES.clear()
        active_faults.add(scenario)
        run_id = f"run-{scenario.replace('_', '-')}-{uuid.uuid4().hex[:8]}"
        active_scenario_runs[scenario] = run_id
        description = SCENARIO_DESCRIPTIONS.get(scenario, f"Injected scenario: {scenario}")
        audit_details = {
            "source": "local_fault_injection",
            "run_id": run_id,
            "actor": user,
            "reason": "controlled_fault_injection",
            "environment": "local-compose",
        }
        with psycopg.connect(database_url) as connection:
            connection.execute(
                "INSERT INTO incident_events (scenario_id, event_type, details) "
                "VALUES (%s, 'injected', %s)",
                (scenario, Jsonb(audit_details)),
            )
            inc_row = connection.execute(
                "INSERT INTO incidents (run_id, scenario_id, description, status, environment, actor, reason) "
                "VALUES (%s, %s, %s, 'open', 'local-compose', %s, %s) RETURNING id",
                (run_id, scenario, description, user, "controlled_fault_injection"),
            ).fetchone()
        return {
            "scenario": scenario,
            "active": True,
            "run_id": run_id,
            "incident_id": inc_row[0] if inc_row else None,
        }

    @app.delete("/_test/faults/{scenario}")
    def clear_fault(scenario: str, user: str = Depends(verify_demo_token)):
        if scenario not in SUPPORTED_FAULTS:
            raise HTTPException(status_code=404, detail="Unknown local test scenario")
        if scenario not in active_faults:
            return {"scenario": scenario, "active": False, "was_active": False}
        active_faults.remove(scenario)
        run_id = active_scenario_runs.pop(scenario, None)
        RECENT_REQUEST_SAMPLES.clear()
        audit_details = {
            "source": "local_fault_injection",
            "run_id": run_id,
            "actor": user,
            "reason": "manual_or_automated_fault_clear",
            "environment": "local-compose",
        }
        with psycopg.connect(database_url) as connection:
            connection.execute(
                "INSERT INTO incident_events (scenario_id, event_type, details) "
                "VALUES (%s, 'cleared', %s)",
                (scenario, Jsonb(audit_details)),
            )
            connection.execute(
                "UPDATE incidents SET status = 'resolved', resolved_at = NOW(), updated_at = NOW() "
                "WHERE scenario_id = %s AND status != 'resolved'",
                (scenario,),
            )
        return {"scenario": scenario, "active": False, "cleared_run_id": run_id}

    @app.get("/api/incidents")
    def list_incidents(_user: str = Depends(verify_demo_token)):
        with psycopg.connect(database_url) as connection:
            rows = connection.execute(
                "SELECT id, run_id, scenario_id, description, status, environment, actor, reason, "
                "diagnosis_id, resolved_at, created_at, updated_at "
                "FROM incidents ORDER BY id DESC LIMIT 100"
            ).fetchall()
        return [incident_dict(row) for row in rows]

    @app.get("/api/incidents/events")
    def list_incident_events(_user: str = Depends(verify_demo_token)):
        with psycopg.connect(database_url) as connection:
            rows = connection.execute(
                "SELECT id, scenario_id, event_type, details, occurred_at "
                "FROM incident_events ORDER BY id DESC LIMIT 100"
            ).fetchall()
        return [
            {
                "id": row[0],
                "scenario_id": row[1],
                "event_type": row[2],
                "details": row[3],
                "occurred_at": row[4].isoformat(),
            }
            for row in rows
        ]

    @app.post("/api/incidents", status_code=201)
    def create_incident(payload: IncidentCreate, user: str = Depends(verify_demo_token)):
        run_id = payload.run_id or f"run-manual-{uuid.uuid4().hex[:8]}"
        with psycopg.connect(database_url) as connection:
            row = connection.execute(
                "INSERT INTO incidents (run_id, scenario_id, description, actor, reason) "
                "VALUES (%s, %s, %s, %s, %s) "
                "RETURNING id, run_id, scenario_id, description, status, environment, actor, reason, "
                "diagnosis_id, resolved_at, created_at, updated_at",
                (run_id, payload.scenario_id, payload.description, payload.actor or user, payload.reason),
            ).fetchone()
        return incident_dict(row)

    @app.get("/api/incidents/{incident_id}")
    def get_incident(incident_id: int, _user: str = Depends(verify_demo_token)):
        with psycopg.connect(database_url) as connection:
            row = connection.execute(
                "SELECT id, run_id, scenario_id, description, status, environment, actor, reason, "
                "diagnosis_id, resolved_at, created_at, updated_at "
                "FROM incidents WHERE id = %s",
                (incident_id,),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Incident not found")
        return incident_dict(row)

    @app.patch("/api/incidents/{incident_id}")
    def update_incident(
        incident_id: int,
        payload: IncidentUpdate,
        _user: str = Depends(verify_demo_token),
    ):
        with psycopg.connect(database_url) as connection:
            resolved_clause = ", resolved_at = NOW()" if payload.status == "resolved" else ""
            row = connection.execute(
                f"UPDATE incidents SET status = %s, updated_at = NOW(){resolved_clause} WHERE id = %s "
                "RETURNING id, run_id, scenario_id, description, status, environment, actor, reason, "
                "diagnosis_id, resolved_at, created_at, updated_at",
                (payload.status, incident_id),
            ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Incident not found")
        return incident_dict(row)

    @app.delete("/api/incidents/{incident_id}", status_code=204)
    def delete_incident(incident_id: int, _user: str = Depends(verify_demo_token)):
        with psycopg.connect(database_url) as connection:
            result = connection.execute("DELETE FROM incidents WHERE id = %s", (incident_id,))
        if result.rowcount == 0:
            raise HTTPException(status_code=404, detail="Incident not found")
        return Response(status_code=204)

    @app.post("/api/experiences", status_code=201)
    def write_experience(payload: ExperienceWrite, _user: str = Depends(verify_demo_token)):
        record = payload.record
        required = {"run_id", "scenario_id", "features", "chosen_action", "outcome"}
        missing = required.difference(record)
        if missing:
            raise HTTPException(
                status_code=422,
                detail=f"Experience record is missing fields: {', '.join(sorted(missing))}",
            )
        with psycopg.connect(database_url) as connection:
            row = connection.execute(
                "INSERT INTO experience_records (run_id, scenario_id, record) "
                "VALUES (%s, %s, %s) RETURNING id, created_at",
                (record["run_id"], record["scenario_id"], Jsonb(record)),
            ).fetchone()
        assert row is not None
        return {
            "id": row[0],
            "run_id": record["run_id"],
            "scenario_id": record["scenario_id"],
            "created_at": row[1].isoformat(),
        }

    @app.get("/api/experiences")
    def list_experiences(_user: str = Depends(verify_demo_token)):
        with psycopg.connect(database_url) as connection:
            rows = connection.execute(
                "SELECT id, run_id, scenario_id, record, created_at "
                "FROM experience_records ORDER BY id DESC LIMIT 100"
            ).fetchall()
        return [
            {
                "id": row[0],
                "run_id": row[1],
                "scenario_id": row[2],
                "record": row[3],
                "created_at": row[4].isoformat(),
            }
            for row in rows
        ]


def incident_dict(row) -> dict[str, Any]:
    created_at = row[10]
    resolved_at = row[9]
    duration_sec = None
    if created_at and resolved_at:
        duration_sec = round(max(0.0, (resolved_at - created_at).total_seconds()), 2)
    return {
        "id": row[0],
        "run_id": row[1],
        "scenario_id": row[2],
        "description": row[3],
        "status": row[4],
        "environment": row[5],
        "actor": row[6],
        "reason": row[7],
        "diagnosis_id": row[8],
        "resolved_at": resolved_at.isoformat() if resolved_at else None,
        "duration_seconds": duration_sec,
        "created_at": created_at.isoformat() if created_at else None,
        "updated_at": row[11].isoformat() if row[11] else None,
    }
