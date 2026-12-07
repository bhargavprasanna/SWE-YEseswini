## UI refresh (visual only)
- New console look: aurora background, glass cards, sliding sidebar pill, staggered tab entrance, cursor spotlight on cards, count-up KPI numbers, ripple buttons, animated pipeline / probe strip / fault toggles / toasts, restyled login form. Motion is transform/opacity only and is disabled under `prefers-reduced-motion`.
- Decoration lives in `sre-platform/frontend/ui-fx.js` (no data or API logic); styles are in `index.html`.
- Two display fixes: the "RECOMMENDED" badge and "Proposed ..." toast now read the API's `recommended_action`; ML precision/recall/ECE show "—" instead of `NaN`/`undefined` before training.
- No backend, scoring, benchmark or API behavior changed.

# Changelog

## v12.0 - Live hard benchmark, real fixes for every claim, and operational features
This release removes every gap between what the documentation claimed and what the code did, and adds the pieces a reviewer would expect from something that wants to be a product.

**Honesty fixes (each was a claim without code behind it)**
- The "hard suite" was a Python simulation: scenario features were hand-written and success was a registry lookup, so no fault was injected and no verifier ran. It is now live: faults are injected into the running API, policies act through the same safety gate, and success is decided by the real 20-probe verifier (`api/remediation/hard_suite.py`).
- `degraded_after_run` in the tool registry was never read. The drift switch point now comes from it (`drift_switch_point`), and the verifier and oracle both read `effective_clears_faults`.
- `api_worker_hang` existed only inside the simulation. It is now a real fault handler in the API (504 timeouts, evidence id `log-worker-hang`), with a diagnosis rule, a feature, a context key and the tool `restart_api_worker` that clears it.
- `apply_active_pg_chaos_if_enabled` was never called, so the "real" Postgres chaos slowed nothing. It now runs inside the `/api/summary` database read, and a test asserts that latency really rises and falls back.
- The noise seed used Python's `hash()`, which changes between runs. Noise is now seeded with `zlib.crc32` over (scenario, repetition, attempt) and is identical for every policy on the same incident.
- Retries forced a switch of tool, which hid the difference between a stuck policy and a learning one. A policy may now repeat a failed tool (`retry_mode=allow_repeat`, the default); `no_repeat` remains as an ablation and `repeated_failed_action` is recorded.
- Committed results and the README tables were from an older benchmark. They are archived in `results/archive_previous_run/` with an explanation, and every table in the README is now produced by `scripts/update_readme_from_results.py` from the files of the latest run.
- The React `frontend-app` was a 150-line stub outside docker-compose and has been removed.
- `GET /api/stream/telemetry` (server-sent events) crashed on every request (it sliced a deque and called `.items()` on a set). Fixed and tested.
- The audit trail recorded a client-supplied `actor` string. It now records the authenticated user.
- The integration test `test_unreachable_service_gives_inconclusive_not_invented_result` patched the wrong module and failed whenever Postgres was available; fixed.
- `restart_cache_service` and `restart_api_worker` now carry real collateral downtime (a real Redis `CLIENT PAUSE` for the cache), so the heavier tool costs measurable MTTR and drift adaptation is a real trade-off.

**Benchmark (see README, Part 2)**: live drift, two attempts, noisy and misleading evidence, two-action faults, a novel fix, 12 scenarios in 5 families, new live baselines `runbook_escalating`, `ml_ranker_retrained` and `ucb_bandit_discounted`; separate route `POST /api/evaluation/run-hard-suite` with progress at `GET /api/evaluation/hard-suite-progress`; `scripts/analyze_hard_benchmark.py`.

**Operational features**
- Session login and roles (`api/auth.py`): signed expiring tokens, viewer / operator / admin, rate-limited login, no secret in the HTML (`frontend/auth.js`).
- Alert ingestion (`api/alerts.py`): Alertmanager webhook -> incident -> diagnosis -> proposal awaiting approval; de-duplicated; never executes.
- Notifications (`api/notify.py`): Slack-compatible webhook, non-blocking, failure-safe.
- LLM metering (`api/llm_usage.py`, `GET /api/llm/usage`): latency percentiles, tokens, errors, optional cost, and an hourly call budget.
- Dry-run Kubernetes plans (`remediation/execution_plans.py`, `GET /api/tools/{action_id}/plan`): `--dry-run=server`, namespace allow-list, R3 refused, never executed.
- `docs/SECURITY.md` and `docs/INTEGRATIONS.md`.

**Structure and quality**
- Modules, folders, routes and policy ids are named after what they do, not after a course week. Module `week2/3/4_5/6_7` shims are gone (`telemetry`, `diagnosis/`, `remediation/`, `bandit`), the app folder is `sre-platform/`, the guides in `docs/` are numbered by topic. Policy ids: `naive_cheapest`, `ml_ranker`, `ucb_bandit`, `llm_selector` (older entries below use these names too). Routes: `/api/evaluation/run-training-suite`, `run-benchmark-suite`, `run-hard-suite`.
- CI now runs the full ruff pyflakes rule set and mypy on the new and the core modules (all clean), plus the whole test suite against Postgres and Redis with skips treated as failures.


## v11.0 — Production Naming, Modular Diagnosis, Real Infra Chaos, SSE Streaming, React+TS Frontend & CI Linting
- **Domain-named modules & modular `diagnosis/`:** Renamed core modules to `telemetry.py`, `diagnosis/` (`loki.py`, `analyzer.py`, `features.py`, `routes.py`), and `bandit.py` (with thin backward-compatible shims), and renamed Grafana dashboards to `observability.json` and `diagnosis-logs.json`.
- **Real infrastructure chaos (`api/remediation/chaos.py`):** Added real PostgreSQL `SELECT pg_sleep(...)` slow-query injection (`/_test/chaos/pg_slow_query`) and real Redis protocol `CLIENT PAUSE` (`/_test/chaos/redis_pause`) alongside safe reversible local switches.
- **Real-time SSE streaming & React+TypeScript console:** Added `GET /api/stream/telemetry` (Server-Sent Events) wired live into `frontend/index.html`, plus a componentized React + TypeScript + Vite + Vitest frontend (`frontend-app/`) with multi-stage Dockerfile and UI contract tests (`tests/test_architecture.py`).
- **Static analysis in CI & Gemini SDK fix:** Added `ruff` and `mypy` to `.github/workflows/ci.yml` and `requirements-dev.txt`, caught `google.genai.errors.APIError` in `diagnosis/analyzer.py`, and fixed frontend `ml_model`/`recent_remediations` field bindings.

## v10.0 — Hard Benchmark Suite (Live Drift, 2-Attempt Retry, Noisy Logs, 2-Action Compounds, Novel Fault & Sage-Forest UI)
- **Live drift (`degraded_after_run: 8`):** Added `restart_cache_service` (`R2`) and `degraded_after_run: 8` on `restore_cache_connection`. Post-drift, `restore_cache_connection` fails verification on `cache_unavailable` and only `restart_cache_service` clears it.
- **Up to 2 non-repeating attempts per incident:** `api/remediation/hard_suite.py` lets every policy retry once without repeating a failed tool, reporting 1st-attempt success, within-2-attempt success, total MTTR (including failed attempt 1), and risk-weighted cost (`R0=0.25`, `R1=1.0`, `R2=2.0`).
- **Deterministic noisy & misleading logs (`api/remediation/noise.py`):** 30% seeded log dropout + cross-fault decoy evidence line, identical across all policies for fair paired comparison.
- **True 2-action compound faults & novel held-out fault:** Expanded to 12 scenarios including `compound_cache_and_api_500`, `compound_db_and_api_latency` (both require 2 sequential fixes), and `api_worker_hang` (`restart_api_worker` never appears in Week 5 training).
- **Live fair baselines & bug fixes:** Added `escalating_runbook` (switches to working fallback after 5 consecutive failures), `retrained_ml`, and `discounted_ucb`; fixed `oracle` to handle all fault classes + drift; fixed `test_unreachable_service_gives_inconclusive_not_invented_result` monkeypatch target.
- **Sage & Forest UI + Upgraded Grafana:** Redesigned `frontend/index.html` (4-tab console, Web Audio micro-sounds, 20-probe recovery strip, SVG calibration plot) and `grafana/dashboards/sre-agent-week2.json`.
- **Analysis & runner:** Added `scripts/analyze_hard_benchmark.py`, `make bench-hard`, `POST /api/evaluation/run-hard-suite`, and updated `scripts/run_final_submission.ps1`.

## v8.0 — Modularization, Interaction ML, Regime-Drift UCB & Synthetic Multi-Stack Log Parser
- **Dropped `action_matches_observed_evidence` shortcut:** Week 5 ML (`api/remediation/predictor.py`) now trains on raw telemetry, generic tool catalog metadata (`target_component`, risk tier), 6 action one-hots (including `flush_cache_hot_keys`), and 30 pairwise `log_signal x action` interactions. Achieves strong k-fold and leave-one-scenario-out generalization without any hand-coded evidence-to-tool answer map.
- **Discounted UCB1 for non-stationary drift:** Added exponential discounting (`discount_gamma`) and `simulate_regime_drift()` in `api/week6_7.py` + `scripts/ucb_recovery_demo.py`, comparing Discounted UCB1 against fair adaptive baselines (human runbook escalation after 5 failures and periodic ML retraining every 8 runs) when production fault behavior shifts.
- **Synthetic multi-stack noisy log parser:** Added `api/remediation/log_replay.py`, `api/remediation/data/synthetic_multistack_logs.jsonl` (realistic synthetic Nginx/PostgreSQL/Redis bursts with 62.5% background HTTP 200 noise), `scripts/evaluate_log_replay.py`, and `POST /api/diagnosis/replay-synthetic-logs`.
- **Modularized `api/week4_5.py`:** Split the 1,940-line monolith into `api/remediation/` (`tools.py`, `predictor.py`, `candidates.py`, `verifier.py`, `benchmark.py`, `log_replay.py`, `routes.py`) with a thin backward-compatible `api/week4_5.py` facade.
- **Exception hygiene & offline test coverage:** Replaced all 14 broad `except Exception:` blocks across `api/` with specific exception tuples and added `tests/test_ml_and_remediation.py` (raising total suite to 42 tests: 30 offline unit + 12 Postgres/Redis integration).
- **Turnkey Gemini benchmark export:** Updated `Makefile` `bench-llm` (`RUNS_LLM=4`) to automatically export `results/benchmark_llm.csv` (with `llm_model` populated) and `results/analysis_llm.json`.

## v6.0 — Randomized Faults, Isolated UCB History, Strong Baselines & Live Gemini Retries
- Added `runbook`, `random_safe`, and `oracle` baselines alongside `naive_cheapest`, `ml_ranker`, `ucb_bandit`, and `llm_selector`.
- Isolated UCB experience lookup strictly to `policy_mode = 'ucb_bandit'` (removing cross-policy history leakage).
- Added Holm-adjusted McNemar tests, Newcombe paired difference CIs, and Wilcoxon rank-biserial effect sizes in `scripts/analyze_benchmark.py`.
- Added retry with exponential backoff, `GEMINI_FALLBACK_MODELS` rotation, and `llm_model` CSV logging in `api/week6_7.py`.
- Committed 576-run deterministic benchmark dataset (`results/benchmark_runs.csv`).

## v1.0–v5.0 — Progressive Weeks 1–5 Foundation
- Sample FastAPI + PostgreSQL + Redis + Nginx + Prometheus + Loki + Grafana Docker stack.
- Structured evidence-grounded diagnosis, R0–R3 safety gate, 20-probe paced HTTP recovery verification, atomic execute-once remediation, and pickle-free Postgres JSON model persistence.
