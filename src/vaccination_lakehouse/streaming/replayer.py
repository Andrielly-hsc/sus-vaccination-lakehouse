"""Replay landed SI-PNI records as a live event stream (F04-T02).

There is no public live feed of vaccinations, so the replayer turns real records into events
(ADR-0004, docs/data/events.md):

* ``event_time`` = vaccination date + a synthesised time of day (07:00–19:00);
* ``emitted_at`` = **real** registration date (``dt_entrada_rnds``) + a synthesised time of day,
  never before ``event_time`` — so late data in the stream is authentic;
* events are written in ``emitted_at`` order as small JSON-lines files, one per simulated
  interval, paced by a simulated clock (``speed`` simulated seconds per real second);
* at-least-once imperfections: some events are **redelivered** (same ``event_id``) and some are
  **delivered late** (in a later file than their ``emitted_at`` implies);
* deterministic for a given seed (apart from ``published_at``, the wall clock).

Memory stays bounded: a first pass buckets the rows of the replay window by emission day into
temporary files; a second pass sorts one day at a time (an external sort).
"""

from __future__ import annotations

import csv
import gzip
import json
import logging
import random
import shutil
import time
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

from vaccination_lakehouse.config import Settings
from vaccination_lakehouse.ingestion.landing import (
    MANIFEST_NAME,
    Manifest,
    atomic_write,
    sipni_dir,
)

logger = logging.getLogger(__name__)

BRT = timezone(timedelta(hours=-3), "BRT")  # Brasília time, no daylight saving since 2019
EVENT_NAMESPACE = uuid.UUID("5d6a8f0e-7c1b-4b9e-9a51-2f3c4d5e6f70")
OPEN_MINUTE, CLOSE_MINUTE, LAST_EMIT_MINUTE = 7 * 60, 19 * 60, 23 * 60
SEP = "\t"  # separates the sort key from the event JSON in the temporary day buckets


def stream_dir(landing_dir: Path) -> Path:
    return sipni_dir(landing_dir) / "stream"


@dataclass
class ReplayResult:
    files: int = 0
    events: int = 0
    redeliveries: int = 0
    delayed: int = 0
    skipped_outside_window: int = 0
    per_file: dict[str, int] = field(default_factory=dict)


def landed_parts(settings: Settings, month: str) -> list[Path]:
    """Landing parts of the **latest** landed version of ``month`` (by source ETag)."""
    manifest = Manifest(sipni_dir(settings.paths.landing_dir) / MANIFEST_NAME)
    source = manifest.completed_source("sipni", month)
    if source is None:
        raise FileNotFoundError(f"month {month} is not landed: run `vaxlake download` first")
    return sorted(
        settings.paths.landing_dir / e.path
        for e in manifest.files("sipni")
        if e.period == month and e.source_etag == source.source_etag
    )


def _read_rows(parts: list[Path]) -> Iterator[dict[str, str]]:
    for part in parts:
        with gzip.open(part, "rt", encoding="latin-1", newline="") as handle:
            yield from csv.DictReader(handle, delimiter=";")


def _at(day: date, minute: int, second: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=BRT) + timedelta(
        minutes=minute, seconds=second
    )


def _clocks(record: dict[str, str], rng: random.Random) -> tuple[datetime, datetime]:
    """(event_time, emitted_at) for a record; emitted_at is never before event_time."""
    event_day = date.fromisoformat(record["dt_vacina"])
    emitted_day = date.fromisoformat(record["dt_entrada_rnds"][:10])
    event_time = _at(event_day, rng.randrange(OPEN_MINUTE, CLOSE_MINUTE), rng.randrange(60))
    emitted_at = _at(emitted_day, rng.randrange(OPEN_MINUTE, LAST_EMIT_MINUTE), rng.randrange(60))
    if emitted_at <= event_time:
        emitted_at = event_time + timedelta(minutes=rng.randrange(1, 121))
    return event_time, emitted_at


def _event(record: dict[str, str], event_time: datetime, emitted_at: datetime) -> dict:
    return {
        "event_id": str(uuid.uuid5(EVENT_NAMESPACE, record["co_documento"])),
        "event_type": "immunization.registered",
        "schema_version": "1.0",
        "event_time": event_time.isoformat(),
        "emitted_at": emitted_at.isoformat(),
        "published_at": None,  # set when the file is written (wall clock)
        "source_system": record["co_sistema_origem"],
        "establishment_code": record["co_cnes_estabelecimento"],
        "dose_id": record["co_documento"],
        "payload": record,
    }


def replay(
    settings: Settings,
    month: str,
    start: datetime,
    end: datetime,
    *,
    speed: float | None = None,
    sample: float = 1.0,
    ufs: list[str] | None = None,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> ReplayResult:
    """Emit the events of ``month`` whose ``emitted_at`` falls in ``[start, end)``.

    Args:
        start, end: simulated time window (timezone-aware).
        speed: simulated seconds per real second; 0 = as fast as possible (tests, backfills).
        sample: share of records to replay (e.g. 0.1 for quick demos).
        ufs: keep only these facility UFs (default: all landed).
    """
    cfg = settings.streaming
    speed = cfg.speed if speed is None else speed
    rng = random.Random(cfg.seed)
    interval = timedelta(minutes=cfg.interval_minutes)
    out_root = stream_dir(settings.paths.landing_dir)
    work = settings.paths.tmp_dir / "replay" / f"{month}_{start:%Y%m%dT%H%M}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    result = ReplayResult()

    # Pass 1 — clocks + bucket by emission day (only rows inside the window).
    buckets: dict[date, list[str]] = defaultdict(list)
    spill: dict[date, Path] = {}
    for record in _read_rows(landed_parts(settings, month)):
        if ufs and record.get("sg_uf_estabelecimento") not in ufs:
            continue
        if sample < 1.0 and rng.random() >= sample:
            continue
        event_time, emitted_at = _clocks(record, rng)
        if not start <= emitted_at < end:
            result.skipped_outside_window += 1
            continue
        event = _event(record, event_time, emitted_at)
        # Sort key prefix: ISO timestamps with the same offset sort chronologically as text.
        body = json.dumps(event, ensure_ascii=False)
        line = SEP.join((event["emitted_at"], event["event_id"], body))
        day = emitted_at.date()
        buckets[day].append(line)
        if len(buckets[day]) >= 50_000:  # spill to disk to keep memory bounded
            spill.setdefault(day, work / f"{day}.jsonl")
            with open(spill[day], "a", encoding="utf-8") as handle:
                handle.write("\n".join(buckets.pop(day)) + "\n")
    for day, lines in buckets.items():
        spill.setdefault(day, work / f"{day}.jsonl")
        with open(spill[day], "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")

    # Pass 2 — one day at a time: sort lines by their key, cut into intervals, inject
    # imperfections. Lines stay text (no JSON parsing): a busy day has ~100 000 events.
    pending: dict[datetime, list[str]] = defaultdict(list)  # interval start -> event JSON
    real_start = clock()
    for day in sorted(spill):
        lines = sorted(x for x in spill[day].read_text(encoding="utf-8").splitlines() if x)
        for line in lines:
            emitted_iso, _, payload = line.split(SEP, 2)
            emitted = datetime.fromisoformat(emitted_iso)
            slot = start + ((emitted - start) // interval) * interval
            if rng.random() < cfg.disorder_rate:
                slot += interval * rng.randrange(1, 4)  # delivered 1-3 files late
                result.delayed += 1
            pending[slot].append(payload)
            if rng.random() < cfg.dup_rate:  # at-least-once: redelivered later
                pending[slot + interval * rng.randrange(1, 3)].append(payload)
                result.redeliveries += 1
        day_end = _at(day + timedelta(days=1), 0)
        for slot in sorted(s for s in list(pending) if s < min(day_end, end)):
            _write_slot(out_root, slot, pending.pop(slot), result)
            if speed > 0:  # pace: wait until the simulated clock reaches the end of the slot
                target = real_start + (slot + interval - start).total_seconds() / speed
                sleep(max(0.0, target - clock()))
    for slot in sorted(pending):  # events delayed beyond the last day of the window
        _write_slot(out_root, slot, pending[slot], result)
    shutil.rmtree(work, ignore_errors=True)
    logger.info(
        "replay %s [%s, %s): %d events in %d files (%d redelivered, %d delayed, %d outside window)",
        month,
        start,
        end,
        result.events,
        result.files,
        result.redeliveries,
        result.delayed,
        result.skipped_outside_window,
    )
    return result


def _write_slot(out_root: Path, slot: datetime, events: list[str], result: ReplayResult) -> None:
    if not events:
        return
    path = out_root / f"{slot:%Y-%m-%d}" / f"events_{slot:%Y%m%dT%H%M}_{result.files:06d}.jsonl"
    published = f'"published_at": "{datetime.now(UTC).isoformat()}"'
    with atomic_write(path) as handle:
        for event in events:
            line = event.replace('"published_at": null', published, 1)
            handle.write((line + "\n").encode("utf-8"))
    result.files += 1
    result.events += len(events)
    result.per_file[path.name] = len(events)
