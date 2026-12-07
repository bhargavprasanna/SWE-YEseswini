"""Context-aware UCB policy (warm-started from ML priors) and evaluation summaries."""

from __future__ import annotations

import json
import math
import os
import time
from collections import defaultdict
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from fastapi import Depends, FastAPI, HTTPException, Query
from auth import build_auth_dependency
from llm_usage import check_budget, record_llm_call, tokens_from_usage_metadata

# Tunable UCB1 + ML prior configuration constants (documented in & reports)
UCB_EXPLORATION_WEIGHT = 0.25
UCB_ML_PRIOR_STRENGTH = 2.0
UCB_MTTR_PENALTY_WEIGHT = 0.08


def derive_context_key(
    diagnosed_component: str,
    features: dict[str, Any] | None = None,
    diagnosis: dict[str, Any] | None = None,
) -> tuple[str, str]:
    """Derive a deterministic (component, symptom) context key strictly from pre-action signals.

    Never reads ground-truth scenario_id. Splits overloaded components like `api`
    into `high_latency` vs `http_5xx`, `cache` into `partial_cache_degradation` vs
    `cache_unavailable`, and assigns the held-out compound fault its own explicit key
    `db_unavailable+high_latency`.
    """
    comp = (diagnosed_component or "api").strip().lower()
    feat = features or {}
    p95 = float(feat.get("prom_api_p95_latency_seconds") or 0.0)
    err_5xx = float(feat.get("prom_api_5xx_per_second") or 0.0)
    log_slow = float(feat.get("log_slow_route_present") or 0.0)
    log_500 = float(feat.get("log_api_500_present") or 0.0)
    log_partial = float(feat.get("log_cache_partial_present") or 0.0)
    log_hang = float(feat.get("log_worker_hang_present") or 0.0)

    if comp == "database":
        # Telemetry only: a DB failure that ALSO shows a slow handler / high p95 gets the combined key.
        if p95 > 0.5 or log_slow > 0:
            return ("database", "db_unavailable+high_latency")
        return ("database", "db_unavailable")

    if comp == "cache":
        if log_partial > 0:
            return ("cache", "partial_cache_degradation")
        return ("cache", "cache_unavailable")

    if comp == "api":
        if log_hang > 0:
            return ("api", "worker_hang")
        if log_slow > 0 or (p95 > 0.5 and log_500 == 0 and err_5xx < 0.01):
            return ("api", "high_latency")
        return ("api", "http_5xx")

    return (comp, "nominal")


def format_context_key(ctx: tuple[str, str]) -> str:
    return f"{ctx[0]}:{ctx[1]}"


def load_action_experiences(
    database_url: str,
    diagnosed_component: str,
    context_key: str | None = None,
    suite_id: str | None = None,
    policy_mode: str = "ucb_bandit",
) -> list[dict[str, Any]]:
    """Load UCB's OWN completed outcomes (policy_mode='ucb_bandit') matching the (component, symptom) context.

    `policy_mode` selects WHICH bandit arm's history is read (the discounted variant keeps its own); with
    `suite_id` only that benchmark block is visible, so a block starts from the ML prior, not from an earlier suite.

    Other policies' runs (oracle, runbook, naive, ML, random, exploration, manual overrides) are deliberately
    not visible, so UCB cannot borrow another arm's result.

    Ground-truth scenario labels are deliberately not used for retrieval: the
    policy only sees pre-action diagnosis and telemetry context.
    """
    import psycopg

    with psycopg.connect(database_url) as connection:
        rows = connection.execute(
            "SELECT chosen_action_id, outcome_status, actual_mttr_seconds, policy_mode, "
            "run_id, completed_at, features_json, diagnosed_component, context_key "
            "FROM remediation_runs WHERE lower(diagnosed_component) = lower(%s) "
            "AND execution_status = 'completed' AND outcome_status IN ('success', 'failure') "
            "AND policy_mode = %s "
            "AND (%s::text IS NULL OR suite_id = %s) "
            "AND verification_json->>'verification_version' = 'recovery-v2-paced' ORDER BY id ASC",
            (diagnosed_component, policy_mode, suite_id, suite_id),
        ).fetchall()

    results: list[dict[str, Any]] = []
    for row in rows:
        action_id, outcome, mttr, pol_mode, run_id, completed_at, feat_json, comp, stored_ctx = row
        # Use the key stored at proposal time; rows from older databases fall back to re-deriving it.
        row_ctx = stored_ctx or format_context_key(derive_context_key(comp or diagnosed_component, feat_json))
        if context_key is not None and row_ctx != context_key:
            continue
        results.append(
            {
                "action_id": action_id,
                "success": outcome == "success",
                "outcome_status": outcome,
                "actual_mttr_seconds": mttr,
                "policy_mode": pol_mode,
                "context_key": row_ctx,
                "run_id": run_id,
                "completed_at": completed_at.isoformat() if completed_at else None,
            }
        )
    return results


def select_ucb_candidate(
    candidates: list[dict[str, Any]],
    experiences: list[dict[str, Any]],
    exploration_weight: float = UCB_EXPLORATION_WEIGHT,
    prior_strength: float = UCB_ML_PRIOR_STRENGTH,
    mttr_penalty_weight: float = UCB_MTTR_PENALTY_WEIGHT,
    discount_gamma: float = 1.0,
) -> tuple[str, list[dict[str, Any]]]:
    """ML-warm-started UCB1 selection over safety-gate-approved candidates.

    Each arm starts with `prior_strength` pseudo-observations at 's
    `predicted_success_probability` (defaulting to 0.5 if absent) and subtracts
    a small normalized MTTR penalty so faster fixes win ties.
    """
    safe = [c for c in candidates if c.get("safety_gate", {}).get("allowed")]
    if not safe:
        raise ValueError("No safety-gate-approved action candidates are available")

    stats: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0])
    total_hist = len(experiences)
    for idx, item in enumerate(experiences):
        age = (total_hist - 1) - idx
        weight = (discount_gamma ** age) if (0.0 < discount_gamma < 1.0) else 1.0
        slot = stats[item["action_id"]]
        slot[0] += weight
        slot[1] += weight * float(bool(item["success"]))

    total_obs = sum(v[0] for v in stats.values())
    total_eff = max(2.0, total_obs + prior_strength * len(safe))

    scored: list[dict[str, Any]] = []
    for c in safe:
        n, wins = stats[c["action_id"]]
        raw_prior = c.get("predicted_success_probability")
        p_ml = float(raw_prior) if raw_prior is not None else 0.5
        n_eff = prior_strength + n
        mean_eff = (prior_strength * p_ml + wins) / n_eff
        bonus = exploration_weight * math.sqrt(2.0 * math.log(total_eff) / n_eff)

        pred_mttr = c.get("predicted_mttr_seconds")
        mttr_norm = min(1.0, float(pred_mttr) / 30.0) if pred_mttr is not None else (5.0 / 30.0)
        mttr_penalty = mttr_penalty_weight * mttr_norm

        score = mean_eff + bonus - mttr_penalty
        scored.append(
            {
                "action_id": c["action_id"],
                "successes": wins,
                "trials": n,
                "ml_prior": round(p_ml, 4),
                "empirical_success_rate": round(wins / n, 4) if n else None,
                "mttr_penalty": round(mttr_penalty, 4),
                "ucb_score": round(score, 6),
                "exploration": n == 0,
            }
        )

    selected = max(scored, key=lambda item: item["ucb_score"])["action_id"]
    return selected, scored


def simulate_ucb_recovery(
    prior_by_action: dict[str, float],
    success_by_action: dict[str, bool],
    runs: int = 30,
    predicted_mttr: float = 5.0,
) -> dict[str, Any]:
    """Offline demo (no database, no Docker): can UCB recover when the prior is wrong?

    `prior_by_action` is the ML predicted success probability for each tool; `success_by_action` is what
    would really happen if that tool were run. The static ML policy always picks the highest prior; UCB
    keeps updating from outcomes. This is a simulation of the selection rule, not a live benchmark.
    """
    candidates = [
        {
            "action_id": action_id,
            "safety_gate": {"allowed": True},
            "predicted_success_probability": prior,
            "predicted_mttr_seconds": predicted_mttr,
        }
        for action_id, prior in prior_by_action.items()
    ]
    static_pick = max(prior_by_action, key=lambda action: prior_by_action[action])
    history: list[dict[str, Any]] = []
    ucb_outcomes: list[int] = []
    for _ in range(runs):
        pick, _scores = select_ucb_candidate(candidates, history)
        ok = bool(success_by_action[pick])
        history.append({"action_id": pick, "success": ok})
        ucb_outcomes.append(int(ok))
    static_outcomes = [int(bool(success_by_action[static_pick]))] * runs
    return {
        "runs": runs,
        "static_ml_pick": static_pick,
        "static_ml_successes": sum(static_outcomes),
        "ucb_successes": sum(ucb_outcomes),
        "ucb_failures_before_first_success": ucb_outcomes.index(1) if 1 in ucb_outcomes else runs,
        "ucb_outcomes": ucb_outcomes,
    }




def _mcnemar_exact(a: list[int], b: list[int]) -> float:
    b_wins = sum(1 for x, y in zip(a, b) if x == 0 and y == 1)
    a_wins = sum(1 for x, y in zip(a, b) if x == 1 and y == 0)
    n_disc = b_wins + a_wins
    if n_disc == 0:
        return 1.0
    k = min(b_wins, a_wins)
    tail = sum(math.comb(n_disc, i) for i in range(k + 1)) / (2 ** n_disc)
    return round(min(1.0, 2.0 * tail), 6)


def simulate_regime_drift(
    phase1_runs: int = 15,
    phase2_runs: int = 20,
    discount_gamma: float = 0.78,
    runbook_update_after_failures: int = 5,
    ml_retrain_interval: int = 8,
) -> dict[str, Any]:
    """Non-stationary regime-drift comparison with fair adaptive baselines.

    Phase 1 (`phase1_runs`): `flush_cache_hot_keys` fixes `partial_cache_degradation`.
    Phase 2 (`phase2_runs`, drift): `flush_cache_hot_keys` stops working and only
    `restore_cache_connection` succeeds.

    Compares Discounted UCB1 against two realistic updating baselines (not just a static strawman):
      - `runbook_with_escalation`: human operator updates the runbook after `runbook_update_after_failures`
        consecutive failures.
      - `ml_periodic_retrain`: ML policy retrains every `ml_retrain_interval` incidents on recent outcomes.
      - `static_runbook`: unmaintained lookup table (reference lower bound only).
    """
    candidates = [
        {"action_id": "flush_cache_hot_keys", "safety_gate": {"allowed": True}, "predicted_success_probability": 0.90, "predicted_mttr_seconds": 3.5},
        {"action_id": "restore_cache_connection", "safety_gate": {"allowed": True}, "predicted_success_probability": 0.55, "predicted_mttr_seconds": 5.1},
    ]
    ucb_history: list[dict[str, Any]] = []
    ucb_out: list[int] = []
    static_rb_out: list[int] = []
    adaptive_rb_out: list[int] = []
    periodic_ml_out: list[int] = []

    rb_action = "flush_cache_hot_keys"
    rb_consec_fails = 0
    ml_action = "flush_cache_hot_keys"
    ml_window_fails = 0

    total = phase1_runs + phase2_runs
    for step in range(total):
        truth = (
            {"flush_cache_hot_keys": True, "restore_cache_connection": True}
            if step < phase1_runs
            else {"flush_cache_hot_keys": False, "restore_cache_connection": True}
        )
        # 1. Static runbook (unmaintained lower bound)
        static_rb_out.append(int(truth["flush_cache_hot_keys"]))

        # 2. Fair human runbook with escalation after M consecutive failures
        rb_ok = bool(truth[rb_action])
        adaptive_rb_out.append(int(rb_ok))
        if not rb_ok:
            rb_consec_fails += 1
            if rb_consec_fails >= runbook_update_after_failures:
                rb_action = "restore_cache_connection"
                rb_consec_fails = 0
        else:
            rb_consec_fails = 0

        # 3. Fair ML with periodic retraining every K incidents on recent window
        ml_ok = bool(truth[ml_action])
        periodic_ml_out.append(int(ml_ok))
        if not ml_ok:
            ml_window_fails += 1
        if (step + 1) % ml_retrain_interval == 0:
            if ml_window_fails >= 2:
                ml_action = "restore_cache_connection"
            ml_window_fails = 0

        # 4. Discounted UCB1 (online adaptation)
        pick, _ = select_ucb_candidate(
            candidates,
            ucb_history,
            exploration_weight=0.35,
            prior_strength=1.5,
            discount_gamma=discount_gamma,
        )
        ok = bool(truth[pick])
        ucb_history.append({"action_id": pick, "success": ok})
        ucb_out.append(int(ok))

    p2_ucb = ucb_out[phase1_runs:]
    p2_rb = adaptive_rb_out[phase1_runs:]
    p2_ml = periodic_ml_out[phase1_runs:]
    return {
        "phase1_runs": phase1_runs,
        "phase2_runs": phase2_runs,
        "total_runs": total,
        "discount_gamma": discount_gamma,
        "runbook_update_after_failures": runbook_update_after_failures,
        "ml_retrain_interval": ml_retrain_interval,
        "static_runbook_successes": sum(static_rb_out),
        "runbook_with_escalation_successes": sum(adaptive_rb_out),
        "runbook_with_escalation_phase2_successes": sum(p2_rb),
        "ml_periodic_retrain_successes": sum(periodic_ml_out),
        "ml_periodic_retrain_phase2_successes": sum(p2_ml),
        "discounted_ucb_successes": sum(ucb_out),
        "discounted_ucb_phase2_successes": sum(p2_ucb),
        "ucb_phase2_failures_before_switch": p2_ucb.index(1) if 1 in p2_ucb else phase2_runs,
        "mcnemar_ucb_vs_adaptive_runbook_p": _mcnemar_exact(adaptive_rb_out, ucb_out),
        "mcnemar_ucb_vs_periodic_ml_p": _mcnemar_exact(periodic_ml_out, ucb_out),
        "mcnemar_ucb_vs_static_runbook_p": _mcnemar_exact(static_rb_out, ucb_out),
    }


LAST_LLM_MODEL: dict[str, Any] = {"name": None, "attempts": 0}
_sleep = time.sleep  # indirection so tests can run without waiting


def _llm_model_order() -> list[str]:
    primary = os.environ.get("GEMINI_MODEL", "gemini-flash-latest").strip() or "gemini-flash-latest"
    fallbacks = os.environ.get("GEMINI_FALLBACK_MODELS", "gemini-flash-lite-latest,gemini-3.5-flash-lite")
    order = [primary] + [m.strip() for m in fallbacks.split(",") if m.strip()]
    seen: list[str] = []
    for model in order:
        if model not in seen:
            seen.append(model)
    return seen


def select_llm_candidate(candidates: list[dict[str, Any]], diagnosis: dict[str, Any]) -> str:
    """Ask Gemini to select among safe tools; validate its answer against the allow-list.

    Google's API is sometimes overloaded (503), rate-limited (429) or slow. The call is retried with a short
    backoff, rotating to the fallback models in GEMINI_FALLBACK_MODELS; the model that finally answered is
    stored in LAST_LLM_MODEL and written to the benchmark CSV (`llm_model`), so results never hide which
    model produced them.
    """
    LAST_LLM_MODEL.update({"name": None, "attempts": 0})
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise HTTPException(
            status_code=503,
            detail="LLM-only selection needs GEMINI_API_KEY configured in the local .env",
        )
    safe = [c for c in candidates if c.get("safety_gate", {}).get("allowed")]
    if not safe:
        raise HTTPException(status_code=409, detail="No safe candidate actions are available")
    allowed = [
        {
            "action_id": c["action_id"],
            "target_component": c["target_component"],
            "risk_level": c["risk_level"],
            "expected_outcome": c["expected_outcome"],
        }
        for c in safe
    ]
    root = diagnosis.get("root_cause", {})
    prompt = (
        "Choose the single safest candidate action that best addresses this evidence-grounded diagnosis. "
        "Return only JSON with one key action_id. Do not invent tools.\n"
        f"Diagnosis: {json.dumps({'component': root.get('component'), 'cause': root.get('cause'), 'evidence_refs': diagnosis.get('evidence_refs', [])})}\n"
        f"Allowed candidates: {json.dumps(allowed)}"
    )
    body = json.dumps(
        {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json"},
        }
    ).encode("utf-8")
    models = _llm_model_order()
    max_attempts = int(os.environ.get("GEMINI_MAX_ATTEMPTS", "8"))
    selected = None
    last_detail = ""
    for attempt in range(max_attempts):
        model = models[attempt % len(models)]
        req = Request(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
            data=body,
            headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        )
        LAST_LLM_MODEL["attempts"] = attempt + 1
        check_budget()
        started = time.perf_counter()
        try:
            with urlopen(req, timeout=45) as response:
                payload = json.loads(response.read().decode("utf-8"))
            text = payload["candidates"][0]["content"]["parts"][0]["text"]
            selected = json.loads(text).get("action_id")
            LAST_LLM_MODEL["name"] = model
            prompt_tokens, completion_tokens = tokens_from_usage_metadata(payload.get("usageMetadata"))
            record_llm_call("tool_selection", model, time.perf_counter() - started, prompt_tokens, completion_tokens)
            break
        except HTTPError as error:
            record_llm_call("tool_selection", model, time.perf_counter() - started, ok=False, error=f"HTTP {error.code}")
            body_text = ""
            try:
                body_text = error.read().decode("utf-8", "ignore")[:300]
            except (OSError, ValueError):  # pragma: no cover - body already consumed
                pass
            last_detail = f"HTTP {error.code} from {model}: {body_text}"
            if error.code not in (404, 429, 500, 503, 504):
                break  # 400/401/403: retrying cannot help
        except (URLError, TimeoutError, OSError) as error:
            record_llm_call("tool_selection", model, time.perf_counter() - started, ok=False, error=type(error).__name__)
            last_detail = f"{type(error).__name__} from {model}: {str(error)[:150]}"
        except (KeyError, IndexError, ValueError) as error:
            last_detail = f"unusable response from {model}: {type(error).__name__}"
        _sleep(min(20, 2 * (attempt + 1)))
    if selected is None:
        raise HTTPException(status_code=502, detail=f"Gemini action selection failed after {LAST_LLM_MODEL['attempts']} attempt(s): {last_detail}")
    allowed_ids = {c["action_id"] for c in safe}
    if selected not in allowed_ids:
        raise HTTPException(
            status_code=502,
            detail="Gemini returned an action outside the safety-gate-approved candidate list",
        )
    return selected


def _wilson(successes: int, n: int) -> list[float]:
    if n == 0:
        return [0.0, 1.0]
    z = 1.96
    p = successes / n
    den = 1 + z * z / n
    center = (p + z * z / (2 * n)) / den
    margin = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return [round(max(0.0, center - margin), 4), round(min(1.0, center + margin), 4)]


def compute_bandit_summary(
    database_url: str,
    model_metrics: dict[str, Any] | None = None,
    suite_id: str | None = None,
) -> dict[str, Any]:
    """Summarize balanced benchmark runs, context-keyed pseudo-regret, and held-out generalization."""
    import psycopg

    with psycopg.connect(database_url) as connection:
        if suite_id is None:
            latest_suite = connection.execute(
                "SELECT suite_id FROM remediation_runs "
                "WHERE suite_id IS NOT NULL AND suite_id LIKE 'wk67-%' "
                "ORDER BY id DESC LIMIT 1"
            ).fetchone()
            active_suite_id = latest_suite[0] if latest_suite else None
        else:
            active_suite_id = suite_id

        if active_suite_id:
            rows = connection.execute(
                "SELECT run_id, scenario_id_ground_truth, diagnosed_component, policy_mode, chosen_action_id, "
                "outcome_status, actual_mttr_seconds, candidates_json, completed_at, features_json, context_key "
                "FROM remediation_runs WHERE execution_status = 'completed' "
                "AND outcome_status IN ('success', 'failure') "
                "AND suite_id = %s "
                "AND verification_json->>'verification_version' = 'recovery-v2-paced' ORDER BY id ASC",
                (active_suite_id,),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT run_id, scenario_id_ground_truth, diagnosed_component, policy_mode, chosen_action_id, "
                "outcome_status, actual_mttr_seconds, candidates_json, completed_at, features_json, context_key "
                "FROM remediation_runs WHERE execution_status = 'completed' "
                "AND outcome_status IN ('success', 'failure') "
                "AND verification_json->>'verification_version' = 'recovery-v2-paced' ORDER BY id ASC"
            ).fetchall()

    grouped: dict[str, list[Any]] = defaultdict(list)
    by_scenario: dict[str, list[Any]] = defaultdict(list)
    for row in rows:
        if row[3] not in {"exploration", "manual_override"}:
            grouped[row[3]].append(row)
            by_scenario[row[1]].append(row)

    def summarize(items: list[Any]) -> dict[str, Any]:
        n = len(items)
        wins = sum(1 for r in items if r[5] == "success")
        mttrs = [float(r[6]) for r in items if r[5] == "success" and r[6] is not None]
        return {
            "count": n,
            "successes": wins,
            "success_rate": round(wins / n, 4) if n else None,
            "wilson_95_ci": _wilson(wins, n),
            "mean_success_mttr_seconds": round(sum(mttrs) / len(mttrs), 2) if mttrs else None,
        }

    modes = ["naive_cheapest", "ml_ranker", "ucb_bandit", "llm_selector", "runbook", "random_safe", "oracle"]
    comparison = {mode: summarize(grouped.get(mode, [])) for mode in modes}

    # Context-keyed pseudo-regret using (component, symptom), matching UCB retrieval
    history: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    cumulative = 0.0
    regret_timeline: list[dict[str, Any]] = []
    for row in rows:
        run_id, scenario, component, mode, chosen, outcome, _mttr, candidates, completed_at, feat_json, stored_ctx = row
        if mode in {"exploration", "manual_override"}:
            continue
        ctx_str = stored_ctx or format_context_key(derive_context_key(component, feat_json))
        if mode == "ucb_bandit":
            prior_rates = []
            for candidate in candidates or []:
                if candidate.get("safety_gate", {}).get("allowed"):
                    hist_n, hist_wins = history[(ctx_str, candidate["action_id"])]
                    if hist_n:
                        prior_rates.append(hist_wins / hist_n)
            chosen_n, chosen_wins = history[(ctx_str, chosen)]
            regret = max(
                0.0,
                (max(prior_rates) if prior_rates else 0.0)
                - (chosen_wins / chosen_n if chosen_n else 0.0),
            )
            cumulative += regret
            regret_timeline.append(
                {
                    "run_id": run_id,
                    "scenario_id": scenario,
                    "context_key": ctx_str,
                    "chosen_action_id": chosen,
                    "estimated_instant_regret": round(regret, 4),
                    "estimated_cumulative_regret": round(cumulative, 4),
                    "prior_context_experiences": sum(
                        v[0] for (c_key, _), v in history.items() if c_key == ctx_str
                    ),
                    "completed_at": completed_at.isoformat() if completed_at else None,
                }
            )
        history[(ctx_str, chosen)][0] += 1
        history[(ctx_str, chosen)][1] += int(outcome == "success")

    return {
        "suite_id": active_suite_id,
        "sample_count": len(rows),
        "ucb_config": {
            "exploration_weight": UCB_EXPLORATION_WEIGHT,
            "ml_prior_strength": UCB_ML_PRIOR_STRENGTH,
            "mttr_penalty_weight": UCB_MTTR_PENALTY_WEIGHT,
        },
        "policy_comparison": comparison,
        "scenario_breakdown": {
            scenario: summarize(items) for scenario, items in sorted(by_scenario.items())
        },
        "ucb_estimated_regret": {
            "definition": "max prior empirical success rate among safe candidate actions for (component, symptom) minus chosen action's prior empirical rate; clipped at zero",
            "is_counterfactual": False,
            "timeline": regret_timeline,
            "cumulative_estimated_regret": round(cumulative, 4),
        },
        "held_out_generalization": (model_metrics or {}).get("strict_leave_one_scenario_out"),
        "evaluation_notes": [
            "Policy comparisons are scoped to the latest balanced suite_id when available so run counts match across policies.",
            "Manual action overrides are recorded as policy_mode='manual_override' and excluded from policy comparisons.",
            "Use scripts/analyze_benchmark.py on results/benchmark_runs.csv for paired McNemar and Wilcoxon significance tests.",
        ],
    }


def install_evaluation_routes(app: FastAPI, database_url: str, demo_token: str, get_model_metrics) -> None:
    verify_demo_token = build_auth_dependency(demo_token)

    @app.get("/api/experiences/retrieve")
    @app.get("/api/v1/experiences/retrieve")
    def retrieve_experiences(
        diagnosed_component: str = Query(min_length=1, max_length=50),
        context_key: str | None = Query(default=None, max_length=100),
        _user: str = Depends(verify_demo_token),
    ):
        allowed = {"api", "database", "cache"}
        component = diagnosed_component.lower()
        if component not in allowed:
            raise HTTPException(
                status_code=422, detail=f"diagnosed_component must be one of {sorted(allowed)}"
            )
        items = load_action_experiences(database_url, component, context_key=context_key)
        return {
            "diagnosed_component": component,
            "context_key": context_key,
            "count": len(items),
            "experiences": items[-50:],
        }

    @app.get("/api/evaluation/bandit")
    @app.get("/api/v1/evaluation/bandit")
    def get_bandit_evaluation(
        suite_id: str | None = Query(default=None),
        _user: str = Depends(verify_demo_token),
    ):
        return compute_bandit_summary(database_url, get_model_metrics(), suite_id=suite_id)
