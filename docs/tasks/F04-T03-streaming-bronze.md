# F04-T03 — Stream events into bronze

| Field | Value |
|---|---|
| **Feature** | [F04 — Real-time feed simulation & streaming bronze](../features/F04-streaming-simulation.md) |
| **Status** | In Review |
| **Estimate** | 3 h |
| **Depends on** | [F04-T02](F04-T02-event-replayer.md) |
| **Branch** | `feat/F04-T03-streaming-bronze` |

## Description

Structured Streaming query from the stream landing folder to `bronze.sipni_dose_events_raw`.

## Steps

1. `readStream.format('json')` with the contract schema, `maxFilesPerTrigger`
2. Add ingestion metadata; append to Delta with checkpoint `checkpoints/bronze_sipni_events`
3. Trigger `processingTime='10 seconds'` (live) or `availableNow` (tests)
4. CLI `vaxlake stream --layer bronze`

## Acceptance criteria

- [x] Events appear in bronze within ~2 trigger intervals
- [x] Integration test with `availableNow` passes

## Deliverables

- `src/vaccination_lakehouse/streaming/bronze_stream.py`
- `tests/integration/test_stream_bronze.py`

## Why this matters (best practice)

Bronze for streams follows the same rule as for batch: append raw, add provenance, no logic. Keeping the stream's first hop trivial makes it robust and replayable.

## Notes

- JSON file source with the contract schema (envelope + nested payload), flattened in `foreachBatch` and written with Delta idempotent writes; live (`processingTime`, 10 s) and `availableNow` modes; `vaxlake stream`.
- Real run: the stream caught up with all 51 772 events 11 s after the replay ended. **End-to-end latency (file published → row in bronze): p50 8 s, p90 12 s, max 15 s** — within the 30 s SLA of the contract.
- `txnAppId`/`reset_stream` moved to `lakehouse.py`, shared with the batch path.
