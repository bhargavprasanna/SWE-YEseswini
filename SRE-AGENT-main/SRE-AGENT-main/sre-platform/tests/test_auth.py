"""Session authentication and role-based access control.

Pure-logic tests need no services; the HTTP tests need Postgres + Redis (skipped without them)."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))

from fastapi import HTTPException

from auth import AuthManager, parse_users


def manager(**kw):
    return AuthManager("svc-token", users_spec="a:pw-a:admin,o:pw-o:operator,v:pw-v:viewer", secret="s3cret", **kw)


def test_token_roundtrip_and_claims():
    m = manager()
    claims = m.verify_token(m.issue_token("o", "operator"))
    assert claims and claims["sub"] == "o" and claims["role"] == "operator"


def test_tampered_or_foreign_tokens_are_rejected():
    m = manager()
    token = m.issue_token("v", "viewer")
    body, sig = token.split(".")
    forged_body = m.issue_token("v", "admin").split(".")[0]
    assert m.verify_token(f"{forged_body}.{sig}") is None
    assert m.verify_token(token + "x") is None
    assert m.verify_token("not-a-token") is None
    other = AuthManager("svc", users_spec="a:b:admin", secret="different")
    assert other.verify_token(token) is None


def test_expired_token_is_rejected():
    m = manager()
    token = m.issue_token("a", "admin", ttl=10, now=1_000_000)
    assert m.verify_token(token, now=1_000_005) is not None
    assert m.verify_token(token, now=1_000_011) is None


def test_role_matrix_by_method_and_path():
    r = AuthManager.required_role
    assert r("GET", "/api/telemetry") == "viewer"
    assert r("POST", "/api/remediation/execute") == "operator"
    assert r("PUT", "/_test/faults/api_latency") == "admin"
    assert r("POST", "/api/evaluation/run-hard-suite") == "admin"
    assert r("GET", "/api/chaos/status") == "admin"


def test_authorize_enforces_hierarchy():
    m = manager()
    viewer, operator, admin = (m.issue_token(*x) for x in (("v", "viewer"), ("o", "operator"), ("a", "admin")))
    assert m.authorize("GET", "/api/telemetry", authorization=f"Bearer {viewer}")["role"] == "viewer"
    with pytest.raises(HTTPException) as e:
        m.authorize("POST", "/api/remediation/execute", authorization=f"Bearer {viewer}")
    assert e.value.status_code == 403
    assert m.authorize("POST", "/api/remediation/execute", authorization=f"Bearer {operator}")["user"] == "o"
    with pytest.raises(HTTPException) as e:
        m.authorize("PUT", "/_test/faults/x", authorization=f"Bearer {operator}")
    assert e.value.status_code == 403
    assert m.authorize("PUT", "/_test/faults/x", authorization=f"Bearer {admin}")["role"] == "admin"


def test_service_token_is_admin_and_wrong_token_is_401():
    m = manager()
    assert m.authorize("PUT", "/_test/faults/x", x_demo_token="svc-token") == {"user": "service-token", "role": "admin"}
    with pytest.raises(HTTPException) as e:
        m.authorize("GET", "/api/telemetry", x_demo_token="nope")
    assert e.value.status_code == 401


def test_login_success_wrong_password_and_unknown_user():
    m = manager()
    out = m.login("o", "pw-o")
    assert out["role"] == "operator" and out["access_token"]
    for bad in (("o", "wrong"), ("ghost", "pw-o")):
        with pytest.raises(HTTPException) as e:
            m.login(*bad)
        assert e.value.status_code == 401


def test_login_is_rate_limited_per_user_and_per_address():
    m = manager()
    for _ in range(8):
        with pytest.raises(HTTPException):
            m.login("o", "bad", client="1.2.3.4", now=1000.0)
    with pytest.raises(HTTPException) as e:
        m.login("o", "pw-o", client="1.2.3.4", now=1001.0)  # even the right password is refused while limited
    assert e.value.status_code == 429
    assert m.login("o", "pw-o", client="1.2.3.4", now=1100.0)["role"] == "operator"  # window passed


def test_parse_users_rejects_bad_specs():
    for spec in ("a:b", "a:b:root", ":b:admin", "a::admin"):
        with pytest.raises(ValueError):
            parse_users(spec)


# ------------------------------------------------------------------------------ over HTTP (needs services)
def _login(client, user, password):
    import httpx

    r = httpx.post(f"{client.base_url}/api/auth/login", json={"username": user, "password": password}, timeout=10)
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['access_token']}"}


def _bare(client, method, path, headers=None, **kw):
    import httpx

    return httpx.request(method, f"{client.base_url}{path}", headers=headers or {}, timeout=60, **kw)


def test_http_requires_a_session_or_service_token(client):
    assert _bare(client, "GET", "/api/telemetry").status_code == 401
    assert _bare(client, "GET", "/api/telemetry", {"X-Demo-Token": "wrong"}).status_code == 401
    assert _bare(client, "GET", "/health").status_code in {200, 503}  # liveness stays public
    assert _bare(client, "GET", "/metrics").status_code == 200
    assert client.get("/api/telemetry").status_code == 200  # service token still works for scripts


def test_http_roles_are_enforced(client):
    viewer = _login(client, "viewer", "viewer-local-only")
    operator = _login(client, "operator", "operator-local-only")
    admin = _login(client, "admin", "admin-local-only")
    assert _bare(client, "GET", "/api/telemetry", viewer).status_code == 200
    assert _bare(client, "GET", "/api/auth/me", viewer).json() == {"user": "viewer", "role": "viewer"}
    assert _bare(client, "POST", "/api/remediation/propose", viewer, json={}).status_code == 403
    assert _bare(client, "PUT", "/_test/faults/api_latency", operator).status_code == 403
    assert _bare(client, "PUT", "/_test/faults/api_latency", admin).status_code == 200
    assert _bare(client, "DELETE", "/_test/faults/api_latency", admin).status_code == 200


def test_http_wrong_password_is_401(client):
    r = _bare(client, "POST", "/api/auth/login", json={"username": "admin", "password": "nope-nope"})
    assert r.status_code == 401


def test_audit_trail_names_the_authenticated_user_not_a_client_supplied_label(client):
    import psycopg

    admin = _login(client, "admin", "admin-local-only")
    operator = _login(client, "operator", "operator-local-only")
    assert _bare(client, "PUT", "/_test/faults/api_error_spike", admin).status_code == 200
    for _ in range(4):
        client.get("/api/summary")
    prop = _bare(client, "POST", "/api/remediation/propose", operator, json={"policy_mode": "runbook", "use_live_llm": False}).json()
    rid = prop["remediation_id"]
    out = _bare(client, "POST", "/api/remediation/execute", operator, json={"remediation_id": rid, "approve_human_gate": True, "actor": "mallory"})
    assert out.status_code == 200, out.text
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        actors = {r[0] for r in c.execute("SELECT actor FROM audit_logs WHERE remediation_id = %s", (rid,)).fetchall()}
    assert "mallory" not in actors
    assert "operator" in actors
