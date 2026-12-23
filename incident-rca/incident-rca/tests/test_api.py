"""API integration tests for IncidentOps FastAPI backend."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.storage import IncidentStore


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "test_incidents.db"
    test_store = IncidentStore(db_path)
    monkeypatch.setattr(main, "store", test_store)
    monkeypatch.setenv("SIMULATE_ALERT_DELAY", "0")
    with TestClient(main.app) as tc:
        yield tc
    test_store.close()


def test_health_config_services_scenarios_knowledge(client):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"

    assert client.get("/api/config").status_code == 200
    svcs = client.get("/api/services").json()
    assert "deps" in svcs and "web" in svcs["deps"]

    scs = client.get("/api/scenarios").json()["scenarios"]
    assert len(scs) == 4

    kb = client.get("/api/knowledge").json()
    assert "problems" in kb and "incidents" in kb


def test_frontend_served(client):
    r = client.get("/")
    assert r.status_code == 200
    assert "IncidentOps" in r.text


def test_simulate_and_persist_crud_and_export(client):
    bad = client.post("/api/simulate/does_not_exist")
    assert bad.status_code == 404

    ok = client.post("/api/simulate/db_slow_query?seed=7")
    assert ok.status_code == 200
    assert ok.json()["status"] == "started"

    incidents = client.get("/api/incidents").json()
    assert len(incidents) >= 1
    inc_id = incidents[0]["id"]
    assert incidents[0]["ranking"][0]["service"] == "db"

    fetched = client.get(f"/api/incidents/{inc_id}")
    assert fetched.status_code == 200

    patched = client.patch(
        f"/api/incidents/{inc_id}",
        json={"status": "resolved", "notes": "Added index on orders.customer_id"},
    )
    assert patched.status_code == 200
    assert patched.json()["status"] == "resolved"
    assert patched.json()["notes"] == "Added index on orders.customer_id"

    filtered = client.get("/api/incidents?status=resolved").json()
    assert any(item["id"] == inc_id for item in filtered)

    md = client.get(f"/api/incidents/{inc_id}/export?format=md")
    assert md.status_code == 200
    assert "Added index on orders.customer_id" in md.text

    js = client.get(f"/api/incidents/{inc_id}/export?format=json")
    assert js.status_code == 200
    assert js.json()["id"] == inc_id

    deleted = client.delete(f"/api/incidents/{inc_id}")
    assert deleted.status_code == 200
    assert client.get(f"/api/incidents/{inc_id}").status_code == 404


def test_custom_analyze_endpoint(client):
    series = {
        "db": [100.0 if i % 2 == 0 else 101.0 for i in range(30)] + [250.0 + i * 6 for i in range(30)],
        "web": [100.0 if i % 2 == 0 else 101.0 for i in range(36)] + [250.0 + i * 6 for i in range(24)],
    }
    resp = client.post(
        "/api/analyze",
        json={
            "scenario": "unit_custom",
            "source": "custom",
            "series": series,
            "alerts": [{"service": "db", "monitor": "latency high", "severity": "critical", "t": 31}],
            "logs": {"db": ["slow query took 10s"], "web": ["upstream timeout"]},
            "deploys": [],
            "deps": {"web": ["db"], "db": []},
            "stream": False,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "analyzed"
    assert body["incident"]["ranking"][0]["service"] == "db"


def test_assistant_validation_and_responses(client):
    assert client.post("/api/assistant", json={"message": "   "}).status_code == 422
    assert client.post("/api/assistant", json={"message": "x" * 501}).status_code == 422

    pitch = client.post("/api/assistant", json={"message": "Give me an interview pitch"})
    assert pitch.status_code == 200
    assert "Server-Sent Events" in pitch.json()["answer"]

    hist = client.post("/api/assistant", json={"message": "How does SQLite history work?"})
    assert hist.status_code == 200
    assert "SQLite" in hist.json()["answer"]


def test_evaluate_endpoint(client):
    r = client.get("/api/evaluate?n=3")
    assert r.status_code == 200
    body = r.json()
    assert body["runs"] == 12
    assert "by_scenario" in body


def test_webhook_secret_enforced_when_configured(client, monkeypatch):
    monkeypatch.setenv("DD_WEBHOOK_SECRET", "top-secret")
    monkeypatch.delenv("DD_API_KEY", raising=False)
    monkeypatch.delenv("DD_APP_KEY", raising=False)

    assert client.post("/api/webhook/datadog").status_code == 401
    # Passes secret check, then fails cleanly because DD keys aren't set
    assert (
        client.post("/api/webhook/datadog", headers={"X-Webhook-Secret": "top-secret"}).status_code
        == 400
    )
