# F04-T01 — Define the event envelope contract

| Field | Value |
|---|---|
| **Feature** | [F04 — Real-time feed simulation & streaming bronze](../features/F04-streaming-simulation.md) |
| **Status** | In Review |
| **Estimate** | 1.5 h |
| **Depends on** | [F02-T04](F02-T04-data-contracts-odcs.md) |
| **Branch** | `feat/F04-T01-event-envelope-contract` |

## Description

Specify the JSON event every 'facility' sends: envelope metadata plus the dose payload.

## Steps

1. Envelope: `event_id` (UUID), `event_type`, `event_time` (vaccination), `emitted_at`, `source_system`, `establishment_code`, `schema_version`, `payload`
2. Delivery semantics: at-least-once → consumers must deduplicate on `event_id` / `dose_id`
3. ODCS contract `contracts/bronze/sipni_dose_events_raw.odcs.yaml`
4. Note how it maps to a real RNDS/FHIR Immunization message (documentation only)

## Acceptance criteria

- [x] Contract reviewed; example event in `docs/data/event_example.json` (fictitious)

## Deliverables

- `contracts/bronze/sipni_dose_events_raw.odcs.yaml`
- `docs/data/event_example.json`

## Why this matters (best practice)

Separating envelope (routing, timing, versioning) from payload is how event-driven systems evolve safely. Stating 'at-least-once' explicitly forces consumers to be idempotent — the honest default for almost every real broker.

## Notes

- Contract `bronze.sipni_dose_events_raw` 0.1.0: 9 envelope fields, the 56 payload fields flattened into the same columns as the batch path, 4 technical columns. Documentation and a fictitious example in `docs/data/events.md` / `event_example.json`.
- Three clocks: `event_time` (vaccination), `emitted_at` (simulated arrival in the RNDS, from the real registration date), `published_at` (wall clock, for the pipeline's own latency).
- FHIR R4 `Immunization` mapping documented as concepts only (the open data is already flattened).
