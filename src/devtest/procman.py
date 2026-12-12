"""One mitmdump per profile (spec §2): start with port checks, stop, orphan cleanup.

- ``start`` refuses a profile that does not load, a port another running or starting
  profile holds, and a port something else listens on. The profile is running once its
  control socket answers ``/health`` for that profile from the started process group and
  every port accepts connections.
- ``stop`` sends SIGTERM to the process group and SIGKILL after ``stop_timeout`` (10 s).
  It also cancels a start that is still waiting to become ready.
- Each running profile has ``<run_dir>/<name>.pid`` with the PID, its start time and the
  control socket; ``cleanup_orphans`` stops the processes a previous manager left behind
  (Linux: it reads ``/proc``).
- mitmdump's own stdout and stderr (startup failures only: it runs with ``-q``) go to
  ``logs/<name>/mitmdump.out``; the add-on's log is ``logs/<name>/mitmdump.log``.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Literal

import aiohttp

from devtest.launch import mitmdump_argv
from devtest.loader import DataDir
from devtest.model import Profile
from devtest.plan import compile_plan

STOP_TIMEOUT = 10.0
START_TIMEOUT = 30.0
SETTLE = 0.3  # mitmdump exits just after listening when a startup hook fails
OUTPUT_TAIL = 4096
SOCKET_PATH_LIMIT = 107

State = Literal["starting", "running", "stopping", "stopped", "exited"]


class ProcessError(Exception):
    """A start or stop that cannot go ahead; ``output`` holds mitmdump's own words."""

    def __init__(self, message: str, output: str = ""):
        super().__init__(message)
        self.output = output


@dataclass
class Status:
    name: str
    state: State = "stopped"
    pid: int | None = None
    exit_code: int | None = None
    ports: list[int] = field(default_factory=list)
    started_at: float | None = None
    ended_at: float | None = None
    killed: bool = False
    output: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class _Running:
    process: asyncio.subprocess.Process
    status: Status
    profile: Profile | None = None  # as started: ports and mitmdump arguments are fixed
    waiter: asyncio.Task | None = None
    stopping: bool = False


def default_launcher() -> list[str]:
    """``mitmdump`` from this Python's environment, else from PATH."""
    beside = Path(sys.executable).with_name("mitmdump")
    if beside.is_file():
        return [str(beside)]
    found = shutil.which("mitmdump")
    return [found or "mitmdump"]


def _stat(pid: int) -> list[bytes] | None:
    """Fields of ``/proc/<pid>/stat`` after the command name (field 3 is index 0)."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as stat:
            # The command name is parenthesised and may hold spaces or parentheses.
            return stat.read().rsplit(b")", 1)[1].split()
    except (OSError, IndexError):
        return None


def _alive(pid: int) -> bool:
    """Whether ``pid`` runs and is not a zombie."""
    fields = _stat(pid)
    return fields is not None and fields[0] != b"Z"


def _start_time(pid: int) -> int | None:
    fields = _stat(pid)
    try:
        return int(fields[19]) if fields else None  # field 22: start time in clock ticks
    except (IndexError, ValueError):
        return None


def _cmdline(pid: int) -> list[str] | None:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return None
    return [part.decode(errors="replace") for part in raw.split(b"\0") if part]


def _signal_group(pid: int, sig: signal.Signals) -> None:
    """Signal the process group a start made (``start_new_session``), else the process."""
    try:
        if os.getpgid(pid) == pid:
            os.killpg(pid, sig)
            return
    except (ProcessLookupError, PermissionError):
        pass
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.kill(pid, sig)


def _kill_group(pid: int) -> None:
    """SIGKILL what is left of a group a start made, after its leader ended."""
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(pid, signal.SIGKILL)


async def _gone(pid: int, wait: float | None) -> bool:
    """Poll until ``pid`` ends (no event exists for a process that is not our child)."""
    deadline = None if wait is None else time.monotonic() + wait
    while _alive(pid):  # noqa: ASYNC110
        if deadline is not None and time.monotonic() >= deadline:
            return False
        await asyncio.sleep(0.05)
    return True


class ProcessManager:
    def __init__(
        self,
        data: DataDir,
        *,
        run_dir: Path,
        confdir: Path | None = None,
        listen_host: str = "127.0.0.1",
        launcher: Sequence[str] | None = None,
        addon: Path | None = None,
        extra: Sequence[str] = (),
        stop_timeout: float = STOP_TIMEOUT,
        start_timeout: float = START_TIMEOUT,
    ):
        self.data = data
        self.run_dir = run_dir
        self.confdir = confdir or data.root / "mitmproxy"
        self.listen_host = listen_host
        self.launcher = list(launcher) if launcher else default_launcher()
        self.addon = addon
        self.extra = list(extra)
        self.stop_timeout = stop_timeout
        self.start_timeout = start_timeout
        self._running: dict[str, _Running] = {}
        self._last: dict[str, Status] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._reserved: dict[int, str] = {}  # ports of starts in progress
        self._cancel: dict[str, asyncio.Event] = {}

    # ------------------------------------------------------------ paths

    def socket_path(self, name: str) -> Path:
        return self.run_dir / f"{name}.sock"

    def pid_path(self, name: str) -> Path:
        return self.run_dir / f"{name}.pid"

    def output_path(self, name: str) -> Path:
        return self.data.logs / name / "mitmdump.out"

    def _lock(self, name: str) -> asyncio.Lock:
        return self._locks.setdefault(name, asyncio.Lock())

    # ------------------------------------------------------------ status

    def status(self, name: str) -> Status:
        if name in self._running:
            return self._running[name].status
        return self._last.get(name) or Status(name)

    def launched(self, name: str) -> Profile | None:
        """The profile a running or starting process was started with."""
        entry = self._running.get(name)
        return entry.profile if entry else None

    def busy(self, name: str) -> bool:
        """Running, or in the middle of a start or stop."""
        return name in self._running or self._lock(name).locked()

    def forget(self, name: str) -> None:
        """Drop the last status of a profile that is gone and not running."""
        if not self.busy(name):
            self._last.pop(name, None)

    def statuses(self) -> list[Status]:
        """Every profile in the data folder, plus any still running after its file went."""
        names = set(self._running) | set(self._last)
        if self.data.profiles.is_dir():
            names.update(p.stem for p in self.data.profiles.glob("*.yaml"))
        return [self.status(name) for name in sorted(names)]

    def owner_of(self, port: int) -> str | None:
        """The running or starting profile that holds ``port``."""
        for name, entry in self._running.items():
            if port in entry.status.ports:
                return name
        return self._reserved.get(port)

    # ------------------------------------------------------------ start

    async def start(self, name: str) -> Status:
        async with self._lock(name):
            if name in self._running:
                raise ProcessError(f"{name} is already running")
            await self._stop_orphan(name)
            profile = self.data.load_profile(name)  # ConfigError for a bad name or file
            compile_plan(profile, self.data.profile_rules(profile))
            ports = [mode.port for mode in profile.modes]
            control = self.socket_path(name)
            if len(os.fsencode(control)) > SOCKET_PATH_LIMIT:
                raise ProcessError(f"control socket path is too long: {control}")
            # No await from here to the reservation: other starts see these ports taken.
            for port in ports:
                owner = self.owner_of(port)
                if owner is not None:
                    raise ProcessError(f"port {port} is used by running profile {owner}")
            for port in ports:
                if not self._port_free(port):
                    raise ProcessError(f"port {port} is already in use")
            for port in ports:
                self._reserved[port] = name
            cancel = self._cancel[name] = asyncio.Event()
            try:
                return await self._spawn(name, profile, ports, control, cancel)
            finally:
                for port in ports:
                    self._reserved.pop(port, None)
                self._cancel.pop(name, None)

    async def _spawn(
        self, name: str, profile: Profile, ports: list[int], control: Path, cancel: asyncio.Event
    ) -> Status:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        output = self.output_path(name)
        output.parent.mkdir(parents=True, exist_ok=True)
        argv = mitmdump_argv(
            self.data.profile_path(name).resolve(),
            profile,
            confdir=self.confdir.resolve(),
            addon=self.addon,
            control_socket=str(control),
            listen_host=self.listen_host,
            extra=self.extra,
        )
        argv = [*self.launcher, *argv[1:]]
        with output.open("wb") as out:
            process = await asyncio.create_subprocess_exec(
                *argv,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,  # signals to the UI never reach mitmdump
            )
        status = Status(name, "starting", process.pid, ports=ports, started_at=time.time())
        entry = _Running(process, status, profile)
        try:
            self._running[name] = entry
            self._write_pid(name, process.pid, control)
            await self._wait_ready(entry, control, ports, cancel)
        except BaseException:
            await self._finish_failed_start(entry, cancelled=cancel.is_set())
            raise
        status.state = "running"
        entry.waiter = asyncio.create_task(self._watch(entry))
        return status

    def _port_free(self, port: int) -> bool:
        if self.listen_host == "":  # mitmproxy then listens on every IPv4 and IPv6 address
            return self._bind_free("0.0.0.0", port) and self._bind_free("::", port)
        return self._bind_free(self.listen_host, port)

    @staticmethod
    def _bind_free(host: str, port: int) -> bool:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        try:
            sock = socket.socket(family, socket.SOCK_STREAM)
        except OSError:
            return True  # no IPv6 on this machine: nothing can listen there
        with sock:
            # Matches the listener's own option, so a closed port in TIME_WAIT is free.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            try:
                sock.bind((host, port))
            except OSError:
                return False
        return True

    def _probe_host(self) -> str:
        if self.listen_host in {"", "0.0.0.0"}:
            return "127.0.0.1"
        if self.listen_host == "::":
            return "::1"
        return self.listen_host

    async def _wait_ready(
        self, entry: _Running, control: Path, ports: list[int], cancel: asyncio.Event
    ) -> None:
        deadline = time.monotonic() + self.start_timeout
        process = entry.process
        while True:
            if cancel.is_set():
                raise ProcessError("start cancelled by stop")
            if process.returncode is not None:
                raise ProcessError(
                    f"mitmdump exited during startup with code {process.returncode}",
                    self._output_tail(entry.status.name),
                )
            if await self._healthy(entry, control) and await self._listening(ports):
                try:
                    await asyncio.wait_for(asyncio.shield(process.wait()), SETTLE)
                except TimeoutError:
                    return
                continue  # it exited: reported above
            if time.monotonic() > deadline:
                raise ProcessError(
                    f"mitmdump did not start within {self.start_timeout:g} s",
                    self._output_tail(entry.status.name),
                )
            await asyncio.sleep(0.1)

    async def _healthy(self, entry: _Running, control: Path) -> bool:
        """The control socket answers for this profile, from the process this start made."""
        try:
            connector = aiohttp.UnixConnector(path=str(control))
            timeout = aiohttp.ClientTimeout(total=1)
            async with aiohttp.ClientSession(connector=connector, timeout=timeout) as client:
                async with client.get("http://devtest/health") as response:
                    code = response.status
                    body = await response.json()
        except (aiohttp.ClientError, OSError, TimeoutError, ValueError):
            return False
        if code != 200 or not isinstance(body, dict) or body.get("ok") is not True:
            return False
        if body.get("profile") != entry.status.name:
            return False
        pid = body.get("pid")
        if type(pid) is not int:
            return False
        # A launcher such as ``uv run`` puts mitmdump below the started process.
        try:
            return pid == entry.process.pid or os.getpgid(pid) == entry.process.pid
        except (ProcessLookupError, PermissionError):
            return False

    async def _listening(self, ports: list[int]) -> bool:
        host = self._probe_host()
        for port in ports:
            try:
                _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 1)
            except (OSError, TimeoutError):
                return False
            writer.close()
            with contextlib.suppress(OSError):
                await writer.wait_closed()
        return True

    async def _finish_failed_start(self, entry: _Running, *, cancelled: bool) -> None:
        name = entry.status.name
        if entry.process.returncode is None:
            await self._terminate(entry)
        status = entry.status
        status.state = "stopped" if cancelled else "exited"
        status.exit_code = entry.process.returncode
        status.ended_at = time.time()
        status.output = self._output_tail(name)
        self._forget(name, status)

    def _output_tail(self, name: str) -> str:
        try:
            with self.output_path(name).open("rb") as stream:
                stream.seek(0, os.SEEK_END)
                stream.seek(max(0, stream.tell() - OUTPUT_TAIL))
                return stream.read().decode(errors="replace")
        except OSError:
            return ""

    async def _watch(self, entry: _Running) -> None:
        code = await entry.process.wait()
        if entry.stopping:
            return
        _kill_group(entry.process.pid)  # whatever the launcher left in its group
        status = entry.status
        status.state = "exited"
        status.exit_code = code
        status.ended_at = time.time()
        status.output = self._output_tail(status.name)
        self._forget(status.name, status)

    def _forget(self, name: str, status: Status) -> None:
        if self._running.get(name) is not None and self._running[name].status is status:
            del self._running[name]
        self._last[name] = status
        self.pid_path(name).unlink(missing_ok=True)

    # ------------------------------------------------------------ stop

    async def stop(self, name: str) -> Status:
        cancel = self._cancel.get(name)
        if cancel is not None:
            cancel.set()  # a start still waiting for readiness gives up at once
        async with self._lock(name):
            entry = self._running.get(name)
            if entry is None:
                return self.status(name)
            entry.stopping = True
            entry.status.state = "stopping"
            await self._terminate(entry)
            if entry.waiter is not None:
                await entry.waiter
            status = entry.status
            status.state = "stopped"
            status.exit_code = entry.process.returncode
            status.ended_at = time.time()
            self._forget(name, status)
            return status

    async def _terminate(self, entry: _Running) -> None:
        process = entry.process
        _signal_group(process.pid, signal.SIGTERM)
        try:
            await asyncio.wait_for(asyncio.shield(process.wait()), self.stop_timeout)
        except TimeoutError:
            entry.status.killed = True
            _signal_group(process.pid, signal.SIGKILL)
            await process.wait()
        _kill_group(process.pid)  # anything the launcher left behind

    async def stop_all(self) -> list[Status]:
        names = set(self._running) | set(self._cancel)
        return list(await asyncio.gather(*(self.stop(name) for name in sorted(names))))

    # ------------------------------------------------------------ orphans

    def _write_pid(self, name: str, pid: int, control: Path) -> None:
        record = {"pid": pid, "start_time": _start_time(pid), "control_socket": str(control)}
        tmp = self.pid_path(name).with_suffix(".pid.tmp")
        tmp.write_text(json.dumps(record))
        os.replace(tmp, self.pid_path(name))

    async def cleanup_orphans(self) -> list[str]:
        """Stop mitmdump processes that a previous manager started; return their names."""
        stopped: list[str] = []
        if not self.run_dir.is_dir():
            return stopped
        for path in sorted(self.run_dir.glob("*.pid")):
            name = path.stem
            async with self._lock(name):
                if name in self._running:  # started by this manager, maybe while we waited
                    continue
                if await self._stop_orphan(name):
                    stopped.append(name)
        return stopped

    async def _stop_orphan(self, name: str) -> bool:
        path = self.pid_path(name)
        try:
            record = json.loads(path.read_text())
            pid = int(record["pid"])
            started = record["start_time"]
            control = str(record["control_socket"])
        except FileNotFoundError:
            return False
        except (OSError, ValueError, KeyError, TypeError):
            path.unlink(missing_ok=True)
            return False
        found = False
        # Only the process that was started then, for this socket: PIDs get reused.
        if (
            pid > 1
            and _alive(pid)
            and started is not None
            and _start_time(pid) == started
            and f"devtest_control_socket={control}" in (_cmdline(pid) or [])
        ):
            found = True
            _signal_group(pid, signal.SIGTERM)
            if not await _gone(pid, self.stop_timeout):
                _signal_group(pid, signal.SIGKILL)
                await _gone(pid, None)  # a zombie counts as gone; its parent reaps it
            _kill_group(pid)  # anything left in its group
        path.unlink(missing_ok=True)
        return found
