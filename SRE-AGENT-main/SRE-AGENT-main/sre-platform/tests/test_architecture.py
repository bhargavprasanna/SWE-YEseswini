"""Offline architecture and UI-contract tests:
- Domain-named modules (`telemetry.py`, `diagnosis/`, `bandit.py`, `remediation/`)
- Real infrastructure chaos module (`remediation/chaos.py`)
- UI-to-API JSON contract verification (prevents field-name drift like ml_model vs model_metrics)
- SSE endpoint registration
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))


def test_domain_named_modules_and_diagnosis_package_exist():
    api = Path(__file__).resolve().parents[1] / "api"
    assert (api / "telemetry.py").exists()
    assert (api / "bandit.py").exists()
    for mod in ("__init__.py", "loki.py", "analyzer.py", "features.py", "routes.py"):
        assert (api / "diagnosis" / mod).exists(), f"Missing diagnosis/{mod}"
    assert not list(api.glob("week*.py")), "no module may be named after a course week"
    assert not list(api.glob("**/*week*.py"))


def test_grafana_dashboards_use_domain_names():
    gd = Path(__file__).resolve().parents[1] / "grafana" / "dashboards"
    assert (gd / "observability.json").exists()
    assert (gd / "diagnosis-logs.json").exists()


def test_real_chaos_pg_slow_query_state_and_clamping():
    from remediation.chaos import clear_pg_slow_query, enable_pg_slow_query
    res = enable_pg_slow_query(2.0)
    assert res["active"] is True and res["seconds"] == 2.0
    assert enable_pg_slow_query(99.0)["seconds"] == 5.0
    assert clear_pg_slow_query()["active"] is False


def test_ui_contract_matches_backend_remediation_and_sse_endpoints():
    app_dir = Path(__file__).resolve().parents[1]
    html = (app_dir / "frontend" / "index.html").read_text(encoding="utf-8")
    assert "d.ml_model" in html
    assert "d.recent_remediations" in html
    assert "/api/stream/telemetry" in html
    app_py = (app_dir / "api" / "app.py").read_text(encoding="utf-8")
    assert "/api/stream/telemetry" in app_py
    assert "/_test/chaos/pg_slow_query" in app_py
    assert "/_test/chaos/redis_pause" in app_py
