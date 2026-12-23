"""IncidentOps - FastAPI backend for AI Incident Root-Cause Analysis.

Supports both package execution (`uvicorn backend.main:app`) and direct
directory execution (`cd backend && uvicorn main:app`).
"""
from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse

try:
    from . import analyzer, config, datadog as dd
    from .schemas import AnalyzeRequest, AssistantRequest, IncidentUpdateRequest
    from .storage import IncidentStore
except ImportError:
    import analyzer
    import config
    import datadog as dd
    from schemas import AnalyzeRequest, AssistantRequest, IncidentUpdateRequest
    from storage import IncidentStore

logger = logging.getLogger("incidentops")
APP_VERSION = "2.0.0"

# Backward-compatible module-level exports (used by mock_datadog.py and tests)
DEPS = analyzer.DEPS
SERVICES = analyzer.SERVICES
SCENARIOS = analyzer.SCENARIOS
KEYWORDS = analyzer.KEYWORDS
FIXES = analyzer.FIXES
KNOWLEDGE = analyzer.KNOWLEDGE
closure = analyzer.closure
simulate = analyzer.simulate
analyze = analyzer.analyze

# Runtime state
subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
store = IncidentStore(config.get_db_path())
_started_at = time.time()
_active_replay_task: asyncio.Task[None] | None = None
_run_counter = 0


def _active_deps() -> dict[str, list[str]]:
    if dd is not None:
        try:
            loaded = dd.load_deps()
            if loaded:
                return loaded
        except Exception as exc:
            logger.warning("Failed to load deps.json, using default DEPS: %s", exc)
    return analyzer.DEPS


@asynccontextmanager
async def lifespan(_app: FastAPI):
    store.init()
    yield
    await _cancel_active_replay()


app = FastAPI(
    title="IncidentOps — Root-Cause Analyzer",
    version=APP_VERSION,
    description=(
        "Full-stack observability & incident triage workbench. Simulates or pulls Datadog telemetry, "
        "detects anomalies via baseline z-score, groups alerts along the dependency graph, ranks root "
        "causes with transparent evidence, persists incidents to SQLite, and streams updates over SSE."
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=config.get_cors_origins(),
    allow_methods=["*"],
    allow_headers=["*"],
)


async def publish(event: dict[str, Any]) -> None:
    for queue in list(subscribers):
        try:
            queue.put_nowait(event)
        except asyncio.QueueFull:
            subscribers.discard(queue)


async def _cancel_active_replay() -> None:
    global _active_replay_task
    task = _active_replay_task
    _active_replay_task = None
    if task and not task.done():
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


async def replay(data: dict[str, Any], *, run_id: int) -> None:
    try:
        result = analyzer.analyze(data)
        deps = data.get("deps") or _active_deps()
        await publish(
            {
                "type": "start",
                "run_id": run_id,
                "scenario": data.get("scenario", "unknown"),
                "source": data.get("source", "synthetic"),
                "series": data.get("series", {}),
                "deploys": data.get("deploys", []),
                "deps": deps,
            }
        )
        delay = config.get_simulate_alert_delay()
        for alert in data.get("alerts", []):
            await publish({"type": "alert", "run_id": run_id, **alert})
            if delay > 0:
                await asyncio.sleep(delay)
        if delay > 0:
            await asyncio.sleep(min(0.4, delay * 3))
        if result is None:
            await publish({"type": "healthy", "run_id": run_id})
            return
        saved = store.save(result)
        await publish({"type": "incident", "run_id": run_id, **saved})
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.exception("Replay task %s failed", run_id)
        await publish({"type": "error", "run_id": run_id, "message": str(exc)})


async def _start_replay(data: dict[str, Any]) -> int:
    global _active_replay_task, _run_counter
    await _cancel_active_replay()
    _run_counter += 1
    run_id = _run_counter
    _active_replay_task = asyncio.create_task(replay(data, run_id=run_id))
    return run_id


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "version": APP_VERSION,
        "uptime_seconds": round(time.time() - _started_at, 1),
        "incidents_stored": store.count(),
        "sse_subscribers": len(subscribers),
        "datadog_configured": bool(dd and dd.configured()),
    }


@app.get("/api/stream")
async def stream() -> StreamingResponse:
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=256)
    subscribers.add(queue)
    heartbeat = config.get_sse_heartbeat_seconds()

    async def event_generator():
        try:
            yield "retry: 2000\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=heartbeat)
                    yield f"data: {json.dumps(event)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            subscribers.discard(queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/scenarios")
def list_scenarios() -> dict[str, Any]:
    return {
        "scenarios": [
            {
                "id": sc_id,
                "label": meta["label"],
                "description": meta["description"],
                "category": meta["cat"],
                "expected_root": meta["root"],
            }
            for sc_id, meta in analyzer.SCENARIOS.items()
        ]
    }


@app.post("/api/simulate/{name}")
async def start_simulation(name: str, seed: int | None = Query(default=None)) -> dict[str, Any]:
    if name not in analyzer.SCENARIOS:
        raise HTTPException(404, f"unknown scenario, choose from {list(analyzer.SCENARIOS)}")
    deps = _active_deps()
    # Keep default graph when user's custom deps.json doesn't include scenario root
    scenario_root = analyzer.SCENARIOS[name]["root"]
    sim_deps = deps if scenario_root in deps else analyzer.DEPS
    data = analyzer.simulate(name, seed=seed, deps=sim_deps)
    run_id = await _start_replay(data)
    return {"status": "started", "scenario": name, "run_id": run_id}


@app.post("/api/analyze")
async def analyze_custom(payload: AnalyzeRequest) -> dict[str, Any]:
    data = payload.model_dump()
    if data["deps"] is None:
        data["deps"] = _active_deps()
    result = analyzer.analyze(data)
    if result is None:
        if payload.stream:
            await _start_replay(data)
        return {"status": "healthy", "incident": None}
    if payload.stream:
        run_id = await _start_replay(data)
        return {"status": "started", "run_id": run_id, "preview": result}
    saved = store.save(result)
    return {"status": "analyzed", "incident": saved}


@app.get("/api/config")
def get_config() -> dict[str, Any]:
    deps = _active_deps()
    return {
        "datadog_configured": bool(dd and dd.configured()),
        "deps_file": bool(config.get_deps_path().exists()),
        "services_count": len(deps),
        "webhook_secret_configured": bool(config.get_webhook_secret()),
        "db_path": str(store.db_path),
    }


@app.get("/api/services")
def get_services() -> dict[str, Any]:
    deps = _active_deps()
    return {
        "deps": deps,
        "services": [
            {
                "name": name,
                "depends_on": dependencies,
                "depended_by": analyzer.reverse_dependents(name, deps),
            }
            for name, dependencies in sorted(deps.items())
        ],
    }


@app.post("/api/assistant")
def assistant(payload: AssistantRequest) -> dict[str, Any]:
    question = payload.message
    text = question.lower()
    selected_service = payload.service
    recent = store.list_recent(limit=1)
    latest = recent[0] if recent else None

    if any(word in text for word in ("interview", "pitch", "tell me about", "introduce")):
        answer = (
            "Here's a concise interview answer you can make your own:\n\n"
            "\"I built an incident triage dashboard to help an on-call engineer move from a noisy "
            "alert burst to a defensible first response. It streams events to the browser over "
            "Server-Sent Events, detects latency anomalies, groups alerts against a service "
            "dependency graph, and ranks candidate causes using timing, blast radius, log "
            "evidence, and recent deployments. Each ranking shows its evidence and a runbook "
            "action, so the result is explainable rather than a black-box prediction. Incidents "
            "are persisted in SQLite with status tracking, notes, and Markdown postmortem export. "
            "The demo uses deterministic synthetic incidents; with Datadog credentials it can fetch "
            "Datadog telemetry. I also benchmark the ranking against known simulated causes. "
            "The main production follow-ups would be calibrated confidence, auth, "
            "and continuous ingestion with deduplication.\"\n\n"
            "Be ready to explain the trade-offs: the current score is a heuristic, not a "
            "statistically calibrated probability."
        )
    elif any(word in text for word in ("confidence", "probability", "score", "rank", "root cause")):
        answer = (
            "The ranking combines four evidence signals: degradation timing (35%), dependent "
            "service impact (30%), matching log keywords (25%), and a deployment in the last "
            "10 minutes (10%). Scores are normalized across the affected services for display. "
            "That percentage is a relative heuristic score—not a calibrated probability. Each "
            "candidate card now shows its exact component breakdown."
        )
    elif any(word in text for word in ("real time", "real-time", "realtime", "datadog", "live data", "live mode")):
        answer = (
            "The dashboard receives events live over an SSE connection with heartbeat keepalives. "
            "Scenario buttons stream deterministic simulated incidents for repeatable demos. "
            "Datadog mode fetches a current telemetry snapshot when you choose \"Analyze Datadog\" "
            "or receive a webhook at POST /api/webhook/datadog (optionally protected by "
            "DD_WEBHOOK_SECRET). It is not a continuous Datadog poller yet. Datadog mode needs "
            "DD_API_KEY, DD_APP_KEY, and a service graph in backend/deps.json."
        )
    elif any(word in text for word in ("current incident", "what happened", "what should i do", "fix", "next step")):
        if latest:
            root = latest["ranking"][0]
            answer = (
                f"Latest finding ({latest.get('status', 'open')}): {latest['summary']}\n"
                f"Leading candidate: {root['service']} ({root['probability']}% relative score).\n"
                f"Evidence: {', '.join(root.get('evidence') or []) or 'no strong evidence'}.\n"
                f"Suggested first action: {latest['fix']}\n\n"
                "Validate the candidate against current dashboards and logs before making a "
                "production change; this tool supports triage, it does not execute remediation."
            )
        else:
            answer = (
                "There is no completed incident saved yet. Start one of the scenario "
                "buttons or run a Datadog analysis; I can then summarize the leading candidate, "
                "evidence, and suggested first response."
            )
    elif any(word in text for word in ("history", "persist", "sqlite", "database", "postmortem", "export")):
        answer = (
            f"Incidents are persisted locally in SQLite ({store.count()} saved so far). "
            "From the Incident History card you can reload any past incident, update its status "
            "(open, acknowledged, resolved), add operator notes, delete records, or export a "
            "Markdown/JSON postmortem report."
        )
    elif any(word in text for word in ("service", "search", "application", "app", "graph", "dependency")):
        if selected_service:
            deps = _active_deps()
            direct = deps.get(selected_service, [])
            impacted = analyzer.reverse_dependents(selected_service, deps)
            answer = (
                f"The dashboard is currently focused on \"{selected_service}\". "
                f"It depends on: {', '.join(direct) or 'none'}. "
                f"Services impacted if it degrades: {', '.join(impacted) or 'none'}. "
                "Clear the search or click \"All\" to restore the full view."
            )
        else:
            answer = (
                "Use the \"Search services\" field or click any node in the Dependency Graph "
                "to focus that service across latency cards, alert rows, and root-cause rankings."
            )
    elif any(word in text for word in ("how", "workflow", "architecture", "work", "pipeline")):
        answer = (
            "The flow is: telemetry (simulated, custom JSON, or Datadog snapshot) -> per-service "
            "latency anomaly detection (two consecutive points above 4 sigma from the baseline) -> "
            "alert grouping and noise suppression -> root-cause ranking using timing, dependency "
            "impact, log matches, and recent deployments -> evidence, runbook suggestion, SQLite "
            "persistence, and Markdown postmortem export. FastAPI serves the API and pushes live "
            "updates over Server-Sent Events."
        )
    elif any(word in text for word in ("limitation", "production", "improve", "next")):
        answer = (
            "Current boundaries worth explaining honestly: synthetic scenarios are deterministic; "
            "Datadog is fetched on demand or via webhook rather than continuously polled; and the "
            "root-cause score is heuristic rather than calibrated. A production roadmap would "
            "add continuous ingestion with deduplication, Postgres, auth/RBAC, calibrated ML "
            "evaluation on labeled incidents, and audited human-approved remediation."
        )
    elif any(word in text for word in ("benchmark", "accuracy", "evaluate", "test")):
        answer = (
            "Choose \"Run benchmark\" to execute seeded simulations for each known failure "
            "scenario. The result reports overall and per-scenario top-1 accuracy, average alerts "
            "per incident, and alert noise suppressed. It measures this demo's synthetic cases—"
            "not performance on unseen production incidents."
        )
    else:
        answer = (
            "I can explain the incident workflow, root-cause scoring, dependency graph, SQLite "
            "history, postmortem export, benchmark, Datadog/demo sources, current incident, or "
            "help you prepare an interview pitch. Try asking: \"Give me a 60-second interview pitch\" "
            "or \"Is this truly real-time?\""
        )

    return {"answer": answer, "service": selected_service}


@app.post("/api/datadog/analyze")
@app.post("/api/webhook/datadog")
async def datadog_analyze(
    payload: dict[str, Any] | None = None,
    x_webhook_secret: str | None = Header(default=None),
) -> dict[str, Any]:
    expected_secret = config.get_webhook_secret()
    if expected_secret and x_webhook_secret != expected_secret:
        raise HTTPException(401, "Invalid or missing X-Webhook-Secret header")
    if dd is None:
        raise HTTPException(400, "datadog.py or httpx missing: run pip install -r backend/requirements.txt")
    if not dd.configured():
        raise HTTPException(400, "Set DD_API_KEY and DD_APP_KEY environment variables (or configure .env)")
    try:
        deps = dd.load_deps()
    except Exception as exc:
        raise HTTPException(400, f"Invalid backend/deps.json: {exc}")
    if not deps:
        raise HTTPException(400, "Create backend/deps.json with your service dependency graph")
    try:
        data = await dd.fetch(deps)
    except Exception as exc:
        raise HTTPException(502, f"Datadog API error: {exc}")
    run_id = await _start_replay(data)
    return {"status": "started", "run_id": run_id, "alerts": len(data["alerts"])}


@app.get("/api/knowledge")
def get_knowledge() -> dict[str, Any]:
    return analyzer.KNOWLEDGE


@app.get("/api/incidents")
def list_incidents(
    limit: int = Query(default=20, ge=1, le=200),
    status: Literal["open", "acknowledged", "resolved"] | None = Query(default=None),
) -> list[dict[str, Any]]:
    return store.list_recent(limit=limit, status=status)


@app.get("/api/incidents/{incident_id}")
def get_incident(incident_id: str) -> dict[str, Any]:
    incident = store.get(incident_id)
    if incident is None:
        raise HTTPException(404, f"Incident '{incident_id}' not found")
    return incident


@app.patch("/api/incidents/{incident_id}")
def update_incident(incident_id: str, payload: IncidentUpdateRequest) -> dict[str, Any]:
    updated = store.update(incident_id, status=payload.status, notes=payload.notes)
    if updated is None:
        raise HTTPException(404, f"Incident '{incident_id}' not found")
    return updated


@app.delete("/api/incidents/{incident_id}")
def delete_incident(incident_id: str) -> dict[str, Any]:
    if not store.delete(incident_id):
        raise HTTPException(404, f"Incident '{incident_id}' not found")
    return {"deleted": True, "id": incident_id}


@app.get("/api/incidents/{incident_id}/export")
def export_incident(
    incident_id: str,
    format: Literal["md", "json"] = Query(default="md"),
):
    incident = store.get(incident_id)
    if incident is None:
        raise HTTPException(404, f"Incident '{incident_id}' not found")
    if format == "json":
        return JSONResponse(
            content=incident,
            headers={"Content-Disposition": f'attachment; filename="incident-{incident_id}.json"'},
        )
    markdown = analyzer.generate_postmortem_markdown(incident)
    return PlainTextResponse(
        content=markdown,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="incident-{incident_id}.md"'},
    )


@app.get("/api/evaluate")
def run_evaluation(n: int = Query(default=25, ge=1, le=200)) -> dict[str, Any]:
    return analyzer.evaluate(n=n)


HERE = Path(__file__).resolve().parent
FRONTEND = next(
    (p for p in [HERE.parent / "frontend" / "index.html", HERE / "index.html"] if p.exists()),
    HERE.parent / "frontend" / "index.html",
)


@app.get("/")
def index() -> FileResponse:
    if not FRONTEND.exists():
        raise HTTPException(404, "frontend/index.html not found")
    return FileResponse(FRONTEND)
