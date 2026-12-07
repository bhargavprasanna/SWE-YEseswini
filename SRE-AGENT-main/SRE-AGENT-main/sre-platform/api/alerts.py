"""Alert ingestion: Prometheus Alertmanager webhook -> incident -> diagnosis -> proposal awaiting human approval.

This is the production entry point for the agent. An alert opens (or de-duplicates into) an incident, the existing
evidence-grounded diagnosis runs on live telemetry, a ranked and safety-gated proposal is stored, and the on-call
channel is notified. Nothing is executed here: R1/R2 actions always wait for `POST /api/remediation/execute` with
`approve_human_gate=true` from an authenticated operator.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Literal

import psycopg
from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from notify import notify_event


class AlertItem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    status: Literal["firing", "resolved"] = "firing"
    labels: dict[str, str] = Field(default_factory=dict)
    annotations: dict[str, str] = Field(default_factory=dict)
    fingerprint: str = Field(default="", max_length=128)


class AlertmanagerPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    alerts: list[AlertItem] = Field(default_factory=list, max_length=20)
    use_live_llm: bool = False


def alert_run_id(alert: AlertItem) -> str:
    key = alert.fingerprint or "-".join(f"{k}={v}" for k, v in sorted(alert.labels.items()))
    return "alert-" + re.sub(r"[^a-zA-Z0-9]+", "", key)[:24].lower().ljust(8, "0")


def scenario_slug(alert: AlertItem) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", alert.labels.get("alertname", "alert").lower())[:60] or "alert"


def install_alert_routes(
    app: FastAPI,
    database_url: str,
    prometheus_url: str,
    loki_url: str,
    verify: Callable[..., str],
) -> None:
    @app.post("/api/alerts/alertmanager", status_code=202, tags=["Alert ingestion"])
    def receive_alertmanager_webhook(payload: AlertmanagerPayload, user: str = Depends(verify)):
        from remediation.candidates import propose_remediation_for_run
        from remediation.execution_plans import build_execution_plan

        results: list[dict[str, Any]] = []
        for alert in payload.alerts:
            run_id = alert_run_id(alert)
            with psycopg.connect(database_url) as connection:
                existing = connection.execute(
                    "SELECT id, status FROM incidents WHERE run_id = %s ORDER BY id DESC LIMIT 1", (run_id,)
                ).fetchone()
                if alert.status == "resolved":
                    if existing and existing[1] != "resolved":
                        connection.execute(
                            "UPDATE incidents SET status = 'resolved', resolved_at = NOW(), updated_at = NOW() WHERE id = %s",
                            (existing[0],),
                        )
                    results.append({"run_id": run_id, "action": "resolved" if existing else "ignored_unknown_resolved_alert"})
                    continue
                if existing and existing[1] != "resolved":
                    results.append({"run_id": run_id, "action": "duplicate_ignored", "incident_id": existing[0]})
                    continue
                summary = alert.annotations.get("summary") or alert.labels.get("alertname", "alert")
                row = connection.execute(
                    "INSERT INTO incidents (run_id, scenario_id, description, actor, reason, environment) "
                    "VALUES (%s, %s, %s, %s, 'alertmanager', %s) RETURNING id",
                    (run_id, scenario_slug(alert), summary[:500], user, alert.labels.get("environment", "unspecified")[:60]),
                ).fetchone()
            assert row is not None
            item: dict[str, Any] = {"run_id": run_id, "action": "incident_opened", "incident_id": row[0]}
            notify_event({"kind": "alert_received", "alertname": alert.labels.get("alertname"), "severity": alert.labels.get("severity", "unknown"), "run_id": run_id})
            try:
                proposal = propose_remediation_for_run(
                    database_url=database_url,
                    prometheus_url=prometheus_url,
                    loki_url=loki_url,
                    run_id=run_id,
                    policy_mode="ml_ranker",
                    use_live_llm=payload.use_live_llm,
                    actor=user,
                )
                chosen = proposal["recommended_action"]
                item.update(
                    remediation_id=proposal["remediation_id"],
                    diagnosed_component=proposal["diagnosis"]["root_cause"]["component"],
                    recommended_action=chosen["action_id"],
                    risk_level=chosen["risk_level"],
                    status="awaiting_human_approval",
                    execution_plan=build_execution_plan(chosen["action_id"]),
                )
                notify_event(
                    {
                        "kind": "proposal_awaiting_approval",
                        "risk_level": chosen["risk_level"],
                        "action_id": chosen["action_id"],
                        "component": item["diagnosed_component"],
                        "run_id": run_id,
                        "remediation_id": proposal["remediation_id"],
                    }
                )
            except HTTPException as error:
                item.update(status="proposal_failed", proposal_error=str(error.detail))
            results.append(item)
        if not results:
            raise HTTPException(status_code=422, detail="Payload contained no alerts")
        return {"received": len(payload.alerts), "results": results}
