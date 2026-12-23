"""Acceptance checks over the request log (spec §8 page 6): count, status sequence, minimum
interval between requests and a start time, as the v1 journal's verify did.

The log is ``requests.log`` plus its rotated files (``requests.log.1`` … ``.10``, oldest last).
Entries are ordered by when each request started (``ts``).
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from devtest.engine import scope_key
from devtest.reqlog import BACKUP_COUNT, REQUESTS_FILE

OUTCOMES = frozenset({"timeout", "reset", "closed", "client_closed", "error"})
# ``ts`` has millisecond precision, so a gap can read up to 1 ms short.
INTERVAL_TOLERANCE = 0.001


@dataclass
class LogRead:
    """``unreadable``: for each line that could not be used (corrupt, or written without its
    details), the time the next usable line's request ended, or None at the end."""

    entries: list[dict[str, Any]] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)
    unreadable: list[float | None] = field(default_factory=list)
    # The oldest rotated file exists, so lines older than its first may be gone.
    history_from: float | None = None
    full: bool = False


def log_files(path: Path) -> list[Path]:
    """The live file and its rotated files, oldest first. ``path`` is the file or its folder."""
    live = path / REQUESTS_FILE if path.is_dir() else path
    rotated = [live.with_name(f"{live.name}.{n}") for n in range(BACKUP_COUNT, 0, -1)]
    found = [p for p in [*rotated, live] if p.is_file()]
    if not found:
        raise FileNotFoundError(f"no request log at {live}")
    return found


def read_log(path: Path) -> LogRead:
    files = log_files(path)
    result = LogRead(files=files)
    # Open newest first, then read: an open file survives a rotation's rename, so a rotation
    # meanwhile repeats a file (skipped by inode) instead of losing one.
    handles = []
    inodes: set[tuple[int, int]] = set()
    try:
        for file in reversed(files):
            try:
                stream = file.open("rb")
            except FileNotFoundError:
                continue
            stat = os.fstat(stream.fileno())
            if (stat.st_dev, stat.st_ino) in inodes:
                stream.close()
                continue
            inodes.add((stat.st_dev, stat.st_ino))
            handles.append((file, stream))
        handles.reverse()
        result.full = bool(handles) and handles[0][0].name.endswith(f".{BACKUP_COUNT}")
        seen: set[str] = set()
        pending: list[int] = []  # unreadable lines waiting for the next usable one
        for index, (_, stream) in enumerate(handles):
            live = index == len(handles) - 1
            for entry in _lines(stream, live, result, pending):
                ident = entry.get("id")
                if isinstance(ident, str):
                    if ident in seen:
                        continue
                    seen.add(ident)
                if result.history_from is None:
                    result.history_from = _start(entry)
                result.entries.append(entry)
    finally:
        for _, stream in handles:
            stream.close()
    return result


def _end(entry: dict[str, Any]) -> float | None:
    start = _start(entry)
    duration = entry.get("duration_ms")
    if start is None:
        return None
    if isinstance(duration, int | float) and math.isfinite(duration) and duration >= 0:
        return start + duration / 1000
    return start


def _lines(
    stream: Any, live: bool, result: LogRead, pending: list[int]
) -> Iterator[dict[str, Any]]:
    for raw in stream:
        if not raw.strip():
            continue
        if live and not raw.endswith(b"\n"):
            break  # still being written
        try:
            entry = json.loads(raw)
        except ValueError:
            entry = None
        if not isinstance(entry, dict) or _start(entry) is None or "log_error" in entry:
            # Corrupt, or written without its details after a logging failure.
            pending.append(len(result.unreadable))
            result.unreadable.append(None)
            continue
        end = _end(entry)
        for index in pending:
            result.unreadable[index] = end
        pending.clear()
        yield entry


def parse_time(value: str) -> datetime:
    """An ISO 8601 time with a zone, such as ``2026-12-12T03:00:00Z``."""
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("time must be ISO 8601, such as 2026-12-12T03:00:00Z") from None
    if moment.tzinfo is None:
        raise ValueError("time needs a zone, such as Z or +09:00")
    return moment


def _start(entry: dict[str, Any]) -> float | None:
    ts = entry.get("ts")
    if not isinstance(ts, str):
        return None
    try:
        return parse_time(ts).timestamp()
    except ValueError:
        return None


def parse_statuses(text: str) -> list[int | str]:
    """``503,503,200`` or with outcomes for requests that got no response:
    ``timeout,reset,200``."""
    expected: list[int | str] = []
    for item in text.split(","):
        item = item.strip()
        if item.isdigit() and 100 <= int(item) <= 599:
            expected.append(int(item))
        elif item in OUTCOMES:
            expected.append(item)
        else:
            choices = ", ".join(sorted(OUTCOMES))
            raise ValueError(f"each status is an HTTP status or one of: {choices}")
    return expected


def scope_filter(value: str) -> str:
    """``global``, ``header:<value>`` or ``ip:<address>``, keyed as the engine keys it."""
    if value == "global":
        return value
    if value.startswith("header:"):
        # The add-on reads header bytes as Latin-1; match what it hashed.
        raw = value.removeprefix("header:").encode("utf-8").decode("latin-1")
        return scope_key("header:", raw)
    if value.startswith("ip:"):
        return scope_key("ip:", value.removeprefix("ip:"))
    raise ValueError("scope is global, header:<value> or ip:<address>")


def _selected(
    entry: dict[str, Any],
    *,
    rule: str | None,
    scope: str | None,
    method: str | None,
    path: str | None,
    since: float | None,
) -> bool:
    if since is not None and (_start(entry) or 0) < since:
        return False
    if method is not None and str(entry.get("method", "")).upper() != method.upper():
        return False
    if path is not None and _path(entry.get("url")) != path:
        return False
    if rule is None and scope is None:
        return True
    hits = entry.get("hits")
    if not isinstance(hits, list):
        return False
    return any(
        isinstance(hit, dict)
        and (rule is None or hit.get("rule") == rule)
        and (scope is None or hit.get("scope") == scope)
        for hit in hits
    )


def _path(url: object) -> str | None:
    if not isinstance(url, str):
        return None
    try:
        return urlsplit(url).path or "/"
    except ValueError:
        return None


def result_of(entry: dict[str, Any]) -> int | str | None:
    """The status for a response, else the outcome (timeout, reset, …)."""
    if entry.get("outcome") == "response":
        status = entry.get("status")
        return status if isinstance(status, int) else None
    outcome = entry.get("outcome")
    return outcome if isinstance(outcome, str) else None


class Settling:
    """Decides when a check that is repeated for up to ``wait`` seconds has its answer.

    A match counts only once it has held for ``settle`` seconds, so a request that comes just
    after the expected ones (one retry too many) is not missed. Expecting no request at all
    can only be confirmed by watching for the whole of ``wait``.
    """

    def __init__(self, wait: float, settle: float, now: float):
        self._deadline = now + wait
        self._settle = settle
        self._since: float | None = None

    def done(self, result: dict[str, Any], now: float) -> bool:
        if not result["matched"]:
            self._since = None
            return now >= self._deadline
        if self._since is None:
            self._since = now
        if result["actual"]["count"] == 0 and now < self._deadline:
            return False
        return now - self._since >= self._settle


def verify(
    log: LogRead,
    *,
    count: int | None = None,
    statuses: list[int | str] | None = None,
    min_interval: float | None = None,
    rule: str | None = None,
    scope: str | None = None,
    method: str | None = None,
    path: str | None = None,
    since: str | None = None,
) -> dict[str, Any]:
    if count is not None and (type(count) is not int or count < 0):
        raise ValueError("count must be a nonnegative integer")
    if statuses is not None and count is not None and len(statuses) != count:
        raise ValueError("statuses must list count entries")
    if min_interval is not None and (not math.isfinite(min_interval) or min_interval < 0):
        raise ValueError("min interval must be finite and nonnegative")
    if count is None and statuses is None and min_interval is None:
        raise ValueError("give at least one of count, statuses, min interval")
    if path is not None and not path.startswith("/"):
        raise ValueError("path must start with /")
    start = parse_time(since).timestamp() if since is not None else None
    key = scope_filter(scope) if scope is not None else None
    rows = [
        e
        for e in log.entries
        if _selected(e, rule=rule, scope=key, method=method, path=path, since=start)
    ]
    rows.sort(key=lambda e: _start(e) or 0.0)  # stable: equal times keep log order
    times = [_start(e) or 0.0 for e in rows]
    actual = [result_of(e) for e in rows]
    intervals = [round(b - a, 3) for a, b in zip(times, times[1:], strict=False)]
    incomplete = []
    if log.full and (start is None or (log.history_from or 0.0) > start):
        incomplete.append("history_lost")
    # An unusable line matters unless the next usable line's request ended before --since.
    unreadable = sum(1 for end in log.unreadable if start is None or end is None or end >= start)
    if unreadable:
        incomplete.append("unreadable_lines")
    failures = []
    expected_count = count if count is not None else (len(statuses) if statuses else None)
    if expected_count is not None and len(rows) != expected_count:
        failures.append("count")
    if statuses is not None and actual != statuses:
        failures.append("statuses")
    # With nothing else asked for, fewer than two requests leave no interval to check: that is
    # a client that never retried (or never called), not one that waited long enough.
    unchecked = expected_count is None and not intervals
    if min_interval is not None and (
        unchecked or any(gap < min_interval - INTERVAL_TOLERANCE for gap in intervals)
    ):
        failures.append("min_interval")
    return {
        "matched": not incomplete and not failures,
        "complete": not incomplete,
        "incomplete_reasons": incomplete,
        "failures": failures,
        "actual": {"count": len(rows), "statuses": actual, "intervals_seconds": intervals},
        "unreadable_lines": unreadable,
        "files": len(log.files),
    }
