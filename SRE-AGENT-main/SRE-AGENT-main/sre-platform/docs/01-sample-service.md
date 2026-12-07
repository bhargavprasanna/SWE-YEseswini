# Week 1 — Build and Learning Report

## Week 1 goal

Build a small service that runs locally in containers and gives us a real request path to observe in later weeks.

## What is implemented

The browser page is served by Nginx. It calls the FastAPI service. The API reads a sample message from PostgreSQL and writes/reads that message through Redis. Docker Compose starts the four services on one private Compose network.

```text
Browser :8080 → Nginx frontend → FastAPI :8000 → PostgreSQL + Redis
```

The health endpoint checks PostgreSQL and Redis. The API and database have Docker health checks; Redis and Nginx are shown as running by Docker Compose. The API has a local-only demo authentication stub for the summary endpoint. It is not production authentication.

## Week 1 deliverables and status

| Deliverable | Status | Evidence |
|---|---|---|
| Sample frontend, API, database, and cache run with Compose | Complete | User observed the app and shared `docker compose ps`; API and database reported healthy, all four services were up. |
| Diagnosis JSON contract | Drafted | `schemas/diagnosis.schema.json` |
| Experience record contract | Drafted | `schemas/experience-record.schema.json` |
| Mock telemetry and grounded diagnosis prompt | Prepared for manual/provider run | `examples/mock-telemetry.json` and `prompts/diagnosis.prompt.md`. A live LLM response still needs to be run and reviewed by the team. |
| Baseline model selected | Logistic regression classification baseline | First target: probability a proposed action passes the recovery check. Training is deferred until labeled examples exist; see `docs/model-baseline.md`. |
| FastAPI and PostgreSQL starter | Complete for the sample path | API and database run in Compose; the API creates its demo table at startup. |
| Authentication stub | Local demo stub | A fixed local token demonstrates an auth boundary only; replace it before any non-local use. |
| Dashboard shell with placeholder panels | Complete | Frontend includes service status, request path, and placeholder incident/telemetry panels. |

The Friday container demo checkpoint is complete. The prompt template and an illustrative, evidence-grounded response are prepared, but the prompt has not yet been exercised against your team's live model provider. No ML model is trained because there are not yet labeled incident outcomes. Keep those limitations explicit in the team report.

## Read this in order

1. **Docker images, containers, and Compose:** [Docker Get Started](https://docs.docker.com/get-started/) and [Compose Quickstart](https://docs.docker.com/compose/gettingstarted/). Learn that an image is the packaged template, a container is a running instance, and Compose defines services, networks, volumes, and startup dependencies.
2. **Service networking and ports:** [Docker networking](https://docs.docker.com/engine/network/). The browser uses host ports 8080 and 8000; API, PostgreSQL, and Redis use service names and container ports on the Compose network.
3. **FastAPI routes and models:** [FastAPI Tutorial](https://fastapi.tiangolo.com/tutorial/). Focus on path operations, request/response data, exceptions, middleware, and dependency injection.
4. **PostgreSQL basics:** [PostgreSQL Tutorial](https://www.postgresql.org/docs/current/tutorial.html). Focus on tables, rows, SQL queries, and why persistent state belongs in the database rather than in the API process.
5. **Redis basics:** [Redis documentation](https://redis.io/docs/latest/). Focus on key/value data, expiration, and why this sample uses Redis as a cache rather than the source of truth.
6. **JSON Schema:** [JSON Schema Getting Started](https://json-schema.org/learn/getting-started-step-by-step). Read the `type`, `required`, `properties`, `enum`, and numeric bounds used in our two schemas.
7. **Logistic regression:** [scikit-learn LogisticRegression](https://scikit-learn.org/stable/modules/generated/sklearn.linear_model.LogisticRegression.html). Understand that it is a classification baseline; it needs labeled examples and a defined target before training.

## Concepts in this project

- **Frontend:** the page the operator sees. It requests information from the API; it should not connect directly to the database or cache.
- **API:** the service boundary. It validates requests, applies rules, and coordinates database/cache access.
- **Database:** the durable source of truth for structured records. The demo message is stored in PostgreSQL.
- **Cache:** a fast, temporary store. Redis keeps a short-lived copy of the last read; the database remains the source of truth.
- **Container:** an isolated running process packaged with its runtime and dependencies.
- **Compose service:** a named component of the local application. Compose gives the services a shared network and starts dependencies in order.
- **Health check:** a repeated probe that answers whether a service is ready to do its job. `Up` means running; `healthy` means its configured health check passed.
- **Diagnosis schema:** the contract for an AI hypothesis. Evidence references make the diagnosis auditable; confidence is not proof of correctness.
- **Experience record:** a link between pre-action context, the selected action, and the observed outcome. Keep ground-truth injected cause out of the agent's input and use it only for evaluation.
- **Logistic regression:** the chosen first ML baseline. It predicts a labeled category (for example, whether an action succeeds); it cannot learn meaningful behavior before examples and labels exist.

## Suggested team walkthrough

1. Trace one browser click through the frontend, API, database, and cache.
2. Point to one Compose service and identify its image, port, health check, and dependency.
3. Read the mock telemetry and identify which IDs are valid evidence references.
4. Review both JSON schemas and explain which fields are pre-action features and which are post-action outcomes.
5. Explain why the model choice is recorded now but training waits for labeled runs.
6. Replace `{{MOCK_TELEMETRY_JSON}}` in the diagnosis prompt with `examples/mock-telemetry.json`, run it with the team's approved LLM provider, and review the result with the manual checklist. Compare its uncertainty and evidence references with `examples/illustrative-diagnosis.json`. Do not send production telemetry or secrets.

## Known limits and next week

- The authentication value is hard-coded for this local learning demo and must not be used outside it.
- Telemetry panels are placeholders; Prometheus and Grafana are Week 2 work.
- The diagnosis prompt is a draft until a real model response is checked against the schema and evidence.
- Logistic regression is selected, not trained. Start training only after the team has enough labeled incident/action outcomes to create a meaningful train/test split.
- Week 2 should add Prometheus/Grafana and controlled fault injection, then verify that the selected scenarios produce the expected signals.
