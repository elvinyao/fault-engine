"""The few mitmproxy internals devtest relies on, checked once at load (spec §11.1).

- The client connection's raw writer (below TLS), reached through the ``proxyserver`` addon:
  ``proxyserver.connections[client_conn.id].transports[client].writer``. Wrapping it for one
  response paces that response (``slow_body``) or ends the connection right after it
  (``truncate`` in ``close`` mode).
- The same writer's socket, for a real TCP reset: ``SO_LINGER(1, 0)`` then ``abort()``.

The version is pinned. Any mismatch stops mitmdump at startup with the reason.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import socket
import struct
from collections import deque
from collections.abc import Callable
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from mitmproxy import ctx, http

logger = logging.getLogger(__name__)

SUPPORTED_MITMPROXY = "12.2.3"
CHUNKS_PER_SECOND = 10
# A client that stops reading for this long while a response is paced is cut off.
STALL_SECONDS = 60.0

_pumps: set[asyncio.Task] = set()  # strong references: the loop only keeps weak ones


class CompatError(RuntimeError):
    """A mitmproxy internal devtest needs is missing for this connection."""


def problems() -> list[str]:
    """Reasons this mitmproxy cannot host the add-on; empty when it can."""
    found: list[str] = []
    try:
        installed = version("mitmproxy")
    except PackageNotFoundError:
        installed = "unknown"
    if installed != SUPPORTED_MITMPROXY:
        found.append(f"mitmproxy {SUPPORTED_MITMPROXY} is required, found {installed}")
    try:
        from mitmproxy.addons.proxyserver import Proxyserver
        from mitmproxy.proxy.server import ConnectionHandler, ConnectionIO
    except ImportError as exc:
        return [*found, f"mitmproxy internals moved: {exc}"]
    if "connections" not in Proxyserver.__init__.__code__.co_names:
        found.append("Proxyserver.connections is missing")
    names = ConnectionHandler.__init__.__code__.co_names
    if "transports" not in names or "client" not in names:
        found.append("ConnectionHandler.transports or .client is missing")
    if "writer" not in {f.name for f in dataclasses.fields(ConnectionIO)}:
        found.append("ConnectionIO.writer is missing")
    return found


def _client_io(flow: http.HTTPFlow) -> Any:
    proxyserver = ctx.master.addons.get("proxyserver")
    try:
        handler = proxyserver.connections[flow.client_conn.id]
        io = handler.transports[handler.client]
    except (AttributeError, KeyError) as exc:
        raise CompatError("client connection not found") from exc
    if not isinstance(io.writer, asyncio.StreamWriter | PacedWriter):
        raise CompatError("client connection has no stream writer")
    return io


def reset(flow: http.HTTPFlow) -> bool:
    """Send a TCP RST to the client and kill the flow. False when only a close was possible."""
    sent = False
    try:
        writer = _client_io(flow).writer
        sock = writer.get_extra_info("socket")
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
        writer.transport.abort()
        sent = True
    except (CompatError, OSError, AttributeError) as exc:
        logger.warning("reset_unavailable reason=%s; closing instead", exc)
    if flow.killable:
        flow.kill()
    return sent


class PacedWriter:
    """Stands in for the client's StreamWriter while one response is written.

    mitmproxy writes an HTTP/1 response in one synchronous burst; the burst is sealed on the
    next loop turn. Its bytes are sent after ``first_byte_delay``, at ``bytes_per_second``
    when set, and the connection is closed afterwards when ``close_after`` is set. The rate
    applies to the body: mitmproxy writes the response head first and on its own (also under
    TLS, one record for one write), and that write goes out whole. Anything written later (the
    next response on a keep-alive connection) passes through unpaced.
    """

    def __init__(
        self,
        inner: asyncio.StreamWriter,
        *,
        bytes_per_second: int | None,
        first_byte_delay: float,
        close_after: bool,
        on_done: Callable[[bool], None],
    ) -> None:
        self._inner = inner
        self._bps = bytes_per_second
        self._first_delay = first_byte_delay
        self._close_after = close_after
        self._on_done = on_done
        self._queue: deque[tuple[bool, bytes]] = deque()
        self._sealed = False
        self._burst_done = asyncio.Event()
        self._pump: asyncio.Task | None = None
        self._pending_eof = False
        self._pending_close = False
        self._closed_by_us = False
        self._delivered = False  # the whole burst reached the socket

    # -- the StreamWriter surface mitmproxy's ConnectionHandler uses

    def write(self, data: bytes) -> None:
        if self._closed_by_us:
            return
        if self._pump is None and (self._pending_eof or self._pending_close):
            self._inner.write(data)  # closing before the response: nothing left to shape
            return
        self._queue.append((not self._sealed, bytes(data)))
        if self._pump is None:
            loop = asyncio.get_running_loop()
            loop.call_soon(self._seal)
            self._pump = loop.create_task(self._run())
            _pumps.add(self._pump)
            self._pump.add_done_callback(_pump_done)

    def is_closing(self) -> bool:
        return self._closed_by_us or self._inner.is_closing()

    def write_eof(self) -> None:
        self._pending_eof = True
        if self._pump is None or self._pump.done():
            self._on_done(False)
            self._inner.write_eof()

    def can_write_eof(self) -> bool:
        return self._inner.can_write_eof()

    def close(self) -> None:
        self._pending_close = True
        if self._pump is None or self._pump.done():
            self._on_done(False)
            self._inner.close()

    async def wait_closed(self) -> None:
        await self._inner.wait_closed()

    async def drain(self) -> None:
        await self._inner.drain()

    def get_extra_info(self, name: str, default: Any = None) -> Any:
        return self._inner.get_extra_info(name, default)

    @property
    def transport(self) -> asyncio.BaseTransport:
        return self._inner.transport

    # -- pacing

    def _seal(self) -> None:
        self._sealed = True
        self._burst_done.set()

    async def _run(self) -> None:
        try:
            # mitmproxy may run new tasks eagerly, inside this first write: wait for the burst.
            await self._burst_done.wait()
            if self._first_delay:
                await asyncio.sleep(self._first_delay)
            await self._send()
        except (ConnectionError, OSError):
            pass
        finally:
            self._finish()

    async def _send(self) -> None:
        writes: list[bytes] = []
        while self._queue and self._queue[0][0]:
            writes.append(self._queue.popleft()[1])
        if self._bps is None:
            self._inner.write(b"".join(writes))
            self._delivered = not self._inner.is_closing()
            return
        head, body = writes[0], b"".join(writes[1:])
        if self._inner.is_closing():
            return
        self._inner.write(head)
        if not await self._drained():
            return
        step = max(1, self._bps // CHUNKS_PER_SECOND)
        for start in range(0, len(body), step):
            chunk = body[start : start + step]
            await asyncio.sleep(len(chunk) / self._bps)
            if self._inner.is_closing():
                return
            self._inner.write(chunk)
            if not await self._drained():
                return
        self._delivered = not self._inner.is_closing()

    async def _drained(self) -> bool:
        """Wait for the client to take what was written; cut it off when it stops reading."""
        try:
            await asyncio.wait_for(self._inner.drain(), STALL_SECONDS)
        except TimeoutError:
            logger.warning("paced_client_stalled seconds=%s; closing", STALL_SECONDS)
            self._closed_by_us = True
            self._queue.clear()
            self._inner.transport.abort()
            return False
        return True

    def _finish(self) -> None:
        self._on_done(self._delivered)
        if self._close_after or self._closed_by_us:
            self._closed_by_us = True
            self._queue.clear()
            self._inner.close()
            return
        try:
            while self._queue:
                self._inner.write(self._queue.popleft()[1])
            if self._pending_eof and not self._inner.is_closing():
                self._inner.write_eof()
        except RuntimeError:  # the client went away while the response was paced
            self._queue.clear()
        if self._pending_close:
            self._inner.close()


def _pump_done(task: asyncio.Task) -> None:
    _pumps.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.error("paced_writer_failed", exc_info=task.exception())


def shape_next_response(
    flow: http.HTTPFlow,
    *,
    bytes_per_second: int | None = None,
    first_byte_delay: float = 0.0,
    close_after: bool = False,
    on_sent: Callable[[bool], None] | None = None,
) -> bool:
    """Pace and/or close after the response mitmproxy writes next on this client connection.

    Call it last in the ``response`` hook. False when the connection cannot be shaped.
    """
    try:
        io = _client_io(flow)
    except CompatError as exc:
        logger.warning("shaping_unavailable reason=%s", exc)
        return False
    original = io.writer
    if isinstance(original, PacedWriter):
        logger.warning("shaping_unavailable reason=already shaping this connection")
        return False

    def restore(delivered: bool) -> None:
        if io.writer is paced:
            io.writer = original
            if on_sent is not None:
                on_sent(delivered)

    paced = PacedWriter(
        original,
        bytes_per_second=bytes_per_second,
        first_byte_delay=first_byte_delay,
        close_after=close_after,
        on_done=restore,
    )
    io.writer = paced
    return True
