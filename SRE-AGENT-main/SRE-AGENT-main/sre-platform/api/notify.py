"""Outbound notifications (Slack-compatible incoming webhook).

`notify_event` never raises and never blocks a request: delivery runs on a daemon thread with a short timeout and every
failure is only logged. With `NOTIFY_WEBHOOK_URL` unset the call is a no-op, so tests and local runs stay silent.
The same JSON (`{"text": ..., "event": {...}}`) works for Slack, Mattermost, and any webhook receiver that ignores
unknown keys.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Any
from urllib.error import URLError
from urllib.request import Request, urlopen

log = logging.getLogger("sre.notify")
DELIVERY_TIMEOUT_SECONDS = 3.0


def format_event(event: dict[str, Any]) -> str:
    kind = event.get("kind", "event")
    if kind == "proposal_awaiting_approval":
        return (
            f":rotating_light: *Approval needed* ({event.get('risk_level')}): `{event.get('action_id')}` proposed for "
            f"{event.get('component')} on incident `{event.get('run_id')}` (remediation `{event.get('remediation_id')}`)."
        )
    if kind == "remediation_finished":
        icon = ":white_check_mark:" if event.get("outcome_status") == "success" else ":x:"
        return (
            f"{icon} Remediation `{event.get('remediation_id')}` finished: *{event.get('outcome_status')}* "
            f"(action `{event.get('action_id')}`, approved by {event.get('actor')}, MTTR {event.get('actual_mttr_seconds')} s)."
        )
    if kind == "alert_received":
        return f":bell: Alert `{event.get('alertname')}` ({event.get('severity')}) opened incident `{event.get('run_id')}`."
    return f"SRE agent event: {json.dumps(event, default=str)[:300]}"


def _post(url: str, body: bytes) -> bool:
    try:
        request = Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
        with urlopen(request, timeout=DELIVERY_TIMEOUT_SECONDS) as response:  # noqa: S310 - operator-configured URL
            return 200 <= response.status < 300
    except (URLError, TimeoutError, OSError, ValueError) as error:
        log.warning("notification delivery failed: %s", error)
        return False


def notify_event(event: dict[str, Any], wait: bool = False) -> bool:
    """Fire-and-forget. Returns True when delivery was attempted (and, with wait=True, succeeded)."""
    url = os.environ.get("NOTIFY_WEBHOOK_URL", "").strip()
    if not url:
        return False
    body = json.dumps({"text": format_event(event), "event": event}, default=str).encode("utf-8")
    if wait:
        return _post(url, body)
    threading.Thread(target=_post, args=(url, body), daemon=True).start()
    return True
