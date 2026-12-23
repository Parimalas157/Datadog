"""SQLite persistence layer for incident history (stdlib only)."""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class IncidentStore:
    """Thread-safe SQLite store for analyzed incidents."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = str(db_path)
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self.init()

    def _connect(self) -> sqlite3.Connection:
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = self._connect()
        return self._conn

    def init(self) -> None:
        with self._lock:
            conn = self._get_conn()
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS incidents (
                    id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    scenario TEXT NOT NULL,
                    source TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'open',
                    category TEXT NOT NULL,
                    top_service TEXT NOT NULL,
                    top_score REAL NOT NULL,
                    alerts_total INTEGER NOT NULL,
                    alerts_grouped INTEGER NOT NULL,
                    suppressed INTEGER NOT NULL,
                    summary TEXT NOT NULL,
                    fix TEXT NOT NULL,
                    truth TEXT,
                    notes TEXT NOT NULL DEFAULT '',
                    payload_json TEXT NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_incidents_created_at ON incidents(created_at DESC)"
            )
            conn.commit()

    def _row_to_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        payload = json.loads(row["payload_json"])
        payload.update(
            {
                "id": row["id"],
                "created_at": row["created_at"],
                "scenario": row["scenario"],
                "source": row["source"],
                "status": row["status"],
                "category": row["category"],
                "alerts_total": row["alerts_total"],
                "alerts_grouped": row["alerts_grouped"],
                "suppressed": row["suppressed"],
                "summary": row["summary"],
                "fix": row["fix"],
                "truth": row["truth"],
                "notes": row["notes"],
            }
        )
        return payload

    def save(self, incident: dict[str, Any]) -> dict[str, Any]:
        incident_id = incident.get("id") or uuid.uuid4().hex[:12]
        created_at = incident.get("created_at") or utc_now_iso()
        status = incident.get("status") or "open"
        notes = incident.get("notes") or ""
        source = incident.get("source") or (
            "datadog" if incident.get("scenario") == "live_datadog" else "synthetic"
        )
        ranking = incident.get("ranking") or []
        top = ranking[0] if ranking else {"service": "unknown", "probability": 0.0}

        record = dict(incident)
        record.update(
            {
                "id": incident_id,
                "created_at": created_at,
                "status": status,
                "notes": notes,
                "source": source,
            }
        )
        payload_json = json.dumps(record)

        with self._lock:
            conn = self._get_conn()
            conn.execute(
                """
                INSERT INTO incidents (
                    id, created_at, scenario, source, status, category,
                    top_service, top_score, alerts_total, alerts_grouped,
                    suppressed, summary, fix, truth, notes, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    incident_id,
                    created_at,
                    record["scenario"],
                    source,
                    status,
                    record.get("category", "Unknown"),
                    top["service"],
                    float(top["probability"]),
                    int(record.get("alerts_total", 0)),
                    int(record.get("alerts_grouped", 0)),
                    int(record.get("suppressed", 0)),
                    record.get("summary", ""),
                    record.get("fix", ""),
                    record.get("truth"),
                    notes,
                    payload_json,
                ),
            )
            conn.commit()
        return record

    def list_recent(self, limit: int = 20, status: str | None = None) -> list[dict[str, Any]]:
        safe_limit = max(1, min(int(limit), 200))
        with self._lock:
            conn = self._get_conn()
            if status:
                rows = conn.execute(
                    "SELECT * FROM incidents WHERE status = ? ORDER BY created_at DESC LIMIT ?",
                    (status, safe_limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM incidents ORDER BY created_at DESC LIMIT ?",
                    (safe_limit,),
                ).fetchall()
        return [self._row_to_dict(row) for row in rows]

    def get(self, incident_id: str) -> dict[str, Any] | None:
        with self._lock:
            conn = self._get_conn()
            row = conn.execute("SELECT * FROM incidents WHERE id = ?", (incident_id,)).fetchone()
        return self._row_to_dict(row) if row else None

    def update(
        self,
        incident_id: str,
        *,
        status: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any] | None:
        existing = self.get(incident_id)
        if existing is None:
            return None
        new_status = status if status is not None else existing["status"]
        new_notes = notes if notes is not None else existing["notes"]
        existing["status"] = new_status
        existing["notes"] = new_notes
        with self._lock:
            conn = self._get_conn()
            conn.execute(
                "UPDATE incidents SET status = ?, notes = ?, payload_json = ? WHERE id = ?",
                (new_status, new_notes, json.dumps(existing), incident_id),
            )
            conn.commit()
        return existing

    def delete(self, incident_id: str) -> bool:
        with self._lock:
            conn = self._get_conn()
            cur = conn.execute("DELETE FROM incidents WHERE id = ?", (incident_id,))
            conn.commit()
            return cur.rowcount > 0

    def count(self) -> int:
        with self._lock:
            conn = self._get_conn()
            row = conn.execute("SELECT COUNT(*) FROM incidents").fetchone()
        return int(row[0]) if row else 0

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
