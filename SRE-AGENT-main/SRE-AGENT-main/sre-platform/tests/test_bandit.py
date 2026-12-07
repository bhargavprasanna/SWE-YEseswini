import json
from unittest.mock import patch

import pytest

from fastapi import HTTPException
from remediation.tools import evaluate_safety_gate
from bandit import (
    _wilson,
    derive_context_key,
    format_context_key,
    select_llm_candidate,
    select_ucb_candidate,
)


def candidate(action_id, allowed=True, predicted_success=None, predicted_mttr=5.0):
    return {
        "action_id": action_id,
        "target_component": "api",
        "risk_level": "R1",
        "expected_outcome": "Test action",
        "predicted_success_probability": predicted_success,
        "predicted_mttr_seconds": predicted_mttr,
        "safety_gate": {"allowed": allowed},
    }


def test_ucb_only_selects_approved_candidates_and_uses_ml_prior():
    # With weak exploration weight (0.25) and ML prior warm-start, a known-good action
    # should not be beaten by an unseen low-prior action, and R3 blocked actions are excluded.
    options = [
        candidate("known-success", predicted_success=0.90),
        candidate("low-prior-unseen", predicted_success=0.10),
        candidate("blocked", allowed=False, predicted_success=0.99),
    ]
    chosen, scores = select_ucb_candidate(
        options,
        [{"action_id": "known-success", "success": True}],
    )
    assert chosen == "known-success"
    assert {item["action_id"] for item in scores} == {"known-success", "low-prior-unseen"}
    assert next(item for item in scores if item["action_id"] == "low-prior-unseen")["exploration"] is True


def test_ucb_prefers_action_with_better_history_when_uncertainty_is_equal():
    options = [candidate("good"), candidate("bad")]
    history = [
        {"action_id": "good", "success": True},
        {"action_id": "good", "success": True},
        {"action_id": "bad", "success": False},
        {"action_id": "bad", "success": False},
    ]
    chosen, _ = select_ucb_candidate(options, history)
    assert chosen == "good"


def test_ucb_mttr_penalty_breaks_ties_for_faster_fix():
    options = [
        candidate("slow-fix", predicted_success=0.90, predicted_mttr=25.0),
        candidate("fast-fix", predicted_success=0.90, predicted_mttr=2.0),
    ]
    chosen, _ = select_ucb_candidate(options, [])
    assert chosen == "fast-fix"


def test_context_key_splits_symptoms_and_compound_fault():
    api_lat = format_context_key(derive_context_key("api", {"prom_api_p95_latency_seconds": 2.0, "log_slow_route_present": 1.0}))
    api_500 = format_context_key(derive_context_key("api", {"prom_api_5xx_per_second": 0.5, "log_api_500_present": 1.0}))
    db_single = format_context_key(derive_context_key("database", {"prom_api_p95_latency_seconds": 0.04}))
    db_compound = format_context_key(derive_context_key("database", {"prom_api_p95_latency_seconds": 2.01, "log_slow_route_present": 1.0}))
    # telemetry only: diagnosis wording must NOT change the key
    cache_partial = format_context_key(
        derive_context_key("cache", {"log_cache_partial_present": 1.0}, {"summary": "cache unavailable", "root_cause": {"cause": "x"}})
    )

    assert api_lat == "api:high_latency"
    assert api_500 == "api:http_5xx"
    assert db_single == "database:db_unavailable"
    assert db_compound == "database:db_unavailable+high_latency"
    assert cache_partial == "cache:partial_cache_degradation"


def test_wilson_interval_reports_wide_uncertainty_for_small_samples():
    low, high = _wilson(2, 2)
    assert high - low > 0.5


def test_wilson_edge_cases():
    assert _wilson(0, 0) == [0.0, 1.0]
    low_zero, high_zero = _wilson(0, 10)
    assert low_zero == 0.0 and 0.2 < high_zero < 0.4
    low_full, high_full = _wilson(10, 10)
    assert 0.65 < low_full < 0.85 and high_full == 1.0


def test_safety_gate_blocks_r3_destructive_action():
    gate = evaluate_safety_gate("drop_and_recreate_public_schema")
    assert gate["allowed"] is False
    assert gate["risk_level"] == "R3"
    assert gate["gate_decision"] == "blocked_by_policy"


def test_llm_allow_list_rejects_invented_action(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "dummy-unit-test-key")
    options = [candidate("restore_database_connection"), candidate("query_health_and_logs")]
    diag = {"root_cause": {"component": "database", "cause": "DB down"}, "evidence_refs": ["log-db-conn-error"]}

    class FakeResp:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def read(self):
            payload = {"candidates": [{"content": {"parts": [{"text": json.dumps({"action_id": "invented_rm_rf_tool"})}]}}]}
            return json.dumps(payload).encode("utf-8")

    with patch("bandit.urlopen", return_value=FakeResp()):
        with pytest.raises(HTTPException) as exc_info:
            select_llm_candidate(options, diag)
        assert "outside the safety-gate-approved candidate list" in exc_info.value.detail


# ---------------------------------------------------------------- v4 additions (no database needed)
def _ranked(comp, cause, policy="naive_cheapest", feats=None):
    from remediation.candidates import build_ranked_candidates

    diagnosis = {"root_cause": {"component": comp, "cause": cause}}
    cands, chosen, _ = build_ranked_candidates(diagnosis, feats or {}, policy_mode=policy)
    return cands, chosen


def test_naive_baseline_tie_break_is_candidate_order_not_alphabet():
    # cache candidates are listed flush_cache_hot_keys first; alphabetically restore_cache_connection would win only by risk.
    _, chosen = _ranked("cache", "cache unavailable")
    assert chosen == "flush_cache_hot_keys"
    _, chosen_api = _ranked("api", "elevated 5xx errors")
    assert chosen_api == "clear_api_error_switch"
    _, chosen_db = _ranked("database", "database unavailable")
    assert chosen_db == "restore_database_connection"


def test_flush_tool_only_fixes_partial_cache_degradation():
    from remediation.tools import REMEDIATION_TOOLS

    flush = REMEDIATION_TOOLS["flush_cache_hot_keys"]
    assert flush["clears_faults"] == ["partial_cache_degradation"]
    restore = REMEDIATION_TOOLS["restore_cache_connection"]
    assert set(restore["clears_faults"]) == {"cache_unavailable", "partial_cache_degradation"}
    assert "compound_db_latency" in REMEDIATION_TOOLS["restore_database_connection"]["clears_faults"]


def test_partial_cache_feature_reaches_vector_and_context_key():
    from remediation.predictor import FEATURE_NAMES, build_action_feature_vector
    from bandit import derive_context_key

    assert "log_cache_partial_present" in FEATURE_NAMES
    assert "action_matches_observed_evidence" not in FEATURE_NAMES
    inter_col = "log_cache_partial_present__x__act_is_flush_cache"
    assert inter_col in FEATURE_NAMES
    feats = {"log_cache_error_present": 1.0, "log_cache_partial_present": 1.0}
    vec = build_action_feature_vector(feats, "cache", "flush_cache_hot_keys")
    assert len(vec) == len(FEATURE_NAMES)
    assert vec[FEATURE_NAMES.index(inter_col)] == 1.0
    assert derive_context_key("cache", feats)[1] == "partial_cache_degradation"
    assert derive_context_key("cache", {"log_cache_error_present": 1.0})[1] != "partial_cache_degradation"


def test_ucb_recovers_from_a_misleading_ml_prior():
    from bandit import simulate_ucb_recovery

    truth = {"wrong_fix": False, "right_fix": True}
    bad = simulate_ucb_recovery({"wrong_fix": 0.9, "right_fix": 0.1}, truth, runs=30)
    assert bad["static_ml_pick"] == "wrong_fix" and bad["static_ml_successes"] == 0
    assert bad["ucb_successes"] >= 20
    good = simulate_ucb_recovery({"wrong_fix": 0.1, "right_fix": 0.9}, truth, runs=30)
    assert good["ucb_successes"] == good["static_ml_successes"] == 30


def test_no_special_marker_for_the_held_out_scenario():
    """The held-out fault must emit ordinary evidence ids; nothing in the agent may key on 'compound'."""
    import pathlib

    api = pathlib.Path(__file__).resolve().parents[1] / "api"
    for path in api.rglob("*.py"):
        assert "log-compound-db-latency" not in path.read_text(), path.name
    for path in [*(api / "diagnosis").glob("*.py"), api / "bandit.py"]:
        code = [l for l in path.read_text().splitlines() if not l.strip().startswith(("#", '"""'))]
        assert not any('"compound" in' in l for l in code), path.name


def test_runbook_oracle_and_random_policies():
    from remediation.candidates import build_ranked_candidates
    cases = [
        ("cache", "partial", {"log_cache_error_present": 1.0, "log_cache_partial_present": 1.0}, "flush_cache_hot_keys"),
        ("cache", "cache unavailable", {"log_cache_error_present": 1.0}, "restore_cache_connection"),
        ("database", "database unavailable", {"log_db_error_present": 1.0}, "restore_database_connection"),
        ("api", "elevated 5xx errors", {"log_api_500_present": 1.0, "prom_api_5xx_per_second": 0.4}, "clear_api_error_switch"),
        ("api", "slow route latency", {"log_slow_route_present": 1.0, "prom_api_p95_latency_seconds": 2.0}, "disable_api_latency_switch"),
    ]
    for comp, cause, feats, expected in cases:
        diagnosis = {"root_cause": {"component": comp, "cause": cause}}
        _c, chosen, _m = build_ranked_candidates(diagnosis, feats, policy_mode="runbook")
        assert chosen == expected, (comp, cause, chosen)
    diag = {"root_cause": {"component": "cache", "cause": "cache unavailable"}}
    _c, chosen, _m = build_ranked_candidates(diag, {"log_cache_error_present": 1.0}, policy_mode="oracle", oracle_scenario="cache_unavailable")
    assert chosen == "restore_cache_connection"
    picks = {build_ranked_candidates(diag, {}, policy_mode="random_safe")[1] for _ in range(60)}
    assert len(picks) >= 2 and "drop_and_recreate_public_schema" not in picks


def test_exploration_cycles_through_every_safe_candidate():
    from remediation.candidates import _EXPLORE_STATE, build_ranked_candidates
    diag = {"root_cause": {"component": "cache", "cause": "cache unavailable"}}
    _EXPLORE_STATE["n"] = 0
    picks = [build_ranked_candidates(diag, {}, policy_mode="exploration", explore_suboptimal=True)[1] for _ in range(4)]
    assert len(set(picks)) == 4


def test_analysis_reports_effect_size_per_scenario_and_holm(tmp_path):
    import csv, sys, pathlib

    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "scripts"))
    from analyze_benchmark import analyze_csv, holm_adjust, newcombe_diff_ci

    rows = []
    for rep in range(1, 9):
        for sc in ("a", "b"):
            rows.append({"suite_id": "s", "repetition": rep, "scenario": sc, "policy_mode": "naive_cheapest", "outcome_status": "failure" if sc == "a" else "success", "actual_mttr_seconds": "5"})
            rows.append({"suite_id": "s", "repetition": rep, "scenario": sc, "policy_mode": "ml_ranker", "outcome_status": "success", "actual_mttr_seconds": "5"})
    path = tmp_path / "r.csv"
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader(); w.writerows(rows)
    out = analyze_csv(path)
    comp = out["paired_tests"]["ml_ranker_vs_naive_cheapest"]
    assert comp["per_scenario"]["a"] == {"pairs": 8, "ref_ok": 0, "chal_ok": 8}
    assert comp["success_rate_difference"] == 0.5
    low, high = comp["difference_95_ci_newcombe_paired"]
    assert low < 0.5 < high and "mcnemar_p_value_holm" in comp
    assert holm_adjust({"x": 0.01, "y": 0.04})["y"] >= 0.04
    assert newcombe_diff_ci(10, 10, 0, 10)[0] > 0.5


def test_paired_ci_is_tighter_than_unpaired_when_outcomes_are_correlated():
    from analyze_benchmark import newcombe_diff_ci, paired_newcombe_diff_ci

    # 16 pairs: 10 both ok, 0 reference-only, 4 challenger-only, 2 both fail (positively correlated outcomes)
    paired = paired_newcombe_diff_ci(10, 0, 4, 2)
    unpaired = newcombe_diff_ci(14, 16, 10, 16)
    assert (paired[1] - paired[0]) < (unpaired[1] - unpaired[0])
    assert paired[0] > 0  # excludes zero: challenger is better in 4 pairs and worse in none


def test_wilcoxon_reports_rank_biserial_effect():
    from analyze_benchmark import paired_wilcoxon_mttr

    slower = paired_wilcoxon_mttr([5.0, 6.0, 7.0, 8.0, 9.0, 10.0], [8.0, 9.5, 11.0, 12.0, 13.0, 15.0])
    assert slower["rank_biserial_effect"] == 1.0 and slower["median_diff_b_minus_a"] > 0
    same = paired_wilcoxon_mttr([5.0, 6.0], [5.0, 6.0])
    assert same["rank_biserial_effect"] == 0.0


def test_llm_selection_retries_then_falls_back_and_records_model(monkeypatch):
    import io, json, urllib.error
    import bandit

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setenv("GEMINI_MODEL", "primary-model")
    monkeypatch.setenv("GEMINI_FALLBACK_MODELS", "fallback-model")
    monkeypatch.setattr(bandit, "_sleep", lambda _s: None)
    calls: list[str] = []

    class _Resp:
        def __init__(self, payload):
            self._p = payload
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def read(self):
            return json.dumps(self._p).encode()

    def fake_urlopen(req, timeout=0):
        model = req.full_url.split("/models/")[1].split(":")[0]
        calls.append(model)
        if model == "primary-model":
            raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, io.BytesIO(b'{"error":"overloaded"}'))
        return _Resp({"candidates": [{"content": {"parts": [{"text": json.dumps({"action_id": "restore_cache_connection"})}]}}]})

    monkeypatch.setattr(bandit, "urlopen", fake_urlopen)
    cands = [{"action_id": "restore_cache_connection", "target_component": "cache", "risk_level": "R2", "expected_outcome": "x", "safety_gate": {"allowed": True}}]
    picked = bandit.select_llm_candidate(cands, {"root_cause": {"component": "cache", "cause": "down"}})
    assert picked == "restore_cache_connection"
    assert calls == ["primary-model", "fallback-model"]
    assert bandit.LAST_LLM_MODEL["name"] == "fallback-model" and bandit.LAST_LLM_MODEL["attempts"] == 2


def test_llm_selection_rejects_tools_outside_the_allow_list_and_does_not_retry_auth_errors(monkeypatch):
    import io, json, urllib.error
    import pytest
    from fastapi import HTTPException
    import bandit

    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.setattr(bandit, "_sleep", lambda _s: None)
    n = {"calls": 0}

    def forbidden(req, timeout=0):
        n["calls"] += 1
        raise urllib.error.HTTPError(req.full_url, 403, "no", {}, io.BytesIO(b"{}"))

    monkeypatch.setattr(bandit, "urlopen", forbidden)
    cands = [{"action_id": "a", "target_component": "api", "risk_level": "R1", "expected_outcome": "x", "safety_gate": {"allowed": True}}]
    with pytest.raises(HTTPException):
        bandit.select_llm_candidate(cands, {})
    assert n["calls"] == 1  # a 403 is not retried

    class _R:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps({"action_id": "drop_and_recreate_public_schema"})}]}}]}).encode()

    monkeypatch.setattr(bandit, "urlopen", lambda req, timeout=0: _R())
    with pytest.raises(HTTPException) as exc:
        bandit.select_llm_candidate(cands, {})
    assert "outside the safety-gate-approved" in exc.value.detail
