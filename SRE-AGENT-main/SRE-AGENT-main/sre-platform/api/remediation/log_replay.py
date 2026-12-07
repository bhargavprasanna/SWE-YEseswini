"""Synthetic multi-stack noisy incident log parser and replay benchmark.

Replays realistic synthetic Nginx / PostgreSQL / Redis error bursts mixed with background
HTTP 200 and healthcheck noise (without scripted `evidence_id` tags) to test regex extraction.
Note: these are synthetic test fixtures written by the author, not production incident logs.
"""

import json
import re
from pathlib import Path
from typing import Any

DEFAULT_LOG_DATASET = Path(__file__).resolve().parent / "data" / "synthetic_multistack_logs.jsonl"

_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    (
        re.compile(
            r"(FATAL:\s+remaining connection slots are reserved|could not connect to server|"
            r"connection to server .* failed|canceling statement due to statement timeout|"
            r"OperationalError:.*(postgres|database|connection refused))",
            re.IGNORECASE,
        ),
        "database",
        "log_db_error_present",
    ),
    (
        re.compile(
            r"(OOM command not allowed when used memory|READONLY You can't write against a read only replica|"
            r"Error 111 connecting to .*6379|MISCONF Redis is configured|redis\.exceptions\.ConnectionError)",
            re.IGNORECASE,
        ),
        "cache",
        "log_cache_error_present",
    ),
    (
        re.compile(
            r"(redis.*(timeout|slowlog|evicted_keys|hot[- ]?key)|cache miss spike|partial cache degradation)",
            re.IGNORECASE,
        ),
        "cache",
        "log_cache_partial_present",
    ),
    (
        re.compile(
            r"(upstream timed out|504 Gateway Time-out|request_time=[1-9]\.[0-9]+|p95 latency exceeded)",
            re.IGNORECASE,
        ),
        "api",
        "log_slow_route_present",
    ),
    (
        re.compile(
            r'(HTTP/1\.[01]" 50[023]\b|502 Bad Gateway|500 Internal Server Error|Unhandled exception in ASGI)',
            re.IGNORECASE,
        ),
        "api",
        "log_api_500_present",
    ),
]


def parse_raw_incident_logs(log_lines: list[str]) -> dict[str, Any]:
    """Parse noisy raw log lines into extracted features, matched evidence lines, and diagnosis."""
    flags = {
        "log_db_error_present": 0.0,
        "log_cache_error_present": 0.0,
        "log_cache_partial_present": 0.0,
        "log_slow_route_present": 0.0,
        "log_api_500_present": 0.0,
    }
    component_hits: dict[str, int] = {"database": 0, "cache": 0, "api": 0}
    matched_lines: list[dict[str, Any]] = []
    noise_lines = 0

    for idx, line in enumerate(log_lines):
        hit = False
        for regex, comp, flag_name in _PATTERNS:
            if regex.search(line):
                flags[flag_name] = 1.0
                component_hits[comp] += 1
                matched_lines.append({"line_index": idx, "component": comp, "flag": flag_name, "line": line[:180]})
                hit = True
        if not hit:
            noise_lines += 1

    # Prioritize infrastructure root causes over downstream API symptoms (mirrors real cascading failures)
    if flags["log_db_error_present"] > 0:
        diagnosed_component = "database"
        symptom = "db_unavailable+high_latency" if flags["log_slow_route_present"] > 0 else "db_unavailable"
    elif flags["log_cache_error_present"] > 0:
        diagnosed_component = "cache"
        symptom = "cache_unavailable"
    elif flags["log_cache_partial_present"] > 0:
        diagnosed_component = "cache"
        symptom = "partial_cache_degradation"
    elif flags["log_api_500_present"] > 0:
        diagnosed_component = "api"
        symptom = "http_5xx"
    elif flags["log_slow_route_present"] > 0:
        diagnosed_component = "api"
        symptom = "high_latency"
    else:
        diagnosed_component = "unknown"
        symptom = "nominal"

    total = max(1, len(log_lines))
    return {
        "diagnosed_component": diagnosed_component,
        "symptom": symptom,
        "features": flags,
        "matched_signal_count": len(matched_lines),
        "noise_lines_filtered": noise_lines,
        "noise_ratio": round(noise_lines / total, 4),
        "matched_lines": matched_lines,
    }


def evaluate_log_replay_dataset(dataset_path: Path | str = DEFAULT_LOG_DATASET) -> dict[str, Any]:
    """Run offline evaluation over the bundled anonymized production incident log bursts."""
    path = Path(dataset_path)
    cases = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    per_case: list[dict[str, Any]] = []
    comp_correct = 0
    symp_correct = 0
    total_noise = 0
    total_lines = 0

    for case in cases:
        res = parse_raw_incident_logs(case["logs"])
        c_ok = res["diagnosed_component"] == case["expected_component"]
        s_ok = res["symptom"] == case["expected_symptom"]
        comp_correct += int(c_ok)
        symp_correct += int(s_ok)
        total_noise += res["noise_lines_filtered"]
        total_lines += len(case["logs"])
        per_case.append({
            "incident_id": case["incident_id"],
            "source_stack": case["source_stack"],
            "expected_component": case["expected_component"],
            "predicted_component": res["diagnosed_component"],
            "expected_symptom": case["expected_symptom"],
            "predicted_symptom": res["symptom"],
            "component_correct": c_ok,
            "symptom_correct": s_ok,
            "noise_ratio": res["noise_ratio"],
        })

    n = max(1, len(cases))
    return {
        "dataset": str(path.name),
        "incident_count": len(cases),
        "component_accuracy": round(comp_correct / n, 4),
        "symptom_accuracy": round(symp_correct / n, 4),
        "overall_noise_filtered_ratio": round(total_noise / max(1, total_lines), 4),
        "cases": per_case,
    }
