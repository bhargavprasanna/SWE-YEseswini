# Week 7 — Baselines, Repeated Evaluation, and Generalization

## Goal

Compare action-selection policies on controlled, repeatable local incidents, then report their limits honestly. The dashboard separates Week 4 rule order, Week 5 ML selection, Week 6 UCB experience selection, and Week 7 Gemini action selection. Diagnosis is held constant as the deterministic evidence-grounded analyzer during this action-policy comparison so that differences are mainly in action choice.

## Before the experiment

1. Start Docker Desktop and confirm the Compose services are healthy.
2. Configure the Gemini key in the ignored local `.env` file; the key is sent to Google in a request header and never returned by the API.
3. Run the Week 4–5 suite first to populate verified outcome history and train the Week 5 model.
4. Ensure the local sample stack is healthy and no fault is currently active.

## Run the balanced comparison

The dashboard's Week 6–7 run control runs all four policies across all four current scenarios. Select **4 repeats / scenario** for 64 completed proposals (16 per policy) or **3 repeats / scenario** for 48. Each proposal sends 20 real recovery probes. The Gemini selector makes one action-selection call per LLM-only run. This can take several minutes; use the one-repeat smoke option first.

PowerShell API alternative (use the local token; don't add the key to this command):

```powershell
$headers = @{ "X-Demo-Token" = "local-dev-token" }
$body = @{ runs_per_scenario = 1; include_llm_only = $true } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://localhost:8000/api/evaluation/run-benchmark-suite" -Headers $headers -ContentType "application/json" -Body $body
```

The suite only manipulates the Compose sample app's reversible fault switches and sandbox tools. It explicitly approves R1/R2 for this local automated benchmark. Do not point it at a production service.

## What gets reported

- Per-policy run count, success count, success rate, 95% Wilson interval, and mean MTTR among successful recoveries.
- Per-scenario results so one easy fault cannot hide a weak result on another.
- Estimated Week 6 cumulative pseudo-regret, clearly labeled as an estimate.
- Week 5's strict leave-one-scenario-out metrics, if the predictor has been trained.

Use paired scenario/run counts when comparing policies. Do not call a small difference an improvement unless it repeats and the uncertainty supports it. The LLM-only row is action selection by Gemini over the safe candidate list; it is not permission for Gemini to bypass safety or approval.

## Generalization test

The repository's Week 5 model evaluation already computes strict leave-one-scenario-out metrics across the four current fault types. Treat that as a first held-out **scenario-type** test, and show its per-fold results. It is not yet a claim about an unseen real-world failure: the faults and logs are scripted, and the test does not create a new fifth failure mechanism. For a stronger variant test, add a new repeatable scenario (new evidence shape and recovery check), keep it out of training, then evaluate it separately and report both the result and sample count.

## Honest result statement

The existing review found that scripted scenarios make diagnosis and candidate ranking unusually easy, and the Week 5 ML predictor did not show a measurable gain over the rule baseline. Report the new Week 6/7 results as local simulation results. Include sample sizes, intervals, failures, inconclusive runs, and any policy with no usable outcomes; don't claim production readiness or robust autonomous learning from this dataset.


## Update: offline statistics and new scenarios

- `scripts/analyze_benchmark.py results/benchmark_runs.csv` computes paired McNemar (success) and Wilcoxon (MTTR) tests; it needs `scipy` from `requirements-dev.txt`. The CSV is written to `./results` on the host (mounted into the container; `RESULTS_DIR`).
- Scenarios: `api_latency`, `database_unavailable`, `cache_unavailable`, `api_error_spike`, `partial_cache_degradation`, and the held-out `compound_db_latency`. Results are scoped by `suite_id`.
- In the 576-run result (16 reps, randomised faults): naive 83%, ML 83%, UCB 98%, runbook 100%, oracle 100%, random 40%. See the README per-scenario table: naive fails on `cache_unavailable`, ML fails on the held-out compound fault, UCB mostly recovers (14/16, one cold-start miss per run).
- `analyze_benchmark.py` now reports per-scenario counts, effect sizes with Newcombe 95% CIs and Holm-adjusted McNemar p-values; pass a second argument to change the reference policy (e.g. `runbook`).
- The held-out scenario is a modest test (same author, scripted, one correct fix) but no longer has a special evidence id; state that in your report.

- Gemini action selection retries on 429/500/503/504 and rotates through `GEMINI_FALLBACK_MODELS`; the answering model is written to the CSV column `llm_model`. 400/401/403 errors are not retried.
- `analyze_benchmark.py` uses the paired Newcombe interval for success-rate differences and reports a rank-biserial effect size next to the Wilcoxon p-value.
