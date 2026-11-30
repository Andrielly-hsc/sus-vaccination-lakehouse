# F04-T05 — Monitor streaming queries

| Field | Value |
|---|---|
| **Feature** | [F04 — Real-time feed simulation & streaming bronze](../features/F04-streaming-simulation.md) |
| **Status** | In Review |
| **Estimate** | 2 h |
| **Depends on** | [F04-T03](F04-T03-streaming-bronze.md) |
| **Branch** | `feat/F04-T05-streaming-monitoring` |

## Description

A `StreamingQueryListener` that records progress metrics for every micro-batch.

## Steps

1. Implement `onQueryProgress`: batch id, input rows, input/processing rate, batch duration, watermark, state rows
2. Write metrics as JSON logs and to `ops.stream_metrics` (Delta)
3. Notebook/plot: end-to-end latency (`_ingested_at − emitted_at`) during a replay

## Acceptance criteria

- [x] Metrics recorded for every batch of a replay
- [x] Latency chart in `docs/performance.md`

## Deliverables

- `src/vaccination_lakehouse/streaming/listeners.py`
- `docs/performance.md (streaming section)`

## Why this matters (best practice)

A stream nobody watches is a silent failure waiting to happen. Processing rate below input rate is the first sign of backlog; these metrics are what dashboards and alerts are built on.

## Notes

- `MetricsListener` (StreamingQueryListener) writes one JSON line per micro-batch to `data/ops/stream_metrics.jsonl`: input/processing rate, batch duration, watermark, state rows. Writing to Delta from inside the listener is avoided on purpose (callbacks run on the driver while queries are active); F10 loads the file into `ops`.
- Real run: 10 micro-batches with data, batch duration median 5.9 s (only the first one, with JVM warm-up, exceeded the 10 s trigger). Latency figures in `docs/performance.md`, experiment 3.
