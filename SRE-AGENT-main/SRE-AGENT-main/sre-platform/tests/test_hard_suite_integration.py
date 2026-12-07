"""Live checks of the hard benchmark against real Postgres + Redis + the running API (skipped without services)."""
import csv
import os
from pathlib import Path

import psycopg

DB = os.environ["DATABASE_URL"]


def _run(client, body):
    r = client.post("/api/evaluation/run-hard-suite", json=body, timeout=1800)
    assert r.status_code == 200, r.text
    out = r.json()
    path = Path(out["csv_exported"])
    with open(path, newline="", encoding="utf-8") as fh:
        return out, list(csv.DictReader(fh))


def test_two_action_and_novel_faults_oracle_and_csv_columns(client):
    out, rows = _run(client, {"blocks": ["breadth"], "breadth_reps": 1, "scenarios": ["compound_cache_and_api_500", "api_worker_hang"], "csv_name": "it_breadth.csv"})
    assert out["errors"] == 0 and len(rows) == 10
    assert {"policy_mode", "scenario", "repetition", "outcome_status", "attempts", "success_at_1", "risk_cost"} <= set(rows[0])
    oracle = {r["scenario"]: r for r in rows if r["policy_mode"] == "oracle"}
    assert oracle["compound_cache_and_api_500"]["outcome_status"] == "success" and oracle["compound_cache_and_api_500"]["attempts"] == "2"
    assert oracle["compound_cache_and_api_500"]["success_at_1"] == "0"  # one action can never clear both faults
    assert oracle["api_worker_hang"]["outcome_status"] == "success" and oracle["api_worker_hang"]["first_action"] == "restart_api_worker"
    naive = {r["scenario"]: r for r in rows if r["policy_mode"] == "naive_cheapest"}
    assert naive["compound_cache_and_api_500"]["outcome_status"] == "failure"  # cheapest-first cannot reach the second fix in two tries


def test_live_drift_breaks_the_stale_fix_and_state_is_restored(client):
    out, rows = _run(client, {"blocks": ["drift"], "drift_pre_reps": 1, "drift_post_reps": 1, "csv_name": "it_drift.csv"})
    assert out["errors"] == 0 and len(rows) == 16
    pre = {r["policy_mode"]: r for r in rows if r["regime"] == "1"}
    post = {r["policy_mode"]: r for r in rows if r["regime"] == "2"}
    assert pre["runbook"]["success_at_1"] == "1" and pre["runbook"]["first_action"] == "restore_cache_connection"
    assert post["runbook"]["first_action"] == "restore_cache_connection" and post["runbook"]["success_at_1"] == "0"
    assert post["oracle"]["first_action"] == "restart_cache_service" and post["oracle"]["outcome_status"] == "success"
    assert client.get("/_test/faults").json()["active_faults"] == []
    from remediation.tools import DRIFT_STATE

    assert DRIFT_STATE["regime"] == 1


def test_hard_suite_rejects_unknown_scenarios_and_reports_progress(client):
    assert client.post("/api/evaluation/run-hard-suite", json={"scenarios": ["nope"]}).status_code == 422
    assert client.get("/api/evaluation/hard-suite-progress").json()["state"] in {"idle", "finished"}


def test_hard_suite_rows_are_scoped_to_their_own_suite_for_ucb(client):
    out, _rows = _run(client, {"blocks": ["breadth"], "breadth_reps": 1, "scenarios": ["api_latency"], "csv_name": "it_scope.csv"})
    with psycopg.connect(DB) as c:
        suites = {r[0] for r in c.execute("SELECT DISTINCT suite_id FROM remediation_runs WHERE policy_mode = 'ucb_bandit' AND suite_id = %s", (out["breadth_suite_id"],)).fetchall()}
    assert suites == {out["breadth_suite_id"]}
