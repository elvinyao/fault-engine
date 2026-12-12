"""The control socket on its own, with stand-in handlers."""

from __future__ import annotations

import asyncio
import re
import socket
import stat
import tempfile
import time
from datetime import datetime
from pathlib import Path

import aiohttp
import pytest

from devtest.control import ControlError, ControlServer, Handlers


@pytest.fixture
def short_dir():
    # Unix socket paths are limited to 107 bytes, so pytest's tmp_path can be too long.
    with tempfile.TemporaryDirectory(prefix="dtc", dir="/tmp") as name:
        yield Path(name)


def handlers(calls: list) -> Handlers:
    def reset(rule, scope):
        calls.append(("reset", rule, scope))
        return 2

    def state(rule, limit):
        calls.append(("state", rule, limit))
        return {"counters": []}

    reload_results = iter([{"error": None, "plan_version": 2}, {"error": "bad", "plan_version": 2}])
    return Handlers(
        health=lambda: {"ok": True},
        state=state,
        reset=reset,
        reload=lambda: next(reload_results),
    )


async def served(server: ControlServer) -> None:
    server.start()
    for _ in range(100):
        try:
            _, writer = await asyncio.open_unix_connection(str(server.path))
        except OSError:
            await asyncio.sleep(0.01)
            continue
        writer.close()
        return


async def test_endpoints(short_dir):
    calls: list = []
    path = short_dir / "run" / "p.sock"
    server = ControlServer(path, handlers(calls))
    await served(server)
    try:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        connector = aiohttp.UnixConnector(path=str(path))
        async with aiohttp.ClientSession(connector=connector) as client:
            base = "http://devtest"
            async with client.get(base + "/health") as r:
                assert r.status == 200 and await r.json() == {"ok": True}
            async with client.get(base + "/state") as r:
                assert await r.json() == {"counters": []}
            async with client.get(base + "/state?rule=a&limit=5") as r:
                assert r.status == 200
            for bad in ("limit=x", "limit=-1", "limit=1000000"):
                async with client.get(base + "/state?" + bad) as r:
                    assert r.status == 400
            before = time.time()
            async with client.post(base + "/reset") as r:
                answer = await r.json()
            # ``at``: when the counters were reset, in the request log's ``ts`` format, so a
            # retry round starts on the proxy's clock, not the browser's.
            assert answer["removed"] == 2 and set(answer) == {"removed", "at"}
            assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", answer["at"])
            at = datetime.fromisoformat(answer["at"]).timestamp()
            assert int(before * 1000) / 1000 <= at <= time.time()
            async with client.post(base + "/reset", json={"rule": "a", "scope": "global"}) as r:
                assert r.status == 200
            for bad in ({"rule": 1}, {"other": "x"}, ["rule"]):
                async with client.post(base + "/reset", json=bad) as r:
                    assert r.status == 400
            async with client.post(base + "/reset", data=b"{nope") as r:
                assert r.status == 400
            async with client.post(base + "/reset", data=b"x" * 70_000) as r:
                assert r.status == 413
            async with client.post(base + "/reload") as r:
                assert r.status == 200
            async with client.post(base + "/reload") as r:
                assert r.status == 422 and (await r.json())["error"] == "bad"
            async with client.get(base + "/reload") as r:
                assert r.status == 405
        assert calls == [
            ("state", None, 1000),
            ("state", "a", 5),
            ("reset", None, None),
            ("reset", "a", "global"),
        ]
    finally:
        closing = server.stop()
        if closing is not None:
            await closing
    assert not path.exists()
    assert server.stop() is None  # stopping twice is harmless


async def test_a_stale_socket_is_replaced_and_a_live_one_refused(short_dir):
    stale = short_dir / "p.sock"
    leftover = socket.socket(socket.AF_UNIX)
    leftover.bind(str(stale))
    leftover.close()
    first = ControlServer(stale, handlers([]))
    await served(first)
    try:
        with pytest.raises(ControlError, match="in use"):
            ControlServer(stale, handlers([])).start()
        assert stale.exists()
    finally:
        closing = first.stop()
        if closing is not None:
            await closing


async def test_stop_leaves_a_newer_socket_alone(short_dir):
    path = short_dir / "p.sock"
    server = ControlServer(path, handlers([]))
    await served(server)
    path.unlink()  # someone else replaced it
    newer = socket.socket(socket.AF_UNIX)
    newer.bind(str(path))
    try:
        closing = server.stop()
        if closing is not None:
            await closing
        assert path.exists()
    finally:
        newer.close()


def test_other_files_and_long_paths_are_refused(short_dir):
    regular = short_dir / "file.sock"
    regular.write_text("keep me")
    with pytest.raises(ControlError, match="not a socket"):
        ControlServer(regular, handlers([])).start()
    assert regular.read_text() == "keep me"
    with pytest.raises(ControlError, match="longer than"):
        ControlServer(short_dir / ("x" * 120), handlers([])).start()
