"""Pydantic request schemas for the IncidentOps API."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator


class AssistantRequest(BaseModel):
    message: str = Field(..., max_length=500, description="Question about the project or current incident")
    service: str | None = Field(default=None, max_length=120)

    @field_validator("message")
    @classmethod
    def validate_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Enter a question for the project assistant")
        return stripped


class IncidentUpdateRequest(BaseModel):
    status: Literal["open", "acknowledged", "resolved"] | None = None
    notes: str | None = Field(default=None, max_length=4000)


class AnalyzeRequest(BaseModel):
    scenario: str = Field(default="custom_telemetry", max_length=100)
    source: str = Field(default="custom", max_length=40)
    series: dict[str, list[float]]
    alerts: list[dict[str, Any]] = Field(default_factory=list)
    logs: dict[str, list[str]] = Field(default_factory=dict)
    deploys: list[dict[str, Any]] = Field(default_factory=list)
    deps: dict[str, list[str]] | None = None
    truth: str | None = None
    stream: bool = Field(default=True, description="Whether to stream events to connected SSE clients")
