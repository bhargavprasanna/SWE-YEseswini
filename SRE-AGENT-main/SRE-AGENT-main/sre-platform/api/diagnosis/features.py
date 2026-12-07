"""Pre-action incident feature extraction, calibration scoring, Wilson CI, and diagnosis pipeline."""

import math
from datetime import datetime, timezone
from typing import Any

import psycopg
from telemetry import active_faults
from psycopg.types.json import Jsonb

from diagnosis.analyzer import (
    call_gemini_diagnosis,
    evidence_grounded_analyzer,
    validate_and_sanitize_diagnosis,
)
from diagnosis.loki import SCENARIO_GROUND_TRUTH, build_enriched_evidence

def extract_incident_features(
    evidence: dict[str, Any], diagnosis: dict[str, Any]
) -> dict[str, Any]:
    """
    : Convert incident telemetry + log signals + diagnosis output into:
    1. Schema-compliant `experience-record.schema.json` `features` object.
    2. Numeric ML feature vector ready for LogisticRegression training.
    """
    signals_list: list[dict[str, Any]] = []
    by_id = {s["evidence_id"]: s for s in evidence.get("signals", [])}

    p95_val = float(by_id.get("prom-api-p95-latency", {}).get("value") or 0.02)
    err_5xx_val = float(by_id.get("prom-api-5xx-rate", {}).get("value") or 0.0)
    req_rate_val = float(by_id.get("prom-request-rate", {}).get("value") or 0.0)
    api_up_val = float(by_id.get("prom-api-up", {}).get("value") or 1.0)

    db_err_logs = 1.0 if ("log-db-conn-error" in by_id or "log-db-health-fail" in by_id) else 0.0
    cache_err_logs = 1.0 if ("log-cache-conn-error" in by_id or "log-cache-health-fail" in by_id or "log-cache-partial-degrade" in by_id) else 0.0
    api_500_logs = 1.0 if "log-api-unhandled-500" in by_id else 0.0
    slow_route_logs = 1.0 if ("log-api-slow-route" in by_id) else 0.0

    numeric_signals = [
        ("prom_api_up", api_up_val, "ratio"),
        ("prom_request_rate", req_rate_val, "req_per_sec"),
        ("prom_api_p95_latency_seconds", p95_val, "seconds"),
        ("prom_api_p95_ratio_to_baseline", round(p95_val / 0.18, 3), "ratio"),
        ("prom_api_5xx_per_second", err_5xx_val, "req_per_sec"),
        ("log_db_error_present", db_err_logs, "count"),
        ("log_cache_error_present", cache_err_logs, "count"),
        ("log_api_500_present", api_500_logs, "count"),
        ("log_slow_route_present", slow_route_logs, "count"),
        ("log_cache_partial_present", 1.0 if "log-cache-partial-degrade" in by_id else 0.0, "count"),
        ("log_worker_hang_present", 1.0 if "log-worker-hang" in by_id else 0.0, "count"),
        ("diagnosis_confidence", float(diagnosis["confidence"]), "probability"),
        ("cited_evidence_count", float(len(diagnosis["evidence_refs"])), "count"),
    ]
    for name, val, unit in numeric_signals:
        signals_list.append({"name": name, "value": round(float(val), 4), "unit": unit})

    return {
        "schema_features": {
            "service": "api",
            "signals": signals_list,
            "diagnosis_id": diagnosis["diagnosis_id"],
        },
        "ml_feature_vector": {name: round(float(val), 4) for name, val, _ in numeric_signals},
    }


def score_diagnosis_against_ground_truth(
    diagnosis: dict[str, Any], scenario_id_ground_truth: str
) -> dict[str, Any]:
    """
    : Evaluate whether the AI's diagnosis matched the hidden ground-truth fault,
    and compute its Brier score component and instant diagnostic regret.
    """
    rubric = SCENARIO_GROUND_TRUTH.get(
        scenario_id_ground_truth, SCENARIO_GROUND_TRUTH["healthy_none"]
    )
    pred_component = diagnosis["root_cause"]["component"].strip().lower()
    pred_text = (
        f"{diagnosis['summary']} {diagnosis['root_cause']['cause']}"
    ).lower()

    component_match = pred_component == rubric["expected_component"]
    keyword_match = any(kw in pred_text for kw in rubric["expected_keywords"])
    is_correct = bool(component_match and keyword_match)

    y = 1.0 if is_correct else 0.0
    p = float(diagnosis["confidence"])

    # Brier score component: (p - y)^2 (0.0 is best, 1.0 is worst)
    brier_comp = round((p - y) ** 2, 4)

    # Regret Metric Formula:
    # Oracle utility u* = 1.0 (correct root cause with full calibrated certainty).
    # Agent diagnostic utility u_t = y - 0.5 * (p - y)^2 (rewards accuracy, penalizes overconfident wrong or underconfident right predictions).
    # Instant regret r_t = u* - u_t = (1 - y) + 0.5 * (p - y)^2.
    instant_regret = round((1.0 - y) + 0.5 * ((p - y) ** 2), 4)

    return {
        "scenario_id_ground_truth": scenario_id_ground_truth,
        "expected_component": rubric["expected_component"],
        "predicted_component": pred_component,
        "diagnosis_correct": is_correct,
        "brier_score_component": brier_comp,
        "instant_regret": instant_regret,
    }


def wilson_95_confidence_interval(successes: int, total: int) -> tuple[float, float]:
    """
    Small-Sample Statistics:
    Compute the 95% Wilson score confidence interval for binomial proportion k/n.
    Demonstrates why small samples (N=15-20) carry wide statistical uncertainty.
    """
    if total <= 0:
        return (0.0, 1.0)
    z = 1.95996
    phat = successes / total
    denom = 1.0 + (z * z) / total
    center = (phat + (z * z) / (2.0 * total)) / denom
    half_width = (
        z
        * math.sqrt((phat * (1.0 - phat) / total) + ((z * z) / (4.0 * total * total)))
        / denom
    )
    return (round(max(0.0, center - half_width), 4), round(min(1.0, center + half_width), 4))


def compute_diagnosis_evaluation_summary(database_url: str) -> dict[str, Any]:
    """Compute overall accuracy, 95% Wilson CI, Brier score, ECE, 5-bin calibration curve, and cumulative regret series."""
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT diagnosis_id, run_id, scenario_id_ground_truth, provider, diagnosis_json, "
            "diagnosis_correct, brier_score_component, instant_regret, created_at "
            "FROM diagnoses ORDER BY id ASC"
        ).fetchall()

    total = len(rows)
    if total == 0:
        return {
            "sample_count": 0,
            "accuracy": None,
            "wilson_95_ci": [0.0, 1.0],
            "small_sample_warning": "No diagnosis runs recorded yet. Trigger a fault or run the evaluation batch.",
            "brier_score": None,
            "expected_calibration_error": None,
            "cumulative_regret": 0.0,
            "regret_formula": "r_t = (1 - y_t) + 0.5 * (confidence_t - y_t)^2 ; Cumulative Regret R_T = sum(r_t)",
            "calibration_bins": [],
            "regret_timeline": [],
            "recent_diagnoses": [],
        }

    successes = sum(1 for r in rows if r[5])
    accuracy = round(successes / total, 4)
    ci_low, ci_high = wilson_95_confidence_interval(successes, total)
    mean_brier = round(sum(float(r[6]) for r in rows) / total, 4)

    # 5 calibration bins: [0.0-0.2), [0.2-0.4), [0.4-0.6), [0.6-0.8), [0.8-1.0]
    bins: list[dict[str, Any]] = [
        {"bin_label": f"{i/5:.1f} - {(i+1)/5:.1f}", "low": i / 5.0, "high": (i + 1) / 5.0, "items": []}
        for i in range(5)
    ]
    for r in rows:
        conf = float(r[4].get("confidence", 0.5))
        correct = 1.0 if r[5] else 0.0
        idx = min(4, max(0, int(conf * 5)))
        bins[idx]["items"].append((conf, correct))

    calibration_bins = []
    ece_accum = 0.0
    for b in bins:
        cnt = len(b["items"])
        if cnt > 0:
            mean_conf = round(sum(x[0] for x in b["items"]) / cnt, 4)
            emp_acc = round(sum(x[1] for x in b["items"]) / cnt, 4)
            gap = round(abs(mean_conf - emp_acc), 4)
            ece_accum += (cnt / total) * gap
        else:
            mean_conf = None
            emp_acc = None
            gap = None
        calibration_bins.append(
            {
                "bin": b["bin_label"],
                "count": cnt,
                "mean_predicted_confidence": mean_conf,
                "empirical_accuracy": emp_acc,
                "calibration_gap": gap,
            }
        )

    cum_regret = 0.0
    regret_timeline = []
    for idx, r in enumerate(rows, start=1):
        inst_reg = float(r[7])
        cum_regret = round(cum_regret + inst_reg, 4)
        regret_timeline.append(
            {
                "step": idx,
                "diagnosis_id": r[0],
                "run_id": r[1],
                "scenario_id_ground_truth": r[2],
                "predicted_component": r[4].get("root_cause", {}).get("component"),
                "confidence": r[4].get("confidence"),
                "diagnosis_correct": bool(r[5]),
                "instant_regret": inst_reg,
                "cumulative_regret": cum_regret,
                "created_at": r[8].isoformat() if r[8] else None,
            }
        )

    recent_list = list(reversed(regret_timeline[-15:]))
    ci_width_pct = round((ci_high - ci_low) * 100, 1)
    small_sample_note = (
        f"With N={total} samples, the 95% Wilson confidence interval for accuracy is "
        f"[{ci_low*100:.1f}%, {ci_high*100:.1f}%] (width: {ci_width_pct} percentage points). "
        + (
            "Small sample size (N < 30): statistical uncertainty is still wide, so avoid over-claiming point accuracy."
            if total < 30
            else "Sample size (N >= 30) provides a narrowing confidence interval suitable for baseline comparison."
        )
    )

    return {
        "sample_count": total,
        "accuracy": accuracy,
        "wilson_95_ci": [ci_low, ci_high],
        "small_sample_warning": small_sample_note,
        "brier_score": mean_brier,
        "expected_calibration_error": round(ece_accum, 4),
        "cumulative_regret": cum_regret,
        "regret_formula": "r_t = (1 - y_t) + 0.5 * (confidence_t - y_t)^2 ; Cumulative Regret R_T = sum(r_t)",
        "calibration_bins": calibration_bins,
        "regret_timeline": regret_timeline,
        "recent_diagnoses": recent_list,
    }


def execute_diagnosis_pipeline(
    database_url: str,
    prometheus_url: str,
    loki_url: str,
    run_id: str | None = None,
    use_live_llm: bool = True,
) -> dict[str, Any]:
    """Run the end-to-end diagnosis, validation, feature extraction, experience logging, and scoring pipeline."""
    # Determine ground-truth scenario strictly for post-diagnosis scoring (never passed into evidence!)
    ground_truth_scenario = "healthy_none"
    if active_faults:
        ground_truth_scenario = sorted(active_faults)[0]
    elif run_id:
        with psycopg.connect(database_url) as connection:
            inc_row = connection.execute(
                "SELECT scenario_id FROM incidents WHERE run_id = %s ORDER BY id DESC LIMIT 1",
                (run_id,),
            ).fetchone()
            if inc_row:
                ground_truth_scenario = inc_row[0]

    evidence = build_enriched_evidence(database_url, prometheus_url, loki_url, run_id=run_id)
    effective_run_id = evidence["run_id"]

    if use_live_llm:
        raw_diag, provider = call_gemini_diagnosis(evidence)
    else:
        raw_diag, provider = evidence_grounded_analyzer(evidence), "evidence-grounded-analyzer"

    diagnosis, removed_refs = validate_and_sanitize_diagnosis(raw_diag, evidence)
    features_bundle = extract_incident_features(evidence, diagnosis)
    scoring = score_diagnosis_against_ground_truth(diagnosis, ground_truth_scenario)

    # Persist diagnosis and link to incidents + experience_records
    experience_payload = {
        "experience_id": f"exp-{diagnosis['diagnosis_id']}",
        "run_id": effective_run_id,
        "scenario_id": ground_truth_scenario,
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "features": features_bundle["schema_features"],
        "chosen_action": {
            "action_id": "observe_and_diagnose",
            "risk_level": "R0",
            "approval_status": "not_required",
            "policy_version": "diagnosis-v1",
            "predicted_success_probability": diagnosis["confidence"],
        },
        "outcome": {
            "status": "success" if scoring["diagnosis_correct"] else "inconclusive",
            "recovery_time_seconds": None,
            "diagnosis_correct": scoring["diagnosis_correct"],
            "notes": f"diagnosis evaluated against ground truth ({ground_truth_scenario}). Brier={scoring['brier_score_component']}, Regret={scoring['instant_regret']}.",
        },
    }

    with psycopg.connect(database_url) as connection:
        inc_row = connection.execute(
            "SELECT id FROM incidents WHERE run_id = %s ORDER BY id DESC LIMIT 1",
            (effective_run_id,),
        ).fetchone()
        incident_id = inc_row[0] if inc_row else None
        if incident_id is not None:
            connection.execute(
                "UPDATE incidents SET diagnosis_id = %s, status = CASE WHEN status = 'open' THEN 'acknowledged' ELSE status END, updated_at = NOW() WHERE id = %s",
                (diagnosis["diagnosis_id"], incident_id),
            )
        connection.execute(
            "INSERT INTO diagnoses (diagnosis_id, run_id, incident_id, scenario_id_ground_truth, provider, "
            "diagnosis_json, evidence_json, features_json, diagnosis_correct, brier_score_component, instant_regret) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (
                diagnosis["diagnosis_id"],
                effective_run_id,
                incident_id,
                ground_truth_scenario,
                provider,
                Jsonb(diagnosis),
                Jsonb(evidence),
                Jsonb(features_bundle["ml_feature_vector"]),
                scoring["diagnosis_correct"],
                scoring["brier_score_component"],
                scoring["instant_regret"],
            ),
        )
        connection.execute(
            "INSERT INTO experience_records (run_id, scenario_id, record) VALUES (%s, %s, %s)",
            (effective_run_id, ground_truth_scenario, Jsonb(experience_payload)),
        )

    return {
        "diagnosis": diagnosis,
        "provider": provider,
        "hallucinated_refs_removed": removed_refs,
        "evidence": evidence,
        "extracted_features": features_bundle["ml_feature_vector"],
        "evaluation": scoring,
        "experience_record_id": experience_payload["experience_id"],
    }

