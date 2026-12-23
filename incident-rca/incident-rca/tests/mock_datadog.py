"""Standalone fake Datadog API (same endpoints/shapes) for key-free integration testing."""
from __future__ import annotations

import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi import FastAPI, Request

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.analyzer import simulate  # noqa: E402

SCENARIO = os.getenv("MOCK_SCENARIO", "bad_deploy")
SEED = int(os.getenv("MOCK_SEED", "1"))
DATA = simulate(SCENARIO, seed=SEED)

app = FastAPI(title="Mock Datadog API")


def _now() -> int:
    return int(time.time())


def _extract_service(text: str) -> str:
    match = re.search(r"service:([a-zA-Z0-9_.-]+)", text or "")
    if match:
        return match.group(1)
    return next(iter(DATA["series"]))


@app.get("/api/v1/query")
def query(query: str):
    svc = _extract_service(query)
    points = DATA["series"].get(svc, [])
    now = _now()
    return {
        "series": [
            {
                "pointlist": [
                    [(now - (len(points) - 1 - i) * 60) * 1000, v / 1000.0]
                    for i, v in enumerate(points)
                ]
            }
        ]
    }


@app.get("/api/v1/monitor")
def monitors():
    now = _now()
    return [
        {
            "name": a["monitor"],
            "tags": [f"service:{a['service']}"],
            "overall_state": "Alert" if a["severity"] == "critical" else "Warn",
            "overall_state_modified": datetime.fromtimestamp(
                now - (59 - a["t"]) * 60, timezone.utc
            ).isoformat(),
        }
        for a in DATA["alerts"]
    ]


@app.get("/api/v1/events")
def events():
    now = _now()
    return {
        "events": [
            {
                "title": f"Deploy {d['version']}",
                "tags": [f"service:{d['service']}"],
                "date_happened": now - d["minutes_ago"] * 60,
            }
            for d in DATA["deploys"]
        ]
    }


@app.post("/api/v2/logs/events/search")
async def logs(req: Request):
    body = await req.json()
    query_str = body.get("filter", {}).get("query", "")
    svc = _extract_service(query_str)
    return {"data": [{"attributes": {"message": m}} for m in DATA["logs"].get(svc, [])]}
