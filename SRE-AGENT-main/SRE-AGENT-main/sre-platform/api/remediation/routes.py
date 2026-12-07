"""FastAPI route registration for remediation, ML training, and benchmarks."""

import csv
import os
import uuid
from pathlib import Path
from typing import Any, Literal

import psycopg
from fastapi import Depends, FastAPI, HTTPException
from auth import build_auth_dependency
from pydantic import BaseModel, Field
from psycopg.types.json import Jsonb

from telemetry import RECENT_REQUEST_SAMPLES, active_faults, active_scenario_runs

from remediation.benchmark import compute_remediation_summary, inject_scenario_with_telemetry
from remediation.candidates import propose_remediation_for_run
from remediation.predictor import ACTIVE_ML_MODEL, predict_candidate_outcomes, train_outcome_models
from remediation.tools import ALLOWED_SANDBOX_NAMESPACE, ALLOWED_SANDBOX_TARGETS, REMEDIATION_TOOLS
from remediation.execution_plans import build_execution_plan
from remediation.verifier import execute_and_verify_remediation
from notify import notify_event

class ProposeRequest(BaseModel):
    run_id: str | None = Field(default=None)
    policy_mode: Literal["naive_cheapest", "ml_ranker", "ucb_bandit", "llm_selector", "runbook", "random_safe"] = Field(default="ml_ranker")
    use_live_llm: bool = Field(default=True)


class ExecuteRemediationRequest(BaseModel):
    remediation_id: str = Field(min_length=1)
    action_id: str | None = Field(default=None, description="Override candidate action_id to execute")
    approve_human_gate: bool = Field(default=False, description="Explicit operator approval for R1/R2 actions (must be set to true)")
    actor: str = Field(default="operator-k")


class PredictOutcomeRequest(BaseModel):
    extracted_features: dict[str, float]
    diagnosed_component: str
    candidate_actions: list[str] = Field(
        default_factory=lambda: [
            "disable_api_latency_switch",
            "clear_api_error_switch",
            "restore_database_connection",
            "restore_cache_connection",
            "query_health_and_logs",
        ]
    )


class SuiteSimulationRequest(BaseModel):
    baseline_runs_per_scenario: int = Field(default=3, ge=1, le=10)
    ml_runs_per_scenario: int = Field(default=3, ge=1, le=10)
    exploration_runs_per_scenario: int = Field(default=2, ge=0, le=10)


class BenchmarkSuiteRequest(BaseModel):
    runs_per_scenario: int = Field(default=1, ge=1, le=20)
    include_llm_only: bool = True
    include_held_out: bool = True
    include_extra_baselines: bool = True  # symptom-aware runbook, random-safe, oracle upper bound
    export_csv: bool = True
    csv_name: str = Field(default="benchmark_runs.csv", pattern=r"^[A-Za-z0-9_.-]+\.csv$")


class HardSuiteRequest(BaseModel):
    """Hard benchmark: see remediation/hard_suite.py and the README section 'Hard benchmark'."""

    blocks: list[Literal["breadth", "drift"]] = Field(default_factory=lambda: ["breadth", "drift"])
    breadth_reps: int = Field(default=8, ge=0, le=50)
    drift_pre_reps: int = Field(default=8, ge=0, le=50, description="Matches degraded_after_run in the tool registry")
    drift_post_reps: int = Field(default=16, ge=0, le=60)
    max_attempts: int = Field(default=2, ge=1, le=3)
    retry_mode: Literal["allow_repeat", "no_repeat"] = "allow_repeat"
    scenarios: list[str] | None = None
    noise_seed: int = 20260101
    noise_drop_prob: float = Field(default=0.30, ge=0.0, le=1.0)
    noise_decoy_prob: float = Field(default=0.25, ge=0.0, le=1.0)
    ml_retrain_interval: int = Field(default=8, ge=1, le=100)
    runbook_escalation_threshold: int = Field(default=5, ge=1, le=50)
    ucb_discount_gamma: float = Field(default=0.85, gt=0.0, le=1.0)
    include_random_safe: bool = False
    export_csv: bool = True
    csv_name: str = Field(default="benchmark_hard.csv", pattern=r"^[A-Za-z0-9_.-]+\.csv$")


def install_remediation_routes(
    app: FastAPI,
    database_url: str,
    demo_token: str,
    prometheus_url: str,
    loki_url: str,
) -> None:
    verify_demo_token = build_auth_dependency(demo_token)

    @app.get("/api/tools")
    @app.get("/api/v1/tools")
    def list_remediation_tools(_user: str = Depends(verify_demo_token)):
        return {
            "sandbox_namespace": ALLOWED_SANDBOX_NAMESPACE,
            "allowed_targets": sorted(ALLOWED_SANDBOX_TARGETS),
            "tools": list(REMEDIATION_TOOLS.values()),
        }

    @app.post("/api/remediation/propose")
    @app.post("/api/v1/remediation/propose")
    def propose_remediation(
        payload: ProposeRequest = ProposeRequest(),
        user: str = Depends(verify_demo_token),
    ):
        result = propose_remediation_for_run(
            database_url=database_url,
            prometheus_url=prometheus_url,
            loki_url=loki_url,
            run_id=payload.run_id,
            policy_mode=payload.policy_mode,
            use_live_llm=payload.use_live_llm,
            actor=user,
        )
        chosen = result["recommended_action"]
        result["execution_plan"] = build_execution_plan(chosen["action_id"])
        if chosen["risk_level"] in {"R1", "R2"}:
            notify_event(
                {
                    "kind": "proposal_awaiting_approval",
                    "risk_level": chosen["risk_level"],
                    "action_id": chosen["action_id"],
                    "component": result["diagnosis"]["root_cause"]["component"],
                    "run_id": result["run_id"],
                    "remediation_id": result["remediation_id"],
                }
            )
        return result

    @app.post("/api/remediation/execute")
    @app.post("/api/v1/remediation/execute")
    def execute_remediation(
        payload: ExecuteRemediationRequest,
        user: str = Depends(verify_demo_token),
    ):
        # The audit trail must name the authenticated person. Only the service token (scripts) may label itself.
        actor = (payload.actor or user) if user == "service-token" else user
        outcome = execute_and_verify_remediation(
            database_url=database_url,
            loki_url=loki_url,
            remediation_id=payload.remediation_id,
            override_action_id=payload.action_id,
            approve_human_gate=payload.approve_human_gate,
            actor=actor,
        )
        notify_event(
            {
                "kind": "remediation_finished",
                "remediation_id": payload.remediation_id,
                "outcome_status": outcome.get("outcome_status"),
                "action_id": outcome.get("action_id") or outcome.get("chosen_action_id"),
                "actor": actor,
                "actual_mttr_seconds": outcome.get("actual_mttr_seconds"),
            }
        )
        return outcome

    @app.get("/api/tools/{action_id}/plan")
    @app.get("/api/v1/tools/{action_id}/plan")
    def tool_execution_plan(action_id: str, namespace: str = "staging", _user: str = Depends(verify_demo_token)):
        """Illustrative, dry-run-only mapping of a sandbox tool onto Kubernetes commands (never executed here)."""
        try:
            return build_execution_plan(action_id, namespace)
        except KeyError as error:
            raise HTTPException(status_code=404, detail=str(error)) from error

    @app.post("/api/predict")
    @app.post("/api/v1/predict")
    def predict_outcomes_endpoint(
        payload: PredictOutcomeRequest,
        _user: str = Depends(verify_demo_token),
    ):
        preds = predict_candidate_outcomes(
            extracted_features=payload.extracted_features,
            diagnosed_component=payload.diagnosed_component,
            candidate_action_ids=payload.candidate_actions,
        )
        return {
            "model_version": ACTIVE_ML_MODEL["model_version"],
            "trained": ACTIVE_ML_MODEL["trained"],
            "predictions": list(preds.values()),
        }

    @app.post("/api/models/train")
    @app.post("/api/v1/models/train")
    def train_models_endpoint(_user: str = Depends(verify_demo_token)):
        return train_outcome_models(database_url)

    @app.get("/api/evaluation/remediation")
    @app.get("/api/v1/evaluation/remediation")
    def get_remediation_evaluation(_user: str = Depends(verify_demo_token)):
        return compute_remediation_summary(database_url)

    @app.post("/api/evaluation/run-training-suite")
    @app.post("/api/v1/evaluation/run-training-suite")
    def run_training_suite(
        payload: SuiteSimulationRequest = SuiteSimulationRequest(),
        user: str = Depends(verify_demo_token),
    ):
        """
        One-click Complete Experiment & Training Loop:
        1. Runs 'Before' Baseline (12 runs across all 4 fault scenarios, mixing optimal and naive suboptimal candidate choices so both 'success' and 'failure' outcomes are logged).
        2. Trains scikit-learn LogisticRegression (balanced class weights) + Ridge MTTR regressor on those labeled experience records.
        3. Runs 'After' ML-Guided Policy (12 runs across all 4 fault scenarios using the trained model's predicted probabilities).
        4. Clears all faults and returns the complete vs comparison and model calibration summary!
        """
        scenarios = ["api_latency", "database_unavailable", "cache_unavailable", "api_error_spike", "partial_cache_degradation"]

        # Phase 1a: pure naive baseline (always the first safe candidate)
        for _ in range(payload.baseline_runs_per_scenario):
            for scenario in scenarios:
                run_id = inject_scenario_with_telemetry(database_url, loki_url, scenario, actor=user)
                prop = propose_remediation_for_run(
                    database_url=database_url,
                    prometheus_url=prometheus_url,
                    loki_url=loki_url,
                    run_id=run_id,
                    policy_mode="naive_cheapest",
                    use_live_llm=False,
                    actor=user,
                )
                execute_and_verify_remediation(
                    database_url=database_url,
                    loki_url=loki_url,
                    remediation_id=prop["remediation_id"],
                    approve_human_gate=True,
                    actor=user,
                )
                active_faults.clear()
                active_scenario_runs.clear()

        # Phase 1b: deliberate exploration (second-ranked action) so the training set contains real
        # failures. Logged as policy_mode="exploration" and EXCLUDED from the baseline success rate.
        for _ in range(payload.exploration_runs_per_scenario):
            for scenario in scenarios:
                run_id = inject_scenario_with_telemetry(database_url, loki_url, scenario, actor=user)
                prop = propose_remediation_for_run(
                    database_url=database_url,
                    prometheus_url=prometheus_url,
                    loki_url=loki_url,
                    run_id=run_id,
                    policy_mode="exploration",
                    use_live_llm=False,
                    explore_suboptimal=True,
                    actor=user,
                )
                execute_and_verify_remediation(
                    database_url=database_url,
                    loki_url=loki_url,
                    remediation_id=prop["remediation_id"],
                    approve_human_gate=True,
                    actor=user,
                )
                active_faults.clear()
                active_scenario_runs.clear()

        # Also test 1 explicit R3 destructive action attempt to prove the Safety Gate blocks R3 in the audit log
        r3_run_id = inject_scenario_with_telemetry(database_url, loki_url, "database_unavailable", actor=user)
        r3_prop = propose_remediation_for_run(
            database_url=database_url,
            prometheus_url=prometheus_url,
            loki_url=loki_url,
            run_id=r3_run_id,
            policy_mode="naive_cheapest",
            use_live_llm=False,
            actor=user,
        )
        execute_and_verify_remediation(
            database_url=database_url,
            loki_url=loki_url,
            remediation_id=r3_prop["remediation_id"],
            override_action_id="drop_and_recreate_public_schema",
            approve_human_gate=True,
            actor=user,
        )
        active_faults.clear()
        active_scenario_runs.clear()

        # Phase 2: Train ML Outcome Predictor (LogisticRegression + Ridge MTTR)
        model_metrics = train_outcome_models(database_url)

        # Phase 3: ML-Guided Remediation Runs
        for _ in range(payload.ml_runs_per_scenario):
            for scenario in scenarios:
                run_id = inject_scenario_with_telemetry(database_url, loki_url, scenario, actor=user)
                prop = propose_remediation_for_run(
                    database_url=database_url,
                    prometheus_url=prometheus_url,
                    loki_url=loki_url,
                    run_id=run_id,
                    policy_mode="ml_ranker",
                    use_live_llm=False,
                    explore_suboptimal=False,
                    actor=user,
                )
                execute_and_verify_remediation(
                    database_url=database_url,
                    loki_url=loki_url,
                    remediation_id=prop["remediation_id"],
                    approve_human_gate=True,
                    actor=user,
                )
                active_faults.clear()
                active_scenario_runs.clear()

        RECENT_REQUEST_SAMPLES.clear()
        summary = compute_remediation_summary(database_url)
        return {
            "status": "completed",
            "model_metrics": model_metrics,
            "remediation_summary": summary,
        }

    @app.post("/api/evaluation/run-benchmark-suite")
    @app.post("/api/v1/evaluation/run-benchmark-suite")
    def run_benchmark_suite(
        payload: BenchmarkSuiteRequest = BenchmarkSuiteRequest(),
        user: str = Depends(verify_demo_token),
    ):
        """Run a balanced local comparison of , 6 and optional Gemini action selection."""
        if payload.include_llm_only and not os.environ.get("GEMINI_API_KEY", "").strip():
            raise HTTPException(status_code=503, detail="Set GEMINI_API_KEY in the local .env before running the LLM-only baseline")
        scenarios = ["api_latency", "database_unavailable", "cache_unavailable", "api_error_spike", "partial_cache_degradation"]
        if payload.include_held_out and "compound_db_latency" not in scenarios:
            scenarios.append("compound_db_latency")
        suite_id = f"wk67-{uuid.uuid4().hex[:8]}"
        policies = ["naive_cheapest", "ml_ranker", "ucb_bandit"]
        if payload.include_extra_baselines:
            policies += ["runbook", "random_safe", "oracle"]
        if payload.include_llm_only:
            policies.append("llm_selector")
        results = []
        try:
            for repetition in range(payload.runs_per_scenario):
                for scenario_index, scenario in enumerate(scenarios):
                    # Rotate the order across scenario/repetition blocks to reduce simple order effects.
                    offset = (repetition + scenario_index) % len(policies)
                    ordered_policies = policies[offset:] + policies[:offset]
                    for policy_mode in ordered_policies:
                        run_id = inject_scenario_with_telemetry(database_url, loki_url, scenario, actor=user)
                        try:
                            proposal = propose_remediation_for_run(
                                database_url=database_url,
                                prometheus_url=prometheus_url,
                                loki_url=loki_url,
                                run_id=run_id,
                                policy_mode=policy_mode,
                                # Keep diagnosis method identical across action-selection baselines.
                                use_live_llm=False,
                                actor=user,
                                suite_id=suite_id,
                            )
                            result = execute_and_verify_remediation(
                                database_url=database_url,
                                loki_url=loki_url,
                                remediation_id=proposal["remediation_id"],
                                approve_human_gate=True,
                                actor=f"{user}:local-evaluation-approval",
                            )
                            results.append({
                                "suite_id": suite_id,
                                "repetition": repetition + 1,
                                "scenario": scenario,
                                "is_held_out": scenario == "compound_db_latency",
                                "policy_mode": policy_mode,
                                "run_id": run_id,
                                "chosen_action_id": result["action_id"],
                                "predicted_success_probability": result.get("predicted_success_probability"),
                                "outcome_status": result["outcome_status"],
                                "actual_mttr_seconds": result.get("actual_mttr_seconds"),
                                "llm_model": (__import__("bandit").LAST_LLM_MODEL.get("name") or "") if policy_mode == "llm_selector" else "",
                            })
                        finally:
                            # Keep the synthetic fault isolated to this evaluation run and persist cleanup.
                            if scenario in active_faults:
                                active_faults.discard(scenario)
                                active_scenario_runs.pop(scenario, None)
                                with psycopg.connect(database_url) as connection:
                                    connection.execute(
                                        "INSERT INTO incident_events (scenario_id, event_type, details) VALUES (%s, 'cleared', %s)",
                                        (scenario, Jsonb({"source": "benchmark_suite_cleanup", "run_id": run_id, "actor": user})),
                                    )
                                    connection.execute(
                                        "UPDATE incidents SET status = 'resolved', resolved_at = NOW(), updated_at = NOW() WHERE run_id = %s",
                                        (run_id,),
                                    )
        finally:
            active_faults.clear()
            active_scenario_runs.clear()
            RECENT_REQUEST_SAMPLES.clear()

        from bandit import compute_bandit_summary

        csv_path_str = None
        if payload.export_csv and results:
            results_dir = Path(os.environ.get("RESULTS_DIR") or (Path(__file__).resolve().parent.parent / "results"))
            results_dir.mkdir(parents=True, exist_ok=True)
            csv_file = results_dir / payload.csv_name
            fieldnames = list(results[0].keys())
            with open(csv_file, "w", newline="", encoding="utf-8") as fh:
                writer = csv.DictWriter(fh, fieldnames=fieldnames)
                writer.writeheader()
                writer.writerows(results)
            csv_path_str = str(csv_file)

        return {
            "status": "completed",
            "suite_id": suite_id,
            "csv_exported": csv_path_str,
            "runs_executed": len(results),
            "runs_per_policy": payload.runs_per_scenario * len(scenarios),
            "results": results,
            "evaluation": compute_bandit_summary(
                database_url,
                ACTIVE_ML_MODEL["metrics"] if ACTIVE_ML_MODEL["trained"] else {},
                suite_id=suite_id,
            ),
            "safety_note": "Actions ran only against the local Compose fault switches and sandbox tools; the suite explicitly approved R1/R2 actions for this automated local benchmark. Never point this route at a production service.",
        }

    @app.post("/api/diagnosis/replay-synthetic-logs")
    def replay_synthetic_incident_logs(
        payload: dict[str, Any] | None = None,
        _user: str = Depends(verify_demo_token),
    ):
        """Parse synthetic multi-stack Nginx/Postgres/Redis logs or evaluate the bundled synthetic fixture dataset."""
        from remediation.log_replay import evaluate_log_replay_dataset, parse_raw_incident_logs
        if payload and isinstance(payload.get("logs"), list):
            return parse_raw_incident_logs([str(x) for x in payload["logs"]])
        return evaluate_log_replay_dataset()

    @app.get("/api/evaluation/drift-demo")
    def get_regime_drift_demo(_user: str = Depends(verify_demo_token)):
        """Run the non-stationary regime-drift comparison (Discounted UCB vs static Runbook & ML)."""
        from bandit import simulate_regime_drift
        return simulate_regime_drift()

    @app.post("/api/evaluation/run-hard-suite")
    @app.post("/api/v1/evaluation/run-hard-suite")
    def run_hard_suite_endpoint(
        payload: HardSuiteRequest = HardSuiteRequest(),
        user: str = Depends(verify_demo_token),
    ):
        """Hard benchmark. Faults are injected into the RUNNING service and success is decided by the real verifier."""
        from remediation.hard_suite import HARD_PROGRESS, HARD_SCENARIOS, run_hard_suite

        unknown = [s for s in (payload.scenarios or []) if s not in HARD_SCENARIOS]
        if unknown:
            raise HTTPException(status_code=422, detail=f"Unknown hard-suite scenario(s): {unknown}")
        if HARD_PROGRESS.get("state") == "running":
            raise HTTPException(status_code=409, detail="A hard-suite run is already in progress")
        return run_hard_suite(database_url, prometheus_url, loki_url, user, payload)

    @app.get("/api/evaluation/hard-suite-progress")
    @app.get("/api/v1/evaluation/hard-suite-progress")
    def hard_suite_progress(_user: str = Depends(verify_demo_token)):
        from remediation.hard_suite import HARD_PROGRESS

        return dict(HARD_PROGRESS)
