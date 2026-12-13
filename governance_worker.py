"""Run source-specific schedules while the application process is running."""

import os
import sqlite3
import threading

import data_governance
import observability


def tick(work, sources, now=None):
    runs = 0
    for path in set(os.path.realpath(s) for s in sources if s):
        try:
            if data_governance.Registry(work, path).run_due(now):
                runs += 1
        except (ValueError, OSError, sqlite3.Error, KeyError):
            observability.count("governance.monitor_error")
    return runs


POLL_SECONDS = 30
_lock = threading.Lock()
_worker = None


def start(work, sources, *, stop=None):
    """Start one monitor per process. A supplied event allows an orderly shutdown."""
    global _worker
    with _lock:
        if _worker and _worker.is_alive():
            return _worker
        stopped = stop if stop is not None else threading.Event()

        def loop():
            while not stopped.is_set():
                try:
                    tick(work, sources())
                except Exception:
                    # A bad source inventory must not silently stop future checks.
                    observability.count("governance.inventory_error")
                stopped.wait(POLL_SECONDS)

        _worker = threading.Thread(target=loop, name="governance-monitor", daemon=True)
        _worker.start()
        return _worker
