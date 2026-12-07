"""Candidate generation, policy selection, and remediation proposal persistence."""

import random
import uuid
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from diagnosis import execute_diagnosis_pipeline

from remediation.predictor import predict_candidate_outcomes
from remediation.tools import REMEDIATION_TOOLS, RUNBOOK, effective_clears_faults, evaluate_safety_gate, log_audit_event

_EXPLORE_STATE = {"n": 0}


def _cheapest_component_remedy(candidates: list[dict[str, Any]], safe_candidates: list[dict[str, Any]], comp: str) -> str:
    """Lowest-risk remediating tool that targets the diagnosed component; ties keep the candidate list order."""
    risk_order = {"R1": 1, "R2": 2}
    list_order = {c["action_id"]: i for i, c in enumerate(candidates)}
    remediating = [c for c in safe_candidates if c["risk_level"] in risk_order]
    comp_matching = [c for c in remediating if c["target_component"] == comp]
    pool = comp_matching or remediating or safe_candidates
    pool_sorted = sorted(pool, key=lambda c: (risk_order.get(c["risk_level"], 9), list_order[c["action_id"]]))
    return pool_sorted[0]["action_id"]


def build_ranked_candidates(
    diagnosis: dict[str, Any],
    extracted_features: dict[str, float],
    policy_mode: str = "ml_ranker",
    explore_suboptimal: bool = False,
    experience_history: list[dict[str, Any]] | None = None,
    oracle_scenario: str | None = None,
    candidate_profile: str = "v1",
    exclude_actions: set[str] | None = None,
    runbook_table: dict[str, str] | None = None,
    ucb_discount_gamma: float = 1.0,
) -> tuple[list[dict[str, Any]], str, str]:
    """
    + :
    Generate 4 candidate remediation actions for the diagnosed incident, score them with M3's ML predictor,
    and select a candidate according to `policy_mode` (`naive_cheapest` vs `ml_ranker`).

    Hard-benchmark extensions (all default to the original behaviour):
      - `candidate_profile="hard"` offers the two tools the original benchmark never listed
        (`restart_cache_service`, `restart_api_worker`) for cache / hung-worker incidents;
      - `exclude_actions` removes actions the policy chose to drop for a retry (empty = repeats allowed);
      - `runbook_table` replaces the static runbook (live escalating-runbook baseline);
      - `ucb_discount_gamma` < 1 turns UCB into discounted UCB (non-stationary environments).
    """
    comp = diagnosis.get("root_cause", {}).get("component", "api").lower()
    cause_text = diagnosis.get("root_cause", {}).get("cause", "").lower()

    # Determine the 4 candidate tools to propose for this incident
    if comp == "database" and float(extracted_features.get("log_slow_route_present", 0.0)) > 0:
        candidate_ids = [
            "disable_api_latency_switch",
            "restore_database_connection",
            "restore_cache_connection",
            "drop_and_recreate_public_schema",
        ]
    elif comp == "database":
        candidate_ids = [
            "restore_database_connection",
            "restore_cache_connection",
            "query_health_and_logs",
            "drop_and_recreate_public_schema",
        ]
    elif comp == "cache":
        candidate_ids = [
            "flush_cache_hot_keys",
            "restore_cache_connection",
            "restore_database_connection",
            "query_health_and_logs",
        ]
    elif "latency" in cause_text or "slow" in cause_text or "delay" in cause_text:
        candidate_ids = [
            "disable_api_latency_switch",
            "clear_api_error_switch",
            "restore_cache_connection",
            "query_health_and_logs",
        ]
    else:
        candidate_ids = [
            "clear_api_error_switch",
            "disable_api_latency_switch",
            "restore_database_connection",
            "drop_and_recreate_public_schema",
        ]

    if candidate_profile == "hard":
        if comp == "cache":
            candidate_ids = ["flush_cache_hot_keys", "restore_cache_connection", "restart_cache_service", "query_health_and_logs"]
        elif comp == "api" and float(extracted_features.get("log_worker_hang_present", 0.0)) > 0:
            candidate_ids = ["disable_api_latency_switch", "clear_api_error_switch", "restart_api_worker", "query_health_and_logs"]
        if policy_mode == "oracle" and oracle_scenario:
            # An upper bound must not be limited by a (possibly noisy) diagnosis: any registry tool that really
            # clears the fault right now may be used.
            for aid, tool in REMEDIATION_TOOLS.items():
                if aid not in candidate_ids and tool["risk_level"] in {"R1", "R2"} and oracle_scenario in effective_clears_faults(aid):
                    candidate_ids = candidate_ids + [aid]

    if exclude_actions:
        remaining = [aid for aid in candidate_ids if aid not in exclude_actions]
        # Never leave the policy without a remediating tool; if everything was excluded, keep the full list.
        if any(REMEDIATION_TOOLS[aid]["risk_level"] in {"R1", "R2"} for aid in remaining):
            candidate_ids = remaining

    predictions = predict_candidate_outcomes(extracted_features, comp, candidate_ids)
    model_version = next(iter(predictions.values()))["model_version"]

    candidates: list[dict[str, Any]] = []
    for idx, aid in enumerate(candidate_ids, start=1):
        tool = REMEDIATION_TOOLS[aid]
        gate = evaluate_safety_gate(aid)
        pred = predictions[aid]
        candidates.append(
            {
                "action_id": aid,
                "title": tool["title"],
                "target_component": tool["target_component"],
                "namespace": tool["namespace"],
                "risk_level": tool["risk_level"],
                "expected_outcome": tool["expected_outcome"],
                "safety_gate": gate,
                "naive_rank": idx,
                "predicted_success_probability": pred["predicted_success_probability"],
                "predicted_mttr_seconds": pred["predicted_mttr_seconds"],
                "model_version": model_version,
            }
        )

    # Sort safe candidates by ML predicted success probability (descending), then predicted MTTR (ascending)
    safe_candidates = [c for c in candidates if c["safety_gate"]["allowed"]]
    ml_sorted = sorted(
        safe_candidates,
        key=lambda c: (
            c["predicted_success_probability"] or 0.0,
            -(c["predicted_mttr_seconds"] or 99.0),
        ),
        reverse=True,
    )
    for rank_idx, c in enumerate(ml_sorted, start=1):
        c["ml_rank"] = rank_idx
    for c in candidates:
        if "ml_rank" not in c:
            c["ml_rank"] = 99

    if policy_mode in {"ucb_bandit", "ucb_bandit_discounted"}:
        from bandit import select_ucb_candidate

        chosen_id, scores = select_ucb_candidate(candidates, experience_history or [], discount_gamma=ucb_discount_gamma)
        scores_by_id = {item["action_id"]: item for item in scores}
        for candidate in candidates:
            item = scores_by_id.get(candidate["action_id"])
            if item:
                candidate["ucb_score"] = item["ucb_score"]
                candidate["experience_count"] = item["trials"]
                candidate["experience_success_rate"] = item["empirical_success_rate"]
                candidate["exploration_choice"] = item["exploration"]
    elif policy_mode == "llm_selector":
        from bandit import select_llm_candidate

        chosen_id = select_llm_candidate(candidates, diagnosis)
    elif explore_suboptimal and len(safe_candidates) >= 2:
        # Training-data collection: CYCLE through every safe candidate (not one fixed wrong action) so the
        # dataset holds varied successes and failures (class-imbalance requirement).
        chosen_id = safe_candidates[_EXPLORE_STATE["n"] % len(safe_candidates)]["action_id"]
        _EXPLORE_STATE["n"] += 1
    elif policy_mode in {"runbook", "runbook_escalating"}:
        # Symptom-aware expert runbook: a human-written (symptom -> tool) table. It is a STRONG baseline and
        # is expected to be near-perfect on these scripted faults; ML/UCB must be judged against it.
        from bandit import derive_context_key, format_context_key

        symptom = format_context_key(derive_context_key(comp, extracted_features))
        wanted = (runbook_table if runbook_table is not None else RUNBOOK).get(symptom)
        allowed_ids = {c["action_id"] for c in safe_candidates}
        if wanted is not None and wanted in allowed_ids:
            chosen_id = wanted
        elif candidate_profile == "hard":
            # A written runbook has no "second step": if its entry is missing or was excluded the operator falls
            # back to the cheapest remedy on the diagnosed component (the same rule as the naive baseline).
            chosen_id = _cheapest_component_remedy(candidates, safe_candidates, comp)
        else:
            chosen_id = ml_sorted[0]["action_id"]
    elif policy_mode == "random_safe":
        remediating_safe = [c for c in safe_candidates if c["risk_level"] in {"R1", "R2"}] or safe_candidates
        chosen_id = random.choice(remediating_safe)["action_id"]
    elif policy_mode == "oracle":
        # Upper bound: peeks at the injected scenario via the tool registry. Never a deployable policy.
        fixing = [c for c in safe_candidates if oracle_scenario in effective_clears_faults(c["action_id"])]
        fixing.sort(key=lambda c: REMEDIATION_TOOLS[c["action_id"]]["base_mttr_seconds"])
        chosen_id = (fixing or ml_sorted)[0]["action_id"]
    elif policy_mode == "naive_cheapest":
        # Rule-based baseline ("try the cheapest remedy first"):
        #   1. keep remediating tools only (R1/R2; the R0 read-only diagnostic never fixes anything),
        #   2. keep tools that target the diagnosed component,
        #   3. pick the lowest risk level; ties keep the diagnosis-ordered candidate list (never the alphabet).
        # It ignores telemetry and history, so it fails when the cheap remedy does not apply
        # (e.g. flush_cache_hot_keys during a full cache outage).
        chosen_id = _cheapest_component_remedy(candidates, safe_candidates, comp)
    else:
        # ML-calibrated policy: pick candidate with highest predicted success probability
        chosen_id = ml_sorted[0]["action_id"]

    return candidates, chosen_id, model_version


def propose_remediation_for_run(
    database_url: str,
    prometheus_url: str,
    loki_url: str,
    run_id: str | None = None,
    policy_mode: str = "ml_ranker",
    use_live_llm: bool = True,
    explore_suboptimal: bool = False,
    actor: str = "operator-k",
    suite_id: str | None = None,
    hard_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run diagnosis (if needed) and generate 4 ranked remediation candidates with Safety Gate & ML predictions.

    `hard_options` (hard benchmark only): candidate_profile, exclude_actions, runbook_table, ucb_discount_gamma,
    history_suite_id. Omitted -> exactly the original behaviour.
    """
    hard = hard_options or {}
    diag_bundle = execute_diagnosis_pipeline(
        database_url=database_url,
        prometheus_url=prometheus_url,
        loki_url=loki_url,
        run_id=run_id,
        use_live_llm=use_live_llm,
    )
    diagnosis = diag_bundle["diagnosis"]
    extracted_features = diag_bundle["extracted_features"]
    effective_run_id = diagnosis["run_id"]
    gt_scenario = diag_bundle["evaluation"]["scenario_id_ground_truth"]

    from bandit import derive_context_key, format_context_key, load_action_experiences

    experience_history = []
    diagnosed_component = diagnosis.get("root_cause", {}).get("component", "api").lower()
    # The (component, symptom) key is computed from pre-action telemetry once, stored in a column, and used
    # for both retrieval and regret, so the key seen at decision time is exactly the key looked up later.
    context_key_str = format_context_key(derive_context_key(diagnosed_component, extracted_features))
    if policy_mode in {"ucb_bandit", "ucb_bandit_discounted"}:
        experience_history = load_action_experiences(
            database_url,
            diagnosed_component,
            context_key=context_key_str,
            suite_id=hard.get("history_suite_id"),
            policy_mode=policy_mode,
        )

    candidates, chosen_action_id, model_version = build_ranked_candidates(
        diagnosis=diagnosis,
        extracted_features=extracted_features,
        policy_mode=policy_mode,
        explore_suboptimal=explore_suboptimal,
        experience_history=experience_history,
        oracle_scenario=gt_scenario if policy_mode == "oracle" else None,
        candidate_profile=hard.get("candidate_profile", "v1"),
        exclude_actions=set(hard.get("exclude_actions") or []),
        runbook_table=hard.get("runbook_table"),
        ucb_discount_gamma=float(hard.get("ucb_discount_gamma", 1.0)),
    )
    chosen_cand = next(c for c in candidates if c["action_id"] == chosen_action_id)
    remediation_id = f"rem-{uuid.uuid4().hex[:8]}"

    with psycopg.connect(database_url) as connection:
        connection.execute(
            "INSERT INTO remediation_runs (remediation_id, run_id, diagnosis_id, scenario_id_ground_truth, "
            "policy_mode, candidates_json, chosen_action_id, risk_level, approval_status, execution_status, "
            "predicted_success_prob, predicted_mttr_seconds, outcome_status, features_json, diagnosed_component, suite_id, context_key) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s, %s, %s, %s)",
            (
                remediation_id,
                effective_run_id,
                diagnosis["diagnosis_id"],
                gt_scenario,
                policy_mode,
                Jsonb(candidates),
                chosen_action_id,
                chosen_cand["risk_level"],
                chosen_cand["safety_gate"]["approval_status"],
                "awaiting_execution",
                chosen_cand["predicted_success_probability"],
                chosen_cand["predicted_mttr_seconds"],
                Jsonb(extracted_features),
                diagnosis["root_cause"]["component"],
                suite_id,
                context_key_str,
            ),
        )

    log_audit_event(
        database_url=database_url,
        run_id=effective_run_id,
        remediation_id=remediation_id,
        event_stage="candidates_proposed",
        actor=actor,
        policy_version=f"{policy_mode}:{model_version}",
        details={
            "diagnosis_id": diagnosis["diagnosis_id"],
            "diagnosed_component": diagnosis["root_cause"]["component"],
            "chosen_action_id": chosen_action_id,
            "risk_level": chosen_cand["risk_level"],
            "predicted_success_probability": chosen_cand["predicted_success_probability"],
            "predicted_mttr_seconds": chosen_cand["predicted_mttr_seconds"],
        },
    )

    return {
        "remediation_id": remediation_id,
        "run_id": effective_run_id,
        "policy_mode": policy_mode,
        "model_version": model_version,
        "experience_count_for_context": len(experience_history),
        "context_key": context_key_str,
        "diagnosis": diagnosis,
        "extracted_features": extracted_features,
        "candidates": candidates,
        "recommended_action": chosen_cand,
    }

