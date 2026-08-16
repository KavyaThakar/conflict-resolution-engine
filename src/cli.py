"""
CLI to replay a fixture file of events through the engine.

Usage:
    python -m src.cli replay fixtures/05_out_of_order_events.json
    python -m src.cli replay fixtures/05_out_of_order_events.json --save-audit audit_logs/run1.json
    python -m src.cli verify-determinism fixtures/05_out_of_order_events.json

`verify-determinism` loads the same fixture twice, feeds the events to two
independent engines in forward order and in reverse order, and asserts the
two engines end up with byte-identical state and audit logs - a concrete,
runnable demonstration of the determinism/replayability requirement.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from pydantic import ValidationError

from .engine import ConflictResolutionEngine, DuplicateConflictError
from .models import EventIn


def load_events(path: Path) -> list[dict]:
    with open(path, "r") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError("fixture file must contain a JSON array of event objects")
    return data


def replay(events_raw: list[dict], engine: ConflictResolutionEngine | None = None, verbose: bool = True) -> ConflictResolutionEngine:
    engine = engine or ConflictResolutionEngine()
    for i, raw in enumerate(events_raw):
        try:
            event = EventIn(**raw)
        except ValidationError as exc:
            if verbose:
                print(f"  [SKIP] item #{i} is malformed: {exc.errors()[0]['msg']}")
            continue
        try:
            result = engine.add_event(event)
            if verbose:
                print(f"  [{result.decision.upper():8s}] {event.event_id} :: {result.reason}")
        except DuplicateConflictError as exc:
            if verbose:
                print(f"  [409-CONFLICT] {exc}")
    return engine


def cmd_replay(args: argparse.Namespace) -> None:
    events_raw = load_events(Path(args.fixture))
    print(f"Replaying {len(events_raw)} event(s) from {args.fixture}\n")
    engine = replay(events_raw)

    print("\nFinal state:")
    print(json.dumps(engine.get_state(), indent=2))

    if args.save_audit:
        out_path = Path(args.save_audit)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        with open(out_path, "w") as f:
            json.dump(engine.get_audit_log(), f, indent=2)
        print(f"\nFull audit log written to {out_path}")
    else:
        print("\nAudit log:")
        print(json.dumps(engine.get_audit_log(), indent=2))


def cmd_verify_determinism(args: argparse.Namespace) -> None:
    events_raw = load_events(Path(args.fixture))

    print(f"Loaded {len(events_raw)} events from {args.fixture}")
    print("Running forward-order replay...")
    forward_engine = replay(events_raw, verbose=False)

    print("Running reverse-order replay...")
    reverse_engine = replay(list(reversed(events_raw)), verbose=False)

    state_match = forward_engine.get_state() == reverse_engine.get_state()
    audit_match = forward_engine.get_audit_log() == reverse_engine.get_audit_log()

    print(f"\nFinal state identical regardless of arrival order: {state_match}")
    print(f"Full audit log identical regardless of arrival order: {audit_match}")

    if not (state_match and audit_match):
        print("\nDETERMINISM CHECK FAILED", file=sys.stderr)
        sys.exit(1)
    print("\nDeterminism check passed.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Replay CLI for the conflict resolution engine")
    sub = parser.add_subparsers(dest="command", required=True)

    p_replay = sub.add_parser("replay", help="Replay a fixture file and print the resulting state/audit log")
    p_replay.add_argument("fixture", help="Path to a JSON fixture file (array of events)")
    p_replay.add_argument("--save-audit", help="Write the audit log to this path instead of stdout")
    p_replay.set_defaults(func=cmd_replay)

    p_verify = sub.add_parser("verify-determinism", help="Prove replay order doesn't affect the final result")
    p_verify.add_argument("fixture", help="Path to a JSON fixture file (array of events)")
    p_verify.set_defaults(func=cmd_verify_determinism)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
