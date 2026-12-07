<#
One-click Windows PowerShell runner for the final submission (run it from sre-platform\):

    powershell -ExecutionPolicy Bypass -File scripts\run_final_submission.ps1 -GeminiApiKey "<your key>"

What it does, in order (a fresh database each time, so no old runs leak into the new results):
  1. writes .env (gitignored) and starts Docker Compose with a CLEAN database
  2. trains the ML predictor                                  -> results\train_response.json
  3. original benchmark, deterministic arms (15 reps)         -> results\benchmark_runs.csv, analysis_vs_naive.json, analysis_vs_runbook.json
  4. original benchmark, live Gemini arm (4 reps)             -> results\benchmark_llm.csv, analysis_llm.json
  5. HARD benchmark (drift, retries, noise, two-action, novel) -> results\benchmark_hard.csv, hard_response.json, analysis_hard.json
  6. rewrites the generated blocks of ..\README.md from those result files

Expected time on a laptop: about 3 to 4 hours in total (hard benchmark ~1.5-2 h). The hard benchmark injects real faults and verifies with real HTTP probes, so it cannot be sped up by skipping work. Progress while it runs:
    Invoke-RestMethod -Uri http://localhost:8000/api/evaluation/hard-suite-progress -Headers @{"X-Demo-Token"="local-dev-token"}
Switches: -SkipLegacyBench (reuse the committed original-benchmark results), -SkipLlm, -HardOnly (steps 1, 2, 5, 6).
#>
param(
    [string]$GeminiApiKey = "",
    [int]$DeterministicRuns = 15,
    [int]$LlmRuns = 4,
    [int]$HardBreadthReps = 8,
    [int]$HardDriftPre = 8,
    [int]$HardDriftPost = 16,
    [string]$GeminiModel = "gemini-3-flash-preview",
    [switch]$SkipLegacyBench,
    [switch]$SkipLlm,
    [switch]$HardOnly
)

$ErrorActionPreference = "Stop"
$headers = @{ "X-Demo-Token" = "local-dev-token"; "Content-Type" = "application/json" }
if ($HardOnly) { $SkipLegacyBench = $true; $SkipLlm = $true }
if ([string]::IsNullOrWhiteSpace($GeminiApiKey)) { $SkipLlm = $true }
New-Item -ItemType Directory -Force -Path results | Out-Null

Write-Host "[1/6] Writing .env and starting a CLEAN Docker stack..." -ForegroundColor Cyan
@(
    "GEMINI_API_KEY=$GeminiApiKey"
    "GEMINI_MODEL=$GeminiModel"
    "GEMINI_FALLBACK_MODELS=gemini-flash-lite-latest,gemini-3.5-flash-lite,gemini-flash-latest"
    "DEMO_API_TOKEN=local-dev-token"
) | Set-Content -Path .env -Encoding Ascii

docker compose down -v
docker compose up --build -d --wait
$ready = $false
for ($i = 0; $i -lt 60; $i++) {
    try { Invoke-WebRequest -UseBasicParsing -Uri "http://localhost:8000/metrics" -TimeoutSec 3 | Out-Null; $ready = $true; break } catch { Start-Sleep -Seconds 2 }
}
if (-not $ready) { throw "API did not become ready on http://localhost:8000" }

Write-Host "[2/6] Training the ML predictor..." -ForegroundColor Cyan
Invoke-RestMethod -Method Post -Uri "http://localhost:8000/api/evaluation/run-training-suite" `
    -Headers $headers -Body '{"baseline_runs_per_scenario":4,"ml_runs_per_scenario":1,"exploration_runs_per_scenario":6}' `
    -TimeoutSec 3600 | ConvertTo-Json -Depth 20 | Set-Content -Path results\train_response.json -Encoding UTF8

if (-not $SkipLegacyBench) {
    Write-Host "[3/6] Original benchmark, deterministic arms ($DeterministicRuns reps x 6 scenarios x 6 policies)..." -ForegroundColor Cyan
    $detBody = "{`"runs_per_scenario`":$DeterministicRuns,`"include_llm_only`":false,`"include_held_out`":true,`"include_extra_baselines`":true,`"export_csv`":true,`"csv_name`":`"benchmark_runs.csv`"}"
    Invoke-RestMethod -Method Post -Uri "http://localhost:8000/api/evaluation/run-benchmark-suite" -Headers $headers -Body $detBody -TimeoutSec 14400 | Out-Null
    python scripts\analyze_benchmark.py results\benchmark_runs.csv naive_cheapest | Set-Content -Path results\analysis_vs_naive.json -Encoding UTF8
    python scripts\analyze_benchmark.py results\benchmark_runs.csv runbook | Set-Content -Path results\analysis_vs_runbook.json -Encoding UTF8
} else { Write-Host "[3/6] Skipped original deterministic benchmark." -ForegroundColor Yellow }

if (-not $SkipLlm) {
    Write-Host "[4/6] Original benchmark, live Gemini arm ($LlmRuns reps x 6 scenarios x 7 policies)..." -ForegroundColor Cyan
    $llmBody = "{`"runs_per_scenario`":$LlmRuns,`"include_llm_only`":true,`"include_held_out`":true,`"include_extra_baselines`":true,`"export_csv`":true,`"csv_name`":`"benchmark_llm.csv`"}"
    Invoke-RestMethod -Method Post -Uri "http://localhost:8000/api/evaluation/run-benchmark-suite" -Headers $headers -Body $llmBody -TimeoutSec 14400 | Out-Null
    python scripts\analyze_benchmark.py results\benchmark_llm.csv naive_cheapest | Set-Content -Path results\analysis_llm.json -Encoding UTF8
} else { Write-Host "[4/6] Skipped live Gemini arm." -ForegroundColor Yellow }

Write-Host "[5/6] HARD benchmark ($HardBreadthReps breadth reps; drift $HardDriftPre before + $HardDriftPost after)... this is the long step" -ForegroundColor Cyan
$hardBody = "{`"breadth_reps`":$HardBreadthReps,`"drift_pre_reps`":$HardDriftPre,`"drift_post_reps`":$HardDriftPost,`"csv_name`":`"benchmark_hard.csv`"}"
Invoke-RestMethod -Method Post -Uri "http://localhost:8000/api/evaluation/run-hard-suite" -Headers $headers -Body $hardBody -TimeoutSec 21600 `
    | ConvertTo-Json -Depth 20 | Set-Content -Path results\hard_response.json -Encoding UTF8
python scripts\analyze_hard_benchmark.py results\benchmark_hard.csv runbook | Set-Content -Path results\analysis_hard.json -Encoding UTF8

Write-Host "[6/6] Rewriting the generated README blocks from the fresh results..." -ForegroundColor Cyan
python scripts\update_readme_from_results.py

Write-Host "ALL DONE. Read README.md (Results section), then: git status (confirm .env is NOT listed), git add -A, git commit, git push." -ForegroundColor Green
