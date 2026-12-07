from urllib.error import HTTPError, URLError
"""Loki log integration, Gemini AI grounded diagnosis, feature extraction, Brier calibration, regret formula, and small-sample statistics."""

import json
import time
import uuid
from collections import deque
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import psycopg

from telemetry import (
    get_active_run_id,
    load_combined_telemetry,
)

# In-memory ring buffer for recent structured logs (fast access + offline fallback alongside Loki & Postgres)
RECENT_LOGS: deque[dict[str, Any]] = deque(maxlen=250)

DIAGNOSIS_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "SRE Agent Diagnosis",
    "type": "object",
    "additionalProperties": False,
    "required": [
        "diagnosis_id",
        "run_id",
        "summary",
        "root_cause",
        "confidence",
        "evidence_refs",
    ],
    "properties": {
        "diagnosis_id": {"type": "string", "minLength": 1},
        "run_id": {"type": "string", "minLength": 1},
        "summary": {"type": "string", "minLength": 1},
        "root_cause": {
            "type": "object",
            "additionalProperties": False,
            "required": ["component", "cause"],
            "properties": {
                "component": {"type": "string", "minLength": 1},
                "cause": {"type": "string", "minLength": 1},
            },
        },
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "evidence_refs": {
            "type": "array",
            "items": {"type": "string", "minLength": 1},
            "minItems": 1,
            "uniqueItems": True,
        },
        "alternative_hypotheses": {"type": "array", "items": {"type": "string"}},
        "limitations": {"type": "array", "items": {"type": "string"}},
    },
}

DEFAULT_DIAGNOSIS_PROMPT = """# Diagnosis prompt (evidence-grounded)

You are diagnosing an incident in a local sample service (`Browser -> Nginx -> FastAPI -> PostgreSQL + Redis`).
Use ONLY the supplied telemetry and log signals below.
Do NOT infer that a test fault was injected unless the evidence explicitly says so.
Do NOT invent metrics, logs, causes, or evidence identifiers.

Return exactly one JSON object matching `schemas/diagnosis.schema.json`, with no Markdown fences or extra prose.
- Set `root_cause.component` to one of: `"api"`, `"database"`, `"cache"`, or `"none"` (if healthy).
- Cite every factual claim using `evidence_refs` (must be exact `evidence_id` values from the input `signals` list).
- If the evidence is insufficient or sample size is small, state that in `limitations`, calibrate your `confidence` (0 to 1) honestly, and list plausible `alternative_hypotheses`.

Telemetry:

```json
{{MOCK_TELEMETRY_JSON}}
```
"""

# Ground-truth rubric used ONLY after diagnosis completes to evaluate accuracy, Brier score, and regret.
SCENARIO_GROUND_TRUTH = {
    "api_latency": {
        "expected_component": "api",
        "expected_keywords": ["latency", "slow", "delay", "duration", "p95", "summary"],
    },
    "database_unavailable": {
        "expected_component": "database",
        "expected_keywords": ["database", "postgres", "db", "connection", "503", "pool", "timeout"],
    },
    "cache_unavailable": {
        "expected_component": "cache",
        "expected_keywords": ["cache", "redis", "503", "socket", "timeout"],
    },
    "partial_cache_degradation": {
        "expected_component": "cache",
        "expected_keywords": ["cache", "redis", "partial", "intermittent", "degradation", "timeout", "503"],
    },
    "compound_db_latency": {
        "expected_component": "database",
        "expected_keywords": ["database", "postgres", "latency", "503", "timeout"],
    },
    "api_error_spike": {
        "expected_component": "api",
        "expected_keywords": ["500", "5xx", "error", "exception", "runtimeerror", "handler", "spike"],
    },
    "api_worker_hang": {
        "expected_component": "api",
        "expected_keywords": ["worker", "hang", "hung", "504", "pool", "unresponsive", "saturated", "timeout"],
    },
    "healthy_none": {
        "expected_component": "none",
        "expected_keywords": ["healthy", "normal", "no fault", "ok", "nominal"],
    },
}


def initialize_diagnosis_tables(database_url: str) -> None:
    with psycopg.connect(database_url) as connection:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS application_logs (
                id BIGSERIAL PRIMARY KEY,
                run_id TEXT,
                level TEXT NOT NULL,
                component TEXT NOT NULL,
                evidence_id TEXT NOT NULL,
                route TEXT NOT NULL,
                message TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS diagnoses (
                id BIGSERIAL PRIMARY KEY,
                diagnosis_id TEXT NOT NULL UNIQUE,
                run_id TEXT NOT NULL,
                incident_id BIGINT,
                scenario_id_ground_truth TEXT NOT NULL,
                provider TEXT NOT NULL,
                diagnosis_json JSONB NOT NULL,
                evidence_json JSONB NOT NULL,
                features_json JSONB NOT NULL,
                diagnosis_correct BOOLEAN NOT NULL,
                brier_score_component DOUBLE PRECISION NOT NULL,
                instant_regret DOUBLE PRECISION NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )"""
        )


def push_log_to_loki(loki_url: str, entry: dict[str, Any]) -> bool:
    """Push a structured log entry to Grafana Loki HTTP API (/loki/api/v1/push)."""
    if not loki_url:
        return False
    url = f"{loki_url.rstrip('/')}/loki/api/v1/push"
    ns_timestamp = str(int(time.time() * 1_000_000_000))
    payload = {
        "streams": [
            {
                "stream": {
                    "service": "sre-agent-api",
                    "level": entry["level"],
                    "component": entry["component"],
                    "evidence_id": entry["evidence_id"],
                },
                "values": [[ns_timestamp, json.dumps(entry)]],
            }
        ]
    }
    try:
        req = Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req, timeout=0.6) as resp:
            return 200 <= resp.status < 300
    except (URLError, HTTPError, TimeoutError, OSError, ValueError):
        return False


def query_loki_logs(loki_url: str, logql: str = '{service="sre-agent-api"}', limit: int = 30) -> list[dict[str, Any]]:
    """Query recent logs from Grafana Loki via LogQL."""
    if not loki_url:
        return []
    params = urlencode({"query": logql, "limit": limit})
    url = f"{loki_url.rstrip('/')}/loki/api/v1/query_range?{params}"
    try:
        with urlopen(url, timeout=1.2) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        results = data.get("data", {}).get("result", [])
        parsed: list[dict[str, Any]] = []
        for stream in results:
            labels = stream.get("stream", {})
            for ts_ns, raw_line in stream.get("values", []):
                try:
                    item = json.loads(raw_line)
                except (json.JSONDecodeError, TypeError, ValueError):
                    item = {
                        "level": labels.get("level", "INFO"),
                        "component": labels.get("component", "api"),
                        "evidence_id": labels.get("evidence_id", "log-loki-line"),
                        "message": raw_line,
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    }
                parsed.append(item)
        return parsed[:limit]
    except (URLError, HTTPError, TimeoutError, OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
        return []


def record_app_log(
    database_url: str,
    loki_url: str,
    level: str,
    component: str,
    evidence_id: str,
    message: str,
    route: str = "/api/summary",
    run_id: str | None = None,
) -> dict[str, Any]:
    """Write structured log to in-memory buffer, PostgreSQL application_logs, and Grafana Loki."""
    now_iso = datetime.now(timezone.utc).isoformat()
    entry = {
        "run_id": run_id or get_active_run_id(),
        "level": level,
        "component": component,
        "evidence_id": evidence_id,
        "route": route,
        "message": message,
        "created_at": now_iso,
    }
    RECENT_LOGS.appendleft(entry)
    try:
        with psycopg.connect(database_url, connect_timeout=1) as connection:
            connection.execute(
                "INSERT INTO application_logs (run_id, level, component, evidence_id, route, message) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (entry["run_id"], level, component, evidence_id, route, message),
            )
    except (psycopg.Error, OSError, ValueError):
        pass
    push_log_to_loki(loki_url, entry)
    return entry


def build_enriched_evidence(
    database_url: str,
    prometheus_url: str,
    loki_url: str,
    run_id: str | None = None,
) -> dict[str, Any]:
    """
    Assemble live Prometheus metrics + structured application logs for AI diagnosis.
    CRITICAL CONTRACT: Never include active_faults or scenario_id ground truth in this payload.
    """
    telemetry = load_combined_telemetry(prometheus_url)
    effective_run_id = run_id or get_active_run_id() or f"run-adhoc-{uuid.uuid4().hex[:8]}"

    signals: list[dict[str, Any]] = []
    metric_specs = [
        ("api_up", "prom-api-up", "prom_api_up", "ratio", 1.0),
        ("request_rate_per_second", "prom-request-rate", "prom_request_rate", "req/s", 0.5),
        ("p95_latency_seconds", "prom-api-p95-latency", "prom_api_p95_latency_seconds", "seconds", 0.18),
        ("http_5xx_per_second", "prom-api-5xx-rate", "prom_api_5xx_per_second", "req/s", 0.0),
    ]
    for key, ev_id, metric_name, unit, baseline in metric_specs:
        val = telemetry.get(key)
        if val is not None:
            signals.append(
                {
                    "evidence_id": ev_id,
                    "kind": "metric",
                    "metric": metric_name,
                    "name": metric_name,
                    "value": val,
                    "unit": unit,
                    "normal_baseline": baseline,
                }
            )

    # Fetch recent structured logs (filtered to the current run_id if active, or last 15 logs)
    recent_logs = list(RECENT_LOGS)
    if not recent_logs:
        try:
            with psycopg.connect(database_url, connect_timeout=1) as connection:
                rows = connection.execute(
                    "SELECT run_id, level, component, evidence_id, route, message, created_at "
                    "FROM application_logs ORDER BY id DESC LIMIT 20"
                ).fetchall()
                recent_logs = [
                    {
                        "run_id": r[0],
                        "level": r[1],
                        "component": r[2],
                        "evidence_id": r[3],
                        "route": r[4],
                        "message": r[5],
                        "created_at": r[6].isoformat() if r[6] else "",
                    }
                    for r in rows
                ]
        except (psycopg.Error, OSError, ValueError):
            recent_logs = []

    # Filter logs matching the active run_id if available, otherwise take recent WARN/ERROR logs
    run_logs = [log for log in recent_logs if run_id and log.get("run_id") == run_id]
    if not run_logs and get_active_run_id():
        active_rid = get_active_run_id()
        run_logs = [log for log in recent_logs if log.get("run_id") == active_rid]
    if not run_logs:
        run_logs = recent_logs[:8]

    # Hard benchmark only: incomplete / misleading logs (a no-op unless `remediation.noise` is enabled).
    from remediation.noise import corrupt_run_logs

    run_logs = corrupt_run_logs(run_logs)

    seen_log_ids: set[str] = set()
    for log_entry in run_logs:
        ev_id = log_entry["evidence_id"]
        # Only attach non-OK logs when abnormal logs exist, or attach log-api-ok if everything is healthy
        has_errors = any(l["level"] in {"WARN", "ERROR"} for l in run_logs)
        if has_errors and ev_id == "log-api-ok":
            continue
        if ev_id in seen_log_ids:
            continue
        seen_log_ids.add(ev_id)
        signals.append(
            {
                "evidence_id": ev_id,
                "kind": "log",
                "metric": f"log_{log_entry['component']}_{log_entry['level'].lower()}",
                "name": f"log_{log_entry['component']}_{log_entry['level'].lower()}",
                "value": f"[{log_entry['level']}] {log_entry['route']}: {log_entry['message']}",
                "unit": "text",
            }
        )

    return {
        "run_id": effective_run_id,
        "service": "api",
        "observed_at": telemetry["observed_at"],
        "signals": signals,
    }

