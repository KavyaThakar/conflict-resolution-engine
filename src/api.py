"""
Local REST API for the conflict resolution engine.

Run with:
    uvicorn src.api:app --reload

Endpoints:
    POST /events   -> ingest one event
    GET  /state    -> current versioned animation state
    GET  /audit    -> full decision / audit log
    POST /reset    -> clear all state (useful for demos / manual testing)
"""
from __future__ import annotations

from fastapi import FastAPI, HTTPException
from pydantic import ValidationError

from .engine import ConflictResolutionEngine, DuplicateConflictError
from .models import EventIn

app = FastAPI(title="Sign Language Conflict Resolution Engine", version="1.0.0")

# Single in-memory engine instance for the life of the process. This is
# intentional: constraints rule out external databases / distributed state,
# and the engine is fully deterministic and replayable from the audit log.
engine = ConflictResolutionEngine()


@app.post("/events", status_code=200)
def post_event(payload: dict):
    try:
        event = EventIn(**payload)
    except ValidationError as exc:
        # exc.errors() can contain non-JSON-serializable context (e.g. the
        # original exception object from a custom validator), so build a
        # clean, serializable summary instead of passing errors() through.
        details = [
            {"field": ".".join(str(p) for p in e["loc"]), "message": e["msg"]}
            for e in exc.errors()
        ]
        raise HTTPException(status_code=400, detail=details)

    try:
        result = engine.add_event(event)
    except DuplicateConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    return {
        "event_id": result.event_id,
        "decision": result.decision,
        "reason": result.reason,
        "state": result.state,
    }


@app.get("/state")
def get_state():
    return engine.get_state()


@app.get("/audit")
def get_audit():
    return engine.get_audit_log()


@app.post("/reset")
def reset():
    global engine
    engine = ConflictResolutionEngine()
    return {"status": "reset"}
