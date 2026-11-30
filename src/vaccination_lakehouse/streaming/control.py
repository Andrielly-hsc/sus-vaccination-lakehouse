"""Run a streaming query until it ends or the process is asked to stop (Ctrl+C, SIGTERM).

Why not ``query.awaitTermination()`` + ``except KeyboardInterrupt``? PySpark installs its own
SIGINT handler, which calls into the JVM (``cancelAllJobs``) while the main thread is blocked in
another JVM call (``awaitTermination``). The two calls collide on the py4j socket and the process
dies with a ``Py4JError`` instead of stopping cleanly (seen in the first live run).

The standard pattern for long-running services: the signal handler only **records** the request
(no I/O, no JVM call); the main loop waits in Python and, when asked, calls ``query.stop()``.
Stopping **interrupts** a micro-batch that is running. That is safe: its offsets are in the
checkpoint but its commit is not, so the batch is replayed on restart, and the Delta idempotent
write (``txnAppId``/``txnVersion``) prevents duplicates if it had already been written.
"""

from __future__ import annotations

import logging
import signal
import threading

logger = logging.getLogger(__name__)


def run_until_stopped(query, poll_seconds: float = 1.0) -> str:
    """Block until the query ends ('finished') or SIGINT/SIGTERM arrives ('stopped').

    Re-raises the query's exception if it failed.
    """
    stop = threading.Event()

    def request_stop(signum, frame) -> None:  # noqa: ARG001 (signal handler signature)
        stop.set()

    previous = {sig: signal.signal(sig, request_stop) for sig in (signal.SIGINT, signal.SIGTERM)}
    try:
        while query.isActive and not stop.is_set():
            stop.wait(poll_seconds)
        if stop.is_set():
            logger.info(
                "stop requested: a running micro-batch is interrupted and replayed on restart"
            )
            query.stop()
            return "stopped"
        query.awaitTermination()  # returns at once; raises if the query failed
        return "finished"
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
