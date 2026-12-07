"""Hard benchmark (v10): live regime drift, two attempts, noisy evidence, two-action faults, a novel fault.

The original benchmark is saturated: every fault has exactly one fix, diagnosis never errs and the runbook is a lookup
table of those same answers, so any policy that learned the table scores ~100%. This module adds situations where a
fixed table is wrong or insufficient. Nothing here changes how the original benchmark runs; it is a separate route
(`POST /api/evaluation/run-hard-suite`) and a separate CSV.

Design (see README "Hard benchmark"):
  1. LIVE DRIFT   - mid-run, `restore_cache_connection` stops clearing `cache_unavailable`; only
                    `restart_cache_service` still does (tools.DRIFT_STATE). A static runbook, a runbook that escalates
                    after N consecutive failures, a periodically retrained ML model, UCB and discounted UCB compete.
  2. TWO ATTEMPTS - if the first fix does not verify, the policy re-diagnoses from fresh telemetry and may try once
                    more. By default a policy MAY repeat a failed tool (`retry_mode="allow_repeat"`), because a policy
                    that is stuck must be able to show it; `retry_mode="no_repeat"` forbids repeats for an ablation.
                    We report success@1, success@2, attempts, MTTR and cost.
  3. NOISY EVIDENCE - log lines are dropped / a misleading line is added before diagnosis (noise.py). The same noise
                    draw is used for every policy on the same incident.
  4. TWO-ACTION FAULTS - two faults at once; verification passes only when BOTH are cleared, so one action can never
                    be enough and the policy must act twice.
  5. NOVEL FIX    - `api_worker_hang` is cleared only by `restart_api_worker`, a tool absent from the ML training data.
"""

from __future__ import annotations

import csv
import os
import time
import uuid
import zlib
from collections import defaultdict
from pathlib import Path
from typing import Any

import psycopg
from fastapi import HTTPException
from psycopg.types.json import Jsonb

from telemetry import RECENT_REQUEST_SAMPLES, active_faults, active_scenario_runs
from diagnosis import RECENT_LOGS

from remediation import noise
from remediation.candidates import propose_remediation_for_run
from remediation.predictor import ACTIVE_ML_MODEL
from remediation.retrain import retrain_in_memory
from remediation.tools import REMEDIATION_TOOLS, RISK_COST, RUNBOOK, set_drift_regime
from remediation.verifier import ProbeUnavailable, execute_and_verify_remediation, probe_service

# ----------------------------------------------------------------------------------------------------------
# Scenario catalogue
# ----------------------------------------------------------------------------------------------------------
FAULT_COMPONENT = {
    "api_latency": "api",
    "api_error_spike": "api",
    "api_worker_hang": "api",
    "database_unavailable": "database",
    "compound_db_latency": "database",
    "cache_unavailable": "cache",
    "partial_cache_degradation": "cache",
}

HARD_SCENARIOS: dict[str, dict[str, Any]] = {
    # --- original single faults (clean evidence) -------------------------------------------------------
    "api_latency": {"faults": ["api_latency"], "family": "clean", "noise": False},
    "database_unavailable": {"faults": ["database_unavailable"], "family": "clean", "noise": False},
    "cache_unavailable": {"faults": ["cache_unavailable"], "family": "clean", "noise": False},
    "api_error_spike": {"faults": ["api_error_spike"], "family": "clean", "noise": False},
    "partial_cache_degradation": {"faults": ["partial_cache_degradation"], "family": "clean", "noise": False},
    # --- original "held-out" fault: two symptoms but ONE fix clears it (kept for continuity) --------------
    "compound_db_latency": {"faults": ["compound_db_latency"], "family": "single_fix_compound", "noise": False},
    # --- same faults, but the agent sees incomplete / misleading logs ----------------------------------
    "noisy_cache_unavailable": {"faults": ["cache_unavailable"], "family": "noisy", "noise": True},
    "noisy_database_unavailable": {"faults": ["database_unavailable"], "family": "noisy", "noise": True},
    "noisy_api_error_spike": {"faults": ["api_error_spike"], "family": "noisy", "noise": True},
    # --- two faults at once: success needs TWO different actions ----------------------------------------
    "compound_cache_and_api_500": {"faults": ["cache_unavailable", "api_error_spike"], "family": "two_action", "noise": False},
    "compound_db_and_cache": {"faults": ["database_unavailable", "cache_unavailable"], "family": "two_action", "noise": False},
    # --- a fault whose only fix never appears in the ML training data -----------------------------------
    "api_worker_hang": {"faults": ["api_worker_hang"], "family": "novel_fix", "noise": False},
}

BREADTH_POLICIES = ["naive_cheapest", "runbook", "ml_ranker", "ucb_bandit", "oracle"]
DRIFT_POLICIES = [
    "naive_cheapest",
    "runbook",
    "runbook_escalating",
    "ml_ranker",
    "ml_ranker_retrained",
    "ucb_bandit",
    "ucb_bandit_discounted",
    "oracle",
]
DRIFT_SCENARIO = "cache_unavailable"

HARD_PROGRESS: dict[str, Any] = {"state": "idle", "done": 0, "total": 0, "current": "", "errors": 0}


def scenario_components(scenario: str) -> set[str]:
    return {FAULT_COMPONENT[f] for f in HARD_SCENARIOS[scenario]["faults"]}


def needs_two_actions(scenario: str) -> bool:
    return HARD_SCENARIOS[scenario]["family"] == "two_action"


def noise_seed_for(suite_seed: int, scenario: str, repetition: int, attempt: int) -> int:
    """Stable seed: every policy sees the same noise draw for the same (scenario, repetition, attempt)."""
    return zlib.crc32(f"{suite_seed}|{scenario}|{repetition}|{attempt}".encode("utf-8"))


def episode_risk_cost(risk_levels: list[str]) -> float:
    return float(sum(RISK_COST.get(level, 0.0) for level in risk_levels))


# ----------------------------------------------------------------------------------------------------------
# Live baseline: a runbook that a human updates after N consecutive failures of the same symptom
# ----------------------------------------------------------------------------------------------------------
def default_investigation(old_action: str, regime: int) -> str | None:
    """What a human finds when they finally investigate a runbook entry that keeps failing.

    They look for the cheapest R1/R2 tool that really clears the fault the old entry was written for, under the
    CURRENT behaviour of the system. This is deliberately generous to the runbook baseline: it is told the answer
    after `threshold` failures, whereas the learning policies must discover it from verified outcomes alone.
    """
    from remediation.tools import DRIFT_STATE, effective_clears_faults

    fault = REMEDIATION_TOOLS.get(old_action, {}).get("clears_fault")
    if not fault:
        return None
    previous = DRIFT_STATE["regime"]
    set_drift_regime(regime)
    try:
        fixing = sorted(
            (tool["base_mttr_seconds"], aid)
            for aid, tool in REMEDIATION_TOOLS.items()
            if tool["risk_level"] in {"R1", "R2"} and fault in effective_clears_faults(aid)
        )
    finally:
        set_drift_regime(previous)
    return fixing[0][1] if fixing else None


class EscalatingRunbook:
    """Runbook table that is edited after `threshold` consecutive first-attempt failures of one symptom.

    Mirrors the regime-drift simulation (`simulate_regime_drift`): until the threshold is reached it behaves
    exactly like the static runbook; then the operator investigates (`investigate`) and rewrites the entry. If a
    retry already found a working tool, that tool is used instead.
    """

    def __init__(self, base_table: dict[str, str], threshold: int = 5, investigate: Any = None) -> None:
        self.investigate = investigate
        self.table = dict(base_table)
        self.threshold = int(threshold)
        self.consecutive_failures: dict[str, int] = defaultdict(int)
        self.working_alternative: dict[str, str] = {}
        self.updates: list[dict[str, str]] = []

    def observe(self, symptom: str, first_action: str, first_ok: bool, final_ok_action: str | None, regime: int = 1) -> None:
        if symptom not in self.table or first_action != self.table[symptom]:
            return  # the runbook entry was not what ran (retry fallback), nothing to learn about the entry
        if first_ok:
            self.consecutive_failures[symptom] = 0
            return
        self.consecutive_failures[symptom] += 1
        if final_ok_action and final_ok_action != first_action:
            self.working_alternative[symptom] = final_ok_action
        if self.consecutive_failures[symptom] >= self.threshold:
            new_action = self.working_alternative.get(symptom)
            if new_action is None and self.investigate is not None:
                new_action = self.investigate(self.table[symptom], regime)
            if new_action and new_action != self.table[symptom]:
                self.updates.append({"symptom": symptom, "old": self.table[symptom], "new": new_action})
                self.table[symptom] = new_action
                self.consecutive_failures[symptom] = 0


# ----------------------------------------------------------------------------------------------------------
# Fault injection and fresh-telemetry helpers
# ----------------------------------------------------------------------------------------------------------
def _traffic_count() -> int:
    n = 16 if "partial_cache_degradation" in active_faults else 6
    return n + 2 * max(0, len(active_faults) - 1)


def send_fresh_traffic() -> None:
    try:
        probe_service(_traffic_count())
    except ProbeUnavailable:
        pass


def inject_hard_scenario(database_url: str, scenario: str, actor: str) -> str:
    """Reset state, activate every fault of `scenario`, then send REAL traffic so the app emits its own telemetry."""
    spec = HARD_SCENARIOS[scenario]
    active_faults.clear()
    active_scenario_runs.clear()
    RECENT_LOGS.clear()
    RECENT_REQUEST_SAMPLES.clear()
    run_id = f"run-{scenario.replace('_', '-')}-{uuid.uuid4().hex[:8]}"
    for fault in spec["faults"]:
        active_faults.add(fault)
        active_scenario_runs[fault] = run_id
    with psycopg.connect(database_url) as connection:
        connection.execute(
            "INSERT INTO incident_events (scenario_id, event_type, details) VALUES (%s, 'injected', %s)",
            (scenario, Jsonb({"source": "hard_suite", "run_id": run_id, "actor": actor, "faults": spec["faults"]})),
        )
        connection.execute(
            "INSERT INTO incidents (run_id, scenario_id, description, status, actor, reason) "
            "VALUES (%s, %s, %s, 'open', %s, 'hard_suite')",
            (run_id, scenario, f"Hard benchmark scenario: {scenario}", actor),
        )
    send_fresh_traffic()
    return run_id


def _cleanup_episode(database_url: str, run_id: str, scenario: str, actor: str) -> None:
    leftovers = sorted(active_faults)
    active_faults.clear()
    active_scenario_runs.clear()
    with psycopg.connect(database_url) as connection:
        for fault in leftovers:
            connection.execute(
                "INSERT INTO incident_events (scenario_id, event_type, details) VALUES (%s, 'cleared', %s)",
                (fault, Jsonb({"source": "hard_suite_cleanup", "run_id": run_id, "actor": actor})),
            )
        connection.execute(
            "UPDATE incidents SET status = 'resolved', resolved_at = NOW(), updated_at = NOW() "
            "WHERE run_id = %s AND status <> 'resolved'",
            (run_id,),
        )


# ----------------------------------------------------------------------------------------------------------
# One incident = up to `max_attempts` diagnose -> choose -> execute -> verify rounds
# ----------------------------------------------------------------------------------------------------------
class SuiteContext:
    def __init__(self, database_url: str, prometheus_url: str, loki_url: str, actor: str, request: Any) -> None:
        self.database_url = database_url
        self.prometheus_url = prometheus_url
        self.loki_url = loki_url
        self.actor = actor
        self.request = request
        self.static_model = {k: ACTIVE_ML_MODEL.get(k) for k in ("trained", "model_version", "classifier", "mttr_regressor", "metrics")}
        self.retrain_model: dict[str, Any] = dict(self.static_model)
        self.retrain_episodes = 0
        self.retrain_events: list[dict[str, Any]] = []
        self.escalating: EscalatingRunbook | None = None
        self.runbook_updates: list[dict[str, str]] = []

    def activate_model(self, policy_mode: str) -> None:
        state = self.retrain_model if policy_mode == "ml_ranker_retrained" else self.static_model
        ACTIVE_ML_MODEL.update({k: state.get(k) for k in ("trained", "model_version", "classifier", "mttr_regressor", "metrics")})

    def maybe_retrain(self, policy_mode: str) -> None:
        """Periodic retraining arm: refit on (training-phase experience + its own outcomes) every K episodes."""
        if policy_mode != "ml_ranker_retrained":
            return
        interval = max(1, int(self.request.ml_retrain_interval))
        if self.retrain_episodes > 0 and self.retrain_episodes % interval == 0:
            try:
                self.retrain_model = retrain_in_memory(self.database_url, ("ml_ranker_retrained",))
                self.retrain_events.append({"after_episode": self.retrain_episodes, "model_version": self.retrain_model["model_version"], "rows": self.retrain_model["training_rows"]})
            except (HTTPException, psycopg.Error, ValueError, RuntimeError):
                pass  # keep the previous model if a refit is impossible (e.g. too few rows)
        self.retrain_episodes += 1


def _hard_options(ctx: SuiteContext, policy_mode: str, suite_id: str, tried: set[str]) -> dict[str, Any]:
    options: dict[str, Any] = {
        "candidate_profile": "hard",
        "exclude_actions": sorted(tried) if ctx.request.retry_mode == "no_repeat" else [],
        "history_suite_id": suite_id,
    }
    if policy_mode == "runbook_escalating" and ctx.escalating is not None:
        options["runbook_table"] = ctx.escalating.table
    if policy_mode == "ucb_bandit_discounted":
        options["ucb_discount_gamma"] = float(ctx.request.ucb_discount_gamma)
    return options


def run_episode(
    ctx: SuiteContext,
    *,
    block: str,
    suite_id: str,
    scenario: str,
    repetition: int,
    policy_mode: str,
    regime: int,
) -> dict[str, Any]:
    spec = HARD_SCENARIOS[scenario]
    max_attempts = int(ctx.request.max_attempts)
    started = time.perf_counter()
    row: dict[str, Any] = {
        "suite_id": suite_id,
        "block": block,
        "repetition": repetition,
        "scenario": scenario,
        "scenario_family": spec["family"],
        "regime": regime,
        "noise": int(bool(spec["noise"])),
        "needs_two_actions": int(needs_two_actions(scenario)),
        "policy_mode": policy_mode,
        "run_id": "",
        "attempts": 0,
        "success_at_1": 0,
        "outcome_status": "failure",
        "first_action": "",
        "second_action": "",
        "repeated_failed_action": 0,
        "first_context_key": "",
        "diagnosed_component_first": "",
        "diag_ok_first": "",
        "actual_mttr_seconds": "",
        "episode_wall_seconds": "",
        "risk_cost": 0.0,
        "error": "",
    }
    tried: set[str] = set()
    risk_levels: list[str] = []
    set_drift_regime(regime)
    ctx.activate_model(policy_mode)
    ctx.maybe_retrain(policy_mode)
    ctx.activate_model(policy_mode)
    run_id = inject_hard_scenario(ctx.database_url, scenario, ctx.actor)
    row["run_id"] = run_id
    final_ok_action: str | None = None
    try:
        for attempt in range(1, max_attempts + 1):
            if attempt > 1:
                RECENT_LOGS.clear()
                RECENT_REQUEST_SAMPLES.clear()
                send_fresh_traffic()
            noise.configure_noise(
                bool(spec["noise"]),
                seed=noise_seed_for(int(ctx.request.noise_seed), scenario, repetition, attempt),
                drop_prob=float(ctx.request.noise_drop_prob),
                decoy_prob=float(ctx.request.noise_decoy_prob),
            )
            proposal = propose_remediation_for_run(
                database_url=ctx.database_url,
                prometheus_url=ctx.prometheus_url,
                loki_url=ctx.loki_url,
                run_id=run_id,
                policy_mode=policy_mode,
                use_live_llm=False,
                actor=ctx.actor,
                suite_id=suite_id,
                hard_options=_hard_options(ctx, policy_mode, suite_id, tried),
            )
            noise.configure_noise(False)
            action_id = proposal["recommended_action"]["action_id"]
            if attempt == 1:
                comp = proposal["diagnosis"]["root_cause"]["component"].lower()
                row["first_action"] = action_id
                row["first_context_key"] = proposal.get("context_key", "")
                row["diagnosed_component_first"] = comp
                row["diag_ok_first"] = int(comp in scenario_components(scenario))
            elif attempt == 2:
                row["second_action"] = action_id
                row["repeated_failed_action"] = int(action_id == row["first_action"])
            result = execute_and_verify_remediation(
                database_url=ctx.database_url,
                loki_url=ctx.loki_url,
                remediation_id=proposal["remediation_id"],
                approve_human_gate=True,
                actor=f"{ctx.actor}:hard-suite-approval",
            )
            row["attempts"] = attempt
            tried.add(action_id)
            if result.get("outcome_status") != "not_executed":
                risk_levels.append(REMEDIATION_TOOLS[action_id]["risk_level"])
            if result.get("outcome_status") == "success":
                row["outcome_status"] = "success"
                row["success_at_1"] = int(attempt == 1)
                row["actual_mttr_seconds"] = result.get("actual_mttr_seconds")
                final_ok_action = action_id
                break
    except (HTTPException, psycopg.Error, RuntimeError, ValueError, OSError, KeyError) as error:
        row["error"] = f"{type(error).__name__}: {str(error)[:160]}"
        row["outcome_status"] = "error"
    finally:
        noise.configure_noise(False)
        set_drift_regime(1)
        _cleanup_episode(ctx.database_url, run_id, scenario, ctx.actor)
    row["risk_cost"] = episode_risk_cost(risk_levels)
    row["episode_wall_seconds"] = round(time.perf_counter() - started, 2)
    if policy_mode == "runbook_escalating" and ctx.escalating is not None and row["first_action"] and row["outcome_status"] != "error":
        ctx.escalating.observe(row["first_context_key"], row["first_action"], bool(row["success_at_1"]), final_ok_action, regime=regime)
    return row


# ----------------------------------------------------------------------------------------------------------
# Suite orchestration
# ----------------------------------------------------------------------------------------------------------
def plan_breadth(request: Any) -> list[tuple[int, str, int]]:
    """(repetition, scenario, regime) triples of the breadth block."""
    names = [s for s in (request.scenarios or list(HARD_SCENARIOS)) if s in HARD_SCENARIOS]
    return [(rep, name, 1) for rep in range(1, request.breadth_reps + 1) for name in names]


def plan_drift(request: Any) -> list[tuple[int, str, int]]:
    total = request.drift_pre_reps + request.drift_post_reps
    return [(rep, DRIFT_SCENARIO, 1 if rep <= request.drift_pre_reps else 2) for rep in range(1, total + 1)]


def csv_fieldnames() -> list[str]:
    return [
        "suite_id", "block", "repetition", "scenario", "scenario_family", "regime", "noise", "needs_two_actions",
        "policy_mode", "run_id", "attempts", "success_at_1", "outcome_status", "first_action", "second_action", "repeated_failed_action",
        "first_context_key", "diagnosed_component_first", "diag_ok_first", "actual_mttr_seconds",
        "episode_wall_seconds", "risk_cost", "error",
    ]


def run_hard_suite(database_url: str, prometheus_url: str, loki_url: str, actor: str, request: Any) -> dict[str, Any]:
    ctx = SuiteContext(database_url, prometheus_url, loki_url, actor, request)
    blocks = list(request.blocks)
    breadth_policies = list(BREADTH_POLICIES) + (["random_safe"] if request.include_random_safe else [])
    drift_policies = list(DRIFT_POLICIES) + (["random_safe"] if request.include_random_safe else [])
    breadth_plan = plan_breadth(request) if "breadth" in blocks else []
    drift_plan = plan_drift(request) if "drift" in blocks else []
    total = len(breadth_plan) * len(breadth_policies) + len(drift_plan) * len(drift_policies)
    HARD_PROGRESS.update(state="running", done=0, total=total, current="", errors=0)
    breadth_suite = f"hard-breadth-{uuid.uuid4().hex[:6]}"
    drift_suite = f"hard-drift-{uuid.uuid4().hex[:6]}"
    rows: list[dict[str, Any]] = []
    try:
        for block, suite_id, plan, policies in (
            ("breadth", breadth_suite, breadth_plan, breadth_policies),
            ("drift", drift_suite, drift_plan, drift_policies),
        ):
            if not plan:
                continue
            if ctx.escalating is not None:
                ctx.runbook_updates.extend(ctx.escalating.updates)
            ctx.escalating = EscalatingRunbook(RUNBOOK, int(request.runbook_escalation_threshold), investigate=default_investigation) if block == "drift" else None
            ctx.retrain_model = dict(ctx.static_model)
            ctx.retrain_episodes = 0
            for index, (repetition, scenario, regime) in enumerate(plan):
                offset = (repetition + index) % len(policies)
                for policy_mode in policies[offset:] + policies[:offset]:
                    HARD_PROGRESS["current"] = f"{block} rep={repetition} {scenario} regime={regime} {policy_mode}"
                    row = run_episode(
                        ctx, block=block, suite_id=suite_id, scenario=scenario,
                        repetition=repetition, policy_mode=policy_mode, regime=regime,
                    )
                    rows.append(row)
                    HARD_PROGRESS["done"] += 1
                    HARD_PROGRESS["errors"] += int(row["outcome_status"] == "error")
                    if HARD_PROGRESS["done"] % 25 == 0:
                        print(f"[hard-suite] {HARD_PROGRESS['done']}/{total} episodes done", flush=True)
    finally:
        if ctx.escalating is not None:
            ctx.runbook_updates.extend(ctx.escalating.updates)
        active_faults.clear()
        active_scenario_runs.clear()
        RECENT_REQUEST_SAMPLES.clear()
        noise.configure_noise(False)
        set_drift_regime(1)
        ACTIVE_ML_MODEL.update({k: ctx.static_model.get(k) for k in ("trained", "model_version", "classifier", "mttr_regressor", "metrics")})
        HARD_PROGRESS["state"] = "finished"

    csv_path_str = None
    if request.export_csv and rows:
        results_dir = Path(os.environ.get("RESULTS_DIR") or (Path(__file__).resolve().parent.parent.parent / "results"))
        results_dir.mkdir(parents=True, exist_ok=True)
        csv_file = results_dir / request.csv_name
        with open(csv_file, "w", newline="", encoding="utf-8") as fh:
            writer = csv.DictWriter(fh, fieldnames=csv_fieldnames())
            writer.writeheader()
            writer.writerows(rows)
        csv_path_str = str(csv_file)

    per_policy: dict[str, dict[str, int]] = defaultdict(lambda: {"episodes": 0, "successes": 0, "errors": 0})
    for row in rows:
        stats = per_policy[row["policy_mode"]]
        stats["episodes"] += 1
        stats["successes"] += int(row["outcome_status"] == "success")
        stats["errors"] += int(row["outcome_status"] == "error")
    return {
        "status": "completed",
        "breadth_suite_id": breadth_suite if breadth_plan else None,
        "drift_suite_id": drift_suite if drift_plan else None,
        "csv_exported": csv_path_str,
        "episodes_executed": len(rows),
        "errors": sum(int(r["outcome_status"] == "error") for r in rows),
        "per_policy_quick_view": dict(per_policy),
        "runbook_updates_made": ctx.runbook_updates,
        "ml_retrain_events": ctx.retrain_events,
        "config": {
            "breadth_reps": request.breadth_reps,
            "drift_pre_reps": request.drift_pre_reps,
            "drift_post_reps": request.drift_post_reps,
            "max_attempts": request.max_attempts,
            "retry_mode": request.retry_mode,
            "noise_drop_prob": request.noise_drop_prob,
            "noise_decoy_prob": request.noise_decoy_prob,
            "ml_retrain_interval": request.ml_retrain_interval,
            "runbook_escalation_threshold": request.runbook_escalation_threshold,
            "ucb_discount_gamma": request.ucb_discount_gamma,
        },
        "safety_note": "Actions ran only against the local Compose fault switches and sandbox tools; the suite explicitly approved R1/R2 actions for this automated local benchmark. Never point this route at a production service.",
    }
