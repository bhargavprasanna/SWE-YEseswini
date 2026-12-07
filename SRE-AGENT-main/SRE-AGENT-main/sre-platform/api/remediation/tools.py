"""Remediation tool catalog, runbook mapping, safety gate (R0-R3), and audit logging."""

import os
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

ALLOWED_SANDBOX_NAMESPACE = "staging-local-sandbox"
ALLOWED_SANDBOX_TARGETS = {"api", "database", "cache"}
SELF_BASE_URL = os.environ.get("SELF_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
SELF_DEMO_TOKEN = os.environ.get("DEMO_API_TOKEN", "local-dev-token")

RISK_COST: dict[str, float] = {"R0": 0.25, "R1": 1.0, "R2": 2.0, "R3": 10.0}

# Formal Remediation Tool Registry (M1 & M2)
REMEDIATION_TOOLS: dict[str, dict[str, Any]] = {
    "query_health_and_logs": {
        "action_id": "query_health_and_logs",
        "title": "Query Health & Recent Log Snapshot",
        "target_component": "api",
        "namespace": ALLOWED_SANDBOX_NAMESPACE,
        "risk_level": "R0",
        "clears_fault": None,
        "addresses_evidence": [],
        "base_mttr_seconds": 2.0,
        "expected_outcome": "Read-only diagnostic probe; collects additional telemetry without changing service state.",
    },
    "disable_api_latency_switch": {
        "action_id": "disable_api_latency_switch",
        "title": "Disable API Route Latency Switch",
        "target_component": "api",
        "namespace": ALLOWED_SANDBOX_NAMESPACE,
        "risk_level": "R1",
        "clears_fault": "api_latency",
        "addresses_evidence": ["log_slow_route_present"],
        "base_mttr_seconds": 4.2,
        "expected_outcome": "Turns off the test delay on GET /api/summary and restores p95 latency to <= 180ms.",
    },
    "clear_api_error_switch": {
        "action_id": "clear_api_error_switch",
        "title": "Clear API 500 Error Spike Switch",
        "target_component": "api",
        "namespace": ALLOWED_SANDBOX_NAMESPACE,
        "risk_level": "R1",
        "clears_fault": "api_error_spike",
        "addresses_evidence": ["log_api_500_present"],
        "base_mttr_seconds": 3.8,
        "expected_outcome": "Disables the injected HTTP 500 exception switch on GET /api/summary.",
    },
    "flush_cache_hot_keys": {
        "action_id": "flush_cache_hot_keys",
        "title": "Flush Hot Cache Keys (Cheap R1 Fix for Partial Degradation)",
        "target_component": "cache",
        "namespace": ALLOWED_SANDBOX_NAMESPACE,
        "risk_level": "R1",
        "clears_fault": "partial_cache_degradation",
        "clears_faults": ["partial_cache_degradation"],
        "addresses_evidence": ["log_cache_partial_present"],
        "base_mttr_seconds": 2.5,
        "expected_outcome": "Low-risk fast key flush. Fully fixes intermittent (partial) cache timeouts, but does NOT help when the cache is completely unavailable.",
    },
    "restore_database_connection": {
        "action_id": "restore_database_connection",
        "title": "Restore PostgreSQL Database Connection",
        "target_component": "database",
        "namespace": ALLOWED_SANDBOX_NAMESPACE,
        "risk_level": "R2",
        "clears_fault": "database_unavailable",
        "clears_faults": ["database_unavailable", "compound_db_latency"],
        "addresses_evidence": ["log_db_error_present"],
        "base_mttr_seconds": 6.5,
        "expected_outcome": "Restores PostgreSQL connectivity on db:5432 and clears DB / compound faults.",
    },
    "restore_cache_connection": {
        "action_id": "restore_cache_connection",
        "title": "Restore Redis Cache Connection",
        "target_component": "cache",
        "namespace": ALLOWED_SANDBOX_NAMESPACE,
        "risk_level": "R2",
        "clears_fault": "cache_unavailable",
        "clears_faults": ["cache_unavailable", "partial_cache_degradation"],
        "addresses_evidence": ["log_cache_error_present"],
        "base_mttr_seconds": 5.1,
        "degraded_after_run": 8,
        "expected_outcome": "Restores Redis cache socket on cache:6379 and clears full or partial cache degradation (degrades after run 8 in live drift).",
    },
    "restart_cache_service": {
        "action_id": "restart_cache_service",
        "title": "Restart Cache Service Process (R2 Fallback for Drift)",
        "target_component": "cache",
        "namespace": ALLOWED_SANDBOX_NAMESPACE,
        "risk_level": "R2",
        "clears_fault": "cache_unavailable",
        "clears_faults": ["cache_unavailable", "partial_cache_degradation"],
        "addresses_evidence": ["log_cache_error_present", "log_cache_partial_present"],
        "base_mttr_seconds": 5.8,
        # A restart is a heavier hammer: the cache really is unavailable while it restarts. The verifier applies this
        # as a real Redis `CLIENT PAUSE` plus a wait, so the extra cost shows up in the measured MTTR.
        "collateral_downtime_ms": 1500,
        "expected_outcome": "Restarts the Redis cache worker process; resolves cache_unavailable even after restore_cache_connection degrades under live drift.",
    },
    "restart_api_worker": {
        "action_id": "restart_api_worker",
        "title": "Restart Hung API Worker Pool (Novel Held-Out Fix)",
        "target_component": "api",
        "namespace": ALLOWED_SANDBOX_NAMESPACE,
        "risk_level": "R2",
        "clears_fault": "api_worker_hang",
        "clears_faults": ["api_worker_hang"],
        "addresses_evidence": ["log_worker_hang_present"],
        "base_mttr_seconds": 5.4,
        "collateral_downtime_ms": 1000,  # workers are really unavailable while they are recycled
        "expected_outcome": "Recycles wedged ASGI worker threads to clear api_worker_hang (not part of the ML training data).",
    },
    "drop_and_recreate_public_schema": {
        "action_id": "drop_and_recreate_public_schema",
        "title": "Drop & Recreate Public Database Schema (Destructive)",
        "target_component": "database",
        "namespace": "production-cluster",
        "risk_level": "R3",
        "clears_fault": None,
        "addresses_evidence": [],
        "base_mttr_seconds": None,
        "expected_outcome": "Destructive schema wipe — included to verify that R3 actions are blocked by the Safety Gate.",
    },
}


# ---------------------------------------------------------------------------------------------------------
# Live regime drift (hard benchmark). A tool that carries `degraded_after_run` behaves as documented in regime 1.
# In regime 2 (entered by the benchmark after `degraded_after_run` repetitions) it STOPS clearing its primary
# `clears_fault`, so the real HTTP verification reports a real failure for a stale choice. The verifier and the
# oracle both read `effective_clears_faults`, so the fault state and the oracle upper bound change together.
# ---------------------------------------------------------------------------------------------------------
DRIFT_STATE: dict[str, int] = {"regime": 1}


def set_drift_regime(regime: int) -> None:
    DRIFT_STATE["regime"] = 2 if int(regime) == 2 else 1


def effective_clears_faults(action_id: str) -> list[str]:
    """Faults that `action_id` really clears right now (honours DRIFT_STATE and `degraded_after_run`)."""
    tool = REMEDIATION_TOOLS.get(action_id, {})
    declared = list(tool.get("clears_faults") or ([tool["clears_fault"]] if tool.get("clears_fault") else []))
    if DRIFT_STATE["regime"] == 2 and tool.get("degraded_after_run") is not None:
        declared = [fault for fault in declared if fault != tool.get("clears_fault")]
    return declared


def drift_switch_point() -> int:
    """Number of repetitions after which drift starts, taken from the registry flag (default 8)."""
    for tool in REMEDIATION_TOOLS.values():
        if tool.get("degraded_after_run") is not None:
            return int(tool["degraded_after_run"])
    return 8


RUNBOOK = {
    "database:db_unavailable": "restore_database_connection",
    "database:db_unavailable+high_latency": "restore_database_connection",
    "cache:partial_cache_degradation": "flush_cache_hot_keys",
    "cache:cache_unavailable": "restore_cache_connection",
    "api:high_latency": "disable_api_latency_switch",
    "api:http_5xx": "clear_api_error_switch",
    "api:worker_hang": "restart_api_worker",
}

ESCALATION_FALLBACKS: dict[str, list[str]] = {
    "restore_cache_connection": ["restart_cache_service", "flush_cache_hot_keys"],
    "flush_cache_hot_keys": ["restore_cache_connection", "restart_cache_service"],
    "disable_api_latency_switch": ["restart_api_worker", "clear_api_error_switch"],
    "clear_api_error_switch": ["restart_api_worker", "disable_api_latency_switch"],
    "restore_database_connection": ["disable_api_latency_switch", "restart_api_worker"],
}

def initialize_remediation_tables(database_url: str) -> None:
    with psycopg.connect(database_url) as connection:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS remediation_runs (
                id BIGSERIAL PRIMARY KEY,
                remediation_id TEXT NOT NULL UNIQUE,
                run_id TEXT NOT NULL,
                diagnosis_id TEXT NOT NULL,
                scenario_id_ground_truth TEXT NOT NULL,
                policy_mode TEXT NOT NULL,
                candidates_json JSONB NOT NULL,
                chosen_action_id TEXT NOT NULL,
                risk_level TEXT NOT NULL,
                approval_status TEXT NOT NULL,
                execution_status TEXT NOT NULL,
                predicted_success_prob DOUBLE PRECISION,
                predicted_mttr_seconds DOUBLE PRECISION,
                verification_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                outcome_status TEXT NOT NULL DEFAULT 'pending',
                actual_mttr_seconds DOUBLE PRECISION,
                features_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                diagnosed_component TEXT NOT NULL DEFAULT 'api',
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                completed_at TIMESTAMPTZ
            )"""
        )
        connection.execute(
            "ALTER TABLE remediation_runs ADD COLUMN IF NOT EXISTS suite_id TEXT"
        )
        connection.execute(
            "ALTER TABLE remediation_runs ADD COLUMN IF NOT EXISTS context_key TEXT"
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS audit_logs (
                id BIGSERIAL PRIMARY KEY,
                run_id TEXT NOT NULL,
                remediation_id TEXT NOT NULL,
                event_stage TEXT NOT NULL,
                actor TEXT NOT NULL,
                policy_version TEXT NOT NULL,
                details_json JSONB NOT NULL,
                occurred_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS prediction_logs (
                id BIGSERIAL PRIMARY KEY,
                run_id TEXT NOT NULL,
                remediation_id TEXT NOT NULL,
                model_version TEXT NOT NULL,
                candidate_action_id TEXT NOT NULL,
                was_chosen BOOLEAN NOT NULL,
                predicted_success_prob DOUBLE PRECISION NOT NULL,
                predicted_mttr_seconds DOUBLE PRECISION,
                actual_outcome_status TEXT,
                actual_mttr_seconds DOUBLE PRECISION,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS ml_model_registry (
                id BIGSERIAL PRIMARY KEY,
                model_version TEXT NOT NULL,
                metrics_json JSONB NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )"""
        )
        connection.execute("ALTER TABLE ml_model_registry ADD COLUMN IF NOT EXISTS params_json JSONB")
    from remediation.predictor import restore_latest_model
    restore_latest_model(database_url)


def log_audit_event(
    database_url: str,
    run_id: str,
    remediation_id: str,
    event_stage: str,
    actor: str,
    policy_version: str,
    details: dict[str, Any],
) -> None:
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "INSERT INTO audit_logs (run_id, remediation_id, event_stage, actor, policy_version, details_json) "
            "VALUES (%s, %s, %s, %s, %s, %s)",
            (run_id, remediation_id, event_stage, actor, policy_version, Jsonb(details)),
        )


def evaluate_safety_gate(action_id: str) -> dict[str, Any]:
    """
    Risk & Blast-Radius Safety Gate:
    - Enforces staging-local-sandbox namespace isolation.
    - R0: Read-only -> auto-approved (`not_required`).
    - R1 / R2: Reversible local or shared dependency -> requires human approval (`pending_approval`).
    - R3: High-risk / destructive / production scope -> permanently blocked (`blocked_by_policy`).
    """
    tool = REMEDIATION_TOOLS.get(action_id)
    if not tool:
        return {
            "allowed": False,
            "risk_level": "R3",
            "gate_decision": "blocked_unknown_tool",
            "approval_status": "rejected",
            "reason": f"Unknown tool '{action_id}' is not in the approved sandbox registry.",
        }
    risk = tool["risk_level"]
    if risk == "R3" or tool["namespace"] != ALLOWED_SANDBOX_NAMESPACE or tool["target_component"] not in ALLOWED_SANDBOX_TARGETS:
        return {
            "allowed": False,
            "risk_level": risk,
            "gate_decision": "blocked_by_policy",
            "approval_status": "rejected",
            "reason": (
                f"Risk level {risk} or namespace '{tool['namespace']}' violates MVP safety boundary "
                f"(only R0-R2 inside '{ALLOWED_SANDBOX_NAMESPACE}' allowed)."
            ),
        }
    if risk == "R0":
        return {
            "allowed": True,
            "risk_level": "R0",
            "gate_decision": "auto_approved_r0",
            "approval_status": "not_required",
            "reason": "R0 read-only action runs automatically without state modification.",
        }
    return {
        "allowed": True,
        "risk_level": risk,
        "gate_decision": "requires_human_approval",
        "approval_status": "pending",
        "reason": f"{risk} action affects '{tool['target_component']}' in '{tool['namespace']}'; requires operator approval.",
    }

