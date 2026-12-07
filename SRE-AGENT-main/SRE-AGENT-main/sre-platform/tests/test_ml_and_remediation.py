"""Pure offline unit tests for ML outcome learning (without cheat features),
non-stationary UCB regime drift, noisy real-world log replay, safety gates, and code hygiene.
Runs with zero external services (no Postgres, Redis, Docker, or Gemini API required).
"""

import re
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))


def _synthetic_training_records():
    rng = np.random.default_rng(7)
    scenarios = [
        ("api_latency", "api", {"prom_api_p95_latency_seconds": 0.9, "prom_api_5xx_per_second": 0.0, "log_slow_route_present": 1.0}, {"disable_api_latency_switch"}),
        ("api_error_spike", "api", {"prom_api_p95_latency_seconds": 0.06, "prom_api_5xx_per_second": 1.1, "log_api_500_present": 1.0}, {"clear_api_error_switch"}),
        ("database_unavailable", "database", {"prom_api_p95_latency_seconds": 0.35, "prom_api_5xx_per_second": 1.4, "log_db_error_present": 1.0}, {"restore_database_connection"}),
        ("cache_unavailable", "cache", {"prom_api_p95_latency_seconds": 0.12, "prom_api_5xx_per_second": 0.9, "log_cache_error_present": 1.0}, {"restore_cache_connection"}),
        ("partial_cache_degradation", "cache", {"prom_api_p95_latency_seconds": 0.09, "prom_api_5xx_per_second": 0.3, "log_cache_partial_present": 1.0}, {"flush_cache_hot_keys", "restore_cache_connection"}),
    ]
    actions = [
        "disable_api_latency_switch",
        "clear_api_error_switch",
        "restore_database_connection",
        "restore_cache_connection",
        "flush_cache_hot_keys",
        "query_health_and_logs",
    ]
    rows = []
    idx = 0
    for _ in range(3):
        for sc, comp, base_feats, winners in scenarios:
            for aid in actions:
                idx += 1
                f = dict(base_feats)
                f["prom_api_p95_latency_seconds"] = round(float(f["prom_api_p95_latency_seconds"] + rng.uniform(-0.03, 0.03)), 4)
                f["prom_request_rate"] = round(float(rng.uniform(0.3, 1.0)), 4)
                ok = aid in winners
                rows.append((f"rem-{idx}", aid, "success" if ok else "failure", 5.2 if ok else None, f, comp, sc))
    return rows


def test_ml_has_no_evidence_match_shortcut():
    from remediation.predictor import FEATURE_NAMES
    assert "action_matches_observed_evidence" not in FEATURE_NAMES
    assert "act_is_flush_cache" in FEATURE_NAMES
    assert "action_targets_diagnosed_component" in FEATURE_NAMES


def test_ml_learns_interactions_without_cheat_feature():
    from remediation.predictor import train_outcome_models_from_records
    rows = _synthetic_training_records()
    clf, reg, metrics = train_outcome_models_from_records(rows)
    assert clf is not None and reg is not None
    assert metrics["uses_evidence_match_shortcut"] is False
    assert metrics["stratified_kfold_out_of_fold"]["roc_auc"] >= 0.95
    assert metrics["strict_leave_one_scenario_out"]["roc_auc"] >= 0.70


def test_ml_json_roundtrip_without_pickle():
    from remediation.predictor import ACTIVE_ML_MODEL, _model_params, predict_candidate_outcomes, restore_model_from_params, train_outcome_models_from_records
    clf, reg, metrics = train_outcome_models_from_records(_synthetic_training_records())
    params = _model_params(clf, reg)
    ACTIVE_ML_MODEL.update(trained=False, classifier=None, mttr_regressor=None)
    assert restore_model_from_params(metrics["model_version"], metrics, params) is True
    preds = predict_candidate_outcomes(
        {"log_cache_error_present": 1.0, "prom_api_5xx_per_second": 1.0},
        "cache",
        ["restore_cache_connection", "flush_cache_hot_keys", "query_health_and_logs"],
    )
    assert preds["restore_cache_connection"]["predicted_success_probability"] > preds["query_health_and_logs"]["predicted_success_probability"]


def test_discounted_ucb_adapts_faster_than_adaptive_baselines_under_drift():
    from bandit import simulate_regime_drift
    d = simulate_regime_drift(phase1_runs=15, phase2_runs=20, discount_gamma=0.78)
    assert d["runbook_with_escalation_phase2_successes"] == 15  # 5 failures then updated
    assert d["ml_periodic_retrain_phase2_successes"] > 0
    assert d["discounted_ucb_phase2_successes"] >= d["runbook_with_escalation_phase2_successes"]
    assert d["ucb_phase2_failures_before_switch"] < d["runbook_update_after_failures"]


def test_real_incident_log_replay_accuracy_and_noise_filtering():
    from remediation.log_replay import evaluate_log_replay_dataset
    res = evaluate_log_replay_dataset()
    assert res["incident_count"] >= 8
    assert res["component_accuracy"] == 1.0
    assert res["symptom_accuracy"] == 1.0
    assert res["overall_noise_filtered_ratio"] >= 0.50


def test_safety_gate_enforces_r0_r1_r2_r3_and_unknown():
    from remediation.tools import evaluate_safety_gate
    r0 = evaluate_safety_gate("query_health_and_logs")
    assert r0["allowed"] is True and r0["gate_decision"] != "requires_human_approval"
    assert evaluate_safety_gate("flush_cache_hot_keys")["gate_decision"] == "requires_human_approval"
    assert evaluate_safety_gate("restore_database_connection")["gate_decision"] == "requires_human_approval"
    assert evaluate_safety_gate("drop_and_recreate_public_schema")["allowed"] is False
    assert evaluate_safety_gate("nonexistent_tool")["allowed"] is False


def test_cold_start_prior_is_neutral_without_peeking():
    from remediation.predictor import ACTIVE_ML_MODEL, predict_candidate_outcomes
    prev = dict(ACTIVE_ML_MODEL)
    try:
        ACTIVE_ML_MODEL.update(trained=False, classifier=None, mttr_regressor=None)
        preds = predict_candidate_outcomes(
            {"log_db_error_present": 1.0},
            "database",
            ["restore_database_connection", "flush_cache_hot_keys", "drop_and_recreate_public_schema"],
        )
        assert preds["restore_database_connection"]["predicted_success_probability"] == 0.5
        assert preds["flush_cache_hot_keys"]["predicted_success_probability"] == 0.5
        assert preds["drop_and_recreate_public_schema"]["predicted_success_probability"] == 0.0
    finally:
        ACTIVE_ML_MODEL.update(prev)


def test_zero_broad_except_blocks_in_api():
    api_dir = Path(__file__).resolve().parents[1] / "api"
    offenders = []
    for path in sorted(api_dir.rglob("*.py")):
        for lineno, line in enumerate(path.read_text().splitlines(), 1):
            if re.search(r"^\s*except\s+(Exception|:)", line):
                offenders.append(f"{path.relative_to(api_dir)}:{lineno}: {line.strip()}")
    assert offenders == [], f"Found broad except blocks: {offenders}"


def test_remediation_modules_are_cleanly_modularized():
    api_dir = Path(__file__).resolve().parents[1] / "api"
    assert not list(api_dir.glob("week*.py")), "modules must be named after what they do, not after a course week"
    rem_files = list((api_dir / "remediation").glob("*.py"))
    assert len(rem_files) >= 7
    for f in [*rem_files, *api_dir.glob("*.py"), *(api_dir / "diagnosis").glob("*.py")]:
        assert len(f.read_text().splitlines()) <= 650, f"{f.name} is too large"
