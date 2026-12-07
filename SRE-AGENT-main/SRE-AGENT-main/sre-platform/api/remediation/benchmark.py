"""Remediation evaluation summary and randomized fault injection helper."""

import uuid
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from telemetry import RECENT_REQUEST_SAMPLES, active_faults, active_scenario_runs
from diagnosis import RECENT_LOGS, wilson_95_confidence_interval

from remediation.predictor import ACTIVE_ML_MODEL
from remediation.verifier import ProbeUnavailable, probe_service

def compute_remediation_summary(database_url: str) -> dict[str, Any]:
    """Compile comprehensive ('Before' baseline, class balance, audit log) and (ML predictor, calibration, 'After' comparison) summary."""
    with psycopg.connect(database_url) as connection:
        # Activity feed: the most recent runs of every kind (training, benchmark suites, manual).
        feed_rows = connection.execute(
            "SELECT remediation_id, run_id, scenario_id_ground_truth, policy_mode, chosen_action_id, "
            "risk_level, approval_status, predicted_success_prob, predicted_mttr_seconds, "
            "outcome_status, actual_mttr_seconds, created_at "
            "FROM remediation_runs WHERE verification_json->>'verification_version' = 'recovery-v2-paced' "
            "ORDER BY id DESC LIMIT 15"
        ).fetchall()
        # The 'before / after' comparison must describe the TRAINING PHASE only (suite_id IS NULL). Benchmark and
        # hard-suite runs carry a suite_id and are reported by their own CSV and analysis; mixing them in made the
        # panel show, for example, the ML policy at 6% after the drift block deliberately broke its favourite tool.
        rem_rows = connection.execute(
            "SELECT remediation_id, run_id, scenario_id_ground_truth, policy_mode, chosen_action_id, "
            "risk_level, approval_status, predicted_success_prob, predicted_mttr_seconds, "
            "outcome_status, actual_mttr_seconds, created_at "
            "FROM remediation_runs WHERE verification_json->>'verification_version' = 'recovery-v2-paced' "
            "AND suite_id IS NULL ORDER BY id DESC"
        ).fetchall()
        audit_rows = connection.execute(
            "SELECT id, run_id, remediation_id, event_stage, actor, policy_version, details_json, occurred_at "
            "FROM audit_logs ORDER BY id DESC LIMIT 30"
        ).fetchall()

    total_runs = len(rem_rows)
    success_runs = [r for r in rem_rows if r[9] == "success"]
    failure_runs = [r for r in rem_rows if r[9] == "failure"]
    inconclusive_runs = [r for r in rem_rows if r[9] == "inconclusive"]
    not_executed_runs = [r for r in rem_rows if r[9] in {"pending"}]

    naive_runs = [r for r in rem_rows if r[3] == "naive_cheapest" and r[9] in {"success", "failure"}]
    ml_runs = [r for r in rem_rows if r[3] == "ml_ranker" and r[9] in {"success", "failure"}]
    exploration_runs = [r for r in rem_rows if r[3] == "exploration" and r[9] in {"success", "failure"}]

    def summarize_group(group):
        if not group:
            return {"count": 0, "success_rate": None, "wilson_95_ci": [0.0, 1.0], "mean_mttr_seconds": None}
        succ = sum(1 for r in group if r[9] == "success")
        mttrs = [float(r[10]) for r in group if r[9] == "success" and r[10] is not None]
        ci_l, ci_h = wilson_95_confidence_interval(succ, len(group))
        return {
            "count": len(group),
            "success_rate": round(succ / len(group), 4),
            "wilson_95_ci": [ci_l, ci_h],
            "mean_mttr_seconds": round(sum(mttrs) / len(mttrs), 2) if mttrs else None,
        }

    return {
        "scope": "training phase only (runs without a suite_id); benchmark and hard-suite runs are analysed from their own CSV files",
        "total_remediation_runs": total_runs,
        "class_imbalance": {
            "success_count": len(success_runs),
            "failure_count": len(failure_runs),
            "inconclusive_count": len(inconclusive_runs),
            "proposed_not_executed_count": len(not_executed_runs),
            "positive_class_ratio": round(len(success_runs) / max(1, len(success_runs) + len(failure_runs)), 4)
            if (success_runs or failure_runs)
            else None,
        },
        "naive_cheapest_baseline": summarize_group(naive_runs),
        "ml_ranker_guided": summarize_group(ml_runs),
        "exploration_runs_excluded_from_baseline": summarize_group(exploration_runs),
        "ml_model": ACTIVE_ML_MODEL["metrics"] if ACTIVE_ML_MODEL["trained"] else {"trained": False, "model_version": "untrained-heuristic-v0"},
        "recent_remediations": [
            {
                "remediation_id": r[0],
                "run_id": r[1],
                "scenario_id": r[2],
                "policy_mode": r[3],
                "chosen_action_id": r[4],
                "risk_level": r[5],
                "approval_status": r[6],
                "predicted_success_prob": r[7],
                "predicted_mttr_seconds": r[8],
                "outcome_status": r[9],
                "actual_mttr_seconds": r[10],
                "created_at": r[11].isoformat() if r[11] else None,
            }
            for r in feed_rows
        ],
        "recent_audit_logs": [
            {
                "id": a[0],
                "run_id": a[1],
                "remediation_id": a[2],
                "event_stage": a[3],
                "actor": a[4],
                "policy_version": a[5],
                "details": a[6],
                "occurred_at": a[7].isoformat() if a[7] else None,
            }
            for a in audit_rows[:15]
        ],
    }


def inject_scenario_with_telemetry(
    database_url: str,
    loki_url: str,
    scenario: str,
    actor: str = "suite-runner",
) -> str:
    """Reset fault state, inject `scenario`, then send REAL requests so the app itself produces the metrics and logs."""
    active_faults.clear()
    active_scenario_runs.clear()
    RECENT_LOGS.clear()
    RECENT_REQUEST_SAMPLES.clear()

    run_id = f"run-{scenario.replace('_', '-')}-{uuid.uuid4().hex[:8]}"
    active_faults.add(scenario)
    active_scenario_runs[scenario] = run_id

    with psycopg.connect(database_url) as connection:
        connection.execute(
            "INSERT INTO incident_events (scenario_id, event_type, details) VALUES (%s, 'injected', %s)",
            (scenario, Jsonb({"source": "training_suite", "run_id": run_id, "actor": actor})),
        )
        connection.execute(
            "INSERT INTO incidents (run_id, scenario_id, description, status, actor, reason) "
            "VALUES (%s, %s, %s, 'open', %s, 'training_suite_automated')",
            (run_id, scenario, f"Automated scenario run: {scenario}", actor),
        )
    try:
        # Real traffic hits the faulty handler, which emits its own metrics and logs. An intermittent fault only
        # logs when a request actually fails, so it gets more traffic to make sure at least one failure is seen.
        probe_service(16 if scenario == "partial_cache_degradation" else 6)
    except ProbeUnavailable:
        pass
    return run_id

