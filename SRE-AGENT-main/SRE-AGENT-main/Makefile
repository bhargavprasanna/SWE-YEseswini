.PHONY: up down ps test test-unit test-services train bench bench-llm bench-hard analyze analyze-hard readme drift replay-logs

RUNS ?= 15
RUNS_LLM ?= 4
TOKEN ?= local-dev-token

up:
	cd sre-platform && docker compose up --build -d

down:
	cd sre-platform && docker compose down

ps:
	cd sre-platform && docker compose ps

test-unit:
	cd sre-platform && pytest tests/test_bandit.py tests/test_ml_and_remediation.py -v

test-services:
	cd sre-platform && docker compose -f docker-compose.yml -f docker-compose.test.yml up -d --wait db cache

test: test-services
	cd sre-platform && REQUIRE_SERVICES=1 pytest tests -v

train:
	curl -s --max-time 3600 -X POST "http://localhost:8000/api/evaluation/run-training-suite" 		-H "X-Demo-Token: $(TOKEN)" -H "Content-Type: application/json" 		-d '{"baseline_runs_per_scenario": 4, "ml_runs_per_scenario": 1, "exploration_runs_per_scenario": 6}' 		-o sre-platform/results/train_response.json
	@echo "Saved sre-platform/results/train_response.json"

bench: train
	curl -s --max-time 14400 -X POST "http://localhost:8000/api/evaluation/run-benchmark-suite" 		-H "X-Demo-Token: $(TOKEN)" -H "Content-Type: application/json" 		-d '{"runs_per_scenario": $(RUNS), "include_llm_only": false, "include_held_out": true, "include_extra_baselines": true, "export_csv": true, "csv_name": "benchmark_runs.csv"}' 		-o sre-platform/results/last_bench_response.json
	@echo "Done. Next: make analyze"

# Runs live Gemini arm (default RUNS_LLM=4 -> 24 runs/policy = 168 total runs) and saves benchmark_llm.csv + analysis_llm.json
bench-llm: train
	curl -s --max-time 14400 -X POST "http://localhost:8000/api/evaluation/run-benchmark-suite" 		-H "X-Demo-Token: $(TOKEN)" -H "Content-Type: application/json" 		-d '{"runs_per_scenario": $(RUNS_LLM), "include_llm_only": true, "include_held_out": true, "include_extra_baselines": true, "export_csv": true, "csv_name": "benchmark_llm.csv"}' 		-o sre-platform/results/last_bench_response.json
	cd sre-platform && python3 scripts/analyze_benchmark.py results/benchmark_llm.csv naive_cheapest > results/analysis_llm.json
	@echo "Saved results/benchmark_llm.csv (with llm_model column) and results/analysis_llm.json"

CSV ?= results/benchmark_runs.csv
REF ?= naive_cheapest
analyze:
	cd sre-platform && python3 scripts/analyze_benchmark.py $(CSV) $(REF)

drift:
	cd sre-platform && python3 scripts/ucb_recovery_demo.py

replay-logs:
	cd sre-platform && python3 scripts/evaluate_log_replay.py

# Hard benchmark: real fault injection, real verification (live drift, two attempts, noisy evidence, two-action
# faults, novel fix). Needs `make train` first. Defaults: 8 breadth repetitions x 12 scenarios x 5 policies and
# 8 + 16 drift repetitions x 8 policies, roughly 1.5 to 2 hours.
BREADTH_REPS ?= 8
DRIFT_PRE ?= 8
DRIFT_POST ?= 16
bench-hard:
	curl -s --max-time 21600 -X POST "http://localhost:8000/api/evaluation/run-hard-suite" \
		-H "X-Demo-Token: $(TOKEN)" -H "Content-Type: application/json" \
		-d '{"breadth_reps": $(BREADTH_REPS), "drift_pre_reps": $(DRIFT_PRE), "drift_post_reps": $(DRIFT_POST), "csv_name": "benchmark_hard.csv"}' \
		-o sre-platform/results/hard_response.json
	@echo "Done. Next: make analyze-hard && make readme"

analyze-hard:
	cd sre-platform && python3 scripts/analyze_hard_benchmark.py results/benchmark_hard.csv runbook > results/analysis_hard.json
	@echo "Saved results/analysis_hard.json"

readme:
	cd sre-platform && python3 scripts/update_readme_from_results.py
