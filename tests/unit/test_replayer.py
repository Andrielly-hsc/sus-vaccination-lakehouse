"""Event replayer: real lags, ordering, imperfections, pacing and determinism."""

from __future__ import annotations

import gzip
import json
from collections import Counter
from datetime import date, datetime
from pathlib import Path

import pytest

from sipni_fake import csv_bytes, row
from vaccination_lakehouse.config import Settings
from vaccination_lakehouse.ingestion.landing import (
    MANIFEST_NAME,
    Manifest,
    ManifestEntry,
    atomic_write,
    sha256_file,
)
from vaccination_lakehouse.streaming.replayer import BRT, landed_parts, replay, stream_dir

START = datetime(2025, 1, 1, tzinfo=BRT)
END = datetime(2025, 3, 1, tzinfo=BRT)


def make_settings(tmp_path: Path, **streaming) -> Settings:
    return Settings(
        paths={"data_dir": tmp_path / "data"},
        scope={"ufs": ["ES", "SP"], "start_month": "2025-01", "end_month": "2025-01"},
        streaming={"dup_rate": 0.0, "disorder_rate": 0.0, "interval_minutes": 60, **streaming},
    )


def land_month(settings: Settings, rows: list[dict], etag: str = '"e1"') -> None:
    """Write one landing part and its manifest lines, as the downloader would."""
    landing = settings.paths.landing_dir
    part = (
        landing
        / "sipni"
        / "batch"
        / "2025-01"
        / f"sipni_2025-01_ES_{etag.strip(chr(34))}_part-0000.csv.gz"
    )
    with atomic_write(part) as handle:
        handle.write(gzip.compress(csv_bytes(rows)))
    Manifest(landing / "sipni" / MANIFEST_NAME).append(
        ManifestEntry(
            kind="file",
            dataset="sipni",
            period="2025-01",
            path=part.relative_to(landing).as_posix(),
            rows=len(rows),
            sha256=sha256_file(part),
            source_etag=etag,
        ),
        ManifestEntry(kind="source", dataset="sipni", period="2025-01", source_etag=etag),
    )


def month_rows(n: int = 40) -> list[dict]:
    """Doses on 1–20 Jan registered 0–30 days later (some after the window)."""
    rows = []
    for i in range(n):
        vaccination = date(2025, 1, 1 + i % 20)
        registered = date.fromordinal(vaccination.toordinal() + (i * 7) % 31)
        rows.append(
            row(i + 1, dt_vacina=vaccination.isoformat(), dt_entrada_rnds=registered.isoformat())
        )
    return rows


def read_events(settings: Settings) -> list[dict]:
    files = sorted(stream_dir(settings.paths.landing_dir).rglob("*.jsonl"))
    return [json.loads(line) for f in files for line in f.read_text(encoding="utf-8").splitlines()]


def test_events_keep_the_real_lag_and_both_clocks(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    rows = month_rows()
    land_month(settings, rows)

    result = replay(settings, "2025-01", START, END, speed=0)
    events = read_events(settings)

    assert result.events == len(events) == len(rows)
    by_dose = {r["co_documento"]: r for r in rows}
    for event in events:
        source = by_dose[event["dose_id"]]
        event_time = datetime.fromisoformat(event["event_time"])
        emitted_at = datetime.fromisoformat(event["emitted_at"])
        assert event_time.date().isoformat() == source["dt_vacina"]
        assert emitted_at >= event_time
        if source["dt_entrada_rnds"] > source["dt_vacina"]:
            assert emitted_at.date().isoformat() == source["dt_entrada_rnds"]  # real lag kept
        assert 7 <= event_time.hour < 19
        assert event["payload"] == source
        assert event["published_at"] is not None


def test_events_are_delivered_in_emission_order(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    land_month(settings, month_rows())

    replay(settings, "2025-01", START, END, speed=0)
    emitted = [datetime.fromisoformat(e["emitted_at"]) for e in read_events(settings)]

    assert emitted == sorted(emitted)


def test_window_keeps_only_events_emitted_inside_it(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    land_month(settings, month_rows())
    end = datetime(2025, 1, 10, tzinfo=BRT)

    result = replay(settings, "2025-01", START, end, speed=0)
    events = read_events(settings)

    assert all(datetime.fromisoformat(e["emitted_at"]) < end for e in events)
    assert result.skipped_outside_window == len(month_rows()) - len(events) > 0


def test_redeliveries_and_late_delivery_are_injected(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, dup_rate=0.3, disorder_rate=0.3)
    land_month(settings, month_rows(200))

    result = replay(settings, "2025-01", START, END, speed=0)
    events = read_events(settings)
    ids = Counter(e["event_id"] for e in events)
    emitted = [datetime.fromisoformat(e["emitted_at"]) for e in events]

    assert result.redeliveries > 0 and sum(n - 1 for n in ids.values()) == result.redeliveries
    assert len(events) == 200 + result.redeliveries
    assert result.delayed > 0 and emitted != sorted(emitted)  # out of order on purpose


def test_same_seed_gives_identical_files(tmp_path: Path) -> None:
    outputs = []
    for run in ("a", "b"):
        settings = make_settings(tmp_path / run, dup_rate=0.1, disorder_rate=0.1)
        land_month(settings, month_rows(100))
        replay(settings, "2025-01", START, END, speed=0)
        files = sorted(stream_dir(settings.paths.landing_dir).rglob("*.jsonl"))
        outputs.append(
            [
                (
                    f.name,
                    [
                        {**json.loads(x), "published_at": None}
                        for x in f.read_text(encoding="utf-8").splitlines()
                    ],
                )
                for f in files
            ]
        )

    assert outputs[0] == outputs[1]  # identical except the wall-clock published_at


def test_files_are_written_atomically(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    land_month(settings, month_rows())

    replay(settings, "2025-01", START, END, speed=0)
    names = [p.name for p in stream_dir(settings.paths.landing_dir).rglob("*")]

    assert names and not [n for n in names if n.startswith(".")]
    assert not (settings.paths.tmp_dir / "replay").exists() or not any(
        (settings.paths.tmp_dir / "replay").iterdir()
    )


def test_pacing_follows_the_simulated_clock(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    land_month(settings, month_rows())
    now = [0.0]
    waits: list[float] = []

    def fake_sleep(seconds: float) -> None:
        waits.append(seconds)
        now[0] += seconds

    replay(settings, "2025-01", START, END, speed=3600, sleep=fake_sleep, clock=lambda: now[0])

    # speed 3600: one simulated hour (one file) per real second. The replay ends when the
    # simulated clock reaches the end of the last written slot.
    files = sorted(stream_dir(settings.paths.landing_dir).rglob("*.jsonl"))
    last_slot = max(
        datetime.strptime(f.name[7:20], "%Y%m%dT%H%M").replace(tzinfo=BRT) for f in files
    )
    expected = (last_slot - START).total_seconds() / 3600 + 1
    assert waits and all(w >= 0 for w in waits)
    assert now[0] == pytest.approx(expected)


def test_latest_landed_version_is_replayed(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    land_month(settings, month_rows(5), etag='"old1"')
    land_month(settings, month_rows(8), etag='"new2"')

    parts = landed_parts(settings, "2025-01")

    assert len(parts) == 1 and "new2" in parts[0].name


def test_unlanded_month_is_reported(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="vaxlake download"):
        replay(make_settings(tmp_path), "2025-01", START, END, speed=0)
