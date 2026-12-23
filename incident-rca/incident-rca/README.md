# IncidentOps — AI Incident Root-Cause Analyzer

Full-stack incident triage and root-cause analysis workbench built with **FastAPI**, **Server-Sent Events (SSE)**, **SQLite**, a **Datadog API adapter**, and a zero-build web dashboard.

It simulates (or fetches from Datadog / custom JSON telemetry) metrics, alerts, logs, and deployments; detects anomalies via baseline z-score; groups alerts against your service dependency graph; ranks root-cause candidates with exact score breakdowns; persists incidents with operator notes and statuses; exports Markdown/JSON postmortems; and streams events live to the browser.

## Project structure

```text
incident-rca/
├── run.bat / run.sh          One-click start (creates .venv, installs deps, runs server)
├── run_mock_datadog.bat      Start local mock Datadog API for key-free testing
├── .env.example              Environment variable template
├── .gitignore                Ignores .venv, .env, SQLite data, caches
├── pyproject.toml            Package & pytest configuration
├── Dockerfile                Production container image (with healthcheck)
├── docker-compose.yml        App + optional mock Datadog profile
├── backend/
│   ├── __init__.py
│   ├── config.py             Environment & .env loader (stdlib only)
│   ├── schemas.py            Pydantic v2 request validation models
│   ├── storage.py            Thread-safe SQLite incident persistence
│   ├── analyzer.py           Simulation, z-score anomaly detection, RCA scoring, postmortems
│   ├── datadog.py            Datadog API v1/v2 snapshot adapter
│   ├── deps.json             Service dependency graph configuration
│   ├── main.py               FastAPI app, SSE stream, REST API, copilot
│   ├── requirements.txt      Runtime dependencies (fastapi, uvicorn, httpx)
│   └── requirements-dev.txt  Dev/test dependencies (includes pytest)
├── frontend/
│   └── index.html            IncidentOps dashboard (SVG dependency graph, live feed, history, copilot)
└── tests/
    ├── __init__.py
    ├── mock_datadog.py       Fake Datadog API server (multi-scenario)
    ├── test_analyzer.py      Unit tests for closure, simulation, anomaly detection, RCA & postmortem
    ├── test_api.py           FastAPI endpoint, CRUD, export, validation & SSE tests
    └── test_datadog.py       Datadog adapter tests against mock FastAPI app
```

## Quick start (requires Python 3.10+)

### Windows
Double-click `run.bat` (or run `.\run.bat` from PowerShell / Command Prompt).

### macOS / Linux
```bash
chmod +x run.sh
./run.sh
```

### Manual start (using an existing Python environment)
```bash
python -m pip install -r backend/requirements.txt
python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Then open:
- Dashboard: http://127.0.0.1:8000
- Interactive API docs (Swagger): http://127.0.0.1:8000/docs
- Health check: http://127.0.0.1:8000/api/health

### Docker
```bash
docker compose up --build
```
To include the mock Datadog server:
```bash
docker compose --profile mock up --build
```

## Testing live Datadog mode without keys

1. Terminal 1 — start the fake Datadog server:
   ```bash
   python -m uvicorn tests.mock_datadog:app --host 127.0.0.1 --port 9000
   ```
   (Windows shortcut: `run_mock_datadog.bat`. Set `MOCK_SCENARIO=db_slow_query|bad_deploy|memory_leak|cert_expired` to test different failures.)
2. Terminal 2 — configure env vars (or copy `.env.example` to `.env`):
   ```bash
   # PowerShell
   $env:DD_BASE="http://127.0.0.1:9000"
   $env:DD_API_KEY="demo"
   $env:DD_APP_KEY="demo"
   python -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
   ```
3. Click **Analyze Datadog** in the dashboard.

## Real Datadog configuration

Copy `.env.example` to `.env` and fill in:
```env
DD_API_KEY=your_datadog_api_key
DD_APP_KEY=your_datadog_app_key
DD_SITE=datadoghq.com
DD_METRIC=avg:trace.http.request.duration{service:%s}
DD_SCALE=1000
DD_WEBHOOK_SECRET=optional_shared_secret
```
Edit `backend/deps.json` with your service dependency graph and tag Datadog monitors/events with `service:<name>`.

## API endpoints

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/health` | Liveness, version, uptime, DB count, SSE subscribers |
| `GET` | `/api/config` | Current config flags (Datadog configured, deps file, DB path) |
| `GET` | `/api/services` | Dependency graph (`deps`) and per-service upstream/downstream lists |
| `GET` | `/api/scenarios` | Available synthetic simulation scenarios |
| `POST` | `/api/simulate/{name}` | Start simulated incident (`?seed=42` optional) |
| `POST` | `/api/analyze` | Analyze custom JSON telemetry directly |
| `GET` | `/api/stream` | Live Server-Sent Events stream (with heartbeat keepalives) |
| `GET` | `/api/incidents` | List persisted incidents from SQLite (`?limit=20&status=open`) |
| `GET` | `/api/incidents/{id}` | Fetch a single saved incident |
| `PATCH` | `/api/incidents/{id}` | Update incident `status` (`open`/`acknowledged`/`resolved`) or `notes` |
| `DELETE` | `/api/incidents/{id}` | Delete a saved incident |
| `GET` | `/api/incidents/{id}/export` | Download postmortem (`?format=md` or `?format=json`) |
| `POST` | `/api/assistant` | Grounded project & incident copilot |
| `POST` | `/api/datadog/analyze` | Fetch live Datadog snapshot and analyze |
| `POST` | `/api/webhook/datadog` | Webhook trigger (validates `X-Webhook-Secret` if set) |
| `GET` | `/api/evaluate` | Synthetic benchmark (`?n=25`, overall + per-scenario breakdown) |
| `GET` | `/api/knowledge` | Common Datadog problems & incident patterns |

## Run automated tests

```bash
python -m pip install -r backend/requirements-dev.txt
pytest
```

## How the RCA pipeline works

1. **Anomaly detection:** latency > 4σ above the baseline window for 2 consecutive points.
2. **Alert grouping:** alerts on degraded services form one incident; unrelated alerts are suppressed as noise.
3. **Root-cause scoring (transparent heuristic, not a calibrated probability):**
   - **35% timing** (degraded first)
   - **30% impact** (dependent services degraded)
   - **25% log match** (runbook keyword match)
   - **10% deploy** (deployment within last 10 minutes)
4. **Runbook & persistence:** maps the matched category to a suggested first response, saves to SQLite, and supports status tracking, operator notes, and Markdown/JSON postmortem export.

## Troubleshooting

- **"localhost refused to connect":** start the server and keep the terminal open.
- **"python not found":** install Python 3.10+ from python.org and tick **Add to PATH**.
- **Port busy:** set `PORT=8080` before running `run.bat` / `run.sh`, or pass `--port 8080` to `uvicorn`.
- **Database reset:** stop the server and delete `data/incidents.db`; it will be recreated on next start.
