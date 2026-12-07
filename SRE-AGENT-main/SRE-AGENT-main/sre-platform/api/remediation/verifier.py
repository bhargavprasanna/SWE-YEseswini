"""Paced HTTP recovery verification, MTTR measurement, and atomic execute-once remediation."""

import os
import time
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import psycopg
from fastapi import HTTPException
from psycopg.types.json import Jsonb

from telemetry import RECENT_REQUEST_SAMPLES, active_faults, active_scenario_runs
from diagnosis import record_app_log

from remediation.predictor import ACTIVE_ML_MODEL
from remediation.tools import (
    ALLOWED_SANDBOX_NAMESPACE,
    REMEDIATION_TOOLS,
    SELF_BASE_URL,
    SELF_DEMO_TOKEN,
    effective_clears_faults,
    evaluate_safety_gate,
    log_audit_event,
)

class ProbeUnavailable(RuntimeError):
    """Raised when the service cannot probe itself over HTTP (verification becomes inconclusive)."""


def _http_get(path: str, timeout: float = 15.0) -> tuple[int, float]:
    started = time.perf_counter()
    request = Request(f"{SELF_BASE_URL}{path}", headers={"X-Demo-Token": SELF_DEMO_TOKEN})
    try:
        with urlopen(request, timeout=timeout) as response:
            response.read()
            status = response.status
    except HTTPError as error:
        status = error.code
    except (URLError, TimeoutError, OSError) as error:
        raise ProbeUnavailable(str(error)) from error
    return status, time.perf_counter() - started


def probe_service(count: int, path: str = "/api/summary") -> list[tuple[int, float]]:
    """Send paced real HTTP requests and return (status, seconds).

    A burst of 10 concurrent requests overloaded the small local Compose stack,
    making healthy responses appear slower than the recovery SLO. Serial probes
    sample recovery without creating that artificial load.
    """
    probes: list[tuple[int, float]] = []
    for index in range(count):
        probes.append(_http_get(path))
        if index + 1 < count:
            time.sleep(0.1)
    return probes


def seconds_since_incident_start(database_url: str, run_id: str, fallback_started: float) -> float:
    """Measured MTTR basis: wall-clock seconds from incident creation to now."""
    try:
        with psycopg.connect(database_url, connect_timeout=2) as connection:
            row = connection.execute(
                "SELECT EXTRACT(EPOCH FROM (NOW() - created_at)) FROM incidents "
                "WHERE run_id = %s ORDER BY id DESC LIMIT 1",
                (run_id,),
            ).fetchone()
        if row and row[0] is not None:
            return max(0.0, float(row[0]))
    except (psycopg.Error, ValueError, TypeError):
        pass
    return max(0.0, time.perf_counter() - fallback_started)


def run_recovery_verification(
    database_url: str,
    loki_url: str,
    run_id: str,
    action_id: str,
    started_monotonic: float,
) -> dict[str, Any]:
    """
    recovery verification using REAL HTTP requests against this service:
      1. GET /health returns 200.
      2. HTTP 5xx rate < 1% across 20 real GET /api/summary requests.
      3. p95 latency of those requests <= 216ms (within 20% of the 180ms baseline).
    If the service cannot be probed at all the outcome is `inconclusive` (never invented).
    MTTR is measured: seconds from incident creation to a passing verification.
    """
    total = 20
    try:
        probes = probe_service(total)
        health_status, _ = _http_get("/health")
    except ProbeUnavailable as error:
        record_app_log(
            database_url=database_url,
            loki_url=loki_url,
            level="WARN",
            component="api",
            evidence_id="log-verification-unavailable",
            message=f"Recovery verification ({action_id}) inconclusive: service not reachable for probing: {error}",
            route="/api/remediation/verify",
            run_id=run_id,
        )
        return {
            "verification_version": "recovery-v2-paced",
            "check_name": "20_real_http_probes",
            "synthetic_requests_run": 0,
            "successful_requests": 0,
            "http_5xx_count": 0,
            "error_rate_ratio": None,
            "measured_p95_latency_seconds": None,
            "baseline_p95_threshold_seconds": 0.216,
            "health_endpoint_passed": False,
            "verification_passed": False,
            "outcome_status": "inconclusive",
            "actual_mttr_seconds": None,
            "reason": f"probe_unavailable: {error}",
            "verified_at": datetime.now(timezone.utc).isoformat(),
        }

    statuses = [status for status, _ in probes]
    latencies = sorted(seconds for _, seconds in probes)
    success_2xx = sum(1 for status in statuses if 200 <= status < 300)
    errors_5xx = sum(1 for status in statuses if 500 <= status < 600)
    p95_lat = latencies[min(len(latencies) - 1, int(0.95 * len(latencies)))]
    error_rate = errors_5xx / total
    health_ok = health_status == 200
    verification_passed = bool(health_ok and p95_lat <= 0.216 and error_rate < 0.01)

    actual_mttr = (
        round(seconds_since_incident_start(database_url, run_id, started_monotonic), 2)
        if verification_passed
        else None
    )
    status: Literal["success", "failure", "inconclusive"] = "success" if verification_passed else "failure"
    record_app_log(
        database_url=database_url,
        loki_url=loki_url,
        level="INFO" if verification_passed else "WARN",
        component="api",
        evidence_id="log-verification-pass" if verification_passed else "log-verification-fail",
        message=(
            f"Recovery verification ({action_id}): status={status}, "
            f"probes={success_2xx}/{total} OK, p95={p95_lat*1000:.1f}ms, 5xx_rate={error_rate*100:.1f}%, health={health_status}"
        ),
        route="/api/remediation/verify",
        run_id=run_id,
    )
    return {
        "verification_version": "recovery-v2-paced",
        "check_name": "20_real_http_probes",
        "synthetic_requests_run": total,
        "successful_requests": success_2xx,
        "http_5xx_count": errors_5xx,
        "error_rate_ratio": round(error_rate, 4),
        "measured_p95_latency_seconds": round(p95_lat, 4),
        "baseline_p95_threshold_seconds": 0.216,
        "health_endpoint_passed": health_ok,
        "verification_passed": verification_passed,
        "outcome_status": status,
        "actual_mttr_seconds": actual_mttr,
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }


def execute_and_verify_remediation(
    database_url: str,
    loki_url: str,
    remediation_id: str,
    override_action_id: str | None = None,
    approve_human_gate: bool = True,
    actor: str = "operator-k",
) -> dict[str, Any]:
    """
    Execute a proposed remediation action through the R0-R3 Safety Gate,
    run the 20-request recovery verification probe, compute actual MTTR,
    log Predicted-vs-Chosen pairs (`prediction_logs`), and save the labeled `experience_records` row.
    """
    started_mono = time.perf_counter()
    with psycopg.connect(database_url) as connection:
        row = connection.execute(
            "SELECT run_id, diagnosis_id, scenario_id_ground_truth, policy_mode, candidates_json, "
            "chosen_action_id, features_json, diagnosed_component, execution_status "
            "FROM remediation_runs WHERE remediation_id = %s",
            (remediation_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"Remediation run {remediation_id} not found")

    run_id, diagnosis_id, gt_scenario, policy_mode, candidates, chosen_action_id, features_dict, diag_comp, exec_state = row
    if exec_state != "awaiting_execution":
        raise HTTPException(
            status_code=409,
            detail=f"Remediation {remediation_id} is already '{exec_state}'; propose a new remediation instead of re-executing.",
        )
    action_id = override_action_id or chosen_action_id
    effective_policy_mode = "manual_override" if (override_action_id and override_action_id != chosen_action_id) else policy_mode
    gate = evaluate_safety_gate(action_id)
    tool = REMEDIATION_TOOLS.get(action_id, {})

    cand_obj = next((c for c in candidates if c["action_id"] == action_id), None)
    pred_prob = cand_obj["predicted_success_probability"] if cand_obj else 0.0
    pred_mttr = cand_obj["predicted_mttr_seconds"] if cand_obj else None
    model_ver = cand_obj.get("model_version", ACTIVE_ML_MODEL["model_version"]) if cand_obj else ACTIVE_ML_MODEL["model_version"]

    # 1. Check R3 / Policy Block
    if not gate["allowed"]:
        log_audit_event(
            database_url,
            run_id,
            remediation_id,
            "safety_gate_blocked",
            actor,
            f"{policy_mode}:{model_ver}",
            {"action_id": action_id, "risk_level": gate["risk_level"], "reason": gate["reason"]},
        )
        return {
            "remediation_id": remediation_id,
            "run_id": run_id,
            "action_id": action_id,
            "safety_gate": gate,
            "execution_status": "blocked_by_safety_gate",
            "outcome_status": "not_executed",
            "verification": None,
        }

    # 2. Check R1 / R2 Human Approval Gate
    if gate["risk_level"] in {"R1", "R2"} and not approve_human_gate:
        log_audit_event(
            database_url,
            run_id,
            remediation_id,
            "human_approval_rejected",
            actor,
            f"{policy_mode}:{model_ver}",
            {"action_id": action_id, "risk_level": gate["risk_level"]},
        )
        return {
            "remediation_id": remediation_id,
            "run_id": run_id,
            "action_id": action_id,
            "safety_gate": gate,
            "execution_status": "rejected_by_operator",
            "outcome_status": "not_executed",
            "verification": None,
        }

    approval_final = "not_required" if gate["risk_level"] == "R0" else "approved"
    log_audit_event(
        database_url,
        run_id,
        remediation_id,
        "action_approved_and_executing",
        actor,
        f"{policy_mode}:{model_ver}",
        {
            "action_id": action_id,
            "risk_level": gate["risk_level"],
            "approval_status": approval_final,
            "namespace": tool.get("namespace"),
            "predicted_success_probability": pred_prob,
            "predicted_mttr_seconds": pred_mttr,
        },
    )

    # Atomically claim this proposal so it can only ever be executed once.
    with psycopg.connect(database_url) as connection:
        claimed = connection.execute(
            "UPDATE remediation_runs SET execution_status = 'executing' "
            "WHERE remediation_id = %s AND execution_status = 'awaiting_execution' RETURNING 1",
            (remediation_id,),
        ).fetchone()
    if not claimed:
        raise HTTPException(status_code=409, detail=f"Remediation {remediation_id} is already being executed.")

    try:
        # 3. Execute Sandbox Tool Action
        # `effective_clears_faults` equals the registry entry unless the hard benchmark switched on regime drift.
        clear_targets = effective_clears_faults(action_id)
        for target_fault in clear_targets:
            if target_fault in active_faults:
                active_faults.discard(target_fault)
                active_scenario_runs.pop(target_fault, None)
                RECENT_REQUEST_SAMPLES.clear()
                with psycopg.connect(database_url) as connection:
                    connection.execute(
                        "INSERT INTO incident_events (scenario_id, event_type, details) VALUES (%s, 'cleared', %s)",
                        (
                            target_fault,
                            Jsonb(
                                {
                                    "source": "autonomous_remediation",
                                    "remediation_id": remediation_id,
                                    "action_id": action_id,
                                    "actor": actor,
                                }
                            ),
                        ),
                    )

        # Heavier tools have a real cost: the component is unavailable while it restarts. For the cache this is a real
        # Redis `CLIENT PAUSE`; in both cases the wait is part of the measured MTTR.
        downtime_ms = int(tool.get("collateral_downtime_ms") or 0)
        if downtime_ms and gate["allowed"]:
            if tool.get("target_component") == "cache":
                from remediation.chaos import trigger_redis_client_pause

                trigger_redis_client_pause(os.environ.get("REDIS_URL", "redis://cache:6379/0"), downtime_ms)
            time.sleep(downtime_ms / 1000.0 + 0.1)

        # 4. Run 20-Probe Recovery Verification Check
        verification = run_recovery_verification(
            database_url=database_url,
            loki_url=loki_url,
            run_id=run_id,
            action_id=action_id,
            started_monotonic=started_mono,
        )
    except (URLError, HTTPError, TimeoutError, OSError, ProbeUnavailable, psycopg.Error, ValueError, RuntimeError):
        with psycopg.connect(database_url) as connection:
            connection.execute(
                "UPDATE remediation_runs SET execution_status = 'error', outcome_status = 'inconclusive', "
                "completed_at = NOW() WHERE remediation_id = %s",
                (remediation_id,),
            )
        raise

    outcome_status = verification["outcome_status"]
    actual_mttr = verification["actual_mttr_seconds"]

    # If verification succeeded, mark incident as resolved in PostgreSQL
    if outcome_status == "success":
        with psycopg.connect(database_url) as connection:
            connection.execute(
                "UPDATE incidents SET status = 'resolved', resolved_at = NOW(), updated_at = NOW() WHERE run_id = %s",
                (run_id,),
            )

    # 5. Build and store schema-valid Experience Record (`schemas/experience-record.schema.json`)
    signals_array = [
        {"name": k, "value": float(v), "unit": "metric"}
        for k, v in (features_dict or {}).items()
    ]
    if not signals_array:
        signals_array = [{"name": "prom_api_up", "value": 1.0, "unit": "ratio"}]

    diag_correct = (
        (diag_comp == "database" and gt_scenario in {"database_unavailable", "compound_db_latency"})
        or (diag_comp == "cache" and gt_scenario in {"cache_unavailable", "partial_cache_degradation"})
        or (diag_comp == "api" and gt_scenario in {"api_latency", "api_error_spike"})
    )

    experience_record = {
        "experience_id": f"exp-{remediation_id}",
        "run_id": run_id,
        "scenario_id": gt_scenario,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "features": {
            "service": "api",
            "signals": signals_array,
            "diagnosis_id": diagnosis_id,
        },
        "chosen_action": {
            "action_id": action_id,
            "risk_level": gate["risk_level"],
            "approval_status": approval_final,
            "policy_version": f"{effective_policy_mode}:{model_ver}",
            "predicted_success_probability": pred_prob,
        },
        "outcome": {
            "status": outcome_status,
            "recovery_time_seconds": actual_mttr,
            "diagnosis_correct": bool(diag_correct),
            "notes": (
                f"Executed {action_id} ({gate['risk_level']}) in {ALLOWED_SANDBOX_NAMESPACE}. "
                f"Verification passed={verification['verification_passed']}, MTTR={actual_mttr}s."
            ),
        },
    }

    with psycopg.connect(database_url) as connection:
        connection.execute(
            "UPDATE remediation_runs SET policy_mode = %s, chosen_action_id = %s, risk_level = %s, approval_status = %s, "
            "execution_status = 'completed', predicted_success_prob = %s, predicted_mttr_seconds = %s, "
            "verification_json = %s, outcome_status = %s, actual_mttr_seconds = %s, completed_at = NOW() "
            "WHERE remediation_id = %s",
            (
                effective_policy_mode,
                action_id,
                gate["risk_level"],
                approval_final,
                pred_prob,
                pred_mttr,
                Jsonb(verification),
                outcome_status,
                actual_mttr,
                remediation_id,
            ),
        )
        connection.execute(
            "INSERT INTO experience_records (run_id, scenario_id, record) VALUES (%s, %s, %s)",
            (run_id, gt_scenario, Jsonb(experience_record)),
        )
        # 6. Store Predicted-vs-Chosen Pairs in `prediction_logs` (requirement)
        for cand in candidates:
            was_chosen = cand["action_id"] == action_id
            connection.execute(
                "INSERT INTO prediction_logs (run_id, remediation_id, model_version, candidate_action_id, "
                "was_chosen, predicted_success_prob, predicted_mttr_seconds, actual_outcome_status, actual_mttr_seconds) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    run_id,
                    remediation_id,
                    model_ver,
                    cand["action_id"],
                    was_chosen,
                    float(cand.get("predicted_success_probability") or 0.0),
                    cand.get("predicted_mttr_seconds"),
                    outcome_status if was_chosen else None,
                    actual_mttr if was_chosen else None,
                ),
            )

    log_audit_event(
        database_url,
        run_id,
        remediation_id,
        "verification_completed",
        actor,
        f"{policy_mode}:{model_ver}",
        {
            "action_id": action_id,
            "outcome_status": outcome_status,
            "actual_mttr_seconds": actual_mttr,
            "verification_passed": verification["verification_passed"],
        },
    )

    return {
        "remediation_id": remediation_id,
        "run_id": run_id,
        "action_id": action_id,
        "risk_level": gate["risk_level"],
        "approval_status": approval_final,
        "predicted_success_probability": pred_prob,
        "predicted_mttr_seconds": pred_mttr,
        "outcome_status": outcome_status,
        "actual_mttr_seconds": actual_mttr,
        "verification": verification,
        "experience_record": experience_record,
    }

