"""Stream replayed events into ``bronze.sipni_dose_events_raw`` (F04-T03).

The first hop of a stream stays as simple as bronze in batch: read, add provenance, append.
Exactly-once relies on the same three pieces (F03): a replayable source (immutable JSON files),
the query **checkpoint**, and Delta **idempotent writes** in ``foreachBatch``. Duplicates that
the *feed* sends on purpose (at-least-once delivery) are kept here — bronze stores what arrived;
silver deduplicates (F05).
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from pyspark.sql import DataFrame, SparkSession
from pyspark.sql import functions as F
from pyspark.sql import types as T
from pyspark.sql.streaming import StreamingQuery

from vaccination_lakehouse.config import Settings
from vaccination_lakehouse.contracts import SchemaObject, table
from vaccination_lakehouse.lakehouse import ensure_table, reset_stream, txn_app_id
from vaccination_lakehouse.logging_setup import RUN_ID
from vaccination_lakehouse.streaming.replayer import stream_dir

logger = logging.getLogger(__name__)

TABLE = "bronze.sipni_dose_events_raw"
QUERY_NAME = "bronze_sipni_events"


@dataclass(frozen=True)
class StreamResult:
    rows: int
    batch_ids: tuple[int, ...]


def _lineage(contract: SchemaObject, prefix: str) -> list:
    return [
        p
        for p in contract.properties
        if any(s.startswith(prefix) for s in (getattr(p, "transformSourceObjects", None) or []))
    ]


def event_schema(contract: SchemaObject) -> T.StructType:
    """Read schema of the JSON events: envelope fields + nested ``payload`` (all text)."""
    envelope = [
        p
        for p in _lineage(contract, "event.")
        if not p.transformSourceObjects[0].startswith("event.payload.")
    ]
    payload = _lineage(contract, "event.payload.")
    return T.StructType(
        [T.StructField(p.name, p.spark_type()) for p in envelope]
        + [
            T.StructField(
                "payload", T.StructType([T.StructField(p.name, T.StringType()) for p in payload])
            )
        ]
    )


def read_events(spark: SparkSession, settings: Settings, contract: SchemaObject) -> DataFrame:
    return (
        spark.readStream.format("json")
        .schema(event_schema(contract))
        .option("maxFilesPerTrigger", settings.streaming.max_files_per_trigger)
        .option("pathGlobFilter", "*.jsonl")
        .load(str(stream_dir(settings.paths.landing_dir) / "*"))
        .withColumn("_source_file", F.col("_metadata.file_path"))
    )


def start_events_stream(
    spark: SparkSession,
    settings: Settings,
    *,
    available_now: bool = False,
    full_refresh: bool = False,
) -> StreamingQuery:
    """Start the query and return it (non-blocking)."""
    contract = table(TABLE)
    path = settings.paths.table_path(TABLE)
    checkpoint = settings.paths.checkpoint_path(QUERY_NAME)
    if full_refresh:
        logger.warning("full refresh: deleting %s and its checkpoint", TABLE)
        reset_stream(path, checkpoint)
    ensure_table(
        spark,
        contract,
        path,
        {"layer": "bronze", "contract_id": "vaxlake-bronze-sipni-dose-events-raw"},
    )
    app_id = txn_app_id(checkpoint, QUERY_NAME)
    columns = contract.columns
    envelope = [f.name for f in event_schema(contract) if f.name != "payload"]

    def write_batch(batch: DataFrame, batch_id: int) -> None:
        started = time.monotonic()
        out = (
            batch.select(*envelope, "payload.*", "_source_file")
            .withColumns(
                {
                    "_batch_id": F.lit(f"{RUN_ID}-{batch_id}"),
                    "_ingested_at": F.current_timestamp(),
                    "_ingest_date": F.current_date(),
                }
            )
            .select(*columns)
        )
        (
            out.write.format("delta")
            .mode("append")
            .option("txnAppId", app_id)
            .option("txnVersion", batch_id)
            .save(str(path))
        )
        logger.info("events batch %d written in %.1fs", batch_id, time.monotonic() - started)

    writer = (
        read_events(spark, settings, contract)
        .writeStream.queryName(QUERY_NAME)
        .option("checkpointLocation", str(checkpoint))
        .foreachBatch(write_batch)
    )
    trigger = (
        {"availableNow": True}
        if available_now
        else {"processingTime": f"{settings.streaming.trigger_seconds} seconds"}
    )
    return writer.trigger(**trigger).start()


def ingest_events(
    spark: SparkSession, settings: Settings, *, full_refresh: bool = False
) -> StreamResult:
    """Process every event file available now, then stop (tests, catch-up)."""
    query = start_events_stream(spark, settings, available_now=True, full_refresh=full_refresh)
    query.awaitTermination()
    progress = query.recentProgress
    return StreamResult(
        rows=sum(p.get("numInputRows", 0) for p in progress),
        batch_ids=tuple(
            sorted({p["batchId"] for p in progress if p.get("durationMs", {}).get("addBatch")})
        ),
    )
