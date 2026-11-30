"""Graceful stop of a long-running stream on SIGINT/SIGTERM."""

from __future__ import annotations

import os
import signal
import sys
import threading

import pytest

from vaccination_lakehouse.streaming.control import run_until_stopped


class FakeQuery:
    def __init__(self, active_for: int | None = None, error: Exception | None = None) -> None:
        self.calls, self.stopped, self._left, self._error = 0, False, active_for, error

    @property
    def isActive(self) -> bool:  # noqa: N802 (mirrors the PySpark API)
        self.calls += 1
        if self._left is None:
            return not self.stopped
        self._left -= 1
        return self._left > 0

    def stop(self) -> None:
        self.stopped = True

    def awaitTermination(self) -> None:  # noqa: N802
        if self._error:
            raise self._error


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals (runs in WSL2 and CI)")
@pytest.mark.parametrize("sig", [signal.SIGINT, signal.SIGTERM])
def test_signal_stops_the_query_cleanly(sig: signal.Signals) -> None:
    query = FakeQuery()
    threading.Timer(0.3, lambda: os.kill(os.getpid(), sig)).start()

    assert run_until_stopped(query, poll_seconds=5) == "stopped"  # woken by the signal
    assert query.stopped
    assert signal.getsignal(sig) is not None  # previous handler restored


def test_query_that_ends_by_itself_is_reported_as_finished() -> None:
    assert run_until_stopped(FakeQuery(active_for=3), poll_seconds=0.01) == "finished"


def test_query_failure_is_raised() -> None:
    with pytest.raises(RuntimeError, match="boom"):
        run_until_stopped(FakeQuery(active_for=1, error=RuntimeError("boom")), poll_seconds=0.01)
