import os
from pathlib import Path

import psycopg

DB = os.environ["DATABASE_URL"]


def propose(client, fault="database_unavailable", mode="naive_cheapest"):
    assert client.put(f"/_test/faults/{fault}").status_code == 200
    for _ in range(16):  # intermittent faults only log when a request fails, so send enough traffic
        client.get("/api/summary")
    r = client.post("/api/remediation/propose", json={"policy_mode": mode, "use_live_llm": False})
    assert r.status_code == 200, r.text
    return r.json()


def test_auth_required(server):
    import httpx

    assert httpx.post(f"{server}/api/remediation/propose", json={}).status_code == 401
    assert httpx.put(f"{server}/_test/faults/api_latency").status_code == 401


def test_approval_is_off_by_default_and_run_stays_executable(client):
    prop = propose(client)
    rid = prop["remediation_id"]
    r = client.post("/api/remediation/execute", json={"remediation_id": rid}).json()
    assert r["execution_status"] == "rejected_by_operator"
    assert r["outcome_status"] == "not_executed"
    ok = client.post("/api/remediation/execute", json={"remediation_id": rid, "approve_human_gate": True})
    assert ok.status_code == 200
    assert ok.json()["outcome_status"] == "success"


def test_r3_and_unknown_actions_blocked_without_mutating_proposal(client):
    prop = propose(client)
    rid = prop["remediation_id"]
    original = prop["recommended_action"]["action_id"]
    for bad in ("drop_and_recreate_public_schema", "rm_rf"):
        r = client.post("/api/remediation/execute", json={"remediation_id": rid, "action_id": bad, "approve_human_gate": True}).json()
        assert r["execution_status"] == "blocked_by_safety_gate"
        assert r["outcome_status"] == "not_executed"
    with psycopg.connect(DB) as c:
        row = c.execute("SELECT chosen_action_id, execution_status, outcome_status FROM remediation_runs WHERE remediation_id=%s", (rid,)).fetchone()
    assert row == (original, "awaiting_execution", "pending")
    ok = client.post("/api/remediation/execute", json={"remediation_id": rid, "approve_human_gate": True})
    assert ok.status_code == 200 and ok.json()["action_id"] == original


def test_cannot_execute_twice_and_no_duplicate_training_rows(client):
    rid = propose(client)["remediation_id"]
    body = {"remediation_id": rid, "approve_human_gate": True}
    assert client.post("/api/remediation/execute", json=body).status_code == 200
    assert client.post("/api/remediation/execute", json=body).status_code == 409
    with psycopg.connect(DB) as c:
        n = c.execute("SELECT count(*) FROM experience_records WHERE record->>'experience_id' = %s", (f"exp-{rid}",)).fetchone()[0]
    assert n == 1


def test_verification_uses_real_probes(client):
    rid = propose(client)["remediation_id"]
    good = client.post("/api/remediation/execute", json={"remediation_id": rid, "approve_human_gate": True}).json()
    v = good["verification"]
    assert good["outcome_status"] == "success" and v["check_name"] == "20_real_http_probes"
    assert v["verification_version"] == "recovery-v2-paced"
    assert v["synthetic_requests_run"] == 20 and v["successful_requests"] == 20
    assert good["actual_mttr_seconds"] is not None and good["actual_mttr_seconds"] >= 0
    assert v["measured_p95_latency_seconds"] != 0.025  # not the old hard-coded constant

    rid2 = propose(client)["remediation_id"]
    wrong = client.post("/api/remediation/execute", json={"remediation_id": rid2, "action_id": "restore_cache_connection", "approve_human_gate": True}).json()
    assert wrong["outcome_status"] == "failure"
    assert wrong["verification"]["http_5xx_count"] == 20
    assert wrong["actual_mttr_seconds"] is None


def test_feature_vector_has_no_ground_truth():
    from remediation.predictor import FEATURE_NAMES, build_action_feature_vector

    feats = {"log_db_error_present": 1.0, "prom_api_5xx_per_second": 0.3}
    vec = build_action_feature_vector(feats, "database", "restore_database_connection")
    assert len(vec) == len(FEATURE_NAMES)
    assert not any("scenario" in n or "fault" in n for n in FEATURE_NAMES)
    assert "action_matches_observed_evidence" not in FEATURE_NAMES
    db_inter = FEATURE_NAMES.index("log_db_error_present__x__act_is_restore_db")
    assert vec[db_inter] == 1.0
    assert build_action_feature_vector(feats, "database", "restore_cache_connection")[db_inter] == 0.0


def test_suite_training_reports_held_out_metrics_and_model_restores(client):
    r = client.post("/api/evaluation/run-training-suite", json={"baseline_runs_per_scenario": 2, "ml_runs_per_scenario": 1, "exploration_runs_per_scenario": 2})
    assert r.status_code == 200, r.text
    m = r.json()["model_metrics"]
    assert m["evaluation_method"] in {"grouped_leave_one_scenario_out"} or m["evaluation_method"].startswith("stratified_")
    assert "strict_leave_one_scenario_out" in m and "ablation_without_interaction_features" in m
    assert "train_set_metrics" in m
    summary = r.json()["remediation_summary"]
    assert summary["exploration_runs_excluded_from_baseline"]["count"] >= 8
    assert summary["naive_cheapest_baseline"]["count"] >= 8

    from remediation.predictor import ACTIVE_ML_MODEL, restore_latest_model
    probe = {"extracted_features": {"log_db_error_present": 1.0}, "diagnosed_component": "database",
             "candidate_actions": ["restore_database_connection", "restore_cache_connection"]}
    before = client.post("/api/predict", json=probe).json()["predictions"]
    ACTIVE_ML_MODEL.update(trained=False, classifier=None, mttr_regressor=None)
    assert restore_latest_model(DB) is True
    after = client.post("/api/predict", json=probe).json()["predictions"]
    assert [p["predicted_success_probability"] for p in before] == [p["predicted_success_probability"] for p in after]


def test_unreachable_service_gives_inconclusive_not_invented_result(client, monkeypatch):

    rid = propose(client)["remediation_id"]
    import remediation.verifier as _ver
    monkeypatch.setattr(_ver, "SELF_BASE_URL", "http://127.0.0.1:1")
    r = client.post("/api/remediation/execute", json={"remediation_id": rid, "approve_human_gate": True}).json()
    assert r["outcome_status"] == "inconclusive"
    assert r["verification"]["reason"].startswith("probe_unavailable")
    assert r["actual_mttr_seconds"] is None


def test_partial_cache_is_fixed_by_flush_but_not_cache_outage(client):
    prop = propose(client, fault="partial_cache_degradation", mode="naive_cheapest")
    assert prop["recommended_action"]["action_id"] == "flush_cache_hot_keys"
    r = client.post("/api/remediation/execute", json={"remediation_id": prop["remediation_id"], "approve_human_gate": True}).json()
    assert r["outcome_status"] == "success", r

    client.delete("/_test/faults/partial_cache_degradation")
    prop2 = propose(client, fault="cache_unavailable", mode="naive_cheapest")
    assert prop2["recommended_action"]["action_id"] == "flush_cache_hot_keys"  # the cheap rule picks the wrong tool here
    r2 = client.post("/api/remediation/execute", json={"remediation_id": prop2["remediation_id"], "approve_human_gate": True}).json()
    assert r2["outcome_status"] == "failure", r2


def test_manual_override_is_not_counted_as_policy_choice(client):
    prop = propose(client, fault="cache_unavailable", mode="naive_cheapest")
    r = client.post(
        "/api/remediation/execute",
        json={"remediation_id": prop["remediation_id"], "approve_human_gate": True, "action_id": "restore_cache_connection"},
    )
    assert r.status_code == 200, r.text
    with psycopg.connect(DB) as conn:
        mode = conn.execute("SELECT policy_mode FROM remediation_runs WHERE remediation_id = %s", (prop["remediation_id"],)).fetchone()[0]
    assert mode == "manual_override"


def test_benchmark_suite_scopes_by_suite_id_and_writes_csv(client):
    r = client.post("/api/evaluation/run-benchmark-suite", json={"runs_per_scenario": 1, "include_llm_only": False, "include_held_out": True, "include_extra_baselines": False, "export_csv": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["suite_id"].startswith("wk67-")
    assert body["csv_exported"] and Path(body["csv_exported"]).exists()
    assert Path(body["csv_exported"]).parent == Path(os.environ["RESULTS_DIR"])


def test_context_key_is_stored_at_proposal_and_matches_ucb_lookup(client):
    from bandit import load_action_experiences

    prop = propose(client, fault="partial_cache_degradation", mode="ucb_bandit")
    rid = prop["remediation_id"]
    with psycopg.connect(DB) as conn:
        stored = conn.execute("SELECT context_key FROM remediation_runs WHERE remediation_id=%s", (rid,)).fetchone()[0]
    assert stored == "cache:partial_cache_degradation"
    r = client.post("/api/remediation/execute", json={"remediation_id": rid, "approve_human_gate": True}).json()
    assert r["outcome_status"] in {"success", "failure"}
    hist = load_action_experiences(DB, "cache", context_key=stored)
    assert any(h["context_key"] == stored for h in hist)


def test_ucb_history_contains_only_its_own_runs(client):
    from bandit import load_action_experiences

    other = propose(client, fault="cache_unavailable", mode="naive_cheapest")
    client.post("/api/remediation/execute", json={"remediation_id": other["remediation_id"], "approve_human_gate": True})
    with psycopg.connect(DB) as conn:
        modes = {m for (m,) in conn.execute("SELECT DISTINCT policy_mode FROM remediation_runs WHERE outcome_status IN ('success','failure')").fetchall()}
    assert "naive_cheapest" in modes
    hist = load_action_experiences(DB, "cache")
    assert hist and all(h["policy_mode"] == "ucb_bandit" for h in hist) or not hist
