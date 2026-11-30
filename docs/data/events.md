# Event format — simulated RNDS feed

> F04-T01. Contract: [`contracts/bronze/sipni_dose_events_raw.odcs.yaml`](../../contracts/bronze/sipni_dose_events_raw.odcs.yaml).
> Example (fictitious values): [`event_example.json`](event_example.json).

## Why an envelope

Each event has two parts:

| Part | Content | Why |
|---|---|---|
| **Envelope** | `event_id`, `event_type`, `schema_version`, `event_time`, `emitted_at`, `published_at`, `source_system`, `establishment_code`, `dose_id` | Routing, timing and versioning that every consumer needs, without parsing the payload. The schema can evolve (`schema_version`) without breaking old consumers. |
| **Payload** | The dose record: the 56 source fields as text, exactly as in the CSV | Same content as the batch path, so silver can merge both paths with the same code. |

## The three clocks

| Field | Meaning | Source |
|---|---|---|
| `event_time` | When the vaccination happened (**event time**) | `dt_vacina` + a synthesised time of day (07:00–19:00); the open data has no time |
| `emitted_at` | When the record reached the RNDS (**processing time**, simulated) | `dt_entrada_rnds` + a synthesised time of day, never before `event_time` |
| `published_at` | When the replayer actually wrote the file (**wall clock**) | Real time; with `_ingested_at` it gives the pipeline's own latency |

The delay between `event_time` and `emitted_at` is the **real registration lag** of each record
(median 10 days for ES + SP in Jan/2025, [sources.md §1.6](sources.md#16-registration-lag--the-data-really-arrives-late)),
so late data in the stream is authentic, not invented.

## Delivery semantics: at-least-once

Like most real brokers, the feed may deliver an event **more than once** (the replayer injects
redeliveries with `--dup-rate`), and not always in order (`--disorder-rate`). Consumers must
therefore be idempotent:

- a redelivered event keeps the same `event_id`;
- `dose_id` (`co_documento`) identifies the dose across deliveries and across the batch and
  streaming paths — the silver MERGE key (F05).

## Mapping to a real RNDS message

In production the RNDS receives each vaccination as a **FHIR** `Bundle` containing an
`Immunization` resource (HL7 FHIR R4, Brazilian profiles). This project does not reproduce FHIR —
the open data is already flattened — but the envelope keeps the concepts that a FHIR-based feed
would carry:

| Envelope / payload | FHIR R4 `Immunization` (concept) |
|---|---|
| `dose_id` | `Bundle.identifier` / document id in the RNDS |
| `event_time` | `Immunization.occurrenceDateTime` |
| `emitted_at` | time the document was received by the RNDS |
| `establishment_code` | `Immunization.performer.actor` (organisation, CNES) |
| `co_vacina`, `co_dose_vacina` | `Immunization.vaccineCode`, `Immunization.protocolApplied.doseNumber` |
| `co_lote_vacina` | `Immunization.lotNumber` |
| `co_paciente` | `Immunization.patient` (pseudonymised in the open data) |
| `co_troca_documento` | a newer document that replaces an earlier one |

## Files

The replayer writes JSON lines (one event per line, UTF-8) under
`data/landing/sipni/stream/<yyyy-mm-dd>/events_<simulated time>_<seq>.jsonl`, each file written
under a hidden temporary name and renamed when complete (same atomic rule as the batch landing).
