"""M0 spike addon for standard mitmdump.  Behaviour is chosen per request by X-Spike.

Not product code.  It only proves which fault primitives standard mitmdump 12.2.3 allows.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import struct
from collections import deque
from pathlib import Path

from mitmproxy import ctx, http

RULES_PATH = Path(os.environ.get("SPIKE_RULES", "/tmp/spike-rules.json"))


def _client_handler(flow: http.HTTPFlow):
    proxyserver = ctx.master.addons.get("proxyserver")
    return proxyserver.connections[flow.client_conn.id]


def _client_writer(flow: http.HTTPFlow):
    handler = _client_handler(flow)
    return handler.transports[handler.client].writer


class ShapedWriter:
    """Paces writes of the next response on one client connection.

    Wraps the StreamWriter mitmproxy writes to; bytes below TLS, so it also works for HTTPS.
    """

    def __init__(self, inner, bytes_per_second: int, first_byte_delay: float) -> None:
        self._inner = inner
        self._bps = bytes_per_second
        self._first_delay = first_byte_delay
        self._queue: deque[bytes] = deque()
        self._pending_close = False
        self._pending_eof = False
        self._pump: asyncio.Task | None = None
        self._sealed = False
        self.done = asyncio.get_running_loop().create_future()

    # StreamWriter surface used by mitmproxy's ConnectionHandler
    def write(self, data: bytes) -> None:
        # Everything written in the first synchronous burst is this response; later writes
        # (the next response on a keep-alive connection) queue behind it unpaced.
        self._queue.append((not self._sealed, bytes(data)))
        if self._pump is None:
            loop = asyncio.get_running_loop()
            loop.call_soon(self._seal)
            self._pump = loop.create_task(self._run())

    def _seal(self) -> None:
        self._sealed = True

    def is_closing(self) -> bool:
        return self._inner.is_closing()

    def write_eof(self) -> None:
        self._pending_eof = True

    def close(self) -> None:
        self._pending_close = True
        if self._pump is None or self._pump.done():
            self._inner.close()

    async def wait_closed(self) -> None:
        await self._inner.wait_closed()

    async def drain(self) -> None:
        await self._inner.drain()

    def get_extra_info(self, name, default=None):
        return self._inner.get_extra_info(name, default)

    @property
    def transport(self):
        return self._inner.transport

    async def _run(self) -> None:
        try:
            await asyncio.sleep(self._first_delay)
            step = max(1, self._bps // 10)
            while self._queue:
                paced, buf = self._queue.popleft()
                if not paced:
                    self._inner.write(buf)
                    continue
                for i in range(0, len(buf), step):
                    if self._inner.is_closing():
                        return
                    self._inner.write(buf[i : i + step])
                    await self._inner.drain()
                    await asyncio.sleep(len(buf[i : i + step]) / self._bps)
        finally:
            if self._pending_eof and not self._inner.is_closing():
                self._inner.write_eof()
            if self._pending_close:
                self._inner.close()
            if not self.done.done():
                self.done.set_result(None)


def _install_shaper(flow: http.HTTPFlow, bps: int, first_delay: float) -> None:
    handler = _client_handler(flow)
    io = handler.transports[handler.client]
    shaped = ShapedWriter(io.writer, bps, first_delay)
    original = io.writer
    io.writer = shaped

    def restore(_fut) -> None:
        if (
            handler.client in handler.transports
            and handler.transports[handler.client].writer is shaped
        ):
            handler.transports[handler.client].writer = original

    shaped.done.add_done_callback(restore)


def _rst(flow: http.HTTPFlow) -> bool:
    writer = _client_writer(flow)
    sock = writer.get_extra_info("socket")
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    except OSError:
        return False
    writer.transport.abort()
    return True


class Spike:
    def __init__(self) -> None:
        self._mtime = 0.0
        self._rules: dict = {"version": 0}

    def _reload(self) -> None:
        try:
            st = RULES_PATH.stat()
        except FileNotFoundError:
            return
        if st.st_mtime_ns != self._mtime:
            try:
                data = json.loads(RULES_PATH.read_text())
            except (OSError, ValueError):
                return  # keep old plan on a half-written / invalid file
            self._rules = data  # atomic reference swap
            self._mtime = st.st_mtime_ns

    async def request(self, flow: http.HTTPFlow) -> None:
        self._reload()
        plan = self._rules  # one snapshot per request
        flow.metadata["spike_version"] = plan.get("version")
        kind = flow.request.headers.get("X-Spike", "")
        flow.metadata["mode"] = flow.client_conn.proxy_mode.full_spec
        flow.metadata["listen_port"] = flow.client_conn.sockname[1]
        if kind == "rst":
            flow.metadata["rst_ok"] = _rst(flow)
            flow.kill()
        elif kind == "timeout":
            await asyncio.sleep(1.0)
            flow.kill()
        elif kind == "where":
            flow.response = http.Response.make(
                200,
                json.dumps(
                    {
                        "mode": flow.metadata["mode"],
                        "port": flow.metadata["listen_port"],
                        "host": flow.request.pretty_host,
                    }
                ),
                {"Content-Type": "application/json"},
            )

    async def response(self, flow: http.HTTPFlow) -> None:
        kind = flow.request.headers.get("X-Spike", "")
        assert flow.response is not None
        flow.response.headers["X-Spike-Version"] = str(flow.metadata.get("spike_version"))
        if kind.startswith("slow"):
            _install_shaper(
                flow, bps=int(flow.request.headers.get("X-Bps", "2000")), first_delay=0.5
            )
        elif kind in ("trunc-close", "trunc-mismatch"):
            body = flow.response.raw_content or b""
            full = len(body)
            flow.response.headers.pop("Transfer-Encoding", None)
            flow.response.raw_content = body[: full // 2]
            flow.response.headers["Content-Length"] = str(full)
            if kind == "trunc-close":
                flow.response.headers["Connection"] = "close"
        elif kind == "rst-after":
            # reset after the upstream answered, before anything reaches the client
            flow.metadata["rst_ok"] = _rst(flow)
            flow.kill()
        elif kind == "version-body":
            flow.response.text = json.dumps({"v": flow.metadata.get("spike_version")})


addons = [Spike()]
