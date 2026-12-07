# Demo script (about 8 minutes)

Everything runs locally. Open `http://localhost:8080`. Use three browser windows (one normal, two Incognito) so three roles can be logged in at once.

| Role | Username | Password |
|---|---|---|
| Viewer | `viewer` | `viewer-local-only` |
| Operator | `operator` | `operator-local-only` |
| Admin | `admin` | `admin-local-only` |

## Before the demo

1. From `sre-platform`: `docker compose up -d`, then wait about 30 seconds.
2. Open `http://localhost:8000/health`. It must say `ok`.
3. Log in as **admin** in window 1, **operator** in window 2, **viewer** in window 3. Put viewer and operator side by side.
4. Make sure no fault switch is on (Fault Injection card in the admin window).

## The flow

**1. Say what it is (30 s).** An AI SRE agent in a sandbox. It diagnoses an incident from real metrics and logs, ranks fixes with an ML model and a bandit, passes them through an R0-R3 safety gate, and checks recovery with 20 real HTTP probes.

**2. Viewer, "What users experience" (1 min).** All four features show *Working*. Point out that the viewer has no controls at all: viewers can only watch.

**3. Admin injects a fault (1 min).** In the admin window turn on **Cache Outage**. In the viewer window, Session and cart flips to *Down* within a few seconds. This is the real `active_faults` stream, so what the viewer sees is what users would see.

**4. Operator fixes it (2 min).** The operator window shows the red banner and a running timer.
- Click **Review fix**. The agent runs diagnosis and proposes ranked fixes with the success probability of each.
- `restore_cache_connection` is marked *Recommended* and is R2. Hold the button for one second. A quick click does not approve it.
- 20 probes run, the timer stops and the banner returns to *All clear*. The viewer window recovers at the same moment.
- Mention that R3 actions (for example dropping the schema) are blocked entirely by the gate.

**5. Benchmarks tab (2 min).** Show the policy comparison and the held-out metrics. Then open the README **Results** section: the hard suite ran 672 live episodes with 0 errors. Quote only the numbers printed in the README, including their confidence intervals.

**6. Drift & Log Lab (1 min).** Click **Run Drift Demo**. Say what it shows: when a fix silently stops working, the bandit notices from verified outcomes and the runbook does not.

## Questions to expect

- *Can I connect my own website?* Not in this prototype. See "Future work" in the README and `docs/INTEGRATIONS.md`.
- *Why do roles see different screens?* The API enforces the roles (viewer GET only, operator can approve, admin can inject faults). The UI only hides what a role cannot use.
- *What is the weakest part?* Read the README **Limitations** section aloud. It lists small samples and the two-fault credit-assignment problem.

## If something goes wrong

- The page shows code as text: you opened the wrong file. Use `http://localhost:8080`.
- A fix shows FAILURE: another fault is still on. Clear it and run Propose Fixes again.
- Nothing updates: press Ctrl+Shift+R, or run `docker compose restart frontend`.
- Keep a screen recording of a clean run as a backup.

## Do not do live unless asked

Injecting two faults at once. The agent reads the newest 30 log lines, so after the first fix the stale cache errors can still dominate the diagnosis. This is the documented credit-assignment limitation.
