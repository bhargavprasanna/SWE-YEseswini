"""Periodic-retraining helpers for the hard benchmark's `ml_ranker_retrained` baseline (no registry writes)."""

from typing import Any

import psycopg

from remediation.predictor import train_outcome_models_from_records


def fetch_retraining_rows(database_url: str, own_policy_modes: tuple[str, ...]) -> list[tuple]:
    """Training rows for the periodic-retraining ML baseline of the hard benchmark.

    It sees the original training-phase experience (rows that belong to no benchmark suite) PLUS its own verified
    outcomes (`own_policy_modes`). It never sees the oracle, runbook, UCB or naive arms of the benchmark, so it
    cannot borrow another policy's answers, only learn from what it did itself.
    """
    with psycopg.connect(database_url) as connection:
        return connection.execute(
            "SELECT remediation_id, chosen_action_id, outcome_status, actual_mttr_seconds, "
            "features_json, diagnosed_component, scenario_id_ground_truth "
            "FROM remediation_runs WHERE outcome_status IN ('success', 'failure') "
            "AND scenario_id_ground_truth <> 'compound_db_latency' "
            "AND verification_json->>'verification_version' = 'recovery-v2-paced' "
            "AND (suite_id IS NULL OR policy_mode = ANY(%s)) ORDER BY id ASC",
            (list(own_policy_modes),),
        ).fetchall()


def retrain_in_memory(database_url: str, own_policy_modes: tuple[str, ...]) -> dict[str, Any]:
    """Fit a fresh model for one benchmark arm WITHOUT touching the global active model or the model registry."""
    rows = fetch_retraining_rows(database_url, own_policy_modes)
    clf, mttr_reg, metrics_summary = train_outcome_models_from_records(rows)
    return {
        "trained": True,
        "model_version": metrics_summary["model_version"],
        "classifier": clf,
        "mttr_regressor": mttr_reg,
        "metrics": metrics_summary,
        "training_rows": len(rows),
    }
