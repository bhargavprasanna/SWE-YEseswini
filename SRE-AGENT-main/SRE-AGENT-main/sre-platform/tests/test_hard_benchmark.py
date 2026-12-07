"""Offline tests for the hard benchmark (no Docker, no Postgres): pure logic only.

The live behaviour (real HTTP verification, drift, retries) is covered by `test_hard_suite_integration.py`,
which needs Postgres + Redis.
"""
import csv
import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import pytest

from remediation import noise
from remediation.candidates import build_ranked_candidates
from remediation.hard_suite import (
    BREADTH_POLICIES,
    DRIFT_POLICIES,
    HARD_SCENARIOS,
    EscalatingRunbook,
    csv_fieldnames,
    episode_risk_cost,
    needs_two_actions,
    noise_seed_for,
    scenario_components,
)
from remediation.tools import (
    DRIFT_STATE,
    REMEDIATION_TOOLS,
    RUNBOOK,
    effective_clears_faults,
    evaluate_safety_gate,
    set_drift_regime,
)
from diagnosis import evidence_grounded_analyzer
from bandit import derive_context_key, format_context_key


@pytest.fixture(autouse=True)
def _reset_state():
    set_drift_regime(1)
    noise.configure_noise(False)
    yield
    set_drift_regime(1)
    noise.configure_noise(False)


def _diag(component: str, cause: str = "") -> dict:
    return {"root_cause": {"component": component, "cause": cause}}


# ---------------------------------------------------------------- scenario catalogue ------------------------
def test_catalogue_has_twelve_scenarios_with_five_families():
    assert len(HARD_SCENARIOS) == 12
    assert {s["family"] for s in HARD_SCENARIOS.values()} == {"clean", "single_fix_compound", "noisy", "two_action", "novel_fix"}


def test_two_action_scenarios_really_have_two_faults_in_two_places():
    for name, spec in HARD_SCENARIOS.items():
        if spec["family"] == "two_action":
            assert len(spec["faults"]) == 2 and needs_two_actions(name)
            assert len(scenario_components(name)) == 2
            # no single registry tool clears both faults at once
            for aid in REMEDIATION_TOOLS:
                assert not set(spec["faults"]) <= set(effective_clears_faults(aid))


def test_noisy_scenarios_reuse_clean_faults():
    for name, spec in HARD_SCENARIOS.items():
        if spec["family"] == "noisy":
            assert spec["noise"] and spec["faults"][0] in HARD_SCENARIOS


# ---------------------------------------------------------------- live drift ----------------------------------
def test_drift_breaks_restore_cache_connection_only_for_cache_unavailable():
    assert "cache_unavailable" in effective_clears_faults("restore_cache_connection")
    set_drift_regime(2)
    assert DRIFT_STATE["regime"] == 2
    assert "cache_unavailable" not in effective_clears_faults("restore_cache_connection")
    assert "partial_cache_degradation" in effective_clears_faults("restore_cache_connection")
    assert "cache_unavailable" in effective_clears_faults("restart_cache_service")
    set_drift_regime(1)
    assert "cache_unavailable" in effective_clears_faults("restore_cache_connection")


def test_oracle_follows_drift():
    diag = _diag("cache", "redis timeout")
    feats = {"log_cache_error_present": 1.0}
    _c, chosen, _m = build_ranked_candidates(diag, feats, policy_mode="oracle", oracle_scenario="cache_unavailable", candidate_profile="hard")
    assert chosen == "restore_cache_connection"  # cheapest effective fix before drift
    set_drift_regime(2)
    _c, chosen, _m = build_ranked_candidates(diag, feats, policy_mode="oracle", oracle_scenario="cache_unavailable", candidate_profile="hard")
    assert chosen == "restart_cache_service"


def test_oracle_is_not_limited_by_a_wrong_diagnosis():
    # diagnosis says "cache" but the real fault is an API error switch: oracle still finds the fix in the registry
    _c, chosen, _m = build_ranked_candidates(_diag("cache", "redis"), {}, policy_mode="oracle", oracle_scenario="api_error_spike", candidate_profile="hard")
    assert chosen == "clear_api_error_switch"


def test_new_tools_pass_the_safety_gate_as_r2_and_stay_inside_the_sandbox():
    for aid in ("restart_cache_service", "restart_api_worker"):
        gate = evaluate_safety_gate(aid)
        assert gate["allowed"] and gate["risk_level"] == "R2" and gate["approval_status"] == "pending"


# ---------------------------------------------------------------- retries -------------------------------------
def test_retry_never_offers_an_action_already_tried():
    diag = _diag("cache", "redis timeout")
    cands, chosen, _ = build_ranked_candidates(diag, {}, policy_mode="naive_cheapest", candidate_profile="hard", exclude_actions={"flush_cache_hot_keys"})
    assert "flush_cache_hot_keys" not in {c["action_id"] for c in cands}
    assert chosen == "restore_cache_connection"
    cands, chosen, _ = build_ranked_candidates(diag, {}, policy_mode="naive_cheapest", candidate_profile="hard", exclude_actions={"flush_cache_hot_keys", "restore_cache_connection"})
    assert chosen == "restart_cache_service"


def test_exclusion_never_empties_the_candidate_list():
    diag = _diag("cache", "redis")
    everything = {"flush_cache_hot_keys", "restore_cache_connection", "restart_cache_service"}
    cands, chosen, _ = build_ranked_candidates(diag, {}, policy_mode="naive_cheapest", candidate_profile="hard", exclude_actions=everything)
    assert cands and chosen


def test_runbook_fallback_on_retry_is_cheapest_remedy_not_ml():
    diag = _diag("cache", "redis timeout")
    feats = {"log_cache_error_present": 1.0}
    _c, first, _ = build_ranked_candidates(diag, feats, policy_mode="runbook", candidate_profile="hard")
    assert first == "restore_cache_connection"
    _c, second, _ = build_ranked_candidates(diag, feats, policy_mode="runbook", candidate_profile="hard", exclude_actions={first})
    assert second == "flush_cache_hot_keys"  # R1 beats R2 in the naive fallback


def test_original_profile_is_unchanged_by_the_new_options():
    diag = _diag("cache", "redis")
    cands, _chosen, _ = build_ranked_candidates(diag, {}, policy_mode="naive_cheapest")
    assert [c["action_id"] for c in cands] == ["flush_cache_hot_keys", "restore_cache_connection", "restore_database_connection", "query_health_and_logs"]


# ---------------------------------------------------------------- novel fault ----------------------------------
def _hang_evidence():
    sig = lambda i, v=1.0: {"evidence_id": i, "kind": "metric", "value": v}
    return {"run_id": "r", "signals": [sig("prom-api-up"), sig("prom-api-p95-latency", 0.9), sig("prom-api-5xx-rate", 0.4), {"evidence_id": "log-worker-hang", "kind": "log", "value": "[ERROR] x"}]}


def test_analyzer_names_worker_hang_before_generic_500_rule():
    diag = evidence_grounded_analyzer(_hang_evidence())
    assert diag["root_cause"]["component"] == "api" and "worker" in diag["root_cause"]["cause"].lower()


def test_context_key_and_runbook_cover_worker_hang():
    key = format_context_key(derive_context_key("api", {"log_worker_hang_present": 1.0, "log_slow_route_present": 1.0}))
    assert key == "api:worker_hang"
    assert RUNBOOK[key] == "restart_api_worker"


def test_hang_candidates_include_the_novel_tool_only_in_the_hard_profile():
    feats = {"log_worker_hang_present": 1.0}
    hard, _c, _ = build_ranked_candidates(_diag("api", "worker pool hung"), feats, policy_mode="runbook", candidate_profile="hard")
    assert "restart_api_worker" in {c["action_id"] for c in hard} and _c == "restart_api_worker"
    v1, _c, _ = build_ranked_candidates(_diag("api", "worker pool hung"), feats, policy_mode="runbook")
    assert "restart_api_worker" not in {c["action_id"] for c in v1}


# ---------------------------------------------------------------- noise ----------------------------------------
def _entries():
    base = {"run_id": "r1", "created_at": "t", "route": "/api/summary"}
    return [
        {**base, "evidence_id": "log-cache-conn-error", "level": "ERROR", "component": "cache", "message": "m"},
        {**base, "evidence_id": "log-cache-conn-error", "level": "ERROR", "component": "cache", "message": "m2"},
        {**base, "evidence_id": "log-api-ok", "level": "INFO", "component": "api", "message": "ok"},
    ]


def test_noise_is_a_noop_when_disabled():
    entries = _entries()
    assert noise.corrupt_run_logs(entries) is entries


def test_noise_is_deterministic_for_a_seed_and_never_touches_info_logs():
    a = noise.corrupt_log_entries(_entries(), random.Random(7), 0.5, 0.5)
    b = noise.corrupt_log_entries(_entries(), random.Random(7), 0.5, 0.5)
    assert a == b
    assert any(e["evidence_id"] == "log-api-ok" for e in a)


def test_noise_rates_match_probabilities():
    drops = decoys = 0
    n = 4000
    for i in range(n):
        out = noise.corrupt_log_entries(_entries(), random.Random(i), 0.3, 0.25)
        drops += int(not any(e["evidence_id"] == "log-cache-conn-error" for e in out))
        decoys += int(any(e.get("message") != "m" and e["evidence_id"] != "log-api-ok" and e["evidence_id"] != "log-cache-conn-error" for e in out))
    assert 0.27 < drops / n < 0.33
    assert 0.21 < decoys / n < 0.29


def test_dropping_the_key_log_changes_the_diagnosis():
    sig = lambda i, v=1.0: {"evidence_id": i, "kind": "metric", "value": v}
    with_log = {"run_id": "r", "signals": [sig("prom-api-up"), sig("prom-api-5xx-rate", 0.5), {"evidence_id": "log-cache-conn-error", "kind": "log", "value": "x"}]}
    without = {"run_id": "r", "signals": [sig("prom-api-up"), sig("prom-api-5xx-rate", 0.5)]}
    assert evidence_grounded_analyzer(with_log)["root_cause"]["component"] == "cache"
    assert evidence_grounded_analyzer(without)["root_cause"]["component"] == "api"


def test_same_incident_same_noise_for_every_policy_but_different_across_attempts():
    assert noise_seed_for(1, "noisy_cache_unavailable", 3, 1) == noise_seed_for(1, "noisy_cache_unavailable", 3, 1)
    assert noise_seed_for(1, "noisy_cache_unavailable", 3, 1) != noise_seed_for(1, "noisy_cache_unavailable", 3, 2)


# ---------------------------------------------------------------- escalating runbook ----------------------------
def test_escalating_runbook_updates_only_after_threshold_consecutive_failures():
    rb = EscalatingRunbook({"cache:cache_unavailable": "restore_cache_connection"}, threshold=5)
    sym = "cache:cache_unavailable"
    for _ in range(4):
        rb.observe(sym, "restore_cache_connection", False, "restart_cache_service")
    assert rb.table[sym] == "restore_cache_connection"
    rb.observe(sym, "restore_cache_connection", False, "restart_cache_service")
    assert rb.table[sym] == "restart_cache_service" and rb.updates


def test_a_success_resets_the_failure_streak():
    rb = EscalatingRunbook({"s": "a"}, threshold=3)
    rb.observe("s", "a", False, "b")
    rb.observe("s", "a", False, "b")
    rb.observe("s", "a", True, "a")
    rb.observe("s", "a", False, "b")
    assert rb.table["s"] == "a"


def test_investigation_finds_the_tool_that_works_under_the_current_regime():
    from remediation.hard_suite import default_investigation

    assert default_investigation("restore_cache_connection", 1) == "restore_cache_connection"
    assert default_investigation("restore_cache_connection", 2) == "restart_cache_service"
    assert DRIFT_STATE["regime"] == 1  # restored afterwards


def test_escalating_runbook_investigates_when_no_retry_ever_succeeded():
    from remediation.hard_suite import default_investigation

    sym = "cache:cache_unavailable"
    rb = EscalatingRunbook({sym: "restore_cache_connection"}, threshold=3, investigate=default_investigation)
    for _ in range(3):
        rb.observe(sym, "restore_cache_connection", False, None, regime=2)
    assert rb.table[sym] == "restart_cache_service"


def test_runbook_does_not_escalate_without_a_known_working_alternative():
    rb = EscalatingRunbook({"s": "a"}, threshold=2)
    for _ in range(5):
        rb.observe("s", "a", False, None)
    assert rb.table["s"] == "a"


def test_fallback_actions_do_not_count_against_the_runbook_entry():
    rb = EscalatingRunbook({"s": "a"}, threshold=1)
    rb.observe("s", "other", False, "b")
    assert rb.table["s"] == "a"


# ---------------------------------------------------------------- metrics / csv ---------------------------------
def test_risk_cost_weights():
    assert episode_risk_cost([]) == 0.0
    assert episode_risk_cost(["R1", "R2"]) == 3.0
    assert episode_risk_cost(["R0", "R1"]) == 1.25


def test_policy_lists_contain_the_baselines_the_readme_promises():
    assert {"runbook", "runbook_escalating", "ml_ranker_retrained", "ucb_bandit_discounted", "oracle"} <= set(DRIFT_POLICIES)
    assert {"naive_cheapest", "runbook", "ml_ranker", "ucb_bandit", "oracle"} == set(BREADTH_POLICIES)


def test_csv_header_is_compatible_with_the_legacy_analysis_columns():
    assert {"policy_mode", "scenario", "repetition", "outcome_status", "actual_mttr_seconds"} <= set(csv_fieldnames())


# ---------------------------------------------------------------- analysis script -------------------------------
def _write_csv(path: Path, rows: list[dict]) -> None:
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=csv_fieldnames())
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in csv_fieldnames()})


def _row(block, rep, scenario, policy, ok, first, regime=1, family="clean", two=0, noise_flag=0, attempts=None, mttr=8.0):
    return {
        "suite_id": "s", "block": block, "repetition": rep, "scenario": scenario, "scenario_family": family, "regime": regime,
        "noise": noise_flag, "needs_two_actions": two, "policy_mode": policy, "run_id": "r", "attempts": attempts or (1 if first else 2),
        "success_at_1": int(first), "outcome_status": "success" if ok else "failure", "first_action": "a", "diag_ok_first": 1,
        "actual_mttr_seconds": mttr if ok else "", "risk_cost": 3.0, "error": "",
    }


def test_analysis_script_end_to_end_on_synthetic_csv(tmp_path):
    from analyze_hard_benchmark import analyze

    rows = []
    for rep in range(1, 9):
        rows.append(_row("breadth", rep, "api_latency", "runbook", True, True))
        rows.append(_row("breadth", rep, "api_latency", "naive_cheapest", rep % 2 == 0, rep % 2 == 0))
        rows.append(_row("breadth", rep, "compound_cache_and_api_500", "runbook", True, False, family="two_action", two=1, attempts=2))
    for rep in range(1, 9):
        regime = 1 if rep <= 3 else 2
        rows.append(_row("drift", rep, "cache_unavailable", "runbook", regime == 1, regime == 1, regime=regime, family="clean"))
        rows.append(_row("drift", rep, "cache_unavailable", "ucb_bandit_discounted", True, rep != 4, regime=regime))
    p = tmp_path / "h.csv"
    _write_csv(p, rows)
    rep = analyze(p, "runbook")
    assert rep["breadth"]["overall"]["runbook"]["single_action_scenarios"]["success_first_attempt"] == 8
    assert rep["breadth"]["by_family"]["two_action"]["runbook"]["success_final"] == 8
    assert "success_first_attempt" not in rep["breadth"]["by_family"]["two_action"]["runbook"]
    assert rep["drift"]["policies"]["runbook"]["post_drift"]["success_first_attempt"] == 0
    assert rep["drift"]["policies"]["ucb_bandit_discounted"]["post_drift"]["success_final"] == 5
    key = "post_drift_ucb_bandit_discounted_vs_runbook_final"
    assert rep["drift"]["paired_vs_reference_post_drift"][key]["challenger_only"] == 5
    assert "naive_cheapest_vs_runbook_final" in rep["breadth"]["paired_vs_reference"]
