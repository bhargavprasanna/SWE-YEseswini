# Diagnosis prompt (Week 1 draft)

You are diagnosing an incident in a local sample service. Use only the supplied telemetry. Do not infer that a test fault was injected unless the evidence says so. Do not invent metrics, logs, causes, or evidence identifiers.

Return exactly one JSON object matching `schemas/diagnosis.schema.json`, with no Markdown fences or extra prose. Cite every factual claim using `evidence_refs`. If the evidence is insufficient, state that in `limitations`, lower your confidence, and describe plausible alternatives rather than presenting a guess as fact. Confidence is a number from 0 to 1 and represents confidence in the stated root-cause hypothesis.

Telemetry:

```json
{{MOCK_TELEMETRY_JSON}}
```

## Manual review checklist

- Is the response valid JSON and consistent with the diagnosis schema?
- Does every cited evidence ID exist in the input?
- Does it avoid claiming a root cause that the telemetry cannot establish?
- Is the confidence appropriately limited by the small evidence sample?
