"""Has today's daily cycle run? The add-on's .last_run file, shared by addon.py and the bot process it starts.

One line, the day and the stage:
  2026-12-24          done (finished, or failed on its own - a failure is not retried the same day)
  2026-12-24 start 1  started, attempt 1. Still there with no cycle running: a restart cut it off, so it runs
                      again, at most MAX_ATTEMPTS times a day (every attempt may pay for a model call)
  2026-12-24 orders   real orders may have been sent. Cut off here the cycle is NOT repeated: it could buy twice

Deleting the file makes today's cycle run again, whatever the stage.
"""
import os
from datetime import datetime
from pathlib import Path

ENV = "BOT_CYCLE_MARKER"  # the file's path, set by the add-on for the processes it starts
MAX_ATTEMPTS = 3


def _write(path, text):
    """Replaced in one step and flushed to disk: a power cut leaves the old or the new line, never half."""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def _stage(path, today):
    """(stage, attempts) of today's cycle: "", "start", "orders" or "done"."""
    path = Path(path)
    parts = path.read_text(encoding="utf-8").split() if path.exists() else []
    if not parts or parts[0] != today:
        return "", 0
    if len(parts) == 1:
        return "done", 0
    return parts[1], int(parts[2]) if len(parts) > 2 else 0


def done(path, today):
    return _stage(path, today)[0] == "done"


def run_daily(path, today, run):
    """Runs today's cycle unless it is done; `run` returns (exit code, last error line).
    Returns (outcome, code, err): "ran", "interrupted" (tried again on the next call), or for a cycle that is
    given up "orders" (cut off while trading) / "attempts" (cut off MAX_ATTEMPTS times)."""
    stage, attempts = _stage(path, today)
    if stage == "orders" or attempts >= MAX_ATTEMPTS:
        _write(path, today)
        return ("orders" if stage == "orders" else "attempts"), None, ""
    _write(path, f"{today} start {attempts + 1}")
    code, err = run()  # a container stop raises SystemExit here, so the line below is not reached
    if code is not None and code < 0:  # the process was killed (a signal), it did not fail on its own
        return "interrupted", code, err
    _write(path, today)
    return "ran", code, err


def orders_started():
    """Called by the bot right before the daily cycle's first real order. An error here stops the cycle
    before it trades. Without the add-on (run by hand) there is nothing to mark."""
    path = os.environ.get(ENV)
    if not path:
        return
    path = Path(path)
    parts = path.read_text(encoding="utf-8").split() if path.exists() else []
    _write(path, f"{parts[0] if parts else datetime.now().strftime('%Y-%m-%d')} orders")
