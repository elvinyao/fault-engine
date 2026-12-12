"""Following a log file that its writer rotates (rename to ``.1``, new file) or truncates.

``Follower.poll()`` is synchronous and cheap: it returns the complete lines appended since
the last call. Callers poll it on a timer.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import BinaryIO

CHUNK = 256 * 1024
MAX_LINE = 4 * 1024 * 1024  # a longer line is dropped, not buffered without end


class Follower:
    def __init__(self, path: Path, *, from_start: bool = False):
        self.path = path
        self._file: BinaryIO | None = None
        self._inode: int | None = None
        self._buffer = b""
        self._skipping = False  # inside an overlong line
        self._at_end = not from_start  # only for a file that is there at the first poll

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None

    def _open(self, *, at_end: bool) -> bool:
        try:
            handle = self.path.open("rb")
        except OSError:
            return False
        self._file = handle
        self._inode = os.fstat(handle.fileno()).st_ino
        if at_end:
            handle.seek(0, os.SEEK_END)
        self._buffer = b""
        self._skipping = False
        return True

    def poll(self) -> list[str]:
        if self._file is None:
            at_end, self._at_end = self._at_end, False
            if not self._open(at_end=at_end):
                return []
        assert self._file is not None
        lines = self._drain()
        try:
            st = os.stat(self.path)
        except OSError:
            return lines  # rotated and not yet replaced: keep reading the old file
        if st.st_ino != self._inode:
            # Rotated: finish the old file, then read the new one from its start.
            lines += self._drain()
            self.close()
            if self._open(at_end=False):
                lines += self._drain()
        elif st.st_size < self._file.tell():
            self._file.seek(0)  # truncated in place
            self._buffer = b""
            self._skipping = False
            lines += self._drain()
        return lines

    def _drain(self) -> list[str]:
        assert self._file is not None
        lines: list[str] = []
        while chunk := self._file.read(CHUNK):
            self._buffer += chunk
            *complete, self._buffer = self._buffer.split(b"\n")
            for raw in complete:
                if self._skipping:
                    self._skipping = False
                    continue
                lines.append(raw.decode(errors="replace"))
            if len(self._buffer) > MAX_LINE:
                self._buffer = b""
                self._skipping = True
            if len(chunk) < CHUNK:
                break
        return lines


def last_lines(path: Path, count: int, *, max_bytes: int = 8 * 1024 * 1024) -> list[str]:
    """The last ``count`` complete lines of a file, reading at most ``max_bytes``."""
    try:
        with path.open("rb") as stream:
            stream.seek(0, os.SEEK_END)
            size = stream.tell()
            start = max(0, size - max_bytes)
            stream.seek(start)
            data = stream.read()
    except OSError:
        return []
    parts = data.split(b"\n")
    if start > 0:
        parts = parts[1:]  # the first line is cut
    parts = parts[:-1]  # empty after the final newline, or a line still being written
    return [p.decode(errors="replace") for p in parts[-count:]] if count > 0 else []
