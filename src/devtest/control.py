"""The per-process control socket: a small HTTP API on a Unix socket, never on TCP.

``GET /health``, ``GET /state`` (``?rule=`` and ``?limit=`` narrow the counters),
``POST /reset`` (JSON ``{"rule"?, "scope"?}``; answers ``{removed, at}``) and
``POST /reload``. Only the owner of the socket file can connect (mode 0600).
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import socket
import stat
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from aiohttp import web

from devtest.reqlog import timestamp

logger = logging.getLogger(__name__)

# sockaddr_un.sun_path is 108 bytes on Linux, including the final NUL.
MAX_SOCKET_PATH = 107
MAX_BODY = 64 * 1024
DEFAULT_COUNTERS = 1000
MAX_COUNTERS = 100_000


class ControlError(RuntimeError):
    pass


class Handlers:
    """What the socket asks of the add-on; plain callables, so tests can stand in."""

    def __init__(
        self,
        *,
        health: Callable[[], dict[str, Any]],
        state: Callable[[str | None, int], dict[str, Any]],
        reset: Callable[[str | None, str | None], int],
        reload: Callable[[], dict[str, Any]],
    ):
        self.health = health
        self.state = state
        self.reset = reset
        self.reload = reload


def application(handlers: Handlers) -> web.Application:
    async def health(_: web.Request) -> web.Response:
        return web.json_response(handlers.health())

    async def state(request: web.Request) -> web.Response:
        try:
            limit = int(request.query.get("limit", DEFAULT_COUNTERS))
        except ValueError:
            return _problem(400, "limit must be a number")
        if not 0 <= limit <= MAX_COUNTERS:
            return _problem(400, f"limit must be from 0 to {MAX_COUNTERS}")
        return web.json_response(handlers.state(request.query.get("rule"), limit))

    async def reset(request: web.Request) -> web.Response:
        try:
            body = await request.json() if request.can_read_body else {}
        except (json.JSONDecodeError, UnicodeDecodeError):
            return _problem(400, "the body must be JSON")
        if not isinstance(body, dict) or set(body) - {"rule", "scope"}:
            return _problem(400, "only rule and scope may be given")
        rule, scope = body.get("rule"), body.get("scope")
        if not all(v is None or isinstance(v, str) for v in (rule, scope)):
            return _problem(400, "rule and scope must be strings")
        removed = handlers.reset(rule, scope)
        # Read in the same step as the reset, with no await between: no request is decided in
        # between, and the request log's ``ts`` uses the same clock and format.
        return web.json_response({"removed": removed, "at": timestamp(time.time())})

    async def reload(_: web.Request) -> web.Response:
        result = handlers.reload()
        return web.json_response(result, status=422 if result.get("error") else 200)

    app = web.Application(client_max_size=MAX_BODY)
    app.router.add_get("/health", health)
    app.router.add_get("/state", state)
    app.router.add_post("/reset", reset)
    app.router.add_post("/reload", reload)
    return app


def _problem(status: int, message: str) -> web.Response:
    return web.json_response({"error": message}, status=status)


def _prepare(path: Path) -> None:
    if len(os.fsencode(path)) > MAX_SOCKET_PATH:
        raise ControlError(f"control socket path is longer than {MAX_SOCKET_PATH} bytes: {path}")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return
    if not stat.S_ISSOCK(mode):
        raise ControlError(f"{path} exists and is not a socket")
    probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    probe.settimeout(0.5)
    try:
        probe.connect(str(path))
    except OSError:
        path.unlink()  # left behind by a process that did not stop cleanly
        return
    finally:
        probe.close()
    raise ControlError(f"{path} is in use by another process")


class ControlServer:
    """Binds synchronously, so mitmproxy's synchronous hook calls can start and stop it."""

    def __init__(self, path: Path, handlers: Handlers):
        self.path = path
        self._app = application(handlers)
        self._identity: tuple[int, int] | None = None
        self._serving: asyncio.Task | None = None
        self._runner: web.AppRunner | None = None

    def start(self) -> None:
        """Bind the socket now (errors raise here) and serve it from a task."""
        _prepare(self.path)
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old = os.umask(0o177)  # the socket file is created 0600; nothing awaits in between
        try:
            sock.bind(str(self.path))
        except OSError:
            sock.close()
            raise
        finally:
            os.umask(old)
        st = self.path.lstat()
        self._identity = (st.st_dev, st.st_ino)
        self._serving = asyncio.get_running_loop().create_task(self._serve(sock))
        self._serving.add_done_callback(self._served)
        logger.info("control_listening path=%s", self.path)

    async def _serve(self, sock: socket.socket) -> None:
        runner = web.AppRunner(self._app, access_log=None, handle_signals=False)
        await runner.setup()
        self._runner = runner
        await web.SockSite(runner, sock).start()

    def _served(self, task: asyncio.Task) -> None:
        if not task.cancelled() and task.exception() is not None:
            logger.error("control_socket_failed path=%s", self.path, exc_info=task.exception())

    def stop(self) -> asyncio.Task | None:
        """Stop serving and remove the socket file if it is still ours."""
        if self._identity is None:
            return None
        identity, self._identity = self._identity, None
        try:
            st = self.path.lstat()
            if (st.st_dev, st.st_ino) == identity:
                self.path.unlink()
        except FileNotFoundError:
            pass
        if self._serving is not None and not self._serving.done():
            self._serving.cancel()
        runner, self._runner = self._runner, None
        if runner is None:
            return None
        task = asyncio.get_running_loop().create_task(runner.cleanup())
        _closing.add(task)
        task.add_done_callback(_closing.discard)
        return task


_closing: set[asyncio.Task] = set()
