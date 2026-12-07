"""Session authentication and role-based access control (stdlib only).

Replaces the single shared token that used to be hard-coded in the web UI.

* `POST /api/auth/login` exchanges a username and password for a signed, expiring session token.
* Roles: `viewer` (read), `operator` (propose and execute remediations), `admin` (inject faults, run training and
  benchmark suites, chaos). A higher role includes every lower one.
* Every protected route depends on `build_auth_dependency(...)`. It accepts a session token
  (`Authorization: Bearer ...`) or, for scripts and the service's own recovery probes, the service token
  (`X-Demo-Token`, treated as admin). The authenticated username becomes the `actor` in the audit log.
* Tokens are `base64url(payload).base64url(HMAC-SHA256(secret, payload))`; passwords are compared as PBKDF2 hashes in
  constant time. The login endpoint is rate limited per username and per client address.

Local defaults exist so that `docker compose up` works with no configuration. They are NOT production credentials:
set `SRE_USERS` and `SESSION_SECRET` for anything else (the API logs a warning while defaults are in use).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
import time
from collections import defaultdict, deque
from typing import Any, Callable

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

log = logging.getLogger("sre.auth")

ROLE_RANK = {"viewer": 1, "operator": 2, "admin": 3}
SESSION_TTL_SECONDS = int(os.environ.get("SESSION_TTL_SECONDS", "28800"))
LOGIN_WINDOW_SECONDS = 60
LOGIN_MAX_ATTEMPTS = 8
DEFAULT_USERS = "admin:admin-local-only:admin,operator:operator-local-only:operator,viewer:viewer-local-only:viewer"
_PBKDF2_ROUNDS = 120_000
_PBKDF2_SALT = b"sre-agent-session-auth"

# Paths that need `admin` regardless of method: fault injection, chaos, training and benchmark suites.
ADMIN_PATH_PREFIXES = ("/_test/", "/api/chaos", "/api/evaluation/run-", "/api/v1/evaluation/run-")
# Everything below is readable without a token: liveness and metrics for the orchestrator and Prometheus.
PUBLIC_PATHS = {"/health", "/metrics", "/api/auth/login"}


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _hash_password(password: str) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), _PBKDF2_SALT, _PBKDF2_ROUNDS)


def parse_users(spec: str) -> dict[str, dict[str, Any]]:
    """`name:password:role,name:password:role` -> {name: {hash, role}}. Invalid entries are rejected loudly."""
    users: dict[str, dict[str, Any]] = {}
    for item in [s.strip() for s in spec.split(",") if s.strip()]:
        parts = item.split(":")
        if len(parts) != 3 or parts[2] not in ROLE_RANK or not parts[0] or not parts[1]:
            raise ValueError(f"SRE_USERS entry must look like name:password:role (role one of {sorted(ROLE_RANK)})")
        users[parts[0]] = {"hash": _hash_password(parts[1]), "role": parts[2]}
    return users


class AuthManager:
    def __init__(self, service_token: str, users_spec: str | None = None, secret: str | None = None) -> None:
        self.service_token = service_token
        self.using_default_users = not (users_spec or os.environ.get("SRE_USERS"))
        self.users = parse_users(users_spec or os.environ.get("SRE_USERS") or DEFAULT_USERS)
        configured = secret or os.environ.get("SESSION_SECRET")
        self.secret = (configured or secrets.token_hex(32)).encode("utf-8")
        self.using_random_secret = not configured
        self._attempts: dict[str, deque[float]] = defaultdict(deque)
        if self.using_default_users:
            log.warning("Using built-in local credentials; set SRE_USERS and SESSION_SECRET outside local development.")

    # ---- tokens -----------------------------------------------------------------------------------------
    def issue_token(self, username: str, role: str, ttl: int | None = None, now: float | None = None) -> str:
        payload = json.dumps({"sub": username, "role": role, "exp": int((now or time.time()) + (ttl or SESSION_TTL_SECONDS))}, separators=(",", ":")).encode()
        signature = hmac.new(self.secret, payload, hashlib.sha256).digest()
        return f"{_b64(payload)}.{_b64(signature)}"

    def verify_token(self, token: str, now: float | None = None) -> dict[str, Any] | None:
        try:
            body, signature = token.split(".", 1)
            payload = _unb64(body)
            expected = hmac.new(self.secret, payload, hashlib.sha256).digest()
            if not hmac.compare_digest(expected, _unb64(signature)):
                return None
            claims = json.loads(payload)
        except (ValueError, TypeError, json.JSONDecodeError):
            return None
        if claims.get("role") not in ROLE_RANK or int(claims.get("exp", 0)) < (now or time.time()):
            return None
        return claims

    # ---- login ------------------------------------------------------------------------------------------
    def _rate_limited(self, key: str, now: float) -> bool:
        window = self._attempts[key]
        while window and now - window[0] > LOGIN_WINDOW_SECONDS:
            window.popleft()
        return len(window) >= LOGIN_MAX_ATTEMPTS

    def login(self, username: str, password: str, client: str = "unknown", now: float | None = None) -> dict[str, Any]:
        moment = now or time.time()
        keys = (f"user:{username}", f"ip:{client}")
        if any(self._rate_limited(k, moment) for k in keys):
            raise HTTPException(status_code=429, detail="Too many login attempts; wait a minute and try again")
        user = self.users.get(username)
        candidate = _hash_password(password)
        ok = bool(user) and hmac.compare_digest(candidate, user["hash"] if user else b"")
        if not ok:
            for k in keys:
                self._attempts[k].append(moment)
            raise HTTPException(status_code=401, detail="Invalid username or password")
        assert user is not None
        return {"access_token": self.issue_token(username, user["role"], now=moment), "token_type": "bearer", "role": user["role"], "expires_in": SESSION_TTL_SECONDS}

    # ---- request authorisation -------------------------------------------------------------------------
    @staticmethod
    def required_role(method: str, path: str) -> str:
        if any(path.startswith(prefix) for prefix in ADMIN_PATH_PREFIXES):
            return "admin"
        return "viewer" if method in {"GET", "HEAD", "OPTIONS"} else "operator"

    def authorize(self, method: str, path: str, x_demo_token: str = "", authorization: str = "", access_token: str = "") -> dict[str, str]:
        if x_demo_token and hmac.compare_digest(x_demo_token.encode(), self.service_token.encode()):
            return {"user": "service-token", "role": "admin"}
        bearer = authorization[7:].strip() if authorization.lower().startswith("bearer ") else access_token
        claims = self.verify_token(bearer) if bearer else None
        if not claims:
            raise HTTPException(status_code=401, detail="Authentication required (log in at /api/auth/login)", headers={"WWW-Authenticate": "Bearer"})
        needed = self.required_role(method, path)
        if ROLE_RANK[claims["role"]] < ROLE_RANK[needed]:
            raise HTTPException(status_code=403, detail=f"Role '{claims['role']}' may not {method} {path}; '{needed}' is required")
        return {"user": claims["sub"], "role": claims["role"]}


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


_MANAGER: AuthManager | None = None


def get_manager(service_token: str | None = None) -> AuthManager:
    global _MANAGER
    if _MANAGER is None:
        _MANAGER = AuthManager(service_token or os.environ.get("DEMO_API_TOKEN", "local-dev-token"))
    return _MANAGER


def reset_manager() -> None:
    """For tests."""
    global _MANAGER
    _MANAGER = None


def build_auth_dependency(service_token: str) -> Callable[..., str]:
    """FastAPI dependency returning the authenticated username (the `actor` for audit logs)."""
    manager = get_manager(service_token)

    def verify_demo_token(
        request: Request,
        x_demo_token: str = Header(default=""),
        authorization: str = Header(default=""),
    ) -> str:
        who = manager.authorize(request.method, request.url.path, x_demo_token, authorization, request.query_params.get("access_token", ""))
        request.state.role = who["role"]
        return who["user"]

    return verify_demo_token


def install_auth_routes(app: FastAPI, service_token: str) -> None:
    manager = get_manager(service_token)
    dependency = build_auth_dependency(service_token)

    @app.post("/api/auth/login", tags=["Authentication"])
    def login(body: LoginRequest, request: Request):
        client = request.client.host if request.client else "unknown"
        return manager.login(body.username, body.password, client)

    @app.get("/api/auth/me", tags=["Authentication"])
    def whoami(request: Request, user: str = dependency_dep(dependency)):
        return {"user": user, "role": getattr(request.state, "role", "viewer")}


def dependency_dep(dependency: Callable[..., str]):
    from fastapi import Depends

    return Depends(dependency)
