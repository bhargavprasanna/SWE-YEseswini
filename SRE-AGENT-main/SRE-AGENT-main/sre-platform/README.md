# SRE Agent sample service (Weeks 1–7)

This small local stack demonstrates the request path:

```text
Browser → Nginx frontend → FastAPI → PostgreSQL + Redis
```

## Run it

From this directory, run:

```powershell
docker compose up --build
```

Then open `http://localhost:8080`, select **Check service**, and confirm the page shows a message from PostgreSQL and the cached value from Redis. The API health endpoint is at `http://localhost:8000/health`.

Stop the stack with `Ctrl+C`, then run `docker compose down`. To also remove the local database volume and its demo data, use `docker compose down -v`.

## What each piece does

- `frontend/`: static page served by Nginx
- `api/`: FastAPI application; reads PostgreSQL and writes/reads Redis
- `db`: PostgreSQL stores the sample message
- `cache`: Redis stores the API's most recent read

The credentials and `X-Demo-Token` in `docker-compose.yml` are fixed demo-only values for this local exercise. The API is published on loopback only. Do not reuse the credentials or demo token outside the sample app or add real credentials to the repository.

The dashboard now reads latency and 5xx metrics from Prometheus. JSON contracts, mock telemetry, the diagnosis prompt, and learning reports live in `schemas/`, `examples/`, `prompts/`, and `docs/`.

## Learning checkpoints: the sample service

- Identify the four containers and the network path between them.
- Explain why the API waits for the database health check.
- Use `docker compose ps` to inspect service state and `docker compose logs api` to read API logs.
- Compare the API's `/health` response with `/api/summary`.

## Observability and fault injection

Start or refresh the full stack with `docker compose up --build -d`. Prometheus is at `http://localhost:9090`; Grafana is at `http://localhost:3000` with the local demo login `admin` / `local_grafana_only`. The data source and starter dashboard are provisioned from this project's files.

The API exposes Prometheus metrics at `/metrics`, a Prometheus-backed view at `/api/telemetry`, and evidence values at `/api/diagnosis/evidence`. The dashboard buttons activate reversible in-process faults and clear them. Fault events are written to PostgreSQL. The database/cache faults simulate dependency failures in the API and do not stop or modify those containers.

The service token, the built-in local login accounts and the Grafana password are fixed local-learning values (see `docs/SECURITY.md` for how to set real ones). Ports bind to loopback. Do not use these values outside the local demo.

## Tests
From the repo root run `make test` (publishes Postgres/Redis ports via `docker-compose.test.yml`, then runs every test; a skipped integration test counts as a failure). Without Docker, start your own Postgres and Redis and run `pip install -r requirements-dev.txt && pytest tests`.
See `../CHANGELOG.md` for what changed in each release and `docs/` for the numbered guides, `SECURITY.md` and `INTEGRATIONS.md`.
