"""Integration-test fixtures. Needs PostgreSQL and Redis (e.g. `docker compose up -d db cache`).
Tests are skipped automatically when the database is not reachable."""
import os
import sys
import threading
import time
from pathlib import Path

import pytest

API_PORT = int(os.environ.get("TEST_API_PORT", "18000"))
os.environ.setdefault("DATABASE_URL", "postgresql://sre:sre_local_only@localhost:5432/sre_demo")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("DEMO_API_TOKEN", "local-dev-token")
os.environ["SELF_BASE_URL"] = f"http://127.0.0.1:{API_PORT}"
os.environ["PROMETHEUS_URL"] = "http://127.0.0.1:1"  # unreachable on purpose: tests use the in-process fallback
os.environ["LOKI_URL"] = ""
os.environ["GEMINI_API_KEY"] = ""
os.environ["RESULTS_DIR"] = str(Path(__import__("tempfile").mkdtemp(prefix="sre-results-")))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "api"))


@pytest.fixture(scope="session")
def server():
    import psycopg
    import uvicorn

    try:
        psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=2).close()
    except Exception as error:  # pragma: no cover
        if os.environ.get("REQUIRE_SERVICES") == "1":
            pytest.fail(f"PostgreSQL not reachable but REQUIRE_SERVICES=1: {error}")
        pytest.skip(f"PostgreSQL not reachable: {error}")
    import app as app_module

    config = uvicorn.Config(app_module.app, host="127.0.0.1", port=API_PORT, log_level="warning")
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    for _ in range(100):
        if srv.started:
            break
        time.sleep(0.1)
    else:  # pragma: no cover
        pytest.fail("test server did not start")
    yield f"http://127.0.0.1:{API_PORT}"
    srv.should_exit = True
    thread.join(timeout=5)


@pytest.fixture()
def client(server):
    import httpx

    faults = (
        "api_latency",
        "database_unavailable",
        "cache_unavailable",
        "api_error_spike",
        "partial_cache_degradation",
        "compound_db_latency",
        "api_worker_hang",
    )
    with httpx.Client(base_url=server, headers={"X-Demo-Token": os.environ["DEMO_API_TOKEN"]}, timeout=300) as c:
        for fault in faults:
            c.delete(f"/_test/faults/{fault}")
        yield c
        for fault in faults:
            c.delete(f"/_test/faults/{fault}")
