from fastapi.testclient import TestClient

from src.api import app, engine as global_engine
from src.engine import ConflictResolutionEngine


def fresh_client():
    # Reset the module-level engine before each test that needs a clean slate.
    import src.api as api_module

    api_module.engine = ConflictResolutionEngine()
    return TestClient(app)


def test_post_valid_event_returns_200():
    client = fresh_client()
    resp = client.post(
        "/events",
        json={
            "event_id": "e1",
            "timestamp": "2026-01-01T00:00:00Z",
            "source_type": "gesture",
            "user_id": "kavya",
            "content": "hello",
            "confidence": 0.8,
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["decision"] == "accepted"
    assert body["state"]["current_event_id"] == "e1"


def test_post_malformed_event_returns_400():
    client = fresh_client()
    resp = client.post(
        "/events",
        json={
            "event_id": "e1",
            "timestamp": "not-a-timestamp",
            "source_type": "gesture",
            "user_id": "kavya",
            "content": "hello",
            "confidence": 0.8,
        },
    )
    assert resp.status_code == 400


def test_post_missing_field_returns_400():
    client = fresh_client()
    resp = client.post(
        "/events",
        json={
            "timestamp": "2026-01-01T00:00:00Z",
            "source_type": "gesture",
            "user_id": "kavya",
            "content": "hello",
            "confidence": 0.8,
        },
    )
    assert resp.status_code == 400


def test_post_confidence_out_of_range_returns_400():
    client = fresh_client()
    resp = client.post(
        "/events",
        json={
            "event_id": "e1",
            "timestamp": "2026-01-01T00:00:00Z",
            "source_type": "gesture",
            "user_id": "kavya",
            "content": "hello",
            "confidence": 1.5,
        },
    )
    assert resp.status_code == 400


def test_post_duplicate_event_id_different_payload_returns_409():
    client = fresh_client()
    client.post(
        "/events",
        json={
            "event_id": "e1",
            "timestamp": "2026-01-01T00:00:00Z",
            "source_type": "gesture",
            "user_id": "kavya",
            "content": "hello",
            "confidence": 0.8,
        },
    )
    resp = client.post(
        "/events",
        json={
            "event_id": "e1",
            "timestamp": "2026-01-01T00:00:00Z",
            "source_type": "gesture",
            "user_id": "kavya",
            "content": "bye",  # different content, same event_id
            "confidence": 0.8,
        },
    )
    assert resp.status_code == 409


def test_state_and_audit_endpoints():
    client = fresh_client()
    client.post(
        "/events",
        json={
            "event_id": "e1",
            "timestamp": "2026-01-01T00:00:00Z",
            "source_type": "gesture",
            "user_id": "kavya",
            "content": "hello",
            "confidence": 0.8,
        },
    )
    state_resp = client.get("/state")
    audit_resp = client.get("/audit")
    assert state_resp.status_code == 200
    assert audit_resp.status_code == 200
    assert len(audit_resp.json()) == 1
