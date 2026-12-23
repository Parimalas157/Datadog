"""Datadog API adapter. Pulls live data and converts it to the analyzer's input format.

Env vars:
  DD_API_KEY, DD_APP_KEY   required
  DD_SITE                  default datadoghq.com (e.g. datadoghq.eu, us5.datadoghq.com)
  DD_METRIC                metric query template, %s = service name
  DD_SCALE                 multiply values (trace durations are in seconds -> 1000 gives ms)
  DD_BASE                  override base URL (used for the local mock server)
Service dependency graph comes from backend/deps.json: {"web": ["checkout"], "checkout": []}
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

try:
    from . import config
except ImportError:
    import config


def configured() -> bool:
    return bool(os.getenv("DD_API_KEY") and os.getenv("DD_APP_KEY"))


def load_deps(path: Path | None = None) -> dict[str, list[str]] | None:
    target = path or config.get_deps_path()
    if not target.exists():
        return None
    data = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{target} must contain a JSON object mapping service -> [dependencies]")
    return {str(k): [str(d) for d in (v or [])] for k, v in data.items()}


def fit(points: list[float], n: int = 60) -> list[float]:
    """Trim or front-pad a series to exactly n points."""
    if not points:
        return [0.0] * n
    trimmed = points[-n:]
    return [trimmed[0]] * (n - len(trimmed)) + trimmed


def service_of(tags: list[str] | None) -> str | None:
    for tag in tags or []:
        if isinstance(tag, str) and tag.startswith("service:"):
            return tag.split(":", 1)[1]
    return None


def _parse_iso_timestamp(value: str | None, fallback: float) -> float:
    if not value:
        return fallback
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return fallback


async def fetch(
    deps: dict[str, list[str]],
    minutes: int = 60,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Fetch a point-in-time telemetry snapshot from Datadog (or a compatible mock server)."""
    now = int(time.time())
    base_url = config.get_dd_base_url()
    metric_tpl = config.get_dd_metric_template()
    scale = config.get_dd_scale()
    headers = {
        "DD-API-KEY": os.environ["DD_API_KEY"],
        "DD-APPLICATION-KEY": os.environ["DD_APP_KEY"],
    }

    async with httpx.AsyncClient(
        base_url=base_url,
        headers=headers,
        timeout=20.0,
        transport=transport,
    ) as client:
        series: dict[str, list[float]] = {}
        logs: dict[str, list[str]] = {}
        for service in deps:
            query = metric_tpl % service if "%s" in metric_tpl else metric_tpl
            resp = await client.get(
                "/api/v1/query",
                params={"from": now - minutes * 60, "to": now, "query": query},
            )
            resp.raise_for_status()
            sers = resp.json().get("series") or [{}]
            raw_points = sers[0].get("pointlist") or []
            pts = [
                float(p[1]) * scale
                for p in raw_points
                if isinstance(p, (list, tuple)) and len(p) >= 2 and p[1] is not None
            ]
            series[service] = [round(v, 1) for v in fit(pts)]

            try:
                lr = await client.post(
                    "/api/v2/logs/events/search",
                    json={
                        "filter": {
                            "query": f"service:{service} status:error",
                            "from": "now-15m",
                            "to": "now",
                        },
                        "page": {"limit": 5},
                    },
                )
                lr.raise_for_status()
                messages = [
                    d.get("attributes", {}).get("message", "")
                    for d in lr.json().get("data", [])
                    if d.get("attributes", {}).get("message")
                ]
                logs[service] = messages or ["no error logs"]
            except Exception:
                logs[service] = ["no error logs"]

        alerts: list[dict[str, Any]] = []
        mr = await client.get("/api/v1/monitor")
        mr.raise_for_status()
        for monitor in mr.json():
            svc = service_of(monitor.get("tags"))
            state = monitor.get("overall_state")
            if state in ("Alert", "Warn") and svc in deps:
                ts = _parse_iso_timestamp(monitor.get("overall_state_modified"), fallback=float(now))
                alerts.append(
                    dict(
                        service=svc,
                        monitor=monitor.get("name", "Unnamed monitor"),
                        severity="critical" if state == "Alert" else "warn",
                        t=max(0, min(59, 59 - int((now - ts) / 60))),
                    )
                )
        alerts.sort(key=lambda a: a["t"])

        deploys: list[dict[str, Any]] = []
        try:
            er = await client.get("/api/v1/events", params={"start": now - 6 * 3600, "end": now})
            er.raise_for_status()
            for event in er.json().get("events", []):
                svc = service_of(event.get("tags"))
                title = str(event.get("title", ""))
                happened = event.get("date_happened")
                if svc and "deploy" in title.lower() and happened is not None:
                    deploys.append(
                        dict(
                            service=svc,
                            version=title,
                            minutes_ago=max(0, int((now - float(happened)) / 60)),
                        )
                    )
        except Exception:
            deploys = []

    return dict(
        scenario="live_datadog",
        source="datadog",
        truth=None,
        series=series,
        alerts=alerts,
        logs=logs,
        deploys=deploys,
        deps=deps,
    )
