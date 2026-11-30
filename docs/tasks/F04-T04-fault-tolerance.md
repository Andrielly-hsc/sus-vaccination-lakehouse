# F04-T04 — Prove fault tolerance and exactly-once

| Field | Value |
|---|---|
| **Feature** | [F04 — Real-time feed simulation & streaming bronze](../features/F04-streaming-simulation.md) |
| **Status** | In Review |
| **Estimate** | 2 h |
| **Depends on** | [F04-T03](F04-T03-streaming-bronze.md) |
| **Branch** | `feat/F04-T04-fault-tolerance` |

## Description

Demonstrate and document what happens on crash, restart and code changes.

## Steps

1. Test: stop the query mid-replay, restart, compare event counts with the replayer's log
2. Document checkpoint contents (offsets, commits, metadata) and the restart-compatibility rules
3. Runbook: when a new checkpoint is required and how to backfill safely

## Acceptance criteria

- [x] Restart test passes: emitted = ingested, no duplicates by `event_id` beyond injected ones
- [x] `docs/runbook.md` has a streaming section

## Deliverables

- `tests/integration/test_stream_restart.py`
- `docs/runbook.md (streaming section)`

## Why this matters (best practice)

Exactly-once is an end-to-end property (replayable source + checkpoint + idempotent sink). Engineers who can explain and prove it are trusted to run streams in production.

## Notes

- Integration test: live stream stopped after 2 micro-batches, restarted with `availableNow`: emitted = ingested.
- **Bug found in the real run:** Ctrl+C killed the process with a `Py4JError` (PySpark's own SIGINT handler calls the JVM while the main thread is blocked in `awaitTermination`). Fixed with `streaming/control.run_until_stopped`: the signal handler only records the request; the loop waits in Python and calls `query.stop()`, then the listener is detached and Spark stopped before exit.
- Correction of my own wording: `query.stop()` **interrupts** a running micro-batch (it does not wait for it). Safe because the batch is replayed from its checkpoint offset and the idempotent write prevents duplicates.
- Verified live twice: interrupted mid-replay, caught up with `--available-now`. Final bronze: **57 917 events = 51 772 + 5 149 + 996** (sum of the three replays), **57 354 distinct ids** (difference 563 = injected redeliveries 506 + 48 + 9), 0 py4j errors.
- Runbook §2: checkpoint contents, when a restart with the same checkpoint is (not) safe, backfills.
