"""Core incident simulation, anomaly detection, alert grouping, and RCA scoring engine."""
from __future__ import annotations

import random
from typing import Any

# Default service -> services it depends on
DEPS: dict[str, list[str]] = {
    "web": ["checkout", "search", "auth"],
    "checkout": ["payments", "db"],
    "payments": ["db"],
    "search": ["db"],
    "auth": [],
    "db": [],
}
SERVICES = list(DEPS)
MONITORS = ["p95 latency high", "5xx error rate", "request timeouts", "apdex low"]

SCENARIOS: dict[str, dict[str, Any]] = {
    "db_slow_query": dict(
        label="Slow database",
        description="Unindexed query exhausts the Postgres connection pool and cascades up to web.",
        root="db",
        cat="DB slow query / pool exhaustion",
        deploy=None,
        logs=["slow query took 8.2s on orders table", "connection pool exhausted (50/50)"],
        kw=["slow query", "pool exhausted"],
        fix="Add the missing index on orders.customer_id, kill long-running queries, temporarily raise the pool size.",
    ),
    "bad_deploy": dict(
        label="Bad deployment",
        description="Payments release v2.14.0 introduces NullPointerExceptions right after rollout.",
        root="payments",
        cat="Bad deployment",
        deploy="v2.14.0",
        logs=["NullPointerException in PaymentHandler", "deploy v2.14.0 finished, errors rising"],
        kw=["nullpointer", "deploy v"],
        fix="Roll back payments to the previous release, then open a bug ticket with the stack trace.",
    ),
    "memory_leak": dict(
        label="Memory leak",
        description="Checkout heap climbs to 97%, triggering OOMKilled restarts and latency spikes.",
        root="checkout",
        cat="Memory leak / OOM",
        deploy=None,
        logs=["OOMKilled: container restarted", "heap usage 97% of limit"],
        kw=["oomkilled", "heap usage"],
        fix="Restart affected pods, raise the memory limit short-term, capture a heap dump to find the leak.",
    ),
    "cert_expired": dict(
        label="Expired certificate",
        description="Expired TLS certificate breaks auth handshakes and stalls dependent web requests.",
        root="auth",
        cat="Expired TLS certificate",
        deploy=None,
        logs=["TLS handshake failed: certificate expired", "x509 certificate has expired"],
        kw=["certificate expired", "tls handshake"],
        fix="Renew and deploy the certificate, then add a certificate-expiry monitor (30 days ahead).",
    ),
}

KEYWORDS: dict[str, list[str]] = {s["cat"]: s["kw"] for s in SCENARIOS.values()}
FIXES: dict[str, str] = {s["cat"]: s["fix"] for s in SCENARIOS.values()}

KNOWLEDGE: dict[str, Any] = {
    "problems": {
        "Monitoring and alerting": [
            "Alert fatigue: noisy or duplicate alerts",
            "Flapping monitors that trigger and resolve repeatedly",
            "Wrong thresholds: false positives or missed incidents",
            "Monitors stuck in 'No Data' (broken agent or tag change)",
        ],
        "Data and agent": [
            "Datadog Agent stopped, crashed or outdated",
            "Missing metrics, logs or traces (network, firewall, API key)",
            "Log pipeline misconfigured: logs not parsed or indexed",
            "High-cardinality tags: slow dashboards, high custom-metrics bill",
        ],
        "Cost and performance": [
            "Log volume spikes causing unexpected billing",
            "Slow dashboards or queries from heavy widgets",
            "APM trace sampling dropping important traces",
        ],
        "Integrations": [
            "Broken AWS, Kubernetes, Slack or PagerDuty integrations",
            "Expired credentials or changed IAM permissions",
        ],
    },
    "incidents": [
        {"incident": "API latency spike", "root_cause": "Slow database query, missing index or exhausted connection pool"},
        {"incident": "5xx error rate jump", "root_cause": "Bad deployment, config change or failing downstream service"},
        {"incident": "High CPU or memory", "root_cause": "Memory leak, traffic surge or runaway process"},
        {"incident": "Pod restarts / OOMKilled", "root_cause": "Memory limit too low or a leak"},
        {"incident": "Service unavailable", "root_cause": "Dependency outage, DNS failure or expired certificate"},
        {"incident": "Disk full", "root_cause": "Log growth without rotation"},
        {"incident": "Alert storm", "root_cause": "One upstream failure cascading into many monitors"},
    ],
}

SCORE_WEIGHTS = {
    "timing": 0.35,
    "impact": 0.30,
    "logs": 0.25,
    "deploy": 0.10,
}


def closure(service: str, deps: dict[str, list[str]] | None = None, seen: set[str] | None = None) -> set[str]:
    """All services that `service` depends on, transitively (cycle-safe)."""
    graph = deps if deps is not None else DEPS
    visited = set()
    stack = list(graph.get(service, []))
    while stack:
        dep = stack.pop()
        if dep != service and dep not in visited:
            visited.add(dep)
            stack.extend(graph.get(dep, []))
    return visited


def reverse_dependents(service: str, deps: dict[str, list[str]] | None = None) -> list[str]:
    """All services that directly or transitively depend on `service`."""
    graph = deps if deps is not None else DEPS
    return sorted(other for other in graph if other != service and service in closure(other, graph))


def simulate(name: str, seed: int | None = None, deps: dict[str, list[str]] | None = None) -> dict[str, Any]:
    """Generate a deterministic synthetic incident scenario."""
    if name not in SCENARIOS:
        raise ValueError(f"Unknown scenario '{name}'. Choose from {list(SCENARIOS)}")
    graph = deps if deps is not None else DEPS
    services = list(graph)
    rng = random.Random(seed)
    sc = SCENARIOS[name]
    root, t0 = sc["root"], 35

    onset_true: dict[str, int] = {root: t0}
    for s in services:
        if s != root and root in closure(s, graph):
            onset_true[s] = t0 + rng.randint(3, 6)

    series: dict[str, list[float]] = {}
    for s in services:
        x = [rng.gauss(100, 6) for _ in range(60)]
        if s in onset_true:
            for i in range(onset_true[s], 60):
                x[i] += (i - onset_true[s] + 1) * rng.uniform(15, 25)
        series[s] = [round(v, 1) for v in x]

    alerts: list[dict[str, Any]] = []
    for s, t in onset_true.items():
        for k in range(rng.randint(4, 7)):
            alerts.append(
                dict(
                    service=s,
                    monitor=rng.choice(MONITORS),
                    severity=rng.choice(["warn", "critical"]),
                    t=min(59, t + k + rng.randint(0, 2)),
                )
            )
    quiet = [s for s in services if s not in onset_true]
    for _ in range(rng.randint(3, 6)):
        if quiet:
            alerts.append(
                dict(
                    service=rng.choice(quiet),
                    monitor="CPU > 80% (flapping)",
                    severity="warn",
                    t=rng.randint(5, 55),
                )
            )
    alerts.sort(key=lambda a: a["t"])

    logs = {s: ["GET /health 200"] for s in services}
    for s in onset_true:
        logs[s] = ["upstream timeout after 5000ms"]
    logs[root] = list(sc["logs"])

    deploys = [
        dict(
            service=rng.choice(quiet or services),
            version=f"v1.{rng.randint(1, 9)}.0",
            minutes_ago=rng.randint(120, 600),
        )
    ]
    if sc["deploy"]:
        deploys.append(
            dict(service=root, version=sc["deploy"], minutes_ago=rng.randint(2, 8))
        )
    return dict(
        scenario=name,
        source="synthetic",
        truth=root,
        series=series,
        alerts=alerts,
        logs=logs,
        deploys=deploys,
        deps=graph,
    )


def detect_anomalies(
    series: dict[str, list[float]],
    *,
    baseline_points: int = 30,
    sigma_threshold: float = 4.0,
    consecutive: int = 2,
) -> dict[str, int]:
    """Detect anomaly onset index per service using baseline z-score."""
    onset: dict[str, int] = {}
    for s, values in series.items():
        if not values or len(values) < consecutive + 2:
            continue
        base_len = min(baseline_points, max(2, len(values) // 2))
        base = values[:base_len]
        mu = sum(base) / len(base)
        variance = sum((v - mu) ** 2 for v in base) / len(base)
        sd = variance ** 0.5 or 1.0
        for i in range(base_len, len(values) - consecutive + 1):
            if all((values[i + offset] - mu) / sd > sigma_threshold for offset in range(consecutive)):
                onset[s] = i
                break
    return onset


def analyze(data: dict[str, Any]) -> dict[str, Any] | None:
    """Run anomaly detection, alert grouping, root-cause ranking, and runbook lookup."""
    deps = data.get("deps") or DEPS
    series = data.get("series") or {}
    alerts = data.get("alerts") or []
    logs_map = data.get("logs") or {}
    deploys = data.get("deploys") or []

    onset = detect_anomalies(series)
    if not onset:
        return None

    grouped = [a for a in alerts if a.get("service") in onset]
    suppressed = len(alerts) - len(grouped)

    lo, hi = min(onset.values()), max(onset.values())
    scores: dict[str, dict[str, Any]] = {}
    for s in onset:
        timing = 1.0 - (onset[s] - lo) / (hi - lo + 1)
        dependents = [o for o in onset if o != s and s in closure(o, deps)]
        impact = len(dependents) / max(len(onset) - 1, 1)

        service_logs = logs_map.get(s) or []
        hits = {
            cat: sum(kw in line.lower() for line in service_logs for kw in kws)
            for cat, kws in KEYWORDS.items()
        }
        cat, hit_count = max(hits.items(), key=lambda kv: kv[1])
        log_score = min(hit_count, 2) / 2.0
        recent_deploy = any(
            d.get("service") == s and float(d.get("minutes_ago", 9999)) <= 10 for d in deploys
        )

        ev: list[str] = []
        if onset[s] == lo:
            ev.append(f"degraded first (minute {onset[s]})")
        if dependents:
            ev.append(f"{len(dependents)} dependent service(s) degraded after it")
        if hit_count:
            ev.append(f"logs match: {cat}")
        if recent_deploy:
            ev.append("deployment in the last 10 minutes")

        components = {
            "timing": round(SCORE_WEIGHTS["timing"] * timing, 4),
            "impact": round(SCORE_WEIGHTS["impact"] * impact, 4),
            "logs": round(SCORE_WEIGHTS["logs"] * log_score, 4),
            "deploy": round(SCORE_WEIGHTS["deploy"] * (1.0 if recent_deploy else 0.0), 4),
        }
        scores[s] = dict(
            raw=sum(components.values()),
            components=components,
            cat=cat if hit_count else None,
            evidence=ev,
        )

    total = sum(v["raw"] for v in scores.values()) or 1.0
    ranking = sorted(
        [
            dict(
                service=s,
                probability=round(v["raw"] / total * 100, 1),
                category=v["cat"],
                evidence=v["evidence"],
                components=v["components"],
            )
            for s, v in scores.items()
        ],
        key=lambda r: (-r["probability"], r["service"]),
    )
    top = ranking[0]
    cat = top["category"] or "Unknown"
    fix = FIXES.get(cat, "Investigate manually: no matching runbook found.")
    affected = sorted(onset, key=lambda svc: (onset[svc], svc))
    summary = (
        f"{len(grouped)} alerts grouped into 1 incident ({suppressed} noisy alerts suppressed). "
        f"{len(onset)} services degraded: {', '.join(affected)}. "
        f"Most likely root cause: {top['service']} ({cat}, {top['probability']}% relative score)."
    )
    scenario = data.get("scenario", "unknown")
    source = data.get("source") or ("datadog" if scenario == "live_datadog" else "synthetic")
    return dict(
        scenario=scenario,
        source=source,
        affected=affected,
        onset=onset,
        alerts_total=len(alerts),
        alerts_grouped=len(grouped),
        suppressed=suppressed,
        ranking=ranking,
        category=cat,
        summary=summary,
        fix=fix,
        truth=data.get("truth"),
        deploys=deploys,
        deps=deps,
    )


def evaluate(n: int = 25) -> dict[str, Any]:
    """Benchmark the analyzer on n seeded simulations per scenario."""
    safe_n = max(1, min(int(n), 200))
    ok = runs = alerts_in = suppressed = 0
    by_scenario: dict[str, dict[str, Any]] = {}

    for name in SCENARIOS:
        sc_ok = sc_alerts = sc_suppressed = 0
        for seed in range(safe_n):
            data = simulate(name, seed)
            result = analyze(data)
            runs += 1
            if result is None:
                alerts_in += len(data["alerts"])
                sc_alerts += len(data["alerts"])
                continue
            matched = result["ranking"][0]["service"] == data["truth"]
            ok += int(matched)
            sc_ok += int(matched)
            alerts_in += result["alerts_total"]
            sc_alerts += result["alerts_total"]
            suppressed += result["suppressed"]
            sc_suppressed += result["suppressed"]
        by_scenario[name] = dict(
            label=SCENARIOS[name]["label"],
            runs=safe_n,
            top1_accuracy_pct=round(sc_ok / safe_n * 100, 1),
            noise_suppressed_pct=round((sc_suppressed / sc_alerts * 100) if sc_alerts else 0.0, 1),
        )

    return dict(
        runs=runs,
        top1_accuracy_pct=round((ok / runs * 100) if runs else 0.0, 1),
        avg_alerts_per_incident=round((alerts_in / runs) if runs else 0.0, 1),
        noise_suppressed_pct=round((suppressed / alerts_in * 100) if alerts_in else 0.0, 1),
        by_scenario=by_scenario,
    )


def generate_postmortem_markdown(incident: dict[str, Any]) -> str:
    """Format an incident record as a shareable Markdown postmortem report."""
    ranking = incident.get("ranking") or []
    top = ranking[0] if ranking else {"service": "unknown", "probability": 0.0}
    lines = [
        f"# Incident Report: {incident.get('category', 'Unknown')}",
        "",
        f"- **Incident ID:** `{incident.get('id', 'n/a')}`",
        f"- **Created:** {incident.get('created_at', 'n/a')}",
        f"- **Status:** {incident.get('status', 'open')}",
        f"- **Source:** {incident.get('source', 'synthetic')}",
        f"- **Scenario:** `{incident.get('scenario', 'unknown')}`",
        f"- **Top Root-Cause Candidate:** `{top['service']}` ({top['probability']}% relative score)",
        f"- **Alerts:** {incident.get('alerts_grouped', 0)} grouped / {incident.get('alerts_total', 0)} total ({incident.get('suppressed', 0)} noise suppressed)",
        f"- **Affected Services:** {', '.join(incident.get('affected') or []) or 'none'}",
        "",
        "## Summary",
        incident.get("summary", ""),
        "",
        "## Ranked Root-Cause Candidates",
    ]
    for idx, item in enumerate(ranking, start=1):
        ev = "; ".join(item.get("evidence") or []) or "no strong evidence"
        lines.append(
            f"{idx}. **{item['service']}** — {item['probability']}% relative score ({item.get('category') or 'No category'}) — {ev}"
        )
    lines.extend(
        [
            "",
            "## Suggested First Response",
            incident.get("fix", ""),
        ]
    )
    if incident.get("notes"):
        lines.extend(["", "## Operator Notes", incident["notes"]])
    if incident.get("truth"):
        matched = top["service"] == incident["truth"]
        lines.extend(
            [
                "",
                "## Synthetic Validation",
                f"Expected root cause: `{incident['truth']}` — {'Matched' if matched else 'Did not match'}.",
            ]
        )
    lines.append("")
    return "\n".join(lines)
