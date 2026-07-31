"""Atomic JSON file I/O.

Write to a temp file in the SAME directory, fsync, then ``os.replace()`` onto the
target. ``os.replace`` is atomic on both Windows and POSIX when source and
destination are on the same filesystem, so a crash, kill, disk-full, or a
concurrent reader never observes a truncated / half-written file — the file is
either the old contents or the new contents, never a mix.

Use this for every live data file (config.json, catalog.json, error_db.json,
feedback.json, knowledge graph, the SQL mirror) instead of ``open(path, "w")``.
"""

import json
import os
import tempfile
import time


class FileLock:
    """Cross-process exclusive lock via a sidecar `.lock` file.

    Uses `O_CREAT | O_EXCL` (atomic on both NTFS and POSIX) to safely
    gate read-modify-write sequences across multiple uvicorn workers
    sharing the same filesystem — without any third-party dependency.

    Usage:
        with FileLock(path):           # path of the DATA file (not the lock)
            data = read_json(path)
            data["key"] = "value"
            write_json_atomic(path, data)

    Stale-lock recovery: if the process holding the lock is killed, the
    `.lock` file stays. We consider it stale after 30 s and remove it
    automatically — long enough to outlast any normal write, short enough
    to recover within one API call timeout.
    """
    _STALE_AFTER = 30.0
    _RETRY_INTERVAL = 0.02

    def __init__(self, path: str, timeout: float = 5.0):
        self._lock_path = path + ".lock"
        self._timeout = timeout
        self._fd = None

    def __enter__(self):
        deadline = time.monotonic() + self._timeout
        while True:
            try:
                self._fd = os.open(
                    self._lock_path,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                )
                return self
            except FileExistsError:
                # Stale lock recovery
                try:
                    if time.time() - os.path.getmtime(self._lock_path) > self._STALE_AFTER:
                        os.unlink(self._lock_path)
                        continue
                except OSError:
                    pass
                if time.monotonic() > deadline:
                    raise TimeoutError(
                        f"Could not acquire lock {self._lock_path} after {self._timeout}s"
                    )
                time.sleep(self._RETRY_INTERVAL)

    def __exit__(self, *_args):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        try:
            os.unlink(self._lock_path)
        except OSError:
            pass


def write_json_atomic(path: str, data, *, indent: int = 2, ensure_ascii: bool = False, default=None):
    """Serialize ``data`` to ``path`` atomically.

    ``default`` is passed through to ``json.dump`` (e.g. ``default=str`` to coerce
    datetimes / Decimals that aren't natively JSON-serializable)."""
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=indent, ensure_ascii=ensure_ascii, default=default)
            f.flush()
            os.fsync(f.fileno())
        # Atomic swap. On Windows os.replace can raise PermissionError if a reader
        # (or an AV/indexer scanning the just-written file) briefly holds the
        # target/temp open — retry with exponential backoff starting at 50ms and
        # capped at 0.4s. Tolerates ~2s of transient contention before giving up,
        # which keeps busy Windows/IIS+AV boxes from surfacing a spurious write
        # failure while still failing fast on a real, persistent lock.
        _delay = 0.05
        for _attempt in range(8):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if _attempt == 7:
                    raise
                time.sleep(_delay)
                _delay = min(_delay * 2, 0.4)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_json(path: str, default=None):
    """Load JSON from ``path``; return ``default`` on a missing or corrupt file."""
    if not os.path.exists(path):
        return default
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default
