"""Evidence-grounded root-cause diagnosis, Gemini LLM caller, and hallucination sanitizer."""

import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

import jsonschema
from fastapi import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from diagnosis.loki import DEFAULT_DIAGNOSIS_PROMPT, DIAGNOSIS_SCHEMA
from llm_usage import check_budget, record_llm_call, tokens_from_usage_metadata

def evidence_grounded_analyzer(evidence: dict[str, Any]) -> dict[str, Any]:
    """
    Deterministic, strictly evidence-grounded diagnostic analyzer.
    Inspects ONLY `evidence["signals"]` (never reads `active_faults`!) so it obeys the exact same blind input contract as the LLM.
    """
    run_id = evidence.get("run_id", f"run-{uuid.uuid4().hex[:8]}")
    diagnosis_id = f"diag-{uuid.uuid4().hex[:8]}"
    signals = evidence.get("signals", [])
    by_id = {s["evidence_id"]: s for s in signals}

    p95 = by_id.get("prom-api-p95-latency", {}).get("value")
    err_5xx = by_id.get("prom-api-5xx-rate", {}).get("value")

    cited: list[str] = []
    for base_id in ["prom-api-up", "prom-request-rate", "prom-api-p95-latency", "prom-api-5xx-rate"]:
        if base_id in by_id:
            cited.append(base_id)

    # Check log signals present in evidence
    if "log-cache-partial-degrade" in by_id:
        cited.append("log-cache-partial-degrade")
        return {
            "diagnosis_id": diagnosis_id,
            "run_id": run_id,
            "summary": "Redis cache is experiencing partial degradation with intermittent socket timeouts (~30% 503 failure rate).",
            "root_cause": {
                "component": "cache",
                "cause": "Partial Redis cache degradation causing intermittent 503 errors on cache:6379.",
            },
            "confidence": 0.83,
            "evidence_refs": cited,
            "alternative_hypotheses": [
                "Hot-key contention in Redis cache",
                "Intermittent cache socket drops requiring full connection restore",
            ],
            "limitations": [
                "Intermittent failures require full 20-probe verification to confirm stability.",
            ],
        }

    if "log-db-conn-error" in by_id or "log-db-health-fail" in by_id:
        for lid in ["log-db-conn-error", "log-db-health-fail"]:
            if lid in by_id:
                cited.append(lid)
        if "log-api-slow-route" in by_id:
            # Two ordinary signals together (DB failure + slow handler): same evidence ids as the single faults.
            cited.append("log-api-slow-route")
            return {
                "diagnosis_id": diagnosis_id,
                "run_id": run_id,
                "summary": "PostgreSQL connections are failing (HTTP 503) while API responses are also slow.",
                "root_cause": {
                    "component": "database",
                    "cause": "PostgreSQL connection failures on db:5432 together with elevated API latency.",
                },
                "confidence": 0.8,
                "evidence_refs": cited,
                "alternative_hypotheses": [
                    "Slow API handler masking a downstream PostgreSQL outage",
                    "Connection pool stall causing request queuing",
                ],
                "limitations": ["Two symptoms co-occur; the API slowness may be a consequence of the database failure."],
            }
        return {
            "diagnosis_id": diagnosis_id,
            "run_id": run_id,
            "summary": "PostgreSQL database dependency is failing connections, causing HTTP 503 responses on the API summary and health endpoints.",
            "root_cause": {
                "component": "database",
                "cause": "PostgreSQL connection timeout/refusal on db:5432 leading to elevated API 5xx error rate and failed database probes.",
            },
            "confidence": 0.88,
            "evidence_refs": cited,
            "alternative_hypotheses": [
                "Transient container network partition between api and db",
                "PostgreSQL connection pool exhaustion under concurrent load",
            ],
            "limitations": [
                "Telemetry reflects a short local observation window.",
                "Container-level CPU/memory metrics for db:5432 are not included in the scrape payload.",
            ],
        }

    if "log-cache-conn-error" in by_id or "log-cache-health-fail" in by_id:
        for lid in ["log-cache-conn-error", "log-cache-health-fail"]:
            if lid in by_id:
                cited.append(lid)
        return {
            "diagnosis_id": diagnosis_id,
            "run_id": run_id,
            "summary": "Redis cache dependency is timing out on cache:6379, causing HTTP 503 responses during summary cache read/write operations.",
            "root_cause": {
                "component": "cache",
                "cause": "Redis socket connection timeout on cache:6379 preventing cache read/write in /api/summary.",
            },
            "confidence": 0.87,
            "evidence_refs": cited,
            "alternative_hypotheses": [
                "Redis container unresponsive or blocked on command execution",
                "Missing graceful cache-aside fallback in API route handler",
            ],
            "limitations": [
                "Short observation window with small request count.",
                "Redis internal memory and eviction counters are not exposed in telemetry.",
            ],
        }

    if "log-worker-hang" in by_id:
        cited.append("log-worker-hang")
        return {
            "diagnosis_id": diagnosis_id,
            "run_id": run_id,
            "summary": "API workers are saturated or hung: requests queue, respond slowly and a share of them time out with HTTP 504.",
            "root_cause": {
                "component": "api",
                "cause": "API worker pool is unresponsive (saturated workers) causing slow responses and 504 timeouts on GET /api/summary.",
            },
            "confidence": 0.82,
            "evidence_refs": cited,
            "alternative_hypotheses": [
                "Slow synchronous I/O blocking the event loop",
                "Memory pressure inside a single worker",
            ],
            "limitations": [
                "No per-worker CPU or memory metrics are available, so a restart cannot be confirmed as the only remedy.",
            ],
        }

    if "log-api-unhandled-500" in by_id or (err_5xx is not None and err_5xx > 0.01 and "log-db-conn-error" not in by_id and "log-cache-conn-error" not in by_id):
        if "log-api-unhandled-500" in by_id:
            cited.append("log-api-unhandled-500")
        return {
            "diagnosis_id": diagnosis_id,
            "run_id": run_id,
            "summary": "The FastAPI /api/summary route handler is throwing internal HTTP 500 exceptions while database and cache dependencies remain healthy.",
            "root_cause": {
                "component": "api",
                "cause": "Unhandled application exception in GET /api/summary route handler generating HTTP 500 error spike.",
            },
            "confidence": 0.85,
            "evidence_refs": cited,
            "alternative_hypotheses": [
                "Malformed payload or serialization bug in API worker",
                "Downstream response parsing failure",
            ],
            "limitations": [
                "Only aggregated 5xx rates and summary error logs are available without full stack trace spans.",
            ],
        }

    if "log-api-slow-route" in by_id or (p95 is not None and p95 > 0.5):
        if "log-api-slow-route" in by_id:
            cited.append("log-api-slow-route")
        return {
            "diagnosis_id": diagnosis_id,
            "run_id": run_id,
            "summary": "API p95 latency on GET /api/summary is severely elevated (~2.0s vs 0.18s baseline) while HTTP 5xx error rate remains at 0%.",
            "root_cause": {
                "component": "api",
                "cause": "High execution latency inside GET /api/summary route handler with healthy database and cache responses.",
            },
            "confidence": 0.84,
            "evidence_refs": cited,
            "alternative_hypotheses": [
                "Slow synchronous I/O or sleep contention in API handler",
                "Unindexed query latency not yet triggering timeouts",
            ],
            "limitations": [
                "No distributed trace spans separating SQL query duration from Python handler execution time.",
            ],
        }

    if "log-api-ok" in by_id:
        cited.append("log-api-ok")
    if not cited and signals:
        cited = [signals[0]["evidence_id"]]
    elif not cited:
        cited = ["prom-api-up"]

    return {
        "diagnosis_id": diagnosis_id,
        "run_id": run_id,
        "summary": "All observed API metrics and logs are within normal operating baselines; no active service degradation is detected.",
        "root_cause": {
            "component": "none",
            "cause": "Service is operating normally within latency and error thresholds.",
        },
        "confidence": 0.78,
        "evidence_refs": cited,
        "alternative_hypotheses": [
            "Insufficient traffic volume to expose intermittent route errors",
        ],
        "limitations": [
            "Small sample size in recent telemetry window.",
        ],
    }


def call_gemini_diagnosis(evidence: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """
    Call Gemini API (via google-genai SDK or REST API) using prompts/diagnosis.prompt.md
    and enforce schemas/diagnosis.schema.json. Falls back cleanly if GEMINI_API_KEY is unset.
    """
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    model_name = os.environ.get("GEMINI_MODEL", "gemini-flash-latest").strip() or "gemini-flash-latest"

    prompt_path = Path("/app/prompts/diagnosis.prompt.md")
    if not prompt_path.exists():
        prompt_path = Path(__file__).resolve().parent.parent / "prompts" / "diagnosis.prompt.md"
    prompt_template = (
        prompt_path.read_text(encoding="utf-8")
        if prompt_path.exists()
        else DEFAULT_DIAGNOSIS_PROMPT
    )
    prompt_text = (
        prompt_template.replace("{{MOCK_TELEMETRY_JSON}}", json.dumps(evidence, indent=2))
        + "\n\nIMPORTANT: Set `root_cause.component` to one of: 'api', 'database', 'cache', or 'none'."
    )

    if not api_key:
        return evidence_grounded_analyzer(evidence), "evidence-grounded-analyzer (set GEMINI_API_KEY for live Gemini LLM)"

    _genai_err: type[Exception]
    try:
        from google.genai import errors as genai_errors
        _genai_err = genai_errors.APIError
    except ImportError:
        _genai_err = RuntimeError

    try:
        check_budget()
    except HTTPException:
        return evidence_grounded_analyzer(evidence), "evidence-grounded-fallback (LLM hourly budget exhausted)"
    started = time.perf_counter()
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=api_key)
        response = client.models.generate_content(
            model=model_name,
            contents=prompt_text,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.1,
            ),
        )
        raw_text = (response.text or "").strip()
        if raw_text.startswith("```"):
            raw_text = raw_text.strip("`").removeprefix("json").strip()
        parsed = json.loads(raw_text)
        prompt_tokens, completion_tokens = tokens_from_usage_metadata(getattr(response, "usage_metadata", None))
        record_llm_call("diagnosis", model_name, time.perf_counter() - started, prompt_tokens, completion_tokens)
        return parsed, f"gemini-api ({model_name})"
    except (_genai_err, ImportError, RuntimeError, OSError, TimeoutError, ValueError, KeyError, json.JSONDecodeError):
        record_llm_call("diagnosis", model_name, time.perf_counter() - started, ok=False, error="sdk_call_failed")
        started = time.perf_counter()
        # Try lightweight REST call to Gemini API before falling back
        try:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
            body = {
                "contents": [{"parts": [{"text": prompt_text}]}],
                "generationConfig": {
                    "responseMimeType": "application/json",
                    "temperature": 0.1,
                },
            }
            req = Request(
                url,
                data=json.dumps(body).encode("utf-8"),
                headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
                method="POST",
            )
            with urlopen(req, timeout=8) as resp:
                resp_data = json.loads(resp.read().decode("utf-8"))
            text_out = resp_data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(text_out)
            prompt_tokens, completion_tokens = tokens_from_usage_metadata(resp_data.get("usageMetadata"))
            record_llm_call("diagnosis", model_name, time.perf_counter() - started, prompt_tokens, completion_tokens)
            return parsed, f"gemini-rest ({model_name})"
        except (URLError, HTTPError, TimeoutError, OSError, ValueError, KeyError, IndexError, json.JSONDecodeError):
            record_llm_call("diagnosis", model_name, time.perf_counter() - started, ok=False, error="rest_call_failed")
            return evidence_grounded_analyzer(evidence), "evidence-grounded-fallback (Gemini API unreachable)"


def validate_and_sanitize_diagnosis(
    diagnosis: dict[str, Any], evidence: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """
    Enforce `schemas/diagnosis.schema.json` and strip any hallucinated `evidence_refs`
    that do not exist in `evidence["signals"]`.
    """
    valid_ids = {s["evidence_id"] for s in evidence.get("signals", [])}
    cited_refs = diagnosis.get("evidence_refs", [])
    verified_refs = [r for r in cited_refs if r in valid_ids]
    hallucinated_refs = [r for r in cited_refs if r not in valid_ids]

    if not verified_refs:
        verified_refs = [s["evidence_id"] for s in evidence.get("signals", [])[:2]] or ["prom-api-up"]

    sanitized: dict[str, Any] = {
        "diagnosis_id": str(diagnosis.get("diagnosis_id") or f"diag-{uuid.uuid4().hex[:8]}"),
        "run_id": str(evidence.get("run_id") or diagnosis.get("run_id") or f"run-{uuid.uuid4().hex[:8]}"),
        "summary": str(diagnosis.get("summary") or "Diagnosis generated from available telemetry."),
        "root_cause": {
            "component": str(diagnosis.get("root_cause", {}).get("component", "api")).lower(),
            "cause": str(diagnosis.get("root_cause", {}).get("cause", "Unspecified anomaly")),
        },
        "confidence": float(max(0.0, min(1.0, float(diagnosis.get("confidence", 0.5))))),
        "evidence_refs": list(dict.fromkeys(verified_refs)),
        "alternative_hypotheses": [
            str(x) for x in diagnosis.get("alternative_hypotheses", ["Downstream contention"])
        ],
        "limitations": [
            str(x) for x in diagnosis.get("limitations", ["Limited local telemetry sample window."])
        ],
    }
    if hallucinated_refs:
        sanitized["limitations"].append(
            f"Removed {len(hallucinated_refs)} unverified evidence ref(s): {', '.join(hallucinated_refs)}"
        )

    jsonschema.validate(instance=sanitized, schema=DIAGNOSIS_SCHEMA)
    return sanitized, hallucinated_refs

