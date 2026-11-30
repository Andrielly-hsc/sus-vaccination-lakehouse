"""Streaming metrics: one JSON line per micro-batch (F04-T05).

A stream nobody watches fails silently. The first numbers an on-call engineer checks:

* **input rate vs processing rate** — if processing is slower than input, a backlog grows;
* **batch duration** — must stay below the trigger interval to keep up;
* **watermark** — how far event time has advanced (stateful queries, F05/F06);
* **state rows** — memory held by stateful operators.

The listener writes them to ``data/ops/stream_metrics.jsonl`` (and the log). Writing to a Delta
table from inside the listener is avoided on purpose: listener callbacks run on the driver while
queries are active, and a slow or failing write there would block or break the stream. F10 loads
the JSON lines into ``ops`` tables.
"""

from __future__ import annotations

import json
import logging
import threading
from pathlib import Path

from pyspark.sql.streaming import StreamingQueryListener

logger = logging.getLogger(__name__)


class MetricsListener(StreamingQueryListener):
    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path
        self._lock = threading.Lock()

    def _write(self, record: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, open(self.path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, default=str) + "\n")

    def onQueryStarted(self, event) -> None:  # noqa: N802 (Spark API name)
        logger.info("query started: %s (%s)", event.name, event.id)

    def onQueryProgress(self, event) -> None:  # noqa: N802
        p = event.progress
        record = {
            "query": p.name,
            "run_id": str(p.runId),
            "batch_id": p.batchId,
            "timestamp": p.timestamp,
            "input_rows": p.numInputRows,
            "input_rows_per_second": p.inputRowsPerSecond,
            "processed_rows_per_second": p.processedRowsPerSecond,
            "batch_duration_ms": p.batchDuration,
            "add_batch_ms": p.durationMs.get("addBatch"),
            "watermark": p.eventTime.get("watermark"),
            "state_rows": sum(s.numRowsTotal for s in p.stateOperators),
        }
        self._write(record)
        if p.numInputRows:
            logger.info(
                "%s batch %d: %d rows, %.0f rows/s in, %.0f rows/s processed, %d ms",
                p.name,
                p.batchId,
                p.numInputRows,
                p.inputRowsPerSecond or 0,
                p.processedRowsPerSecond or 0,
                p.batchDuration,
            )

    def onQueryIdle(self, event) -> None:  # noqa: N802
        pass

    def onQueryTerminated(self, event) -> None:  # noqa: N802
        if event.exception:
            logger.error("query %s terminated with error: %s", event.id, event.exception)
        else:
            logger.info("query %s terminated", event.id)
