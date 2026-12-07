"""Offline evaluation of the synthetic multi-stack noisy log parser (Nginx/Postgres/Redis format)."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))
from remediation.log_replay import evaluate_log_replay_dataset  # noqa: E402

result = evaluate_log_replay_dataset()
print(json.dumps(result, indent=2))
