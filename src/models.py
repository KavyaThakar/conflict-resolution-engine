"""
Event models for the conflict resolution engine.

An Event represents a single unit of input from either the audio pipeline
(speech-to-sign) or the gesture pipeline (sign-to-speech). Events are the
only thing that ever crosses the system boundary (via POST /events or a
fixture file loaded by the CLI) - everything else (state, audit log) is
derived from the set of Events the engine has seen.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class EventIn(BaseModel):
    """Wire format for an incoming event, exactly as specified in the PRD."""

    event_id: str = Field(min_length=1)
    timestamp: str  # ISO 8601 string, validated below
    source_type: Literal["audio", "gesture"]
    user_id: str = Field(min_length=1)
    content: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)

    @field_validator("timestamp")
    @classmethod
    def _validate_timestamp(cls, v: str) -> str:
        # Raises ValueError (-> pydantic ValidationError -> 400) if unparsable.
        _parse_iso8601(v)
        return v

    @property
    def parsed_timestamp(self) -> datetime:
        return _parse_iso8601(self.timestamp)

    def canonical(self) -> dict:
        """Used to compare two events with the same event_id for idempotency."""
        return self.model_dump()


def _parse_iso8601(value: str) -> datetime:
    s = value.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        # Treat naive timestamps as UTC so comparisons are always well-defined.
        from datetime import timezone

        dt = dt.replace(tzinfo=timezone.utc)
    return dt
