"""Helpers to create and write lakehouse tables from their contracts."""

from __future__ import annotations

import shutil
import uuid
from pathlib import Path

from delta.tables import DeltaTable
from pyspark.sql import DataFrame, SparkSession

from vaccination_lakehouse.contracts import SchemaObject


def ensure_table(
    spark: SparkSession,
    contract: SchemaObject,
    path: Path,
    properties: dict[str, str] | None = None,
) -> None:
    """Create the Delta table with the contract's columns, comments and partitioning (no-op if
    it exists). Column comments and table properties make the table self-describing."""
    builder = DeltaTable.createIfNotExists(spark).location(str(path))
    for prop in contract.properties:
        builder = builder.addColumn(
            prop.name, prop.spark_type(), nullable=not prop.required, comment=prop.description
        )
    if contract.partition_columns:
        builder = builder.partitionedBy(*contract.partition_columns)
    if contract.description:
        builder = builder.comment(contract.description)
    for key, value in (properties or {}).items():
        builder = builder.property(key, value)
    builder.execute()


def replace_where(df: DataFrame, path: Path, predicate: str) -> None:
    """Atomically replace the rows matching ``predicate`` (idempotent reload of a slice)."""
    df.write.format("delta").mode("overwrite").option("replaceWhere", predicate).save(str(path))


def txn_app_id(checkpoint: Path, query_name: str) -> str:
    """Stable id for Delta idempotent writes (``txnAppId``), stored next to the checkpoint.

    It must live exactly as long as the checkpoint: if only the checkpoint were reset, batch ids
    would restart at 0 and Delta would wrongly skip them as already committed.
    """
    marker = checkpoint.parent / f"{checkpoint.name}.txn_app_id"
    if not marker.exists():
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(f"{query_name}-{uuid.uuid4()}", encoding="utf-8")
    return marker.read_text(encoding="utf-8").strip()


def reset_stream(table_path: Path, checkpoint: Path) -> None:
    """Delete a streaming table, its checkpoint and its txnAppId together (full refresh)."""
    shutil.rmtree(table_path, ignore_errors=True)
    shutil.rmtree(checkpoint, ignore_errors=True)
    checkpoint.parent.joinpath(f"{checkpoint.name}.txn_app_id").unlink(missing_ok=True)
