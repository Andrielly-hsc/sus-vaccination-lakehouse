# F04-T02 — Build the event replayer

| Field | Value |
|---|---|
| **Feature** | [F04 — Real-time feed simulation & streaming bronze](../features/F04-streaming-simulation.md) |
| **Status** | In Review |
| **Estimate** | 4 h |
| **Depends on** | [F04-T01](F04-T01-event-envelope-contract.md), [F03-T02](F03-T02-landing-zone-layout.md) |
| **Branch** | `feat/F04-T02-event-replayer` |

## Description

A CLI that replays landing records as a live event stream in accelerated event time.

## Steps

1. Read a month's extract; synthesise time of day within opening hours (documented assumption)
2. Emission time = event time + real registration lag (scaled by speed factor), so late data is authentic
3. Emit in emission-time order as small JSON-lines files (write temp → atomic rename) every N simulated minutes
4. Inject configurable duplicates and reordering; deterministic with `--seed`
5. CLI `vaxlake replay --month 2025-07 --speed 2880 --dup-rate 0.01`

## Acceptance criteria

- [x] Same seed → identical files
- [x] Lag distribution of emitted events matches the source distribution (test)
- [x] No partially written file is ever visible

## Deliverables

- `src/vaccination_lakehouse/streaming/replayer.py`
- `tests/unit/test_replayer.py`

## Why this matters (best practice)

Simulations are only useful if they are realistic and reproducible. Deriving lateness from real registration lags avoids teaching the pipeline on an invented, too-friendly distribution.

## Notes

- Memory-bounded external sort: pass 1 buckets the window's rows by emission day into temporary files, pass 2 sorts one day at a time as text (no JSON parsing). Reading the 2.75 M landed rows takes ~1.5 min before the first event is emitted.
- Deterministic per seed (verified by a test comparing two runs, ignoring the wall-clock `published_at`). Pacing checked with a fake clock: the run ends exactly when the simulated clock reaches the last slot.
- Real run: 3 simulated days of Jan/2025 → **51 772 events in 186 files, 506 redeliveries, 1 020 late deliveries**, 156 s at 1 day ≈ 30 s.
- **Limitation found:** with only Jan/2025 landed, the events emitted on 1–3 January are vaccinations of those same days (no lag > 7 days). To see late arrivals in the stream, land the previous months too (their late registrations are emitted in January).
