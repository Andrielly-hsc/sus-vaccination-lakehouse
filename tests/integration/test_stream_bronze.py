"""Replayed events → bronze: exactly-once, duplicates kept, restart, latency and metrics."""

from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

import pytest
from pyspark.sql import SparkSession
from pyspark.sql import functions as F

from sipni_fake import land_month, month_rows
from vaccination_lakehouse.config import Settings
from vaccination_lakehouse.streaming.bronze_stream import (
    TABLE,
    ingest_events,
    start_events_stream,
)
from vaccination_lakehouse.streaming.listeners import MetricsListener
from vaccination_lakehouse.streaming.replayer import BRT, replay

pytestmark = pytest.mark.integration
START, END = datetime(2025, 1, 1, tzinfo=BRT), datetime(2025, 3, 1, tzinfo=BRT)


def make_settings(tmp_path: Path, **streaming) -> Settings:
    return Settings(
        paths={"data_dir": tmp_path / "data"},
        scope={"ufs": ["ES"], "start_month": "2025-01", "end_month": "2025-01"},
        streaming={
            "interval_minutes": 360,
            "dup_rate": 0.1,
            "disorder_rate": 0.1,
            "trigger_seconds": 1,
            **streaming,
        },
    )


def events_table(spark: SparkSession, settings: Settings):
    return spark.read.format("delta").load(str(settings.paths.table_path(TABLE)))


def wait_for(predicate, timeout: float = 60.0, step: float = 0.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(step)
    return False


def test_every_delivered_event_lands_once(spark: SparkSession, tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    land_month(settings, month_rows(60))
    replayed = replay(settings, "2025-01", START, END, speed=0)

    first = ingest_events(spark, settings)
    df = events_table(spark, settings)

    assert first.rows == replayed.events == df.count()  # redeliveries kept in bronze
    assert df.select("event_id").distinct().count() == 60  # ...but each dose once by id
    assert df.filter(F.col("dose_id") != F.col("co_documento")).count() == 0  # payload flattened
    types = dict(df.dtypes)
    assert types["event_time"] == "timestamp" and types["co_documento"] == "string"
    assert df.filter("emitted_at < event_time").count() == 0

    second = ingest_events(spark, settings)  # nothing new
    assert second.rows == 0 and events_table(spark, settings).count() == replayed.events


def test_stopping_and_restarting_loses_and_duplicates_nothing(
    spark: SparkSession, tmp_path: Path
) -> None:
    settings = make_settings(tmp_path, interval_minutes=60, max_files_per_trigger=1)
    land_month(settings, month_rows(80))
    replayed = replay(settings, "2025-01", START, END, speed=0)
    assert replayed.files > 5

    query = start_events_stream(spark, settings)  # live mode, 1 file per micro-batch
    assert wait_for(lambda: (query.lastProgress or {}).get("batchId", -1) >= 2)
    query.stop()  # stopped mid-replay
    partial = events_table(spark, settings).count()
    assert 0 < partial < replayed.events

    ingest_events(spark, settings)  # restart from the checkpoint

    assert events_table(spark, settings).count() == replayed.events  # emitted = ingested


def test_live_stream_picks_up_new_files_within_a_few_triggers(
    spark: SparkSession, tmp_path: Path
) -> None:
    settings = make_settings(tmp_path, dup_rate=0.0, disorder_rate=0.0)
    land_month(settings, month_rows(20))
    query = start_events_stream(spark, settings)
    try:
        assert wait_for(lambda: query.status.get("isTriggerActive") is not None, timeout=30)
        published = time.monotonic()
        replayed = replay(settings, "2025-01", START, END, speed=0)

        arrived = wait_for(
            lambda: events_table(spark, settings).count() == replayed.events, timeout=60
        )
        latency = time.monotonic() - published
    finally:
        query.stop()

    assert arrived, "events did not reach bronze"
    assert latency < 30  # contract SLA: ~2 trigger intervals plus processing


def test_metrics_listener_records_every_batch(spark: SparkSession, tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    land_month(settings, month_rows(30))
    replayed = replay(settings, "2025-01", START, END, speed=0)
    metrics = tmp_path / "stream_metrics.jsonl"
    listener = MetricsListener(metrics)
    spark.streams.addListener(listener)
    try:
        ingest_events(spark, settings)

        def recorded_rows() -> int:
            if not metrics.exists():
                return 0
            lines = metrics.read_text(encoding="utf-8").splitlines()
            return sum(json.loads(line)["input_rows"] for line in lines)

        assert wait_for(lambda: recorded_rows() == replayed.events, timeout=30)
    finally:
        spark.streams.removeListener(listener)

    record = json.loads(metrics.read_text(encoding="utf-8").splitlines()[0])
    assert {
        "batch_id",
        "input_rows_per_second",
        "processed_rows_per_second",
        "batch_duration_ms",
    } <= set(record)
