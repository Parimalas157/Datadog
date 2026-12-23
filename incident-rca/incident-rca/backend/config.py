"""Configuration and lightweight .env loader (no external dependencies)."""
from __future__ import annotations

import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BACKEND_DIR.parent


def load_env_file(path: Path | None = None) -> None:
    """Load KEY=VALUE pairs from a .env file without overriding existing env vars."""
    env_path = path or (PROJECT_ROOT / ".env")
    if not env_path.is_file():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


load_env_file()


def get_db_path() -> Path:
    raw = os.getenv("DB_PATH")
    if raw:
        return Path(raw)
    return PROJECT_ROOT / "data" / "incidents.db"


def get_deps_path() -> Path:
    raw = os.getenv("DEPS_PATH")
    if raw:
        return Path(raw)
    return BACKEND_DIR / "deps.json"


def get_cors_origins() -> list[str]:
    raw = os.getenv("CORS_ORIGINS", "*").strip()
    if not raw or raw == "*":
        return ["*"]
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


def get_dd_base_url() -> str:
    override = os.getenv("DD_BASE")
    if override:
        return override.rstrip("/")
    site = os.getenv("DD_SITE", "datadoghq.com").strip() or "datadoghq.com"
    return f"https://api.{site}"


def get_dd_metric_template() -> str:
    return os.getenv("DD_METRIC", "avg:trace.http.request.duration{service:%s}")


def get_dd_scale() -> float:
    try:
        return float(os.getenv("DD_SCALE", "1000"))
    except ValueError:
        return 1000.0


def get_webhook_secret() -> str | None:
    secret = os.getenv("DD_WEBHOOK_SECRET", "").strip()
    return secret or None


def get_simulate_alert_delay() -> float:
    try:
        return max(0.0, float(os.getenv("SIMULATE_ALERT_DELAY", "0.12")))
    except ValueError:
        return 0.12


def get_sse_heartbeat_seconds() -> float:
    try:
        return max(1.0, float(os.getenv("SSE_HEARTBEAT_SECONDS", "15")))
    except ValueError:
        return 15.0
