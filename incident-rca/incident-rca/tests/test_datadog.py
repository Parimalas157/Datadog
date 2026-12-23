"""Tests for the Datadog adapter (datadog.py) using the mock Datadog payload handlers."""
from __future__ import annotations

import json

import anyio
import httpx

from backend import analyzer, datadog as dd
from tests import mock_datadog


def test_fit_trims_and_pads():
    assert dd.fit([], 5) == [0.0] * 5
    assert dd.fit([10.0, 20.0], 4) == [10.0, 10.0, 10.0, 20.0]
    assert dd.fit([1.0, 2.0, 3.0, 4.0], 2) == [3.0, 4.0]


def test_service_of_extracts_tag():
    assert dd.service_of(["env:prod", "service:payments"]) == "payments"
    assert dd.service_of(["env:prod"]) is None
    assert dd.service_of(None) is None


def test_fetch_against_mock_datadog(monkeypatch):
    monkeypatch.setenv("DD_API_KEY", "test-key")
    monkeypatch.setenv("DD_APP_KEY", "test-app")
    monkeypatch.setenv("DD_BASE", "http://mock-datadog.local")
    monkeypatch.setenv("DD_SCALE", "1000")

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/query":
            return httpx.Response(200, json=mock_datadog.query(request.url.params["query"]))
        if path == "/api/v1/monitor":
            return httpx.Response(200, json=mock_datadog.monitors())
        if path == "/api/v1/events":
            return httpx.Response(200, json=mock_datadog.events())
        if path == "/api/v2/logs/events/search":
            body = json.loads(request.content.decode("utf-8"))
            svc = mock_datadog._extract_service(body.get("filter", {}).get("query", ""))
            msgs = mock_datadog.DATA["logs"].get(svc, [])
            return httpx.Response(200, json={"data": [{"attributes": {"message": m}} for m in msgs]})
        return httpx.Response(404, json={"detail": f"unexpected path: {path}"})

    async def _run():
        return await dd.fetch(analyzer.DEPS, transport=httpx.MockTransport(handler))

    data = anyio.run(_run)

    assert data["scenario"] == "live_datadog"
    assert data["source"] == "datadog"
    assert set(data["series"]) == set(analyzer.DEPS)
    assert all(len(v) == 60 for v in data["series"].values())

    result = analyzer.analyze(data)
    assert result is not None
    assert result["ranking"][0]["service"] == mock_datadog.DATA["truth"]


def test_fetch_tolerates_logs_and_events_errors(monkeypatch):
    monkeypatch.setenv("DD_API_KEY", "test-key")
    monkeypatch.setenv("DD_APP_KEY", "test-app")
    monkeypatch.setenv("DD_BASE", "http://mock-datadog.local")

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/query":
            return httpx.Response(200, json=mock_datadog.query(request.url.params["query"]))
        if path == "/api/v1/monitor":
            return httpx.Response(200, json=[])
        return httpx.Response(500, json={"error": "temporary failure"})

    async def _run():
        return await dd.fetch(analyzer.DEPS, transport=httpx.MockTransport(handler))

    data = anyio.run(_run)
    assert data["deploys"] == []
    assert all(v == ["no error logs"] for v in data["logs"].values())
