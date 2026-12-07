# Week 2 — Observability and controlled failures

## Goal

Trigger one known local fault, observe the change in API metrics through Prometheus and Grafana, and save the injection event in PostgreSQL.

## Start the updated stack

From `sre-platform` in PowerShell:

```powershell
docker compose up --build -d
docker compose ps
```

Open the app at `http://localhost:8080`, Prometheus at `http://localhost:9090`, and Grafana at `http://localhost:3000`. The local Grafana demo login is `admin` / `local_grafana_only`.

## Follow the data

1. FastAPI records request counts and request duration in `/metrics`.
2. Prometheus scrapes `api:8000/metrics` every five seconds over the private Compose network.
3. Grafana queries Prometheus using its provisioned data source. The starter dashboard shows request rate, API p95 latency, 5xx response rate, and whether Prometheus can scrape the API.
4. The web dashboard asks the API to query Prometheus and displays the p95 and 5xx values.
5. Fault activation and clear events are written to PostgreSQL and shown in the dashboard event list.

## Safe fault walkthrough

Use only one fault at a time. Select **Inject** for API latency, then select **Check sample service** to create an API request. Wait for a Prometheus scrape and inspect the latency panel. Select **Clear** and check again.

Then repeat for the database, cache, and API error faults. The database/cache faults are simulated inside the API; they do not stop the actual containers or alter stored data. Clear each fault after observing it.

| Fault | Simulated behavior | Expected signal |
|---|---|---|
| API latency | Adds two seconds to `/api/summary` | Higher API p95 latency |
| Database unavailable | Returns a controlled 503 from the API | 503 response and degraded health |
| Cache unavailable | Returns a controlled 503 from the API | 503 response and degraded health |
| API error spike | Returns a controlled 500 from the API | Higher 5xx rate |

## Understand the metric types

- `sre_http_requests_total` is a **counter**. It only increases. PromQL `rate(...[1m])` estimates how quickly it increased during the last minute.
- `sre_http_request_duration_seconds` is a **histogram**. It records request durations in buckets. `histogram_quantile(0.95, ...)` estimates the 95th percentile from those buckets.
- Prometheus `up{job="sre-agent-api"}` is `1` when its last scrape succeeded and `0` when it failed.
- A graph can be empty until there are enough requests and scrapes. A short demo is not enough to make statistically strong reliability claims.
- Prometheus can return `NaN` for a percentile before samples exist. The telemetry API converts non-finite values to JSON `null`; the dashboard should show “No API request samples yet” in that case.

## API paths added

All paths except `/health` and `/metrics` require the local `X-Demo-Token: local-dev-token` header.

- `PUT /_test/faults/{scenario}` activates a supported local fault; `DELETE` clears it.
- `GET /api/telemetry` returns values queried from Prometheus.
- `GET /api/diagnosis/evidence` returns metric values with evidence IDs, without exposing the injected scenario label to the diagnosis input.
- `POST`, `GET`, `PATCH`, and `DELETE /api/incidents` provide incident record CRUD; `/api/incidents/events` lists fault events.
- `POST /api/experiences` stores an experience record; `GET /api/experiences` lists recent records.

## Learning checklist

- Explain a counter and histogram in your own words.
- Explain why `up = 1` can coexist with a simulated 503 on one API request.
- Point out Prometheus's scrape target and Grafana's data source URL.
- Inject and clear every fault, then locate its event in the dashboard and in PostgreSQL-backed API records.
- Explain why injected scenario ground truth is kept out of the diagnosis evidence payload.

The evidence endpoint is the live-metrics handoff for the diagnosis prompt; it does not call an LLM by itself. The team can connect it to its chosen provider after reviewing the returned evidence shape and agreeing how to handle missing metrics.

## Reading

- [Prometheus getting started](https://prometheus.io/docs/prometheus/latest/getting_started/) for scrape configuration and targets.
- [Prometheus metric types](https://prometheus.io/docs/concepts/metric_types/) for counters, gauges, histograms, and summaries.
- [Grafana Docker installation](https://grafana.com/docs/grafana/latest/setup-grafana/installation/docker/) for running Grafana locally.
- [Grafana provisioning](https://grafana.com/docs/grafana/latest/administration/provisioning/) for loading data sources and dashboards from files.
