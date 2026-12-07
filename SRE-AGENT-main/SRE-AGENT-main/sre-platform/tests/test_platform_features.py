"""Notifications, LLM metering, execution plans, alert ingestion, SSE stream and real infrastructure chaos."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from fastapi import HTTPException


# ------------------------------------------------------------------------------------------ notifications
@pytest.fixture()
def webhook():
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *a):  # silence
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/hook", received
    srv.shutdown()


def test_notify_is_a_noop_without_a_webhook(monkeypatch):
    from notify import notify_event

    monkeypatch.delenv("NOTIFY_WEBHOOK_URL", raising=False)
    assert notify_event({"kind": "alert_received"}) is False


def test_notify_posts_slack_compatible_json(monkeypatch, webhook):
    from notify import notify_event

    url, received = webhook
    monkeypatch.setenv("NOTIFY_WEBHOOK_URL", url)
    ev = {"kind": "proposal_awaiting_approval", "risk_level": "R2", "action_id": "restore_cache_connection", "component": "cache", "run_id": "r1", "remediation_id": "rem-1"}
    assert notify_event(ev, wait=True) is True
    assert "Approval needed" in received[0]["text"] and "restore_cache_connection" in received[0]["text"]
    assert received[0]["event"]["remediation_id"] == "rem-1"


def test_notify_failure_never_raises(monkeypatch):
    from notify import notify_event

    monkeypatch.setenv("NOTIFY_WEBHOOK_URL", "http://127.0.0.1:1/unreachable")
    assert notify_event({"kind": "alert_received"}, wait=True) is False
    assert notify_event({"kind": "alert_received"}) is True  # fire-and-forget returns immediately


# ------------------------------------------------------------------------------------------ LLM metering
def test_usage_summary_percentiles_errors_tokens_and_cost(monkeypatch):
    import llm_usage as u

    u.reset_usage()
    for i, lat in enumerate([0.5, 1.0, 1.5, 2.0, 10.0]):
        u.record_llm_call("diagnosis", "m1", lat, 100, 20, now=1000 + i)
    u.record_llm_call("tool_selection", "m2", 0.2, ok=False, error="HTTP 503", now=1005)
    monkeypatch.delenv("GEMINI_PRICE_PER_1M_INPUT", raising=False)
    s = u.summarize_usage(3600, now=1010)
    assert s["calls"] == 6 and s["errors"] == 1 and s["error_rate"] == round(1 / 6, 4)
    assert s["latency_p50_seconds"] == 1.5 and s["prompt_tokens"] == 500 and s["completion_tokens"] == 100
    assert s["estimated_cost_usd"] is None and s["calls_by_model"] == {"m1": 5, "m2": 1}
    monkeypatch.setenv("GEMINI_PRICE_PER_1M_INPUT", "1.0")
    monkeypatch.setenv("GEMINI_PRICE_PER_1M_OUTPUT", "4.0")
    assert u.summarize_usage(3600, now=1010)["estimated_cost_usd"] == round(500 / 1e6 * 1.0 + 100 / 1e6 * 4.0, 6)
    assert u.summarize_usage(3600, now=1000 + 5000)["calls"] == 0  # outside the window
    u.reset_usage()


def test_budget_blocks_calls_over_the_hourly_limit(monkeypatch):
    import llm_usage as u

    u.reset_usage()
    monkeypatch.setenv("LLM_MAX_CALLS_PER_HOUR", "2")
    u.check_budget()
    u.record_llm_call("diagnosis", "m", 0.1)
    u.record_llm_call("diagnosis", "m", 0.1)
    with pytest.raises(HTTPException) as e:
        u.check_budget()
    assert e.value.status_code == 429
    u.reset_usage()


def test_tool_selection_call_is_metered_with_tokens(monkeypatch):
    import bandit
    import llm_usage as u
    from remediation.candidates import build_ranked_candidates

    u.reset_usage()
    monkeypatch.setenv("GEMINI_API_KEY", "test-key-not-real")
    monkeypatch.delenv("LLM_MAX_CALLS_PER_HOUR", raising=False)
    cands, _c, _m = build_ranked_candidates({"root_cause": {"component": "cache", "cause": "redis down"}}, {}, policy_mode="runbook")

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps({"candidates": [{"content": {"parts": [{"text": json.dumps({"action_id": "restore_cache_connection"})}]}}], "usageMetadata": {"promptTokenCount": 321, "candidatesTokenCount": 7}}).encode()

    monkeypatch.setattr(bandit, "urlopen", lambda req, timeout=0: Resp())
    assert bandit.select_llm_candidate(cands, {"root_cause": {"component": "cache", "cause": "x"}}) == "restore_cache_connection"
    s = u.summarize_usage()
    assert s["calls"] == 1 and s["prompt_tokens"] == 321 and s["completion_tokens"] == 7
    u.reset_usage()


# ------------------------------------------------------------------------------------------ execution plans
def test_plans_are_dry_run_for_every_changing_command():
    from remediation.execution_plans import build_execution_plan
    from remediation.tools import REMEDIATION_TOOLS

    for aid, tool in REMEDIATION_TOOLS.items():
        plan = build_execution_plan(aid)
        if tool["risk_level"] == "R3":
            assert plan["executable"] is False and plan["commands"] == []
            continue
        assert plan["executable"] and plan["dry_run"] is True
        for cmd in plan["commands"]:
            read_only = " get " in cmd or " logs " in cmd
            assert read_only or cmd.endswith("--dry-run=server"), cmd
            assert cmd.startswith("kubectl -n staging ")


def test_plan_refuses_unlisted_and_malformed_namespaces():
    from remediation.execution_plans import build_execution_plan

    for ns in ("production", "kube-system", "staging; rm -rf /", "Staging", ""):
        plan = build_execution_plan("restart_api_worker", ns)
        assert plan["executable"] is False and plan["commands"] == []
    with pytest.raises(KeyError):
        build_execution_plan("no_such_tool")


def test_http_plan_endpoint(client):
    r = client.get("/api/tools/restart_api_worker/plan")
    assert r.status_code == 200 and r.json()["dry_run"] is True
    assert client.get("/api/tools/drop_and_recreate_public_schema/plan").json()["executable"] is False
    assert client.get("/api/tools/nope/plan").status_code == 404


# ------------------------------------------------------------------------------------------ alert ingestion
ALERT = {"alerts": [{"status": "firing", "labels": {"alertname": "HighErrorRate", "severity": "page", "service": "api"}, "annotations": {"summary": "API 5xx above 5%"}, "fingerprint": "abc123def456"}]}


def _load(client, fault, n=5):
    assert client.put(f"/_test/faults/{fault}").status_code == 200
    for _ in range(n):
        client.get("/api/summary")


def test_alert_opens_incident_and_proposes_but_never_executes(client):
    import psycopg

    _load(client, "cache_unavailable")
    body = json.loads(json.dumps(ALERT))
    body["alerts"][0]["fingerprint"] = f"fp{int(time.time() * 1000)}"
    r = client.post("/api/alerts/alertmanager", json=body)
    assert r.status_code == 202, r.text
    item = r.json()["results"][0]
    assert item["action"] == "incident_opened" and item["status"] == "awaiting_human_approval"
    assert item["risk_level"] in {"R1", "R2"} and item["execution_plan"]["dry_run"] is True
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        status = c.execute("SELECT execution_status FROM remediation_runs WHERE remediation_id = %s", (item["remediation_id"],)).fetchone()[0]
    assert status == "awaiting_execution"  # a human must still approve


def test_alert_is_deduplicated_then_resolved(client):
    body = json.loads(json.dumps(ALERT))
    body["alerts"][0]["fingerprint"] = f"dup{int(time.time() * 1000)}"
    _load(client, "api_error_spike")
    assert client.post("/api/alerts/alertmanager", json=body).json()["results"][0]["action"] == "incident_opened"
    assert client.post("/api/alerts/alertmanager", json=body).json()["results"][0]["action"] == "duplicate_ignored"
    body["alerts"][0]["status"] = "resolved"
    assert client.post("/api/alerts/alertmanager", json=body).json()["results"][0]["action"] == "resolved"


def test_alert_endpoint_limits_and_roles(client):
    import httpx

    assert client.post("/api/alerts/alertmanager", json={"alerts": ALERT["alerts"] * 21}).status_code == 422
    assert client.post("/api/alerts/alertmanager", json={"alerts": []}).status_code == 422
    login = httpx.post(f"{client.base_url}/api/auth/login", json={"username": "viewer", "password": "viewer-local-only"}).json()
    r = httpx.post(f"{client.base_url}/api/alerts/alertmanager", json=ALERT, headers={"Authorization": f"Bearer {login['access_token']}"})
    assert r.status_code == 403


# ------------------------------------------------------------------------------------------ SSE + chaos + LLM endpoint
def test_sse_stream_needs_auth_and_emits_valid_events(client):
    import httpx

    assert httpx.get(f"{client.base_url}/api/stream/telemetry", timeout=5).status_code == 401
    _load(client, "api_error_spike", n=1)
    with client.stream("GET", "/api/stream/telemetry") as r:
        assert r.status_code == 200
        first = next(line for line in r.iter_lines() if line.startswith("data:"))
    event = json.loads(first[5:])
    assert "api_error_spike" in event["active_faults"] and event["healthy"] is False
    assert {"api_p95_latency_seconds", "recent_log_count", "latest_log"} <= set(event)


def test_real_pg_chaos_really_slows_the_summary_endpoint(client):
    def timed():
        t = time.perf_counter()
        assert client.get("/api/summary").status_code == 200
        return time.perf_counter() - t

    baseline = timed()
    assert client.post("/_test/chaos/pg_slow_query", params={"seconds": 1.2}).json()["active"] is True
    try:
        slowed = timed()
    finally:
        client.delete("/_test/chaos/pg_slow_query")
    assert slowed >= 1.1 and slowed > baseline + 0.8
    assert timed() < 1.0  # cleared


def test_real_redis_pause_is_a_real_protocol_command(client):
    out = client.post("/_test/chaos/redis_pause", params={"duration_ms": 200}).json()
    assert out["applied"] is True and out["duration_ms"] == 200


def test_llm_usage_endpoint_reports_the_window(client):
    r = client.get("/api/llm/usage")
    assert r.status_code == 200 and {"calls", "latency_p95_seconds", "estimated_cost_usd", "cost_note"} <= set(r.json())


def test_restart_tools_cost_real_measured_downtime(client):
    """The heavier tool must really cost MTTR (a real Redis pause plus the restart wait), or drift adaptation is free."""
    from remediation.tools import REMEDIATION_TOOLS

    assert REMEDIATION_TOOLS["restart_cache_service"]["collateral_downtime_ms"] >= 1000

    def run(action):
        client.put("/_test/faults/cache_unavailable")
        for _ in range(4):
            client.get("/api/summary")
        rid = client.post("/api/remediation/propose", json={"policy_mode": "runbook", "use_live_llm": False}).json()["remediation_id"]
        out = client.post("/api/remediation/execute", json={"remediation_id": rid, "action_id": action, "approve_human_gate": True}).json()
        assert out["outcome_status"] == "success", out
        return out["actual_mttr_seconds"]

    restore, restart = run("restore_cache_connection"), run("restart_cache_service")
    assert restart >= restore + 1.2, (restore, restart)
