# Integrations

All of these are optional and off by default.

## Prometheus Alertmanager -> incident -> proposal

`POST /api/alerts/alertmanager` accepts the standard Alertmanager webhook body (an `operator` or `admin` session, or the service token). For each **firing** alert it opens an incident (`run_id = alert-<fingerprint>`), runs the evidence-grounded diagnosis on live telemetry, stores a ranked, safety-gated proposal and returns `status: awaiting_human_approval` together with a dry-run execution plan. A repeated firing alert is de-duplicated; a `resolved` alert closes the incident. **Nothing is executed**: an operator must approve through `POST /api/remediation/execute`.

Example receiver (not wired into `docker-compose.yml`):

```yaml
# alertmanager.yml
route:
  receiver: sre-agent
receivers:
  - name: sre-agent
    webhook_configs:
      - url: http://api:8000/api/alerts/alertmanager
        http_config:
          authorization: { type: Bearer, credentials: "<session token of an operator>" }
        send_resolved: true
```

Example alert rule:

```yaml
groups:
  - name: sre-agent
    rules:
      - alert: HighErrorRate
        expr: sum(rate(http_requests_total{status=~"5.."}[1m])) / sum(rate(http_requests_total[1m])) > 0.05
        for: 1m
        labels: { severity: page, service: api }
        annotations: { summary: "API 5xx rate above 5%" }
```

## Slack-compatible notifications

Set `NOTIFY_WEBHOOK_URL` to an incoming-webhook URL. The service posts `{"text": ..., "event": {...}}` when a proposal needs approval, when a remediation finishes and when an alert opens an incident. Delivery is fire-and-forget on a daemon thread with a 3 s timeout; a failing webhook is logged and never affects a request.

## LLM cost and latency

`GET /api/llm/usage?window_seconds=3600` reports calls, errors, p50 / p95 latency, prompt and completion tokens and, if `GEMINI_PRICE_PER_1M_INPUT` and `GEMINI_PRICE_PER_1M_OUTPUT` are set, the estimated cost. `LLM_MAX_CALLS_PER_HOUR` makes the service refuse (tool selection) or fall back (diagnosis) once the budget is spent.

## Kubernetes mapping (dry run only)

`GET /api/tools/{action_id}/plan?namespace=staging` returns the kubectl commands that would implement a tool on a real cluster, each with `--dry-run=server`, and `executable: false` for R3 or for a namespace outside the allow-list. The mapping is illustrative and has never been run against a cluster.

## Real infrastructure chaos

`POST /_test/chaos/pg_slow_query?seconds=1.5` (admin) makes the database read in `/api/summary` really run `pg_sleep`; `DELETE` clears it. `POST /_test/chaos/redis_pause?duration_ms=500` sends a real Redis `CLIENT PAUSE`. Tests assert that the endpoint's latency really changes.
