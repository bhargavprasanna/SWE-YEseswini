"""Outcome Prediction Engine (domain-agnostic features + state-by-action interactions).

Removes the hand-engineered `action_matches_observed_evidence` shortcut completely. Instead, the
classifier learns from raw telemetry, generic tool catalog metadata (target component and risk tier),
action one-hot indicators, and automatic pairwise `log_signal x action` interactions.
"""

from datetime import datetime, timezone
from typing import Any

import numpy as np
import psycopg
from fastapi import HTTPException
from psycopg.types.json import Jsonb

try:
    from sklearn.linear_model import LogisticRegression, Ridge
    from sklearn.metrics import brier_score_loss, f1_score, precision_score, recall_score, roc_auc_score
except ImportError:
    class LogisticRegression:  # type: ignore[no-redef]
        """Pure-NumPy L2-regularized Logistic Regression with balanced class weighting fallback."""

        def __init__(self, class_weight="balanced", C=1.5, max_iter=1000, random_state=42):
            self.class_weight = class_weight
            self.C = C
            self.max_iter = max_iter
            self.random_state = random_state
            self.coef_ = np.zeros((1, 1))
            self.intercept_ = np.zeros(1)
            self.classes_ = np.array([0, 1])
            self.n_features_in_ = 1

        def fit(self, X: np.ndarray, y: np.ndarray):
            X = np.asarray(X, dtype=float)
            y = np.asarray(y, dtype=float)
            n_samples, n_features = X.shape
            w = np.zeros(n_features, dtype=float)
            b = 0.0
            if self.class_weight == "balanced":
                n_pos = max(1.0, float(np.sum(y == 1)))
                n_neg = max(1.0, float(np.sum(y == 0)))
                sample_weights = np.where(y == 1, n_samples / (2.0 * n_pos), n_samples / (2.0 * n_neg))
            else:
                sample_weights = np.ones(n_samples, dtype=float)
            lr = 0.2
            reg_lambda = 1.0 / max(1e-6, float(self.C))
            for _ in range(self.max_iter):
                logits = np.clip(X @ w + b, -30.0, 30.0)
                probs = 1.0 / (1.0 + np.exp(-logits))
                diff = (probs - y) * sample_weights
                grad_w = (X.T @ diff) / n_samples + (reg_lambda / n_samples) * w
                grad_b = float(np.mean(diff))
                w -= lr * grad_w
                b -= lr * grad_b
            self.coef_ = w.reshape(1, -1)
            self.intercept_ = np.array([b])
            self.n_features_in_ = n_features
            return self

        def predict_proba(self, X: np.ndarray) -> np.ndarray:
            X = np.asarray(X, dtype=float)
            logits = np.clip(X @ self.coef_[0] + self.intercept_[0], -30.0, 30.0)
            p1 = 1.0 / (1.0 + np.exp(-logits))
            return np.column_stack([1.0 - p1, p1])

    class Ridge:  # type: ignore[no-redef]
        """Pure-NumPy Ridge Regression fallback."""

        def __init__(self, alpha=1.0):
            self.alpha = alpha
            self.coef_ = np.zeros(1)
            self.intercept_ = 0.0
            self.n_features_in_ = 1

        def fit(self, X: np.ndarray, y: np.ndarray):
            X = np.asarray(X, dtype=float)
            y = np.asarray(y, dtype=float)
            X_aug = np.column_stack([X, np.ones(X.shape[0])])
            reg = np.eye(X_aug.shape[1]) * float(self.alpha)
            reg[-1, -1] = 0.0
            params = np.linalg.pinv(X_aug.T @ X_aug + reg) @ (X_aug.T @ y)
            self.coef_ = params[:-1]
            self.intercept_ = float(params[-1])
            self.n_features_in_ = X.shape[1]
            return self

        def predict(self, X: np.ndarray) -> np.ndarray:
            X = np.asarray(X, dtype=float)
            return X @ self.coef_ + self.intercept_

    def brier_score_loss(y_true, y_prob) -> float:  # type: ignore[no-redef]
        return float(np.mean((np.asarray(y_prob, dtype=float) - np.asarray(y_true, dtype=float)) ** 2))

    def precision_score(y_true, y_pred, zero_division=0) -> float:  # type: ignore[no-redef]
        yt, yp = np.asarray(y_true), np.asarray(y_pred)
        tp = int(np.sum((yt == 1) & (yp == 1)))
        fp = int(np.sum((yt == 0) & (yp == 1)))
        return tp / (tp + fp) if (tp + fp) > 0 else float(zero_division)

    def recall_score(y_true, y_pred, zero_division=0) -> float:  # type: ignore[no-redef]
        yt, yp = np.asarray(y_true), np.asarray(y_pred)
        tp = int(np.sum((yt == 1) & (yp == 1)))
        fn = int(np.sum((yt == 1) & (yp == 0)))
        return tp / (tp + fn) if (tp + fn) > 0 else float(zero_division)

    def f1_score(y_true, y_pred, zero_division=0) -> float:  # type: ignore[no-redef]
        p = precision_score(y_true, y_pred, zero_division=zero_division)
        r = recall_score(y_true, y_pred, zero_division=zero_division)
        return (2.0 * p * r / (p + r)) if (p + r) > 0 else float(zero_division)

    def roc_auc_score(y_true, y_prob) -> float:  # type: ignore[no-redef]
        yt, yp = np.asarray(y_true, dtype=int), np.asarray(y_prob, dtype=float)
        pos, neg = yp[yt == 1], yp[yt == 0]
        if len(pos) == 0 or len(neg) == 0:
            return 0.5
        return float(np.mean((pos[:, None] > neg[None, :]) + 0.5 * (pos[:, None] == neg[None, :])))

from remediation.tools import REMEDIATION_TOOLS

LOG_FLAG_NAMES = [
    "log_db_error_present",
    "log_cache_error_present",
    "log_api_500_present",
    "log_slow_route_present",
    "log_cache_partial_present",
]

ACTION_ONEHOT_SPEC = [
    ("act_is_disable_latency", "disable_api_latency_switch"),
    ("act_is_clear_error", "clear_api_error_switch"),
    ("act_is_restore_db", "restore_database_connection"),
    ("act_is_restore_cache", "restore_cache_connection"),
    ("act_is_flush_cache", "flush_cache_hot_keys"),
    ("act_is_query_only", "query_health_and_logs"),
]

BASE_FEATURE_NAMES = [
    "prom_api_p95_latency_seconds",
    "prom_api_p95_ratio_to_baseline",
    "prom_api_5xx_per_second",
    "prom_request_rate",
    "diagnosis_confidence",
    *LOG_FLAG_NAMES,
    "diag_is_api",
    "diag_is_database",
    "diag_is_cache",
    "action_targets_diagnosed_component",
    "action_is_readonly",
    "action_is_r1_partial",
    "action_is_r2_reset",
    *[col for col, _aid in ACTION_ONEHOT_SPEC],
]

INTERACTION_FEATURE_NAMES = [
    f"{log_name}__x__{act_col}"
    for log_name in LOG_FLAG_NAMES
    for act_col, _aid in ACTION_ONEHOT_SPEC
]

FEATURE_NAMES = BASE_FEATURE_NAMES + INTERACTION_FEATURE_NAMES

ACTIVE_ML_MODEL: dict[str, Any] = {
    "trained": False,
    "model_version": "untrained-neutral-prior-v0",
    "classifier": None,
    "mttr_regressor": None,
    "metrics": {},
}


def build_action_feature_vector(
    extracted_features: dict[str, float],
    diagnosed_component: str,
    action_id: str,
) -> list[float]:
    """Turn `(incident_state + diagnosis + candidate_action)` into a 53-element numerical vector.

    Contains ZERO ground-truth scenario labels and ZERO hand-coded `addresses_evidence` mapping.
    Instead, it pairs raw telemetry and generic tool catalog metadata (target component + risk tier)
    with automatic `log_signal x action_onehot` pairwise interactions so LogisticRegression can
    learn which tool fixes which telemetry signature directly from verified outcomes.
    """
    p95 = float(extracted_features.get("prom_api_p95_latency_seconds", 0.02))
    p95_ratio = float(extracted_features.get("prom_api_p95_ratio_to_baseline", round(p95 / 0.18, 3)))
    err_5xx = float(extracted_features.get("prom_api_5xx_per_second", 0.0))
    req_rate = float(extracted_features.get("prom_request_rate", 0.2))
    diag_conf = float(extracted_features.get("diagnosis_confidence", 0.8))

    log_vals = [float(extracted_features.get(name, 0.0)) for name in LOG_FLAG_NAMES]

    comp = diagnosed_component.strip().lower()
    diag_is_api = 1.0 if comp == "api" else 0.0
    diag_is_db = 1.0 if comp == "database" else 0.0
    diag_is_cache = 1.0 if comp == "cache" else 0.0

    tool = REMEDIATION_TOOLS.get(action_id, {})
    tool_comp = str(tool.get("target_component", "")).strip().lower()
    risk_level = str(tool.get("risk_level", "R1")).strip().upper()
    action_targets_comp = 1.0 if (tool_comp and tool_comp == comp) else 0.0
    action_is_readonly = 1.0 if risk_level == "R0" else 0.0
    action_is_r1 = 1.0 if risk_level == "R1" else 0.0
    action_is_r2 = 1.0 if risk_level == "R2" else 0.0

    act_vals = [1.0 if action_id == aid else 0.0 for _col, aid in ACTION_ONEHOT_SPEC]
    interactions = [lv * av for lv in log_vals for av in act_vals]

    return [
        p95,
        p95_ratio,
        err_5xx,
        req_rate,
        diag_conf,
        *log_vals,
        diag_is_api,
        diag_is_db,
        diag_is_cache,
        action_targets_comp,
        action_is_readonly,
        action_is_r1,
        action_is_r2,
        *act_vals,
        *interactions,
    ]


def predict_candidate_outcomes(
    extracted_features: dict[str, float],
    diagnosed_component: str,
    candidate_action_ids: list[str],
) -> dict[str, dict[str, Any]]:
    """Predict recovery probability and MTTR for each candidate action."""
    if ACTIVE_ML_MODEL["trained"] and ACTIVE_ML_MODEL["classifier"] is not None:
        clf: LogisticRegression = ACTIVE_ML_MODEL["classifier"]
        reg: Ridge | None = ACTIVE_ML_MODEL["mttr_regressor"]
        model_version = ACTIVE_ML_MODEL["model_version"]

        X_rows = [
            build_action_feature_vector(extracted_features, diagnosed_component, aid)
            for aid in candidate_action_ids
        ]
        X_mat = np.array(X_rows, dtype=float)
        probs = clf.predict_proba(X_mat)[:, 1]
        mttrs = reg.predict(X_mat) if reg is not None else np.full(len(candidate_action_ids), 5.0)

        results: dict[str, dict[str, Any]] = {}
        for idx, aid in enumerate(candidate_action_ids):
            tool = REMEDIATION_TOOLS.get(aid, {})
            if tool.get("risk_level") == "R3":
                results[aid] = {
                    "action_id": aid,
                    "predicted_success_probability": 0.0,
                    "predicted_mttr_seconds": None,
                    "model_version": model_version,
                }
            else:
                prob = round(float(max(0.01, min(0.99, probs[idx]))), 4)
                est_mttr = round(float(max(1.5, min(30.0, mttrs[idx]))), 2)
                results[aid] = {
                    "action_id": aid,
                    "predicted_success_probability": prob,
                    "predicted_mttr_seconds": est_mttr,
                    "model_version": model_version,
                }
        return results

    # Neutral cold-start prior before training (zero evidence-match peeking)
    results = {}
    for aid in candidate_action_ids:
        tool = REMEDIATION_TOOLS.get(aid, {})
        if tool.get("risk_level") == "R3":
            results[aid] = {
                "action_id": aid,
                "predicted_success_probability": 0.0,
                "predicted_mttr_seconds": None,
                "model_version": "cold-start-neutral-v0",
            }
        else:
            results[aid] = {
                "action_id": aid,
                "predicted_success_probability": 0.5,
                "predicted_mttr_seconds": tool.get("base_mttr_seconds", 5.5),
                "model_version": "cold-start-neutral-v0",
            }
    return results


def _fit_classifier(X: np.ndarray, y: np.ndarray) -> LogisticRegression:
    clf = LogisticRegression(class_weight="balanced", C=1.5, max_iter=1000, random_state=42)
    clf.fit(X, y)
    return clf


def _stratified_folds(y: np.ndarray, k: int, seed: int = 42) -> list[tuple[np.ndarray, np.ndarray]]:
    rng = np.random.default_rng(seed)
    fold_of = np.zeros(len(y), dtype=int)
    for label in (0, 1):
        idx = np.where(y == label)[0]
        rng.shuffle(idx)
        for pos, i in enumerate(idx):
            fold_of[i] = pos % k
    all_idx = np.arange(len(y))
    return [(all_idx[fold_of != f], all_idx[fold_of == f]) for f in range(k)]


def _group_folds(groups: list[str]) -> list[tuple[np.ndarray, np.ndarray]]:
    arr = np.array(groups)
    all_idx = np.arange(len(arr))
    return [(all_idx[arr != g], all_idx[arr == g]) for g in sorted(set(groups))]


def _classification_metrics(y: np.ndarray, probs: np.ndarray) -> dict[str, Any]:
    n = len(y)
    preds = (probs >= 0.5).astype(int)
    both = len(set(y.tolist())) > 1
    bins: list[list[tuple[float, float]]] = [[] for _ in range(5)]
    for p_val, y_val in zip(probs, y):
        bins[min(4, max(0, int(float(p_val) * 5)))].append((float(p_val), float(y_val)))
    curve: list[dict[str, Any]] = []
    ece = 0.0
    for i, items in enumerate(bins):
        cnt = len(items)
        mean_p = round(sum(x[0] for x in items) / cnt, 4) if cnt else None
        emp = round(sum(x[1] for x in items) / cnt, 4) if cnt else None
        gap = round(abs(mean_p - emp), 4) if (mean_p is not None and emp is not None) else None
        if cnt and gap is not None:
            ece += (cnt / n) * gap
        curve.append({
            "bin": f"{i/5:.1f} - {(i+1)/5:.1f}",
            "count": cnt,
            "mean_predicted_prob": mean_p,
            "actual_success_rate": emp,
            "calibration_gap": gap,
        })
    return {
        "n": n,
        "accuracy": round(float(np.mean(preds == y)), 4),
        "precision": round(float(precision_score(y, preds, zero_division=0)), 4),
        "recall": round(float(recall_score(y, preds, zero_division=0)), 4),
        "f1_score": round(float(f1_score(y, preds, zero_division=0)), 4),
        "roc_auc": round(float(roc_auc_score(y, probs)), 4) if both else None,
        "brier_score": round(float(brier_score_loss(y, probs)), 4),
        "expected_calibration_error": round(ece, 4),
        "calibration_curve": curve,
    }


def _out_of_fold_metrics(
    X: np.ndarray, y: np.ndarray, folds: list[tuple[np.ndarray, np.ndarray]]
) -> dict[str, Any] | None:
    probs = np.full(len(y), np.nan)
    for train_idx, test_idx in folds:
        if len(test_idx) == 0 or len(set(y[train_idx].tolist())) < 2:
            continue
        probs[test_idx] = _fit_classifier(X[train_idx], y[train_idx]).predict_proba(X[test_idx])[:, 1]
    mask = ~np.isnan(probs)
    if mask.sum() < 2:
        return None
    return _classification_metrics(y[mask], probs[mask])


def _model_params(clf: Any, reg: Any) -> dict[str, Any]:
    return {
        "feature_names": FEATURE_NAMES,
        "clf_coef": [float(c) for c in clf.coef_[0]],
        "clf_intercept": [float(c) for c in clf.intercept_],
        "reg_coef": [float(c) for c in reg.coef_] if reg is not None else None,
        "reg_intercept": float(reg.intercept_) if reg is not None else None,
    }


def restore_model_from_params(version: str, metrics: dict[str, Any], params: dict[str, Any]) -> bool:
    """Pure-memory model reconstruction from JSON parameters (no pickle, testable without Postgres)."""
    if not params or params.get("feature_names") != FEATURE_NAMES:
        return False
    try:
        clf = LogisticRegression()
        clf.classes_ = np.array([0, 1])
        clf.coef_ = np.array([params["clf_coef"]], dtype=float)
        clf.intercept_ = np.array(params["clf_intercept"], dtype=float)
        clf.n_features_in_ = len(FEATURE_NAMES)
        reg = None
        if params.get("reg_coef") is not None:
            reg = Ridge()
            reg.coef_ = np.array(params["reg_coef"], dtype=float)
            reg.intercept_ = float(params["reg_intercept"])
            reg.n_features_in_ = len(FEATURE_NAMES)
        clf.predict_proba(np.zeros((1, len(FEATURE_NAMES))))
        ACTIVE_ML_MODEL.update(
            trained=True, model_version=version, classifier=clf, mttr_regressor=reg, metrics=metrics
        )
        return True
    except (KeyError, TypeError, ValueError):
        return False


def restore_latest_model(database_url: str) -> bool:
    """Rebuild the trained predictor from JSON coefficients stored in Postgres (no pickle)."""
    try:
        with psycopg.connect(database_url) as connection:
            row = connection.execute(
                "SELECT model_version, metrics_json, params_json FROM ml_model_registry "
                "WHERE params_json IS NOT NULL ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if not row:
            return False
        version, metrics, params = row
        return restore_model_from_params(version, metrics or {}, params or {})
    except (psycopg.Error, KeyError, TypeError, ValueError):
        return False


def train_outcome_models_from_records(
    rows: list[tuple[Any, ...]],
) -> tuple[LogisticRegression, Ridge | None, dict[str, Any]]:
    """Train and cross-validate the outcome predictor on in-memory records (no DB required)."""
    if len(rows) < 6:
        raise HTTPException(
            status_code=400,
            detail=f"Need at least 6 completed remediation runs to train ML models; currently have {len(rows)}.",
        )

    X_list: list[list[float]] = []
    y_list: list[int] = []
    groups: list[str] = []
    X_mttr: list[list[float]] = []
    y_mttr: list[float] = []
    seen: set[tuple] = set()
    duplicates_dropped = 0
    for _, action_id, status, mttr, feat_dict, diag_comp, scenario in rows:
        vec = build_action_feature_vector(feat_dict or {}, diag_comp or "api", action_id)
        label = 1 if status == "success" else 0
        sig = (tuple(round(float(v), 2) for v in vec), label)
        if sig in seen:
            duplicates_dropped += 1
            continue
        seen.add(sig)
        X_list.append(vec)
        y_list.append(label)
        groups.append(scenario)
        if label == 1 and mttr is not None:
            X_mttr.append(vec)
            y_mttr.append(float(mttr))

    X_arr = np.array(X_list, dtype=float)
    y_arr = np.array(y_list, dtype=int)
    n_total = len(y_arr)
    n_pos = int(np.sum(y_arr == 1))
    n_neg = int(np.sum(y_arr == 0))
    if n_pos == 0 or n_neg == 0:
        raise HTTPException(
            status_code=400,
            detail="Training set must contain at least one 'success' and one 'failure' outcome.",
        )

    k = min(5, n_pos, n_neg)
    strat_folds = _stratified_folds(y_arr, k) if k >= 2 else []
    scen_folds = _group_folds(groups)
    X_no_interactions = X_arr[:, : len(BASE_FEATURE_NAMES)]

    held_out = _out_of_fold_metrics(X_arr, y_arr, strat_folds) if strat_folds else None
    strict = _out_of_fold_metrics(X_arr, y_arr, scen_folds)
    headline_grouped = len(set(groups)) >= 2 and strict is not None
    ablation_linear_only = {
        "stratified_kfold": _out_of_fold_metrics(X_no_interactions, y_arr, strat_folds) if strat_folds else None,
        "leave_one_scenario_out": _out_of_fold_metrics(X_no_interactions, y_arr, scen_folds),
    }

    clf = _fit_classifier(X_arr, y_arr)
    mttr_reg = None
    if len(X_mttr) >= 2:
        mttr_reg = Ridge(alpha=1.0)
        mttr_reg.fit(np.array(X_mttr, dtype=float), np.array(y_mttr, dtype=float))
    train_metrics = _classification_metrics(y_arr, clf.predict_proba(X_arr)[:, 1])
    headline: dict[str, Any] = (strict if headline_grouped else (held_out or train_metrics)) or {}

    coef_list = sorted(
        [{"feature": name, "coefficient": round(float(c), 4)} for name, c in zip(FEATURE_NAMES, clf.coef_[0])],
        key=lambda x: abs(float(x["coefficient"])),  # type: ignore[arg-type]
        reverse=True,
    )
    model_version = f"logreg-interactions-v3 (N={n_total})"
    metrics_summary = {
        "model_version": model_version,
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "sample_count": n_total,
        "uses_evidence_match_shortcut": False,
        "feature_count": len(FEATURE_NAMES),
        "class_balance": {
            "success_count": n_pos,
            "failure_count": n_neg,
            "success_ratio": round(n_pos / n_total, 4),
            "balanced_weight_success": round(n_total / (2.0 * n_pos), 3),
            "balanced_weight_failure": round(n_total / (2.0 * n_neg), 3),
        },
        "evaluation_method": (
            "grouped_leave_one_scenario_out"
            if headline_grouped
            else (f"stratified_{k}fold_out_of_fold" if held_out else "train_set_only")
        ),
        "duplicates_dropped": duplicates_dropped,
        "stratified_kfold_out_of_fold": {key: held_out[key] for key in ("accuracy", "roc_auc", "brier_score")} if held_out else None,
        "evaluation_note": (
            "Zero hand-coded evidence-match shortcut: uses raw telemetry, generic tool metadata, and "
            "pairwise log x action interactions. strict_leave_one_scenario_out tests unseen-scenario transfer."
        ),
        "accuracy": headline["accuracy"],
        "precision": headline["precision"],
        "recall": headline["recall"],
        "f1_score": headline["f1_score"],
        "roc_auc": headline["roc_auc"],
        "brier_score": headline["brier_score"],
        "expected_calibration_error": headline["expected_calibration_error"],
        "calibration_curve": headline["calibration_curve"],
        "strict_leave_one_scenario_out": strict,
        "ablation_without_interaction_features": ablation_linear_only,
        "train_set_metrics": {key: train_metrics[key] for key in ("accuracy", "roc_auc", "brier_score")},
        "top_feature_coefficients": coef_list[:6],
    }
    return clf, mttr_reg, metrics_summary


def train_outcome_models(database_url: str) -> dict[str, Any]:
    """Fetch verified runs from Postgres, fit interaction LogisticRegression + Ridge, and persist JSON params."""
    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT remediation_id, chosen_action_id, outcome_status, actual_mttr_seconds, "
            "features_json, diagnosed_component, scenario_id_ground_truth "
            "FROM remediation_runs WHERE outcome_status IN ('success', 'failure') "
            "AND scenario_id_ground_truth <> 'compound_db_latency' "
            "AND verification_json->>'verification_version' = 'recovery-v2-paced' ORDER BY id ASC"
        ).fetchall()

    clf, mttr_reg, metrics_summary = train_outcome_models_from_records(rows)
    ACTIVE_ML_MODEL.update(
        trained=True,
        model_version=metrics_summary["model_version"],
        classifier=clf,
        mttr_regressor=mttr_reg,
        metrics=metrics_summary,
    )
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "INSERT INTO ml_model_registry (model_version, metrics_json, params_json) VALUES (%s, %s, %s)",
            (metrics_summary["model_version"], Jsonb(metrics_summary), Jsonb(_model_params(clf, mttr_reg))),
        )
    return metrics_summary
