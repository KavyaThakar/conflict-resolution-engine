"""
The conflict resolution engine.

Design summary (see README for the full explanation):

- The engine never mutates state incrementally in arrival order. Instead it
  keeps the full set of distinct events it has ever received (keyed by
  event_id) and, whenever that set changes, recomputes the entire decision
  history from scratch by sorting all events chronologically and replaying
  them through the resolution rules. This is what makes the system:
    * deterministic  - output depends only on the *set* of events, never on
                        the order they arrived over the wire
    * replayable     - replaying a fixture file is the exact same code path
                        as normal ingestion
    * correct for
      out-of-order /
      late events    - a late event is simply inserted into its correct
                        chronological slot and the whole timeline downstream
                        of it is re-resolved
- "Overlap" between two events is defined as their timestamps being within
  OVERLAP_WINDOW of each other. This is a modelling simplification (the PRD
  does not define an exact window) and is called out in the README.
- The engine tracks a single "current" (active) animation event at a time.
  Walking the sorted timeline left-to-right, each event is compared against
  whatever is currently active:
    * no overlap with current      -> accepted, becomes the new current
    * overlap, same user & source  -> higher confidence wins
    * overlap, diff source, same
      user                         -> gesture wins if confidence > 0.7,
                                       else audio wins
    * overlap, different users     -> primary user wins (fallback: higher
                                       confidence, then earliest event_id)
  Duplicate event_ids are idempotent no-ops if the payload is identical, and
  a 409-worthy conflict if the payload differs (same id, different data).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Literal, Optional

from .models import EventIn

Decision = Literal["accepted", "rejected", "replaced"]

# Two events within this many milliseconds of each other are considered to
# "overlap" and therefore compete for the same slot in the animation state.
OVERLAP_WINDOW = timedelta(milliseconds=500)


class DuplicateConflictError(Exception):
    """Raised when an event_id is reused with a different payload."""

    def __init__(self, event_id: str):
        super().__init__(
            f"event_id '{event_id}' was already received with different content"
        )
        self.event_id = event_id


@dataclass
class AuditEntry:
    sequence: int
    event_id: str
    input_event: dict
    decision: Decision
    reason: str
    state_after: dict
    related_event_id: Optional[str] = None  # e.g. who replaced / was replaced

    def to_dict(self) -> dict:
        d = {
            "sequence": self.sequence,
            "event_id": self.event_id,
            "input_event": self.input_event,
            "decision": self.decision,
            "reason": self.reason,
            "state_after": self.state_after,
        }
        if self.related_event_id is not None:
            d["related_event_id"] = self.related_event_id
        return d


@dataclass
class EngineResult:
    event_id: str
    decision: Decision
    reason: str
    state: dict
    http_status: int


EMPTY_STATE = {
    "version": 0,
    "current_event_id": None,
    "user_id": None,
    "source_type": None,
    "content": None,
    "confidence": None,
    "timestamp": None,
}


class ConflictResolutionEngine:
    def __init__(self, primary_user_id: Optional[str] = None, overlap_window: timedelta = OVERLAP_WINDOW):
        self._events: dict[str, EventIn] = {}
        self.audit_log: list[AuditEntry] = []
        self.state: dict = dict(EMPTY_STATE)
        # If not given explicitly, the user of the chronologically-*earliest*
        # event becomes primary. This is computed in _recompute() (not here,
        # and not from arrival order) so that it is a pure function of the
        # event set - required for determinism regardless of arrival order.
        self._explicit_primary_user_id = primary_user_id
        self.primary_user_id = primary_user_id
        self._overlap_window = overlap_window

    # ------------------------------------------------------------------ #
    # Public API
    # ------------------------------------------------------------------ #
    def add_event(self, event: EventIn) -> EngineResult:
        existing = self._events.get(event.event_id)
        if existing is not None:
            if existing.canonical() == event.canonical():
                # Idempotent duplicate: no reprocessing needed.
                result = self._latest_result_for(event.event_id)
                return EngineResult(
                    event_id=event.event_id,
                    decision=result.decision,
                    reason=f"duplicate of already-processed event (idempotent no-op): {result.reason}",
                    state=self.state,
                    http_status=200,
                )
            raise DuplicateConflictError(event.event_id)

        self._events[event.event_id] = event
        self._recompute()
        result = self._latest_result_for(event.event_id)
        return EngineResult(
            event_id=event.event_id,
            decision=result.decision,
            reason=result.reason,
            state=self.state,
            http_status=200,
        )

    def get_state(self) -> dict:
        return self.state

    def get_audit_log(self) -> list[dict]:
        return [e.to_dict() for e in self.audit_log]

    # ------------------------------------------------------------------ #
    # Internals
    # ------------------------------------------------------------------ #
    def _latest_result_for(self, event_id: str) -> AuditEntry:
        for entry in reversed(self.audit_log):
            if entry.event_id == event_id:
                return entry
        raise KeyError(event_id)  # pragma: no cover - should never happen

    def _snapshot(self, current: Optional[EventIn], version: int) -> dict:
        if current is None:
            snap = dict(EMPTY_STATE)
            snap["version"] = version
            return snap
        return {
            "version": version,
            "current_event_id": current.event_id,
            "user_id": current.user_id,
            "source_type": current.source_type,
            "content": current.content,
            "confidence": current.confidence,
            "timestamp": current.timestamp,
        }

    def _overlaps(self, a: EventIn, b: EventIn) -> bool:
        return abs(a.parsed_timestamp - b.parsed_timestamp) <= self._overlap_window

    def _resolve_pair(self, new: EventIn, existing: EventIn) -> tuple[Literal["new", "existing"], str]:
        """Decide the winner between two temporally overlapping events."""
        if new.user_id != existing.user_id:
            primary = self.primary_user_id
            if new.user_id == primary and existing.user_id != primary:
                return "new", (
                    f"identity conflict: '{new.user_id}' is the primary user, "
                    f"outranks '{existing.user_id}'"
                )
            if existing.user_id == primary and new.user_id != primary:
                return "existing", (
                    f"identity conflict: '{existing.user_id}' is the primary user, "
                    f"outranks '{new.user_id}'"
                )
            # Neither (or ambiguously both) is the primary user - fall back to
            # confidence, then to the earlier event_id for a total order.
            if new.confidence != existing.confidence:
                winner = "new" if new.confidence > existing.confidence else "existing"
                return winner, (
                    "identity conflict with no primary-user distinction available; "
                    f"fell back to higher confidence ({new.confidence:.2f} vs {existing.confidence:.2f})"
                )
            winner = "new" if new.event_id < existing.event_id else "existing"
            return winner, (
                "identity conflict with no primary-user distinction and tied confidence; "
                "fell back to lexicographically-first event_id for a stable, deterministic result"
            )

        if new.source_type != existing.source_type:
            gesture_ev = new if new.source_type == "gesture" else existing
            audio_ev = new if new.source_type == "audio" else existing
            if gesture_ev.confidence > 0.7:
                winner = "new" if gesture_ev is new else "existing"
                return winner, (
                    f"source conflict: gesture confidence {gesture_ev.confidence:.2f} > 0.7, gesture wins over audio"
                )
            winner = "new" if audio_ev is new else "existing"
            return winner, (
                f"source conflict: gesture confidence {gesture_ev.confidence:.2f} <= 0.7, audio wins by default"
            )

        # Same user, same source type -> higher confidence wins.
        if new.confidence > existing.confidence:
            return "new", f"confidence conflict: {new.confidence:.2f} > {existing.confidence:.2f}"
        if existing.confidence > new.confidence:
            return "existing", f"confidence conflict: {existing.confidence:.2f} >= {new.confidence:.2f}, existing kept"
        return "existing", "confidence conflict: tied confidence, existing kept (first-seen priority)"

    def _recompute(self) -> None:
        """Rebuild audit_log and state from scratch from self._events.

        Deterministic by construction: sorting key is (timestamp, event_id),
        so the result depends only on the *set* of events, never on the
        order add_event() was called.
        """
        ordered = sorted(self._events.values(), key=lambda e: (e.parsed_timestamp, e.event_id))

        # Primary user is a pure function of the event set: the user_id of
        # the chronologically-earliest event, unless explicitly configured.
        if self._explicit_primary_user_id is not None:
            self.primary_user_id = self._explicit_primary_user_id
        elif ordered:
            self.primary_user_id = ordered[0].user_id

        audit: list[AuditEntry] = []
        current: Optional[EventIn] = None
        version = 0
        seq = 0

        def emit(ev: EventIn, decision: Decision, reason: str, related: Optional[str] = None) -> None:
            nonlocal seq
            seq += 1
            audit.append(
                AuditEntry(
                    sequence=seq,
                    event_id=ev.event_id,
                    input_event=ev.model_dump(),
                    decision=decision,
                    reason=reason,
                    state_after=self._snapshot(current, version),
                    related_event_id=related,
                )
            )

        for ev in ordered:
            if current is None:
                current = ev
                version += 1
                emit(ev, "accepted", "no active event yet; accepted as initial state")
                continue

            if not self._overlaps(ev, current):
                old = current
                current = ev
                version += 1
                delta_ms = abs((ev.parsed_timestamp - old.parsed_timestamp).total_seconds()) * 1000
                emit(
                    ev,
                    "accepted",
                    f"no temporal overlap with active event {old.event_id} "
                    f"(Δt={delta_ms:.0f}ms > {self._overlap_window.total_seconds() * 1000:.0f}ms window)",
                )
                continue

            winner, reason = self._resolve_pair(ev, current)
            if winner == "new":
                old = current
                current = ev
                version += 1
                emit(ev, "accepted", reason, related=old.event_id)
                emit(old, "replaced", f"superseded by {ev.event_id}: {reason}", related=ev.event_id)
            else:
                emit(ev, "rejected", reason, related=current.event_id)

        self.audit_log = audit
        self.state = self._snapshot(current, version)
