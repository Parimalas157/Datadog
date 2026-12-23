"""Unit tests for the core RCA engine (analyzer.py)."""
from __future__ import annotations

import pytest

from backend import analyzer


def test_closure_and_reverse_dependents():
    assert analyzer.closure("web") == {"checkout", "payments", "search", "auth", "db"}
    assert analyzer.closure("db") == set()
    assert analyzer.reverse_dependents("db") == ["checkout", "payments", "search", "web"]


def test_closure_handles_cycles():
    cyclic = {"a": ["b"], "b": ["c"], "c": ["a"]}
    assert analyzer.closure("a", cyclic) == {"b", "c"}
    assert analyzer.reverse_dependents("a", cyclic) == ["b", "c"]


@pytest.mark.parametrize("scenario", list(analyzer.SCENARIOS))
def test_simulate_and_analyze_finds_root_cause(scenario):
    data = analyzer.simulate(scenario, seed=42)
    result = analyzer.analyze(data)
    assert result is not None
    assert result["ranking"][0]["service"] == data["truth"]
    assert result["alerts_grouped"] + result["suppressed"] == result["alerts_total"]
    assert result["components"] if "components" in result else "components" in result["ranking"][0]
    comps = result["ranking"][0]["components"]
    assert set(comps) == {"timing", "impact", "logs", "deploy"}


def test_simulate_unknown_scenario_raises():
    with pytest.raises(ValueError, match="Unknown scenario"):
        analyzer.simulate("nonexistent_scenario")


def test_analyze_returns_none_when_healthy():
    healthy = {
        "scenario": "healthy_check",
        "series": {
            "web": [100.0 + (i % 3) for i in range(60)],
            "db": [80.0 + (i % 2) for i in range(60)],
        },
        "alerts": [],
        "logs": {},
        "deploys": [],
    }
    assert analyzer.analyze(healthy) is None


def test_detect_anomalies_handles_short_series():
    assert analyzer.detect_anomalies({"tiny": [10.0, 20.0]}) == {}
    series = {"api": [100.0, 100.0, 101.0, 99.0, 100.0, 100.0, 300.0, 350.0, 400.0, 420.0]}
    onset = analyzer.detect_anomalies(series)
    assert "api" in onset


def test_analyze_handles_missing_logs_and_deploys():
    series = {
        "db": [100.0 if i % 2 == 0 else 102.0 for i in range(30)] + [250.0 + i * 5 for i in range(30)],
        "web": [100.0 if i % 2 == 0 else 102.0 for i in range(35)] + [250.0 + i * 5 for i in range(25)],
    }
    result = analyzer.analyze(
        {
            "scenario": "minimal",
            "series": series,
            "alerts": [{"service": "db", "monitor": "p95 high", "severity": "critical", "t": 31}],
            "deps": {"web": ["db"], "db": []},
        }
    )
    assert result is not None
    assert result["ranking"][0]["service"] == "db"
    assert result["category"] == "Unknown"


def test_evaluate_returns_per_scenario_breakdown():
    report = analyzer.evaluate(n=5)
    assert report["runs"] == 5 * len(analyzer.SCENARIOS)
    assert report["top1_accuracy_pct"] >= 90.0
    assert set(report["by_scenario"]) == set(analyzer.SCENARIOS)


def test_generate_postmortem_markdown():
    data = analyzer.simulate("bad_deploy", seed=1)
    result = analyzer.analyze(data)
    assert result is not None
    result.update({"id": "abc123", "status": "acknowledged", "notes": "Rolled back v2.14.0"})
    md = analyzer.generate_postmortem_markdown(result)
    assert "# Incident Report: Bad deployment" in md
    assert "abc123" in md
    assert "Rolled back v2.14.0" in md
    assert "payments" in md
