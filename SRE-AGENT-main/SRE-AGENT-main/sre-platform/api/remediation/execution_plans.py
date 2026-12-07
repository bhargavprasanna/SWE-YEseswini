"""How each sandbox tool would map onto a real platform (illustrative, dry-run only, never executed here).

The agent in this repository acts on switches inside a local sandbox. A reviewer's obvious question is "what would
this do on a real cluster?". `build_execution_plan` answers it with the equivalent Kubernetes commands, always with
`--dry-run=server`, restricted to an allow-list of namespaces, and refuses anything the safety gate refuses (R3, or a
namespace outside the allow-list). Nothing in this module runs a command; it only describes one, so it is safe to
call from request handlers and unit-testable without a cluster. A real executor would be a separate, audited
component that consumes these plans after the same human approval.
"""

from __future__ import annotations

import os
import re
from typing import Any

from remediation.tools import REMEDIATION_TOOLS

_DEFAULT_ALLOWED = "staging,staging-local-sandbox"
_NAME = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")

# action_id -> argument templates for kubectl (namespace is injected; `{ns}` is never user-controlled free text)
_TEMPLATES: dict[str, list[list[str]]] = {
    "query_health_and_logs": [["get", "pods", "-l", "app=api", "-o", "wide"], ["logs", "deployment/api", "--tail=100"]],
    "disable_api_latency_switch": [["set", "env", "deployment/api", "FAULT_API_LATENCY-"]],
    "clear_api_error_switch": [["set", "env", "deployment/api", "FAULT_API_ERRORS-"]],
    "flush_cache_hot_keys": [["exec", "deploy/cache", "--", "redis-cli", "--scan", "--pattern", "hot:*"]],
    "restore_cache_connection": [["rollout", "restart", "deployment/api"]],
    "restart_cache_service": [["rollout", "restart", "statefulset/cache"]],
    "restore_database_connection": [["rollout", "restart", "deployment/api"]],
    "restart_api_worker": [["rollout", "restart", "deployment/api"]],
}


def allowed_namespaces() -> set[str]:
    return {n.strip() for n in os.environ.get("K8S_ALLOWED_NAMESPACES", _DEFAULT_ALLOWED).split(",") if n.strip()}


def build_execution_plan(action_id: str, namespace: str = "staging") -> dict[str, Any]:
    tool = REMEDIATION_TOOLS.get(action_id)
    if tool is None:
        raise KeyError(f"unknown action {action_id}")
    if tool["risk_level"] == "R3":
        return {"action_id": action_id, "executable": False, "reason": "R3 actions are never planned for execution", "commands": []}
    if not _NAME.match(namespace) or namespace not in allowed_namespaces():
        return {"action_id": action_id, "executable": False, "reason": f"namespace '{namespace}' is not in the allow-list {sorted(allowed_namespaces())}", "commands": []}
    templates = _TEMPLATES.get(action_id)
    if not templates:
        return {"action_id": action_id, "executable": False, "reason": "no platform mapping defined for this tool", "commands": []}
    commands = []
    for args in templates:
        read_only = args[0] in {"get", "logs"}
        parts = ["kubectl", "-n", namespace, *args]
        if not read_only:
            parts.append("--dry-run=server")
        commands.append(" ".join(parts))
    return {
        "action_id": action_id,
        "risk_level": tool["risk_level"],
        "executable": True,
        "requires_human_approval": tool["risk_level"] in {"R1", "R2"},
        "dry_run": True,
        "commands": commands,
        "note": "Illustrative mapping. Commands are described, never executed, by this service.",
    }
