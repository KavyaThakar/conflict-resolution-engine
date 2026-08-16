# Real-Time Multimodal Conflict Resolution Engine for Sign Language Synthesis

A deterministic, replayable, and fully audited engine that resolves conflicts
between asynchronous **audio** and **gesture** input streams for a
speech↔sign-language assistive system. Given a stream of timestamped events
(possibly out of order, duplicated, or from multiple users), it decides which
event should drive the current animation state, and can explain and replay
every decision it ever made.

This repo implements the MVP scope described in the project PRD:
event ingestion & normalization, a temporal conflict resolution engine, a
versioned stateful animation engine, and an audit/replay system — exposed
both as a local REST API and a CLI.

## Why no ML / no webcam?

Per the PRD constraints, this is a **backend/systems** problem, not a
computer-vision problem: no ML/LLM components, no real-time video or webcam
integration, no distributed infra (Kafka/Kubernetes). The "animation state"
is modelled as a small dictionary (current gesture/content, source, user,
confidence) rather than an actual rendered animation — swapping in a real
renderer downstream doesn't change anything about this engine.

---

## Quick start

```bash
git clone <this-repo-url>
cd conflict-resolution-engine
python3 -m venv .venv && source .venv/bin/activate      # optional but recommended
pip install -r requirements.txt
```

### Run the API

```bash
uvicorn src.api:app --reload
# -> http://127.0.0.1:8000
```

```bash
curl -X POST http://127.0.0.1:8000/events \
  -H "Content-Type: application/json" \
  -d '{
        "event_id": "evt-1",
        "timestamp": "2026-01-01T00:00:00Z",
        "source_type": "gesture",
        "user_id": "kavya",
        "content": "hello",
        "confidence": 0.9
      }'

curl http://127.0.0.1:8000/state
curl http://127.0.0.1:8000/audit
```

| Endpoint       | Method | Behaviour                                                                 |
| -------------- | ------ | -------------------------------------------------------------------------- |
| `/events`      | POST   | Ingest one event. `200` on success (accepted/rejected/replaced are all "success"), `400` on malformed input, `409` if the same `event_id` is reused with **different** content. |
| `/state`       | GET    | Current versioned animation state.                                         |
| `/audit`       | GET    | Full, ordered decision/audit log.                                          |
| `/reset`       | POST   | Clears all in-memory state (useful for demos).                             |

### Run the CLI (replay from a file)

```bash
python3 -m src.cli replay fixtures/07_comprehensive_scenario.json
python3 -m src.cli replay fixtures/07_comprehensive_scenario.json --save-audit audit_logs/run1.json
python3 -m src.cli verify-determinism fixtures/05_out_of_order_events.json
```

`verify-determinism` is a concrete, runnable proof of the determinism
requirement: it loads a fixture, replays it once forward and once in
reverse arrival order through two independent engine instances, and asserts
the final state **and** the full audit log are byte-identical either way.

### Run the tests

```bash
python3 -m pytest tests/ -v
```

30 tests covering the engine, the API, and fixture-based replay (see
[Test suite](#test-suite) below).

---

## Conflict resolution rules

Two events **overlap** if their timestamps are within `OVERLAP_WINDOW`
(default **500ms**, `src/engine.py`) of each other. This window is a
modelling choice — the PRD doesn't specify one — and is the one knob you'd
tune against real latency data in production.

The engine tracks a single **active/current** event at a time. Walking all
known events in chronological order (`(timestamp, event_id)`, so ties are
still deterministic), each new event is compared against whatever is
currently active:

1. **No overlap with the active event** → accepted unconditionally, becomes
   the new active event.
2. **Overlap, different `user_id`** → the **primary user** wins, regardless
   of confidence. The primary user defaults to whoever's event is
   chronologically first (can be pinned explicitly via
   `ConflictResolutionEngine(primary_user_id=...)`). If somehow neither
   event belongs to the primary user, the engine falls back to higher
   confidence, then to the lexicographically-smaller `event_id`, so the
   result is always deterministic.
3. **Overlap, same user, different `source_type`** → gesture wins if
   `confidence > 0.7`, otherwise audio wins.
4. **Overlap, same user, same `source_type`** → higher `confidence` wins;
   exact ties keep the existing (first-seen) event.

The losing event is logged as `"rejected"`. If the *new* event wins against
the previously-active event, the old one is retroactively logged as
`"replaced"` (with a pointer to what replaced it) — the audit log entry for
the old event is never deleted or mutated, only appended to.

### Determinism, replay & idempotency — how they're actually guaranteed

Rather than mutating state incrementally as events arrive (which would make
the result depend on arrival order), the engine keeps the **full set** of
distinct events it has ever seen and, on every new event, **recomputes the
entire decision history from scratch**: sort all events chronologically,
then replay them through the rules above. Consequences:

- **Deterministic**: the result is a pure function of the *set* of events,
  never of the order `add_event()`/`POST /events` was called. Two engines
  fed the same events in different orders end up byte-identical (see
  `verify-determinism` and `test_replay_is_deterministic_regardless_of_arrival_order`).
- **Late / out-of-order events "just work"**: a delayed event is inserted at
  its correct chronological slot and the timeline is re-resolved from there
  — no special-casing needed. This also naturally implements the bonus
  "replay of historical decisions" requirement.
- **Idempotent duplicates**: re-sending an `event_id` with an **identical**
  payload is a no-op (state doesn't change, no new version). Re-sending the
  same `event_id` with **different** content is treated as a genuine data
  conflict and rejected with `409` (this is the one case the PRD's `409`
  status code is used for — the resolution rules above always resolve
  cleanly to accepted/rejected/replaced, so `409` is reserved for this
  "same ID, different data" integrity conflict rather than for ordinary
  temporal conflicts).

**Trade-off, stated plainly**: recomputing from scratch on every event is
O(n) per event (O(n²) over a whole session) instead of O(1) amortized. For
the scale this MVP targets (a demo/interview-scale event stream, not a
production firehose) this is comfortably under the 100ms/event budget — see
[Performance](#performance). A production version handling thousands of
events per session would replace this with an incremental algorithm (e.g.
only re-resolving the local neighbourhood of an inserted event) while
keeping the same rule logic; the full-recompute approach here was chosen
because it makes the determinism/replay guarantees trivially, obviously
correct rather than something you have to trust.

---

## Project structure

```
conflict-resolution-engine/
├── src/
│   ├── models.py     # EventIn — validation for the wire format
│   ├── engine.py      # ConflictResolutionEngine — all resolution logic
│   ├── api.py          # FastAPI app: POST /events, GET /state, GET /audit
│   └── cli.py            # `replay` and `verify-determinism` commands
├── fixtures/            # Sample event sequences, one per edge case (see below)
├── tests/                # pytest suite (engine, API, fixture replay)
├── audit_logs/           # Output location for --save-audit runs
└── requirements.txt
```

## Fixture files

Located in `fixtures/`, loaded by both the CLI and `tests/test_replay.py`:

| File                                    | Demonstrates                                                              |
| ---------------------------------------- | -------------------------------------------------------------------------- |
| `01_duplicate_events.json`               | Idempotent duplicate `event_id` handling                                   |
| `02_overlap_same_user_confidence.json`   | Same user + same source, confidence decides the winner (both accept & reject) |
| `03_overlap_different_source.json`       | Audio vs. gesture, both sub-cases of the `>0.7` rule                       |
| `04_overlap_different_users.json`        | Identity conflict — primary user wins over a higher-confidence guest       |
| `05_out_of_order_events.json`            | Events arrive scrambled; final state reflects chronological order, not arrival order |
| `06_malformed_events.json`               | Bad timestamp, invalid `source_type`, out-of-range confidence, missing `event_id` — all skipped, valid events still processed |
| `07_comprehensive_scenario.json`         | All of the above interacting together in a single realistic session        |

## Audit logs

`audit_logs/` holds sample output from `--save-audit`
(`07_comprehensive_scenario_audit.json` included as a worked example). Each
entry contains the input event, the decision (`accepted` / `rejected` /
`replaced`), a human-readable reason, and the full state snapshot immediately
after that decision — enough to reconstruct *why* the system is in its
current state without re-running anything.

## Test suite

```bash
python3 -m pytest tests/ -v
```

- `tests/test_engine.py` — unit tests for every resolution rule, duplicate
  idempotency vs. 409 conflict, out-of-order arrival, late events revising
  history, and determinism.
- `tests/test_api.py` — REST layer: 200/400/409 status codes, `/state` and
  `/audit` endpoints.
- `tests/test_replay.py` — every fixture file replays cleanly, exact
  expected winners for the identity/confidence fixtures, and a forward-vs-
  reverse determinism check across several fixtures.

## Performance

On this machine, a `POST /events` round-trip (including the full timeline
recompute) is on the order of low single-digit milliseconds for the fixture
sizes here, well inside the 100ms/event budget. The in-memory engine holds
only plain Python objects (no numpy/pandas/DB buffers), so memory footprint
for any realistic demo session is a few MB, well under the 500MB budget.

## Future scope (not implemented — out of MVP)

- Cross-session identity resolution for multiple recurring users
- A simulated webcam/audio fixture feed (CSV) driving the API automatically
- A small visualization of state + decision history over time
- Persisting the audit log to disk continuously instead of on-demand via `--save-audit`
