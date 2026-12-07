"""FastAPI route registration for diagnosis, structured logs, and calibration endpoints."""

import uuid

import psycopg
from fastapi import Depends, FastAPI, Query
from auth import build_auth_dependency
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

from telemetry import active_faults, active_scenario_runs, record_synthetic_sample
from diagnosis.features import compute_diagnosis_evaluation_summary, execute_diagnosis_pipeline
from diagnosis.loki import RECENT_LOGS, build_enriched_evidence, query_loki_logs, record_app_log

class DiagnoseRequest(BaseModel):
    run_id: str | None = Field(default=None, description="Optional incident run_id to diagnose")
    use_live_llm: bool = Field(default=True, description="Use Gemini API when GEMINI_API_KEY is configured")


class BatchSimulationRequest(BaseModel):
    runs_per_scenario: int = Field(default=2, ge=1, le=10)
    use_live_llm: bool = Field(default=False, description="Use fast evidence-grounded analyzer for batch speed unless true")


def install_diagnosis_routes(
    app: FastAPI,
    database_url: str,
    demo_token: str,
    prometheus_url: str,
    loki_url: str,
) -> None:
    verify_demo_token = build_auth_dependency(demo_token)

    # Override / upgrade /api/diagnosis/evidence so it includes both Prometheus metrics AND Loki/structured logs
    app.router.routes = [
        r for r in app.router.routes if getattr(r, "path", "") != "/api/diagnosis/evidence"
    ]

    @app.get("/api/diagnosis/evidence")
    @app.get("/api/v1/diagnosis/evidence")
    def get_enriched_diagnosis_evidence(
        run_id: str | None = Query(default=None),
        _user: str = Depends(verify_demo_token),
    ):
        return build_enriched_evidence(database_url, prometheus_url, loki_url, run_id=run_id)

    @app.get("/api/logs")
    @app.get("/api/v1/logs")
    def get_application_logs(
        limit: int = Query(default=30, ge=1, le=200),
        component: str | None = Query(default=None),
        _user: str = Depends(verify_demo_token),
    ):
        loki_logs = query_loki_logs(loki_url, limit=limit)
        with psycopg.connect(database_url) as connection:
            if component:
                rows = connection.execute(
                    "SELECT id, run_id, level, component, evidence_id, route, message, created_at "
                    "FROM application_logs WHERE component = %s ORDER BY id DESC LIMIT %s",
                    (component, limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT id, run_id, level, component, evidence_id, route, message, created_at "
                    "FROM application_logs ORDER BY id DESC LIMIT %s",
                    (limit,),
                ).fetchall()
        db_logs = [
            {
                "id": r[0],
                "run_id": r[1],
                "level": r[2],
                "component": r[3],
                "evidence_id": r[4],
                "route": r[5],
                "message": r[6],
                "created_at": r[7].isoformat() if r[7] else None,
            }
            for r in rows
        ]
        return {
            "loki_connected": len(loki_logs) > 0,
            "logs": db_logs,
        }

    @app.post("/api/diagnose")
    @app.post("/api/v1/diagnose")
    def run_diagnosis(
        payload: DiagnoseRequest = DiagnoseRequest(),
        _user: str = Depends(verify_demo_token),
    ):
        return execute_diagnosis_pipeline(
            database_url=database_url,
            prometheus_url=prometheus_url,
            loki_url=loki_url,
            run_id=payload.run_id,
            use_live_llm=payload.use_live_llm,
        )

    @app.get("/api/diagnoses")
    @app.get("/api/v1/diagnoses")
    def list_diagnoses(_user: str = Depends(verify_demo_token)):
        with psycopg.connect(database_url) as connection:
            rows = connection.execute(
                "SELECT diagnosis_id, run_id, incident_id, scenario_id_ground_truth, provider, "
                "diagnosis_json, features_json, diagnosis_correct, brier_score_component, instant_regret, created_at "
                "FROM diagnoses ORDER BY id DESC LIMIT 100"
            ).fetchall()
        return [
            {
                "diagnosis_id": r[0],
                "run_id": r[1],
                "incident_id": r[2],
                "scenario_id_ground_truth": r[3],
                "provider": r[4],
                "diagnosis": r[5],
                "features": r[6],
                "diagnosis_correct": r[7],
                "brier_score_component": r[8],
                "instant_regret": r[9],
                "created_at": r[10].isoformat() if r[10] else None,
            }
            for r in rows
        ]

    @app.get("/api/evaluation/diagnosis")
    @app.get("/api/v1/evaluation/diagnosis")
    def get_diagnosis_evaluation(_user: str = Depends(verify_demo_token)):
        return compute_diagnosis_evaluation_summary(database_url)

    @app.post("/api/evaluation/simulate-batch")
    @app.post("/api/v1/evaluation/simulate-batch")
    def simulate_evaluation_batch(
        payload: BatchSimulationRequest = BatchSimulationRequest(),
        user: str = Depends(verify_demo_token),
    ):
        """
        Automated experiment runner:
        Cycles through all 4 scenarios (`api_latency`, `database_unavailable`, `cache_unavailable`, `api_error_spike`),
        injects each fault, records synthetic requests and structured logs, runs the AI diagnosis pipeline,
        clears the fault, and returns the updated calibration and regret statistics.
        """
        scenarios = ["api_latency", "database_unavailable", "cache_unavailable", "api_error_spike"]
        batch_results = []

        for _ in range(payload.runs_per_scenario):
            for scenario in scenarios:
                active_faults.clear()
                active_scenario_runs.clear()
                RECENT_LOGS.clear()

                run_id = f"run-{scenario.replace('_', '-')}-{uuid.uuid4().hex[:8]}"
                active_faults.add(scenario)
                active_scenario_runs[scenario] = run_id

                with psycopg.connect(database_url) as connection:
                    connection.execute(
                        "INSERT INTO incident_events (scenario_id, event_type, details) VALUES (%s, 'injected', %s)",
                        (scenario, Jsonb({"source": "batch_simulation", "run_id": run_id, "actor": user})),
                    )
                    connection.execute(
                        "INSERT INTO incidents (run_id, scenario_id, description, status, actor, reason) "
                        "VALUES (%s, %s, %s, 'open', %s, 'diagnosis_batch_evaluation')",
                        (run_id, scenario, f"Batch evaluation fault: {scenario}", user),
                    )

                # Generate synthetic traffic samples & structured log evidence for this fault
                if scenario == "api_latency":
                    for _ in range(5):
                        record_synthetic_sample("/api/summary", 200, 2.02)
                    record_app_log(
                        database_url,
                        loki_url,
                        "WARN",
                        "api",
                        "log-api-slow-route",
                        "GET /api/summary took 2015ms (exceeds 180ms normal baseline; upstream DB/cache healthy)",
                        "/api/summary",
                        run_id,
                    )
                elif scenario == "database_unavailable":
                    for _ in range(5):
                        record_synthetic_sample("/api/summary", 503, 0.04)
                    record_app_log(
                        database_url,
                        loki_url,
                        "ERROR",
                        "database",
                        "log-db-conn-error",
                        "OperationalError: connection to PostgreSQL server at db:5432 failed: timeout expired (HTTP 503)",
                        "/api/summary",
                        run_id,
                    )
                elif scenario == "cache_unavailable":
                    for _ in range(5):
                        record_synthetic_sample("/api/summary", 503, 0.03)
                    record_app_log(
                        database_url,
                        loki_url,
                        "ERROR",
                        "cache",
                        "log-cache-conn-error",
                        "RedisError: Timeout reading from socket cache:6379 during key set/get sre-demo:last-read (HTTP 503)",
                        "/api/summary",
                        run_id,
                    )
                elif scenario == "api_error_spike":
                    for _ in range(5):
                        record_synthetic_sample("/api/summary", 500, 0.02)
                    record_app_log(
                        database_url,
                        loki_url,
                        "ERROR",
                        "api",
                        "log-api-unhandled-500",
                        "Unhandled RuntimeError in route handler GET /api/summary: worker serialization failure (HTTP 500)",
                        "/api/summary",
                        run_id,
                    )

                diag_result = execute_diagnosis_pipeline(
                    database_url=database_url,
                    prometheus_url=prometheus_url,
                    loki_url=loki_url,
                    run_id=run_id,
                    use_live_llm=payload.use_live_llm,
                )
                batch_results.append(
                    {
                        "run_id": run_id,
                        "scenario": scenario,
                        "diagnosed_component": diag_result["diagnosis"]["root_cause"]["component"],
                        "confidence": diag_result["diagnosis"]["confidence"],
                        "correct": diag_result["evaluation"]["diagnosis_correct"],
                        "instant_regret": diag_result["evaluation"]["instant_regret"],
                    }
                )

                # Clear fault and resolve incident
                active_faults.discard(scenario)
                active_scenario_runs.pop(scenario, None)
                with psycopg.connect(database_url) as connection:
                    connection.execute(
                        "INSERT INTO incident_events (scenario_id, event_type, details) VALUES (%s, 'cleared', %s)",
                        (scenario, Jsonb({"source": "batch_simulation", "run_id": run_id, "actor": user})),
                    )
                    connection.execute(
                        "UPDATE incidents SET status = 'resolved', resolved_at = NOW(), updated_at = NOW() WHERE run_id = %s",
                        (run_id,),
                    )

        summary = compute_diagnosis_evaluation_summary(database_url)
        return {
            "runs_executed": len(batch_results),
            "batch_results": batch_results,
            "evaluation_summary": summary,
        }
