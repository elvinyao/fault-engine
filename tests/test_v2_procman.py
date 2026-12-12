"""Process management (spec §2): one mitmdump per profile, port checks, stop, orphans."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import signal
import socket
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import aiohttp
import pytest
from test_v2_proxy import pool_port, raw, send, upstream  # noqa: F401

from devtest.loader import DataDir
from devtest.procman import ProcessError, ProcessManager
from devtest.yamlio import ConfigError

MITMDUMP = [sys.executable, "-c", "from mitmproxy.tools.main import mitmdump; mitmdump()"]

# Stands in for mitmdump: listens on the --mode ports, answers /health on the control
# socket and, with --ignore-term, ignores SIGTERM.
FAKE = textwrap.dedent(
    """
    import asyncio, json, os, signal, sys

    async def main():
        args = sys.argv[1:]
        if "--ignore-term" in args:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
        modes = [a for a in args if a.startswith(("reverse:", "regular@"))]
        ports = [int(a.rsplit("@", 1)[1]) for a in modes]
        prefix = "devtest_control_socket="
        control = next(a[len(prefix):] for a in args if a.startswith(prefix))
        profile = next(a for a in args if a.startswith("devtest_profile="))
        name = profile.rsplit("/", 1)[1].removesuffix(".yaml")

        async def tcp(reader, writer):
            writer.close()

        async def health(reader, writer):
            await reader.readuntil(b"\\r\\n\\r\\n")
            body = json.dumps({"ok": True, "profile": name, "pid": os.getpid()}).encode()
            head = (b"HTTP/1.1 200 OK\\r\\nContent-Type: application/json\\r\\n"
                    b"Content-Length: %d\\r\\nConnection: close\\r\\n\\r\\n")
            writer.write(head % len(body) + body)
            await writer.drain()
            writer.close()

        servers = [await asyncio.start_server(tcp, "127.0.0.1", p) for p in ports]
        servers.append(await asyncio.start_unix_server(health, control))
        print("fake ready", flush=True)
        await asyncio.Event().wait()

    asyncio.run(main())
    """
)


@pytest.fixture
def run_dir():
    # Unix socket paths are limited to 107 bytes, longer than some pytest tmp paths.
    path = Path(tempfile.mkdtemp(prefix="dtm", dir="/tmp"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


def make_data(tmp: Path, origin: str, profiles: dict[str, list[int]]) -> DataDir:
    data = DataDir(tmp / "data")
    data.profiles.mkdir(parents=True)
    data.rules.mkdir()
    (data.rules / "main.yaml").write_text(
        "version: 2\nrules:\n  - id: r\n    match: {path: /fail}\n"
        "    sequence: [{action: respond, status: 503}]\n    after_sequence: repeat_last\n"
    )
    for name, ports in profiles.items():
        modes = "".join(f"  - reverse: {origin}\n    port: {p}\n" for p in ports)
        (data.profiles / f"{name}.yaml").write_text(
            f"name: {name}\nmodes:\n{modes}rulesets: [main]\n"
        )
    return data


def manager(data: DataDir, run_dir: Path, **kwargs) -> ProcessManager:
    kwargs.setdefault("launcher", MITMDUMP)
    return ProcessManager(data, run_dir=run_dir, confdir=data.root / "ca", **kwargs)


def fake_launcher(tmp: Path, *flags: str) -> list[str]:
    script = tmp / "fake_mitmdump.py"
    script.write_text(FAKE)
    return [sys.executable, str(script), *flags]


def port_free(port: int) -> bool:
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


async def status_of(port: int, path: str) -> int | None:
    result = await send(port, raw("GET", path))
    if result.writer is not None:
        result.writer.close()
    return result.status


def alive(pid: int) -> bool:
    try:
        stat = Path(f"/proc/{pid}/stat").read_bytes()
    except OSError:
        return False
    return stat.rsplit(b")", 1)[1].split()[0] != b"Z"


async def test_two_profiles_start_and_stop_in_parallel(tmp_path, run_dir, upstream):  # noqa: F811
    a, b = pool_port(), pool_port()
    data = make_data(tmp_path, upstream.url, {"a": [a], "b": [b]})
    procs = manager(data, run_dir)
    assert [s.state for s in procs.statuses()] == ["stopped", "stopped"]
    started = await asyncio.gather(procs.start("a"), procs.start("b"))
    assert [(s.name, s.state, s.ports) for s in started] == [
        ("a", "running", [a]),
        ("b", "running", [b]),
    ]
    assert all(s.pid and alive(s.pid) for s in started)
    for port in (a, b):
        assert await status_of(port, "/ok") == 200
        assert await status_of(port, "/fail") == 503
    assert procs.pid_path("a").exists() and procs.socket_path("b").exists()
    record = json.loads(procs.pid_path("a").read_text())
    assert record["pid"] == started[0].pid and record["start_time"] > 0
    assert record["control_socket"] == str(procs.socket_path("a"))
    assert (data.logs / "a" / "requests.log").exists()
    assert procs.status("a").to_dict()["state"] == "running"

    stopped = await asyncio.gather(procs.stop("a"), procs.stop("b"))
    for status in stopped:
        assert (status.state, status.killed) == ("stopped", False)
        assert status.exit_code is not None and status.ended_at is not None
        assert not alive(status.pid or 0)
    assert port_free(a) and port_free(b)
    assert not procs.pid_path("a").exists() and not procs.socket_path("b").exists()
    assert (await procs.stop("a")).state == "stopped"  # stopping twice is fine
    # It starts again after a stop.
    again = await procs.start("a")
    assert again.state == "running" and again.pid != started[0].pid
    await procs.stop_all()
    assert procs.status("a").state == "stopped"


async def test_ports_are_checked_before_start(tmp_path, run_dir, upstream):  # noqa: F811
    a, b, other = pool_port(), pool_port(), pool_port()
    data = make_data(tmp_path, upstream.url, {"a": [a], "shares": [b, a], "busy": [other]})
    procs = manager(data, run_dir)
    await procs.start("a")
    try:
        with pytest.raises(ProcessError, match="already running"):
            await procs.start("a")
        with pytest.raises(ProcessError, match=f"port {a} is used by running profile a"):
            await procs.start("shares")
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", other))
            sock.listen()
            with pytest.raises(ProcessError, match=f"port {other} is already in use"):
                await procs.start("busy")
        assert procs.status("busy").state == "stopped"
        assert not procs.pid_path("busy").exists()
    finally:
        await procs.stop_all()
    # Nothing holds the ports now, so it starts.
    assert (await procs.start("shares")).state == "running"
    await procs.stop_all()


async def test_a_profile_that_does_not_load_is_refused(tmp_path, run_dir, upstream):  # noqa: F811
    data = make_data(tmp_path, upstream.url, {"a": [pool_port()]})
    (data.rules / "main.yaml").write_text("version: 2\nrules:\n  - id: r\n    sequence: []\n")
    procs = manager(data, run_dir)
    with pytest.raises(ConfigError):
        await procs.start("a")
    with pytest.raises(ConfigError, match="profile not found"):
        await procs.start("missing")
    with pytest.raises(ValueError, match="invalid profile name"):
        await procs.start("../a")
    assert not procs.pid_path("a").exists()


async def test_startup_failure_reports_mitmdump_output(tmp_path, run_dir, upstream):  # noqa: F811
    port = pool_port()
    data = make_data(tmp_path, upstream.url, {"a": [port]})
    procs = manager(data, run_dir, extra=["--set", "body_size_limit=nonsense"])
    with pytest.raises(ProcessError, match="exited during startup") as caught:
        await procs.start("a")
    assert "body_size_limit" in caught.value.output
    status = procs.status("a")
    assert status.state == "exited" and status.exit_code not in (None, 0)
    assert "body_size_limit" in status.output
    assert not procs.pid_path("a").exists()
    assert port_free(port)


async def test_a_start_that_never_gets_ready_is_stopped(tmp_path, run_dir, upstream):  # noqa: F811
    port = pool_port()
    data = make_data(tmp_path, upstream.url, {"a": [port]})
    procs = manager(
        data,
        run_dir,
        launcher=[sys.executable, "-c", "import time; time.sleep(60)"],
        start_timeout=1,
        stop_timeout=1,
    )
    with pytest.raises(ProcessError, match="did not start within 1 s"):
        await procs.start("a")
    status = procs.status("a")
    assert status.state == "exited" and not alive(status.pid or 0)


async def test_sigkill_after_the_stop_timeout(tmp_path, run_dir, upstream):  # noqa: F811
    port = pool_port()
    data = make_data(tmp_path, upstream.url, {"a": [port]})
    procs = manager(
        data, run_dir, launcher=fake_launcher(tmp_path, "--ignore-term"), stop_timeout=1
    )
    status = await procs.start("a")
    assert "fake ready" in procs.output_path("a").read_text()
    started = time.monotonic()
    stopped = await procs.stop("a")
    assert time.monotonic() - started >= 0.9
    assert (stopped.state, stopped.killed, stopped.exit_code) == ("stopped", True, -9)
    assert not alive(status.pid or 0)


async def test_an_exit_while_running_is_recorded(tmp_path, run_dir, upstream):  # noqa: F811
    data = make_data(tmp_path, upstream.url, {"a": [pool_port()]})
    procs = manager(data, run_dir, launcher=fake_launcher(tmp_path))
    status = await procs.start("a")
    os.kill(status.pid or 0, signal.SIGKILL)
    deadline = time.monotonic() + 5
    while procs.status("a").state == "running" and time.monotonic() < deadline:
        await asyncio.sleep(0.05)
    after = procs.status("a")
    assert (after.state, after.exit_code) == ("exited", -9)
    assert not procs.pid_path("a").exists()
    assert (await procs.start("a")).state == "running"
    await procs.stop_all()


async def test_orphans_from_an_earlier_manager_are_stopped(tmp_path, run_dir, upstream):  # noqa: F811
    a, b = pool_port(), pool_port()
    data = make_data(tmp_path, upstream.url, {"a": [a], "b": [b]})
    # The default launcher is the environment's mitmdump: a #! script, whose process
    # reads as ``python .../mitmdump ...``, not as the command that was run.
    first = manager(data, run_dir, launcher=None)
    orphan_a = await first.start("a")
    orphan_b = await first.start("b")
    # A manager that starts later (the UI restarted) finds both.
    second = manager(data, run_dir, launcher=None)
    assert await second.cleanup_orphans() == ["a", "b"]
    for pid in (orphan_a.pid, orphan_b.pid):
        assert not alive(pid or 0)
    assert not list(run_dir.glob("*.pid"))
    assert port_free(a) and port_free(b)
    await first.stop_all()


async def test_start_stops_its_own_orphan_first(tmp_path, run_dir, upstream):  # noqa: F811
    port = pool_port()
    data = make_data(tmp_path, upstream.url, {"a": [port]})
    first = manager(data, run_dir)
    orphan = await first.start("a")
    second = manager(data, run_dir)
    status = await second.start("a")
    assert status.state == "running" and status.pid != orphan.pid
    assert not alive(orphan.pid or 0)
    assert await status_of(port, "/fail") == 503
    await second.stop_all()
    await first.stop_all()


async def test_a_pid_file_for_another_program_is_not_followed(tmp_path, run_dir):
    data = DataDir(tmp_path / "data")
    procs = manager(data, run_dir)
    run_dir.mkdir(exist_ok=True)
    # Our own PID, but not the command that was recorded: the PID was reused.
    procs.pid_path("x").write_text(json.dumps({"pid": os.getpid(), "argv": ["mitmdump"]}))
    procs.pid_path("bad").write_text("not json")
    assert await procs.cleanup_orphans() == []
    assert not list(run_dir.glob("*.pid"))
    assert await ProcessManager(data, run_dir=tmp_path / "none").cleanup_orphans() == []


async def test_cleanup_during_a_start_leaves_the_new_process(tmp_path, run_dir, upstream):  # noqa: F811
    port = pool_port()
    data = make_data(tmp_path, upstream.url, {"a": [port]})
    first = manager(data, run_dir, launcher=fake_launcher(tmp_path))
    orphan = await first.start("a")
    second = manager(data, run_dir, launcher=fake_launcher(tmp_path))
    started, cleaned = await asyncio.gather(second.start("a"), second.cleanup_orphans())
    assert cleaned == []  # the start stopped the orphan itself
    assert not alive(orphan.pid or 0)
    assert started.state == "running" and alive(started.pid or 0)
    assert second.status("a").state == "running"
    await second.stop_all()
    await first.stop_all()


async def test_two_starts_cannot_take_the_same_port(tmp_path, run_dir, upstream):  # noqa: F811
    port = pool_port()
    data = make_data(tmp_path, upstream.url, {"x": [port], "y": [port]})
    procs = manager(data, run_dir, launcher=fake_launcher(tmp_path))
    results = await asyncio.gather(procs.start("x"), procs.start("y"), return_exceptions=True)
    running = [r for r in results if not isinstance(r, BaseException)]
    errors = [r for r in results if isinstance(r, ProcessError)]
    assert len(running) == 1 and len(errors) == 1
    assert f"port {port} is used by running profile {running[0].name}" in str(errors[0])
    await procs.stop_all()


async def test_stop_cancels_a_start_that_is_still_waiting(tmp_path, run_dir, upstream):  # noqa: F811
    data = make_data(tmp_path, upstream.url, {"a": [pool_port()]})
    procs = manager(data, run_dir, launcher=[sys.executable, "-c", "import time; time.sleep(60)"])
    start = asyncio.create_task(procs.start("a"))
    await asyncio.sleep(0.5)
    assert procs.status("a").state == "starting"
    began = time.monotonic()
    stopped = await procs.stop("a")
    assert time.monotonic() - began < 5
    with pytest.raises(ProcessError, match="cancelled"):
        await start
    assert stopped.state == "stopped" and not alive(stopped.pid or 0)
    assert not procs.pid_path("a").exists()


@pytest.mark.parametrize("listen_host", ["0.0.0.0", ""])
async def test_wildcard_listen_hosts_see_a_loopback_listener(tmp_path, run_dir, listen_host):
    port = pool_port()
    data = make_data(tmp_path, "http://127.0.0.1:9", {"a": [port]})
    procs = manager(data, run_dir, listen_host=listen_host)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))
        sock.listen()
        with pytest.raises(ProcessError, match=f"port {port} is already in use"):
            await procs.start("a")


async def test_stop_reaches_what_a_wrapper_launcher_started(tmp_path, run_dir, upstream):  # noqa: F811
    data = make_data(tmp_path, upstream.url, {"a": [pool_port()]})
    # sh runs the fake as a child (no exec), as ``uv run`` would.
    wrapper = ["sh", "-c", '"$@"; exit 3', "sh", *fake_launcher(tmp_path)]
    procs = manager(data, run_dir, launcher=wrapper)
    status = await procs.start("a")
    connector = aiohttp.UnixConnector(path=str(procs.socket_path("a")))
    async with aiohttp.ClientSession(connector=connector) as client:
        async with client.get("http://devtest/health") as response:
            inner = (await response.json())["pid"]
    assert inner != status.pid and alive(inner)
    await procs.stop("a")
    assert await asyncio.wait_for(_until_gone(inner), 5)


async def _until_gone(pid: int) -> bool:
    while alive(pid):
        await asyncio.sleep(0.05)
    return True
