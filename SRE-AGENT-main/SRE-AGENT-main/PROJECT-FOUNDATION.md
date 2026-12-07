# Project Foundation

## Week 0 working draft

This document is the shared contract for the SRE agent project. Treat the choices below as a starting draft and revise them together before implementation.

### End-to-end record

Each incident run should connect:

1. Incident identity and scenario
2. Observed signals and evidence references
3. Diagnosis and confidence
4. Candidate actions with risk and expected outcome
5. Selected action and approval decision
6. Execution result and verification evidence
7. Actual outcome, including recovery time
8. Experience record used for later evaluation

Suggested record shape (keep one run as the top-level unit; related events can be stored separately and linked by `run_id`):

| Field | Meaning |
|---|---|
| `run_id` | Unique ID for this incident run |
| `scenario_id` | Stable ID for the injected failure scenario |
| `started_at` | UTC timestamp when injection begins |
| `environment` | Local or isolated staging environment identifier |
| `incident` | Scenario details and known injected cause (hidden from the agent during evaluation) |
| `observations` | Timestamped metrics/log evidence and source references |
| `diagnosis` | Root-cause hypothesis, confidence from 0 to 1, and cited evidence IDs |
| `candidates` | Proposed action, expected outcome, risk level, and predicted success probability if available |
| `decision` | Selected candidate, policy name/version, and approval status |
| `execution` | Action status, timestamps, and result details |
| `verification` | Health check used, result, evidence, and completion time |
| `outcome` | Success/failure/inconclusive, actual recovery time, and reason |
| `experience` | Features and labels exposed to future learning, linked to this run |

Do not expose the known injected cause to the agent in the evaluation input; retain it as ground truth for scoring diagnosis.

### Success measures to agree

- **Detection:** Was the injected incident detected, and how long after injection?
- **Diagnosis:** Did the diagnosis match the known injected cause? Record confidence and evidence.
- **Action safety:** Was the proposed action allowed by the risk policy and approved when required?
- **Recovery:** Did verification show the service returned to its defined healthy state?
- **MTTR:** Measure from injection time to verified recovery time.
- **Learning/evaluation:** Compare policies on the same scenarios and report sample count and uncertainty.

For the first MVP, a run counts as a **successful remediation** only when the action is allowed, execution completes, and the pre-agreed verification check passes. Record diagnosis accuracy separately from remediation success.

### Safety defaults

- Start with deterministic, reversible actions in a local or isolated staging environment.
- Require human approval for action execution until the safety gate is reviewed.
- Record every proposal, approval, execution, and verification result.
- A failed or inconclusive verification is not a successful remediation.

### Week 0 exit checklist

- [ ] Team agrees on the shared incident and experience record fields.
- [ ] Team selects a small set of repeatable failure scenarios.
- [ ] Team defines the healthy state and recovery check for each scenario.
- [ ] Team agrees on action risk levels and approval behavior.
- [ ] Repository contains ownership, branching, and pull-request conventions.
- [ ] Each member can explain the full record flow from incident to experience record.

## Proposed ownership

- **M1:** sample service, failure scenarios, telemetry, and verification signals
- **M2:** diagnosis output and evidence references
- **M3:** experience fields, outcome labels, and evaluation definitions
- **M4:** persistence, API contracts, audit events, and action safety gate
- **M5:** incident timeline, outcome display, and evaluation views

All members review the shared record and agree on field names before parallel implementation.

## Starter failure scenarios (team review draft)

These are controlled faults for the local sample app. They are designed to be repeatable and reversible. First measure normal behavior in Week 1; adjust the example thresholds in Week 2 to fit the app.

| Scenario | Injection | Expected evidence | Healthy state | Recovery check | Candidate action | Risk and approval |
|---|---|---|---|---|---|---|
| API high latency | Use a test-only fault switch to add a fixed delay to one API route. | API p95 latency rises; request rate stays visible; API logs identify the affected route. | The health endpoint passes, errors stay below 1%, and p95 latency returns to within 20% of the measured normal baseline. | Run at least 20 synthetic requests and require the healthy conditions for 30 continuous seconds. | Turn off the test delay; re-run the synthetic check. | R1: reversible, limited to the local test app. Require human approval during the MVP. |
| Database unavailable | Stop the local database container or use a test-only connection fault switch. | Database health/connection checks fail; API errors or dependency timeout metrics rise; logs show database connection failures. | Database accepts a health query and the API’s database-backed synthetic request succeeds. | Require the database check and API request to pass for 30 continuous seconds, with at least 20 successful API requests. | Restart the local database container or restore the test connection; verify database-backed API behavior. | R2: affects a shared dependency. Human approval required; local environment only. |
| Cache unavailable | Stop the local cache container or use a test-only cache fault switch. | Cache health check fails; cache errors rise; cache hit rate may fall; API logs show cache errors or fallback. | Cache health check passes and the API’s cache-backed request succeeds (or its documented fallback works, if fallback is the intended behavior). | Require the agreed cache/API checks to pass for 30 continuous seconds with at least 20 successful API requests. | Restart the local cache container or restore the test connection; verify the intended cache or fallback behavior. | R1/R2 depending on whether the action only toggles the local test fault or restarts a shared dependency. Human approval required in the MVP. |
| API error spike | Use a test-only fault switch to return controlled 5xx responses for a selected route. | 5xx rate rises; request volume and affected route are visible; application logs show the injected failure. | The selected route returns successful responses, the health endpoint passes, and 5xx rate is below 1%. | Require at least 20 successful synthetic requests and healthy conditions for 30 continuous seconds. | Turn off the test error switch; re-run the synthetic check. | R1: reversible and local. Human approval required during the MVP. |

### How to use the scenarios

1. Measure the app with no fault and record normal latency, error rate, and dependency health.
2. Trigger one fault at a time and confirm its expected evidence appears.
3. Agree on thresholds using those measurements. The example 1%, 20%, 20-request, and 30-second values are initial test targets, not universal SRE standards.
4. Run the recovery check after the candidate action. A run is successful only when the check passes; otherwise record failure or inconclusive.
5. Keep ground truth (which fault was injected) out of the agent's diagnosis input, but save it for evaluation.

### Initial action risk levels

| Level | Meaning | MVP behavior |
|---|---|---|
| R0 — Read only | Query metrics, logs, traces, and health endpoints. No state changes. | May run automatically; log the query and result. |
| R1 — Low risk | Reversible change limited to the local test app, such as disabling a test-only fault. | Human approval required for execution during the MVP. |
| R2 — Moderate risk | Restart or reconfigure a local service or shared dependency. Could disrupt other tests or lose ephemeral state. | Explicit human approval required; local environment only. |
| R3 — High risk | Destructive data changes, production access, broad infrastructure changes, or security/network changes. | Out of scope for the MVP; agent must not execute. |

The action level depends on the actual target and effect. Restarting a disposable local cache is R1 or R2 depending on its use; the same operation against a production dependency is out of scope here.
