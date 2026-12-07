# Week 3 — AI Diagnosis, Loki Log Grounding, Calibration & Regret (Basic to Advanced Guide)

## 1. Goal of Week 3

In Week 2, we built Prometheus metric scraping and controlled fault switches (`api_latency`, `database_unavailable`, `cache_unavailable`, `api_error_spike`). However, metrics alone had a critical blind spot:
- When `database_unavailable`, `cache_unavailable`, or `api_error_spike` occurred, Prometheus only saw `prom_api_5xx_per_second` rise. It could not tell *which* component (`database`, `cache`, or `api`) caused the 5xx spike.

**Week 3 solves this and builds the complete AI Diagnosis & Evaluation layer across all 5 team roles:**
1. **M1 (Observability & Logs):** Adds **Grafana Loki** (`http://localhost:3100`) and structured application logs (`application_logs` table + `/api/logs`) with unique `evidence_id` tags (`log-db-conn-error`, `log-cache-conn-error`, `log-api-slow-route`, `log-api-unhandled-500`).
2. **M2 (Evidence-Grounded AI Diagnosis):** Connects **Google Gemini (`gemini-2.5-flash` / `gemini-2.5-pro`)** via `POST /api/diagnose`, feeding it live Prometheus metrics + structured logs while hiding the injected fault name. Enforces `schemas/diagnosis.schema.json` and strips any hallucinated `evidence_refs`.
3. **M3 (Feature Extraction, Calibration & Regret Math):** Extracts a 11-dimensional numerical feature vector from every incident run into `experience_records`, computes the **Brier Score** and **5-bin Calibration Curve**, and tracks **Instant & Cumulative Diagnostic Regret ($R_T$)**.
4. **M4 (End-to-End Incident & Diagnosis Persistence):** Wires `incidents` ↔ `diagnoses` ↔ `experience_records` using shared `run_id` and `diagnosis_id` foreign keys with versioned `/api/v1/...` routes.
5. **M5 (Small-Sample Statistics & Evaluation Dashboard):** Tracks predicted confidence vs. actual ground-truth root cause on the dashboard and computes the **95% Wilson Score Confidence Interval** to show why 15–20 samples carry statistical uncertainty.

---

## 2. Core Concepts Explained (Zero to Advanced)

### A. Loki & LogQL (M1)
- **Basic Idea:** Prometheus stores *numbers over time* (like CPU % or request latency), whereas **Grafana Loki** stores *text log lines over time* indexed by small metadata labels (`{service="sre-agent-api", component="database", level="ERROR"}`).
- **How LogQL Works:** In Grafana (`http://localhost:3000` → Explore → select **Loki**), you query logs using stream selectors:
  - `{service="sre-agent-api"}` — shows all logs from our FastAPI service.
  - `{service="sre-agent-api", level="ERROR"} |= "PostgreSQL"` — filters only error logs containing the word `"PostgreSQL"`.

### B. Evidence-Grounded LLM Diagnosis & Hallucination Prevention (M2)
- **Basic Idea:** If you ask an LLM *"Why is my server returning 503?"*, it might guess *"Your AWS load balancer timed out."* That is a **hallucination** because we aren't even running on AWS.
- **Advanced Mechanism (`validate_and_sanitize_diagnosis` in `api/week3.py`):**
  1. Every piece of telemetry passed to the LLM has a unique `evidence_id` (e.g., `prom-api-p95-latency`, `log-db-conn-error`).
  2. The prompt (`prompts/diagnosis.prompt.md`) and JSON Schema (`schemas/diagnosis.schema.json`) force the LLM to return `evidence_refs: ["prom-api-5xx-rate", "log-db-conn-error"]`.
  3. Before saving the diagnosis, Python computes `valid_ids = {s["evidence_id"] for s in evidence["signals"]}` and checks every ID in `evidence_refs`. Any invented ID is immediately stripped and flagged in `hallucinated_refs_removed`.

### C. Probability Calibration, Brier Score & Expected Calibration Error (M3)
- **Basic Idea:** What does it mean when an AI agent says `"confidence": 0.85` (85% confident)?
  - If the AI claims **85% confidence** on 100 different incidents, it should be **correct on ~85 of those 100 incidents**.
  - If it claims 95% confidence but is only right 50% of the time, the AI is **overconfident** (poorly calibrated).
- **Advanced Math — The Brier Score:**
  For $N$ diagnosis runs, let $p_t \in [0, 1]$ be the AI's stated confidence on run $t$, and let $y_t \in \{0, 1\}$ be whether the diagnosed root cause actually matched the ground-truth injected fault ($1 = 	ext{correct}, 0 = 	ext{wrong}$). The **Brier Score** is the mean squared error of the probabilistic forecast:
  $$\text{Brier Score} = \frac{1}{N} \sum_{t=1}^{N} (p_t - y_t)^2$$
  - **Perfect calibration & accuracy:** $p_t = 1.0$ when $y_t = 1$ gives $\text{BS} = 0.00$.
  - **Random coin-flip guessing ($p_t = 0.5$):** gives $\text{BS} = (0.5)^2 = 0.25$.
  - **Completely wrong & 100% arrogant ($p_t = 1.0, y_t = 0$):** gives $\text{BS} = 1.00$.

### D. Diagnostic & Decision Regret Formula (M3)
- **Basic Idea:** Accuracy only tells you right vs. wrong. **Regret** measures *how much utility you lost* compared to an omniscient Oracle that always knows the true root cause with 100% calibrated certainty.
- **Advanced Math:**
  - Define Oracle utility on incident $t$ as $u^* = 1.0$.
  - Define the agent's realized diagnostic utility as $u_t = y_t - \frac{1}{2}(p_t - y_t)^2$.
  - Then **Instant Regret ($r_t$)** on incident $t$ is:
    $$r_t = u^* - u_t = (1 - y_t) + \frac{1}{2}(p_t - y_t)^2$$
  - **Cumulative Regret ($R_T$)** after $T$ incidents is:
    $$R_T = \sum_{t=1}^{T} r_t$$
  - When $R_T$ grows slowly (sub-linearly, flattening over time), your system is well-calibrated and accurate; when $R_T$ grows steeply (linearly), your agent is repeatedly misdiagnosing or overconfident.

### E. Small-Sample Statistics & The 95% Wilson Confidence Interval (M5)
- **Why 15–20 Data Points Isn't Much:** Suppose you run 16 incidents and the AI gets 14 right ($14/16 = 87.5\%$ accuracy). Can you claim in your research paper that the agent is definitely 87.5% accurate? **No!**
- Using the **95% Wilson Score Confidence Interval** (implemented in `wilson_95_confidence_interval` in `api/week3.py`):
  $$\text{CI}_{95\%} = \frac{\hat{p} + \frac{z^2}{2n} \pm z \sqrt{\frac{\hat{p}(1-\hat{p})}{n} + \frac{z^2}{4n^2}}}{1 + \frac{z^2}{n}}, \quad z = 1.96$$
  At $n = 16, k = 14$, the 95% confidence interval is **[64.0%, 96.5%]**—a massive **32.5 percentage-point** spread! That is why Week 3 M5 teaches small-sample reporting and why Week 7 runs a larger 50–100 incident batch.

---

## 3. How to Run & Demo Week 2 + Week 3

1. Optional: Copy `sre-platform/.env.example` to `sre-platform/.env` and paste your `GEMINI_API_KEY` from Google AI Studio (if left blank, the app automatically uses its built-in deterministic evidence-grounded analyzer so everything still works offline!).
2. Start the stack:
   ```powershell
   cd sre-platform
   docker compose up --build -d
   docker compose ps
   ```
3. Open `http://localhost:8080`:
   - Click **Inject** on any fault (e.g., **Database unavailable**). Notice how it automatically creates an `OPEN` incident with a `run_id` in the **Readable Incident Timeline** and logs a PostgreSQL error in the **Structured Logs** panel.
   - Click **Run AI Diagnosis** in the top-right header. Inspect the **Week 3 AI Diagnosis Card**, confidence bar, cited `evidence_refs`, and extracted `features_json`.
   - Click **Clear** on the fault to mark the incident `RESOLVED` and record recovery duration.
   - Click **Simulate 8-Incident Evaluation Batch** in the top-right header to automatically execute 8 full fault → traffic → diagnosis → clear loops and populate the **5-Bin Calibration Table**, **Brier Score**, **95% Wilson CI**, and **Cumulative Regret ($R_T$)**!
