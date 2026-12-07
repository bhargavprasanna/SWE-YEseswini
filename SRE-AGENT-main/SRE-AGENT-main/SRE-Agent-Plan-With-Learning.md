# 8-Week Master Plan — Build + Learning Combined
### Outcome-Calibrated Autonomous AI SRE Agent

**Team:** M1 Infra · M2 AI Agent · M3 ML/Prediction · M4 Backend · M5 Evaluation/UI

**Golden rule:** every Friday, a live demo — even ugly. If a row isn't demoable by Friday, it's not done.

---

## WEEK 0 (before Day 1, if there's any lead time)
**All 5 members**, 2-3 hr shared session: walk through the full data schema together — incident → diagnosis → candidate actions → predictions → chosen action → actual outcome → experience record. Write it down in a shared doc.
Also learn: Git branching (`main`/`develop`/`feature/*`) and PR workflow as a group — 30 min walkthrough, everyone should be equally comfortable.

---

## WEEK 1 — Infrastructure Foundation

| Member | Build this week | Learn this week |
|---|---|---|
| M1 | Sample microservice app (Frontend → API → DB → Cache) in Docker Compose or local K8s | Docker fundamentals (if not solid already); Kubernetes core objects — Pods, Deployments, Services, ConfigMaps; basic `kubectl` |
| M2 | Diagnosis JSON schema drafted; prompts tested against mock telemetry | LLM tool-calling/function-calling API basics; how to force structured JSON output from a prompt |
| M3 | Experience-record schema finalized; pick baseline model (logistic regression) | Supervised learning fundamentals — classification vs regression; scikit-learn basics (fit, train/test split, precision/recall/AUC) |
| M4 | FastAPI skeleton + Postgres schema; auth stub | FastAPI routing + Pydantic models; SQL/Postgres schema design basics |
| M5 | Dashboard shell with placeholder charts | Basic React/Next.js data fetching; a charting library (Recharts or Chart.js) |

**Friday checkpoint:** App runs in containers.

---

## WEEK 2 — Observability + Failure Injection

| Member | Build this week | Learn this week |
|---|---|---|
| M1 | Prometheus + Grafana wired up; failure-injection API for 4-5 scenarios | PromQL basics; Grafana dashboard/data-source setup |
| M2 | Diagnosis pipeline switched to M1's real metrics | RAG basics — chunking, embeddings, vector similarity (conceptual, don't over-build yet) |
| M3 | Start logging every injected incident into the schema | Feature engineering for tabular/event data — how to turn "incident + action + state" into a feature vector |
| M4 | Incident CRUD endpoints; experience-memory write path | Designing an auditable write path (who/why/timestamp on every record) |
| M5 | Dashboard pulls live Prometheus data | Reading time-series data into a frontend; designing a readable incident timeline |

**Friday checkpoint:** Trigger a failure → see it as real metrics/graphs → auto-logged to DB.

---

## WEEK 3 — AI Diagnosis

| Member | Build this week | Learn this week |
|---|---|---|
| M1 | Add Loki for logs; basic tracing if ahead of schedule | Loki log querying (LogQL basics); OpenTelemetry/Jaeger only if time allows |
| M2 | Full diagnosis pipeline with evidence citations | How to ground LLM output in retrieved evidence rather than free-associating (prompt patterns for "cite your source") |
| M3 | First feature-extraction pass on real data; define regret metric formula | Calibration concepts — what "70% confidence" should actually mean; intro to Brier score / calibration curves |
| M4 | Wire diagnosis output into incident record end to end | API versioning/contract discipline — since M2 and M3 will both consume this schema soon |
| M5 | Track diagnosis confidence vs actual root cause | Basic statistics for small-sample reporting — why 15-20 data points isn't much |

**Friday checkpoint:** Failure injected → AI produces root cause + confidence + evidence.

---

## WEEK 4 — Agent + Tools (First Complete MVP)

| Member | Build this week | Learn this week |
|---|---|---|
| M1 | Safe sandbox/staging namespace for action execution | Kubernetes namespaces/RBAC basics — enough to isolate a safe execution zone |
| M2 | Tool-calling layer + candidate remediation generation (3-4 candidates) | Multi-tool orchestration patterns — how an agent picks among several available tools per turn |
| M3 | Keep collecting labeled outcomes from real remediation runs | Class-imbalance handling — early data likely skews toward one outcome class |
| M4 | Safety/risk gate + full audit log | Designing approval-gated vs auto-approved code paths (the risk/blast-radius branching logic) |
| M5 | Dashboard shows full loop end to end | Visualizing a multi-stage pipeline (incident→diagnosis→action→verify) as one coherent view, not separate charts |

**Friday checkpoint: ⭐ FIRST COMPLETE MVP.** Detect → Diagnose → Fix → Verify, even with naive action selection. Record this as your "before" baseline.

---

## WEEK 5 — Outcome Prediction Engine

| Member | Build this week | Learn this week |
|---|---|---|
| M1 | Reliable, repeatable re-runs of the same failure scenario | Scripting reproducible failure sequences (idempotent injection calls) |
| M2 | Agent requests predictions from M3's model before executing | How to inject a model's prediction into a prompt/decision step cleanly |
| M3 | Train the real outcome predictor (success prob + MTTR); compute calibration curve | Reading and interpreting your own calibration curve; when to consider XGBoost/Random Forest as an upgrade |
| M4 | Prediction-serving endpoint; store predicted-vs-chosen pairs | Serving a trained model behind an API endpoint (pickling/loading, versioning the model artifact) |
| M5 | Add prediction-accuracy + calibration tracking to dashboard | Visualizing calibration curves and probability distributions, not just point accuracy |

**Friday checkpoint:** Agent shows predicted success probability per candidate action before acting.

---

## WEEK 6 — Experience Memory + Learning Loop + Novelty Elements ⭐⭐⭐

The most important week — core loop and both novelty additions land here.

| Member | Build this week | Learn this week |
|---|---|---|
| M1 | Ensure 2+ repeat occurrences of 2-3 incident types exist | Nothing new to learn — focus on reliability/support for the other members this week |
| M2 | Retrieve past experiences; **swap greedy argmax for explore-exploit selection** (Thompson sampling or UCB) | Contextual bandit basics — explore-exploit tradeoff, Thompson sampling or UCB intuition (this is the one real "new concept" week for M2) |
| M3 | Prediction-error feedback into action weighting; **implement cumulative regret tracking** | Regret as an RL/bandit evaluation concept — how it's computed and why it's a stronger learning signal than raw accuracy |
| M4 | Experience-memory retrieval service (filter by type; embeddings if ahead) | pgvector or a simple vector-search setup, if going beyond basic filtering |
| M5 | Build "before vs after" comparison view: success-rate AND regret-over-time plots | Plotting cumulative/rolling metrics over time (not just snapshot bar charts) |

**Friday checkpoint:** Same incident type occurs twice → second occurrence shows a measurably better decision. **Record this now.**

---

## WEEK 7 — Evaluation, Baselines, Generalization Test (buffer week)

| Member | Build this week | Learn this week |
|---|---|---|
| M1 | Stability pass; 2-3 more scenarios only if ahead | Nothing new — support/debugging role this week |
| M2 | Robustness fixes on prompts/tool-calls | Prompt failure-mode analysis — reviewing transcripts to find where the agent got confused |
| M3 | Run full experiment batch (50-100 incidents); **generalization test** on a held-out incident variant; report honestly | Train/test split discipline for held-out generalization testing; how to argue a negative result honestly instead of hiding it |
| M4 | API hardening, bug fixes | Load/stress-testing basics if time allows |
| M5 | Implement Baseline 1 (rule-based) + Baseline 2 (LLM-only); compile comparison table | Designing a fair baseline (same task, same data access) — the core skill of ML evaluation |
| ALL | — | This week is a buffer: catch up, don't add scope |

**Friday checkpoint:** Full comparison table with real numbers + generalization-test result.

---

## WEEK 8 — Finalization

| Member | Build this week | Learn this week |
|---|---|---|
| ALL | Architecture diagrams, final report, demo video, slide deck | How to present a negative/mixed result credibly — framing "what we'd do differently" as a strength, not a weakness |
| M5 leads | Compile results into research narrative (RQ1-RQ5, regret curve, generalization result) | — |
| ALL | Rehearse live demo twice minimum | — |

**Friday checkpoint:** Full pipeline demoed live or on video; report + deck finalized.

---

## Quick Reference: Learning Load by Member (so nobody over- or under-preps)

- **M1 (Infra):** front-loaded — most learning happens Weeks 1-2 (Docker/K8s/Prometheus/Grafana), then it's mostly execution and support from Week 4 onward.
- **M2 (AI Agent):** steady weekly learning — tool-calling → RAG → evidence-grounding → bandit selection (Week 6 is the one genuinely new concept for this role).
- **M3 (ML/Prediction):** fundamentals up front (Week 1), then continuous — calibration (Wk3), model serving (Wk5), regret (Wk6), generalization testing (Wk7). This role learns the most spread out across the whole project — that's expected.
- **M4 (Backend):** front-loaded — FastAPI/Postgres in Week 1-2, then mostly execution; pgvector in Week 6 if scope requires it.
- **M5 (Eval/UI):** front-loaded on frontend basics (Week 1), then a second learning bump in Week 6-7 around evaluation design and statistics — arguably the most important learning moment for this role, since it directly determines whether your final numbers are credible.
