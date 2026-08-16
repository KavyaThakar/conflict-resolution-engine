import json
from pathlib import Path

import pytest

from src.cli import load_events, replay

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


@pytest.mark.parametrize(
    "filename",
    [
        "01_duplicate_events.json",
        "02_overlap_same_user_confidence.json",
        "03_overlap_different_source.json",
        "04_overlap_different_users.json",
        "05_out_of_order_events.json",
        "06_malformed_events.json",
        "07_comprehensive_scenario.json",
    ],
)
def test_fixture_replays_without_crashing(filename):
    events_raw = load_events(FIXTURES / filename)
    engine = replay(events_raw, verbose=False)
    # Every fixture should leave the engine in *some* valid final state.
    assert engine.get_state()["version"] >= 0
    assert isinstance(engine.get_audit_log(), list)


def test_fixture_02_higher_confidence_wins_then_lower_is_rejected():
    events_raw = load_events(FIXTURES / "02_overlap_same_user_confidence.json")
    engine = replay(events_raw, verbose=False)
    assert engine.get_state()["current_event_id"] == "evt-102"  # highest confidence


def test_fixture_04_primary_user_beats_higher_confidence_guest():
    events_raw = load_events(FIXTURES / "04_overlap_different_users.json")
    engine = replay(events_raw, verbose=False)
    assert engine.get_state()["current_event_id"] == "evt-301"
    assert engine.get_state()["user_id"] == "kavya"


def test_fixture_05_out_of_order_ends_on_chronologically_last_event():
    events_raw = load_events(FIXTURES / "05_out_of_order_events.json")
    engine = replay(events_raw, verbose=False)
    assert engine.get_state()["current_event_id"] == "evt-403"


def test_fixture_06_malformed_events_are_skipped_valid_ones_processed():
    events_raw = load_events(FIXTURES / "06_malformed_events.json")
    engine = replay(events_raw, verbose=False)
    # Only evt-501 and evt-506 are valid and far enough apart to both be accepted.
    audit_ids = {a["event_id"] for a in engine.get_audit_log()}
    assert audit_ids == {"evt-501", "evt-506"}
    assert engine.get_state()["current_event_id"] == "evt-506"


def test_replay_matches_regardless_of_file_order():
    for filename in [
        "02_overlap_same_user_confidence.json",
        "05_out_of_order_events.json",
        "07_comprehensive_scenario.json",
    ]:
        events_raw = load_events(FIXTURES / filename)
        forward = replay(events_raw, verbose=False)
        backward = replay(list(reversed(events_raw)), verbose=False)
        assert forward.get_state() == backward.get_state(), filename
        assert forward.get_audit_log() == backward.get_audit_log(), filename
