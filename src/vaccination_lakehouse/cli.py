"""Command-line interface: ``vaxlake <command>``.

Each pipeline step becomes a sub-command as features are implemented (see docs/README.md).
"""

from __future__ import annotations

import logging
import tempfile
from pathlib import Path

import typer
from pydantic import ValidationError

from vaccination_lakehouse import __version__
from vaccination_lakehouse.config import Settings, get_settings
from vaccination_lakehouse.logging_setup import configure_logging

logger = logging.getLogger(__name__)

app = typer.Typer(
    name="vaxlake",
    help="Real-time SUS vaccination lakehouse (PySpark + Delta Lake).",
    no_args_is_help=True,
    add_completion=False,
)


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"vaxlake {__version__}")
        raise typer.Exit()


def _load_settings() -> Settings:
    """Load settings or exit with a readable message instead of a traceback."""
    try:
        return get_settings()
    except (ValidationError, FileNotFoundError, ValueError) as exc:
        typer.secho(f"Invalid configuration:\n{exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        help="Show the version and exit.",
        callback=_print_version,
        is_eager=True,
    ),
) -> None:
    """Real-time SUS vaccination lakehouse (PySpark + Delta Lake)."""


@app.command()
def info() -> None:
    """Show installed versions and the active configuration profile."""
    from importlib.metadata import version as pkg_version

    settings = _load_settings()
    for package in ("vaccination-lakehouse", "pyspark", "delta-spark"):
        typer.echo(f"{package:<22} {pkg_version(package)}")
    typer.echo(f"{'profile':<22} {settings.profile}")
    typer.echo(
        f"{'scope':<22} {','.join(settings.scope.ufs)} "
        f"{settings.scope.start_month}..{settings.scope.end_month}"
    )


@app.command("smoke-test")
def smoke_test() -> None:
    """Start Spark, write and read back a small Delta table (checks Java, Spark and Delta)."""
    settings = _load_settings()
    configure_logging(settings.logging.level, settings.logging.json_format)

    from vaccination_lakehouse.spark import get_spark  # imported late: starting Spark is slow

    spark = get_spark(settings, app_name="vaxlake-smoke-test")
    with tempfile.TemporaryDirectory() as tmp:
        path = str(Path(tmp) / "smoke_delta")
        spark.range(5).write.format("delta").save(path)
        rows = spark.read.format("delta").load(path).count()
        version = spark.sql(f"DESCRIBE HISTORY delta.`{path}`").first()["version"]
    spark.stop()

    if rows != 5:
        typer.secho(f"Expected 5 rows, read {rows}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)
    typer.secho(
        f"OK - Spark {spark.version} wrote and read a Delta table (version {version}).",
        fg=typer.colors.GREEN,
    )


def _parse_months(value: str | None) -> list[str] | None:
    """``2025-01`` or ``2025-01:2025-03`` → list of months; None → configured scope."""
    if not value:
        return None
    from vaccination_lakehouse.ingestion.download import months_between

    start, _, end = value.partition(":")
    return months_between(start, end or start)


@app.command()
def download(
    months: str = typer.Option(
        None, "--months", help="YYYY-MM or YYYY-MM:YYYY-MM (default: the configured scope)."
    ),
    force: bool = typer.Option(False, "--force", help="Download again even if already landed."),
) -> None:
    """Download SI-PNI months and land the rows of the scope UFs (gzip CSV parts + manifest)."""
    settings = _load_settings()
    configure_logging(settings.logging.level, settings.logging.json_format)
    from vaccination_lakehouse.ingestion.download import download as run_download

    results = run_download(settings, _parse_months(months), force=force)
    for result in results:
        typer.echo(
            f"{result.month}  {result.status:<10} {result.rows_kept:>12,} rows  "
            f"{result.files} files"
        )


@app.command()
def ingest(
    full_refresh: bool = typer.Option(
        False, "--full-refresh", help="Delete bronze and its checkpoint, then reload all landing."
    ),
    yes: bool = typer.Option(False, "--yes", help="Confirm --full-refresh without prompting."),
) -> None:
    """Load new landing files into bronze (exactly once) and reconcile with the manifest."""
    settings = _load_settings()
    configure_logging(settings.logging.level, settings.logging.json_format)
    if full_refresh and not yes:
        typer.confirm("Delete bronze.sipni_doses_raw and reload everything?", abort=True)

    from vaccination_lakehouse.ingestion.bronze_batch import ingest_sipni, reconcile
    from vaccination_lakehouse.spark import get_spark

    spark = get_spark(settings, app_name="vaxlake-ingest")
    result = ingest_sipni(spark, settings, full_refresh=full_refresh)
    problems = reconcile(spark, settings)
    typer.echo(f"bronze.sipni_doses_raw: +{result.rows:,} rows in {result.batches} micro-batches")
    if problems:
        for problem in problems:
            typer.secho(f"  ✗ {problem}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)
    typer.secho("  ✓ every landing file reconciles with bronze", fg=typer.colors.GREEN)


@app.command()
def reference(
    force: bool = typer.Option(False, "--force", help="Download again even if unchanged."),
) -> None:
    """Load IBGE municipalities, SINASC live births (aggregated) and seeds into bronze."""
    settings = _load_settings()
    configure_logging(settings.logging.level, settings.logging.json_format)
    from vaccination_lakehouse.ingestion.reference import ingest_reference
    from vaccination_lakehouse.spark import get_spark

    spark = get_spark(settings, app_name="vaxlake-reference")
    for result in ingest_reference(spark, settings, force=force):
        typer.echo(f"{result.name:<22} {result.status:<11} {result.rows:>8,} rows")


@app.command()
def replay(
    month: str = typer.Option(..., "--month", help="Landed vaccination month to replay, YYYY-MM."),
    start: str = typer.Option(
        None, "--start", help="Simulated start date (default: 1st of month)."
    ),
    days: int = typer.Option(7, "--days", min=1, help="Simulated days of emission to replay."),
    speed: float = typer.Option(
        None, "--speed", help="Simulated seconds per real second; 0 = as fast as possible."
    ),
    sample: float = typer.Option(1.0, "--sample", min=0.0, max=1.0, help="Share of records."),
    ufs: str = typer.Option(None, "--ufs", help="Comma-separated facility UFs, e.g. ES."),
) -> None:
    """Replay landed records as a live event stream (JSON lines in landing/sipni/stream)."""
    from datetime import date, datetime, timedelta

    from vaccination_lakehouse.streaming.replayer import BRT
    from vaccination_lakehouse.streaming.replayer import replay as run_replay

    settings = _load_settings()
    configure_logging(settings.logging.level, settings.logging.json_format)
    first = date.fromisoformat(start) if start else date.fromisoformat(f"{month}-01")
    window_start = datetime(first.year, first.month, first.day, tzinfo=BRT)
    result = run_replay(
        settings,
        month,
        window_start,
        window_start + timedelta(days=days),
        speed=speed,
        sample=sample,
        ufs=ufs.split(",") if ufs else None,
    )
    typer.echo(
        f"{result.events:,} events in {result.files} files "
        f"({result.redeliveries} redelivered, {result.delayed} delayed, "
        f"{result.skipped_outside_window:,} outside the window)"
    )


@app.command()
def stream(
    available_now: bool = typer.Option(
        False, "--available-now", help="Process the files available now, then stop."
    ),
    full_refresh: bool = typer.Option(False, "--full-refresh", help="Reset table and checkpoint."),
    yes: bool = typer.Option(False, "--yes", help="Confirm --full-refresh without prompting."),
) -> None:
    """Stream replayed events into bronze.sipni_dose_events_raw (Ctrl+C stops cleanly)."""
    settings = _load_settings()
    configure_logging(settings.logging.level, settings.logging.json_format)
    if full_refresh and not yes:
        typer.confirm("Delete bronze.sipni_dose_events_raw and its checkpoint?", abort=True)

    from vaccination_lakehouse.spark import get_spark
    from vaccination_lakehouse.streaming.bronze_stream import start_events_stream
    from vaccination_lakehouse.streaming.listeners import MetricsListener

    spark = get_spark(settings, app_name="vaxlake-stream")
    listener = MetricsListener(settings.paths.data_dir / "ops" / "stream_metrics.jsonl")
    spark.streams.addListener(listener)
    query = start_events_stream(
        spark, settings, available_now=available_now, full_refresh=full_refresh
    )
    typer.echo(f"streaming into bronze.sipni_dose_events_raw (query {query.id}); Ctrl+C to stop")
    from vaccination_lakehouse.streaming.control import run_until_stopped

    try:
        outcome = run_until_stopped(query)
    finally:
        # Detach the Python listener and stop Spark while Python is still alive; otherwise the
        # JVM delivers the last "query terminated" event to a process that is shutting down.
        spark.streams.removeListener(listener)
        spark.stop()
    typer.echo(f"stream {outcome} cleanly; the checkpoint is consistent")
