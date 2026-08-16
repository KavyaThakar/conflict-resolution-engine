import pytest

from src.engine import ConflictResolutionEngine, DuplicateConflictError
from src.models import EventIn


def ev(event_id, ts, source_type, user_id, content, confidence):
    return EventIn(
        event_id=event_id,
        timestamp=ts,
        source_type=source_type,
        user_id=user_id,
        content=content,
        confidence=confidence,
    )


# --------------------------------------------------------------------- #
# Duplicate / idempotent events
# --------------------------------------------------------------------- #
def test_duplicate_event_is_idempotent():
    engine = ConflictResolutionEngine()
    e1 = ev("e1", "2026-01-01T00:00:00Z", "gesture", "kavya", "hello", 0.8)

    r1 = engine.add_event(e1)
    r2 = engine.add_event(e1)  # identical payload, same id

    assert r1.decision == "accepted"
    assert r2.decision == "accepted"
    assert "idempotent" in r2.reason
    # State must not change (no version bump) on the duplicate.
    assert engine.get_state()["version"] == 1


def test_duplicate_event_id_with_different_payload_raises_conflict():
    engine = ConflictResolutionEngine()
    e1 = ev("e1", "2026-01-01T00:00:00Z", "gesture", "kavya", "hello", 0.8)
    e1_changed = ev("e1", "2026-01-01T00:00:00Z", "gesture", "kavya", "bye", 0.8)

    engine.add_event(e1)
    with pytest.raises(DuplicateConflictError):
        engine.add_event(e1_changed)


# --------------------------------------------------------------------- #
# Overlapping events, same user, same source
# --------------------------------------------------------------------- #
def test_overlap_same_user_same_source_higher_confidence_wins():
    engine = ConflictResolutionEngine()
    low = ev("e1", "2026-01-01T00:00:00.000Z", "gesture", "kavya", "sorry", 0.4)
    high = ev("e2", "2026-01-01T00:00:00.200Z", "gesture", "kavya", "thanks", 0.9)

    engine.add_event(low)
    r2 = engine.add_event(high)

    assert r2.decision == "accepted"
    state = engine.get_state()
    assert state["current_event_id"] == "e2"
    audit = engine.get_audit_log()
    replaced = [a for a in audit if a["event_id"] == "e1" and a["decision"] == "replaced"]
    assert len(replaced) == 1


def test_overlap_same_user_same_source_lower_confidence_rejected():
    engine = ConflictResolutionEngine()
    high = ev("e1", "2026-01-01T00:00:00.000Z", "gesture", "kavya", "thanks", 0.9)
    low = ev("e2", "2026-01-01T00:00:00.200Z", "gesture", "kavya", "sorry", 0.4)

    engine.add_event(high)
    r2 = engine.add_event(low)

    assert r2.decision == "rejected"
    assert engine.get_state()["current_event_id"] == "e1"


# --------------------------------------------------------------------- #
# Overlapping events, different sources
# --------------------------------------------------------------------- #
def test_overlap_different_source_high_confidence_gesture_wins():
    engine = ConflictResolutionEngine()
    audio = ev("e1", "2026-01-01T00:00:00.000Z", "audio", "kavya", "fine", 0.6)
    gesture = ev("e2", "2026-01-01T00:00:00.200Z", "gesture", "kavya", "done", 0.85)

    engine.add_event(audio)
    r2 = engine.add_event(gesture)

    assert r2.decision == "accepted"
    assert engine.get_state()["current_event_id"] == "e2"


def test_overlap_different_source_low_confidence_gesture_loses_to_audio():
    engine = ConflictResolutionEngine()
    audio = ev("e1", "2026-01-01T00:00:00.000Z", "audio", "kavya", "no", 0.7)
    gesture = ev("e2", "2026-01-01T00:00:00.200Z", "gesture", "kavya", "clapping", 0.5)

    engine.add_event(audio)
    r2 = engine.add_event(gesture)

    assert r2.decision == "rejected"
    assert engine.get_state()["current_event_id"] == "e1"


# --------------------------------------------------------------------- #
# Overlapping events, different users (identity conflict)
# --------------------------------------------------------------------- #
def test_overlap_different_users_primary_user_wins_even_with_lower_confidence():
    engine = ConflictResolutionEngine()
    primary = ev("e1", "2026-01-01T00:00:00.000Z", "gesture", "kavya", "hello", 0.5)
    other = ev("e2", "2026-01-01T00:00:00.200Z", "gesture", "guest", "bye", 0.99)

    engine.add_event(primary)  # kavya becomes primary (first chronologically)
    r2 = engine.add_event(other)

    assert r2.decision == "rejected"
    assert engine.get_state()["current_event_id"] == "e1"
    assert engine.get_state()["user_id"] == "kavya"


def test_explicit_primary_user_id_overrides_first_seen():
    engine = ConflictResolutionEngine(primary_user_id="guest")
    primary = ev("e1", "2026-01-01T00:00:00.000Z", "gesture", "kavya", "hello", 0.9)
    other = ev("e2", "2026-01-01T00:00:00.200Z", "gesture", "guest", "bye", 0.1)

    engine.add_event(primary)
    r2 = engine.add_event(other)

    assert r2.decision == "accepted"
    assert engine.get_state()["current_event_id"] == "e2"


# --------------------------------------------------------------------- #
# Out-of-order events
# --------------------------------------------------------------------- #
def test_out_of_order_arrival_produces_chronologically_correct_state():
    engine = ConflictResolutionEngine()
    third = ev("e3", "2026-01-01T00:00:10.000Z", "gesture", "kavya", "cheering", 0.8)
    first = ev("e1", "2026-01-01T00:00:00.000Z", "gesture", "kavya", "hello", 0.7)
    second = ev("e2", "2026-01-01T00:00:05.000Z", "audio", "kavya", "thinking", 0.65)

    # Arrive in a scrambled order.
    engine.add_event(third)
    engine.add_event(first)
    engine.add_event(second)

    # Final state must reflect the chronologically last event (e3), not the
    # arrival-order-last event.
    assert engine.get_state()["current_event_id"] == "e3"


def test_late_event_can_revise_earlier_decision():
    """A late-arriving event that is chronologically *earlier* than events
    already processed should still be correctly folded into the timeline
    (support for delayed events / replay of historical decisions)."""
    engine = ConflictResolutionEngine()
    e_far_future = ev("e_future", "2026-01-01T00:01:00.000Z", "gesture", "kavya", "bye", 0.9)
    engine.add_event(e_far_future)
    assert engine.get_state()["current_event_id"] == "e_future"

    # A late event overlapping something already in the past (not the
    # current active slot) just gets slotted in at the correct point in
    # history without disturbing the active state.
    e_late_but_old = ev("e_old", "2026-01-01T00:00:00.000Z", "gesture", "kavya", "hello", 0.99)
    engine.add_event(e_late_but_old)
    assert engine.get_state()["current_event_id"] == "e_future"
    audit_ids = [a["event_id"] for a in engine.get_audit_log()]
    assert "e_old" in audit_ids


# --------------------------------------------------------------------- #
# Determinism / replay
# --------------------------------------------------------------------- #
def test_replay_is_deterministic_regardless_of_arrival_order():
    events = [
        ev("e1", "2026-01-01T00:00:00.000Z", "audio", "kavya", "hello", 0.75),
        ev("e2", "2026-01-01T00:00:00.100Z", "gesture", "kavya", "hello", 0.9),
        ev("e3", "2026-01-01T00:00:03.000Z", "gesture", "guest", "bye", 0.99),
        ev("e4", "2026-01-01T00:00:12.300Z", "audio", "kavya", "worry", 0.55),
        ev("e5", "2026-01-01T00:00:12.000Z", "gesture", "kavya", "thinking", 0.3),
    ]

    forward = ConflictResolutionEngine()
    for e in events:
        forward.add_event(e)

    reverse = ConflictResolutionEngine()
    for e in reversed(events):
        reverse.add_event(e)

    assert forward.get_state() == reverse.get_state()
    assert forward.get_audit_log() == reverse.get_audit_log()


def test_final_state_has_correct_version_count():
    engine = ConflictResolutionEngine()
    engine.add_event(ev("e1", "2026-01-01T00:00:00.000Z", "gesture", "kavya", "hello", 0.5))
    engine.add_event(ev("e2", "2026-01-01T00:00:10.000Z", "gesture", "kavya", "bye", 0.5))
    engine.add_event(ev("e3", "2026-01-01T00:00:20.000Z", "gesture", "kavya", "thanks", 0.5))
    # No overlaps -> every event accepted -> version increments each time.
    assert engine.get_state()["version"] == 3
