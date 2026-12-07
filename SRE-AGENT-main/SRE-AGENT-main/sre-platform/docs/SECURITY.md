# Security model

This is a local research platform, not a hardened product. This page states what is protected, how, and what a real deployment would still have to add.

## Authentication and roles

* `POST /api/auth/login` takes a username and password and returns a signed session token (HMAC-SHA256, 8 hour expiry, `SESSION_TTL_SECONDS`). The web console keeps it in `sessionStorage` and shows a login form when there is none or it has expired. No secret is stored in the HTML any more.
* Roles: **viewer** (read everything), **operator** (also propose and execute remediations), **admin** (also inject faults, run training and benchmark suites, chaos endpoints). A higher role includes the lower ones. The role needed is decided centrally in `api/auth.py` (`required_role`): `GET` needs viewer, other methods need operator, and the paths `/_test/`, `/api/chaos`, `/api/evaluation/run-` need admin.
* The **audit trail names the authenticated user.** Executing a remediation records the session user as the actor; a client-supplied `actor` field is ignored for sessions. Only the service token (used by scripts and by the service's own recovery probes) may label itself.
* Login attempts are rate limited per username and per client address (8 failures per minute, then HTTP 429).
* `/health` and `/metrics` stay public so the orchestrator and Prometheus work. Everything else needs a session or the service token.

### Local development accounts

If `SRE_USERS` is not set the service starts with these accounts and logs a warning:

| user | password | role |
| :--- | :--- | :--- |
| `admin` | `admin-local-only` | admin |
| `operator` | `operator-local-only` | operator |
| `viewer` | `viewer-local-only` | viewer |

Outside local development set `SRE_USERS="name:password:role,..."` and `SESSION_SECRET` (a random string; without it sessions end whenever the API restarts). `DEMO_API_TOKEN` is the service token for scripts and the verifier's self-probes; it grants admin, so treat it as a secret.

## Remediation safety (unchanged and tested)

* Tools are classed R0-R3. R3 (destructive) is blocked outright; R1/R2 execute only with explicit human approval; every tool is confined to the `staging-local-sandbox` namespace.
* A remediation executes at most once (atomic claim in Postgres) and success is decided by 20 real HTTP probes, not by the tool's own return value.
* `remediation/execution_plans.py` describes the equivalent Kubernetes commands, always `--dry-run=server`, restricted to `K8S_ALLOWED_NAMESPACES` (default `staging,staging-local-sandbox`), and refuses R3. It never runs them.

## LLM safety

Gemini output is validated against `schemas/diagnosis.schema.json`, evidence references that do not exist are stripped, tool selections are checked against the safety-gated allow-list, and `LLM_MAX_CALLS_PER_HOUR` bounds spend (calls over budget fall back to the rule analyzer for diagnosis and are refused for tool selection).

## What a real deployment would still need

TLS in front of the API, secrets from a vault rather than environment files, SSO instead of local accounts, per-tenant isolation, a real executor with its own credentials and audit, network policy around the sandbox, and a review of the CORS allow-list. None of that exists here, and the tests do not claim otherwise.
