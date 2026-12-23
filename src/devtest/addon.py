"""The mitmproxy add-on: loads a profile, decides each flow with the engine, applies effects.

Use it with standard mitmdump::

    mitmdump -s addons/fault.py --set devtest_profile=/data/profiles/orders.yaml \
        --mode reverse:https://api.example.com@18001 --set http2=false

Rule files are watched; a valid change replaces the plan whole, an invalid one keeps the old
plan and is reported. Each request uses the plan it started with (spec §10).
"""

from __future__ import annotations

import asyncio
import dataclasses
import fcntl
import logging
import os
import time
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mitmproxy import ctx, exceptions, http
from mitmproxy.connection import ConnectionState

from devtest import effects, mitm_compat, reqlog
from devtest.bodymatch import BODY_MATCH_LIMIT
from devtest.control import ControlError, ControlServer, Handlers
from devtest.engine import Decision, Engine
from devtest.launch import mitmproxy_modes
from devtest.loader import DataDir
from devtest.model import (
    Disconnect,
    LogOptions,
    Profile,
    Redirect,
    Respond,
    Timeout,
)
from devtest.plan import Plan, Request, compile_plan
from devtest.yamlio import ConfigError

logger = logging.getLogger("devtest")

DEFAULT_RELOAD_MS = 500
MIN_RELOAD_MS = 50
# How soon a wait notices that its client has left.
CLIENT_POLL_SECONDS = 0.05

Signature = tuple[tuple[str, int, int, int] | tuple[str], ...]


@dataclass
class FlowState:
    """What devtest decided for one flow; the request log (S4) reads it."""

    request: Request
    decision: Decision
    plan_version: int
    started: float
    applied: bool = False
    upstream_called: bool = True
    skipped: list[str] = field(default_factory=list)
    reset_sent: bool | None = None
    upstream_status: int | None = None
    client_left: bool = False  # the client closed its side before the fault was over
    streamed: effects.StreamedBody | None = None  # the response is passed on as it arrives
    logged: bool = False


@dataclass
class ReloadStatus:
    plan_version: int = 0
    loaded_at: float = 0.0
    error: str | None = None
    error_at: float | None = None
    restart_required: bool = False


class DevtestAddon:
    def __init__(self) -> None:
        self.data: DataDir | None = None
        self.profile_name = ""
        self.profile: Profile | None = None
        self.engine: Engine | None = None
        self.status = ReloadStatus()
        self._signature: Signature = ()
        self._watched: list[str] = []  # rulesets whose files the signature covers
        self._pending: Signature = ()
        self._started_modes: list = []
        self._watcher: asyncio.Task | None = None
        # Kept off flow.metadata, which mitmproxy copies and serialises (-w, replay).
        self.flows: weakref.WeakKeyDictionary[http.HTTPFlow, FlowState] = (
            weakref.WeakKeyDictionary()
        )
        self.requests: reqlog.RequestLog | None = None
        self._log_dir: Path | None = None
        self._process_log: logging.Handler | None = None
        self._log_lock: int | None = None
        self._rejected = False  # a devtest_profile value was refused
        self._control: ControlServer | None = None
        self._started = time.time()

    # ------------------------------------------------------------ lifecycle

    def load(self, loader) -> None:
        loader.add_option(
            "devtest_profile", str, "", "Path to a devtest profile: <data>/profiles/<name>.yaml"
        )
        loader.add_option(
            "devtest_reload_ms",
            int,
            DEFAULT_RELOAD_MS,
            "Milliseconds between checks for changed rule files; 0 turns watching off.",
        )
        loader.add_option(
            "devtest_log_dir",
            str,
            "",
            "Directory for requests.log and mitmdump.log; default <data>/logs/<profile>.",
        )
        loader.add_option(
            "devtest_control_socket",
            str,
            "",
            "Unix socket for /health /state /reset /reload; empty turns it off.",
        )
        found = mitm_compat.problems()
        if found:
            raise exceptions.OptionsError("devtest cannot run here: " + "; ".join(found))

    def configure(self, updated: set[str]) -> None:
        if "devtest_profile" in updated:
            self._configure_profile()
        if "devtest_log_dir" in updated and self.engine is not None:
            self._open_logs()  # a no-op when the directory is the one already open

    def _configure_profile(self) -> None:
        value = ctx.options.devtest_profile
        if not value:
            if self.engine is not None or self._rejected:
                # Cleared while running, or mitmproxy restoring the empty default after we
                # rejected a value: keep what runs, and let the first error be the one shown.
                return
            raise exceptions.OptionsError("set devtest_profile to <data>/profiles/<name>.yaml")
        path = Path(value)
        if path.suffix != ".yaml":
            self._rejected = True
            raise exceptions.OptionsError("devtest_profile must be a .yaml file")
        data = DataDir(path.resolve().parent.parent)
        name = path.stem
        if self.engine is not None and self.data == data and self.profile_name == name:
            return  # unchanged, e.g. mitmproxy restoring it after another option failed
        previous = (self.data, self.profile_name, self._watched)
        self.data, self.profile_name = data, name
        try:
            self._open_logs()  # first, so loading problems are in the new profile's log too
            self._load()
        except (ConfigError, ValueError, OSError, exceptions.OptionsError) as exc:
            self._rejected = True
            self.data, self.profile_name, self._watched = previous
            if self.engine is not None:
                self._open_logs()
            if isinstance(exc, exceptions.OptionsError):
                raise
            raise exceptions.OptionsError(f"devtest profile is invalid:\n{exc}") from None
        assert self.profile is not None
        expected = sorted(mitmproxy_modes(self.profile))
        if sorted(ctx.options.mode) != expected:
            logger.warning(
                "mode_mismatch profile=%s expected=%s running=%s",
                self.profile_name,
                expected,
                sorted(ctx.options.mode),
            )

    def _open_logs(self) -> None:
        """Point both logs at the profile's directory; ``_load`` sets the request log options."""
        assert self.data is not None
        directory = Path(ctx.options.devtest_log_dir or self.data.logs / self.profile_name)
        if directory == self._log_dir and self.requests is not None:
            return
        options = self.requests.options if self.requests is not None else LogOptions()
        self._close_logs()
        directory.mkdir(parents=True, exist_ok=True)
        lock = os.open(directory / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
        try:
            # Two writers would rotate the same files and lose lines.
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(lock)
            raise exceptions.OptionsError(
                f"another devtest process is writing logs in {directory}"
            ) from None
        self._log_lock = lock
        self.requests = reqlog.RequestLog(directory, options)
        handler = reqlog.rotating_handler(directory / reqlog.MITMDUMP_FILE)
        handler.setLevel(logging.INFO)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
        logging.getLogger().addHandler(handler)
        self._process_log = handler
        self._log_dir = directory

    def _close_logs(self) -> None:
        if self.requests is not None:
            self.requests.close()
            self.requests = None
        if self._process_log is not None:
            logging.getLogger().removeHandler(self._process_log)
            self._process_log.close()
            self._process_log = None
        if self._log_lock is not None:
            os.close(self._log_lock)  # also releases the lock
            self._log_lock = None
        self._log_dir = None

    def running(self) -> None:
        if ctx.options.http2:
            # One client connection carries many HTTP/2 streams, so pacing or closing it would
            # hit every stream. This version injects faults over HTTP/1.1 only.
            ctx.options.update(http2=False)
            logger.info("http2_disabled reason=faults are injected over HTTP/1.1 only")
        if "stream_large_bodies" in ctx.options and ctx.options.stream_large_bodies:
            # A streamed body is already on its way before the hooks run, so no rule could
            # change it; flows that still stream are passed through untouched.
            ctx.options.update(stream_large_bodies=None)
            logger.info("streaming_disabled reason=rules need whole bodies")
        if ctx.options.devtest_reload_ms > 0 and self._watcher is None:
            self._watcher = asyncio.get_running_loop().create_task(self._watch())
        # Read once at start; the UI restarts the process to change it.
        path = ctx.options.devtest_control_socket
        if path and self._control is None:
            server = ControlServer(Path(path), self._handlers())
            try:
                server.start()
            except (ControlError, OSError) as exc:
                logger.error("control_socket_failed path=%s reason=%s", path, exc)
                return
            self._control = server

    def done(self) -> None:
        # Synchronous: mitmproxy calls it directly when the script is reloaded or removed.
        if self._watcher is not None:
            self._watcher.cancel()
            self._watcher = None
        if self._control is not None:
            self._control.stop()
            self._control = None
        self._close_logs()

    # ------------------------------------------------------------ loading

    def _load(self) -> Plan:
        """Load the profile and its rules and swap the plan in; raises on any problem."""
        assert self.data is not None
        before = self._stat(self.data.profile_path(self.profile_name))
        profile = self.data.load_profile(self.profile_name)
        # Taken before the rule files are read, so a later change is always noticed.
        signature = self._current_signature(profile.rulesets)
        if signature[0] != before:
            signature = ()  # the profile changed while it was read: check again next time
        self._watched = list(profile.rulesets)
        self._pending = signature
        plan = compile_plan(profile, self.data.profile_rules(profile))
        if self.engine is None:
            self.engine = Engine(plan)
            self._started_modes = profile.modes
        else:
            self.engine.load(plan)
        # Ports and modes belong to the running mitmdump; changing them needs a restart.
        self.status.restart_required = profile.modes != self._started_modes
        self.profile = profile
        if self.requests is not None:
            self.requests.options = profile.log
        self._signature = signature
        self.status.plan_version = plan.version
        self.status.loaded_at = time.time()
        self.status.error = None
        self.status.error_at = None
        logger.info(
            "plan_loaded profile=%s version=%s rules=%s",
            self.profile_name,
            plan.version,
            len(plan.rules),
        )
        return plan

    def reload(self) -> ReloadStatus:
        """Reload now; an invalid change keeps the current plan and is recorded."""
        self._pending = self._current_signature()
        try:
            self._load()
        except (ConfigError, ValueError, OSError, RecursionError) as exc:
            # Wait for the next change instead of retrying the same invalid files. The
            # signature is the one taken before the files were read, so no change is missed.
            self._signature = self._pending
            self.status.error = str(exc)
            self.status.error_at = time.time()
            logger.warning("plan_rejected profile=%s problems=%s", self.profile_name, exc)
        return self.status

    def _handlers(self) -> Handlers:
        def reset(rule: str | None, scope: str | None) -> int:
            assert self.engine is not None
            removed = self.engine.reset(rule=rule, scope=scope)
            logger.info("counters_reset rule=%s scope=%s removed=%s", rule, scope, removed)
            return removed

        return Handlers(
            health=self.health,
            state=lambda rule, limit: self.state(rule=rule, limit=limit),
            reset=reset,
            reload=lambda: dataclasses.asdict(self.reload()),
        )

    def health(self) -> dict[str, Any]:
        return {
            "ok": self.engine is not None,
            "profile": self.profile_name,
            "pid": os.getpid(),
            "plan_version": self.status.plan_version,
            "uptime_seconds": round(time.time() - self._started, 3),
        }

    def state(self, *, rule: str | None = None, limit: int = 1000) -> dict[str, Any]:
        assert self.engine is not None
        plan = self.engine.plan
        return {
            **self.health(),
            "reload": dataclasses.asdict(self.status),
            "rules": [
                {
                    "rule": r.id,
                    "ruleset": r.ruleset,
                    "phase": r.rule.phase,
                    "enabled": r.rule.enabled,
                }
                for r in plan.rules
            ],
            "counters": self.engine.snapshot(rule_id=rule, limit=limit),
            "counters_total": self.engine.counter_total(rule),
            "logs": {
                "requests": str(self.requests.path) if self.requests else None,
                "mitmdump": str(self._log_dir / reqlog.MITMDUMP_FILE) if self._log_dir else None,
            },
        }

    @staticmethod
    def _stat(path: Path) -> tuple[str, int, int, int] | tuple[str]:
        try:
            st = os.stat(path)
        except OSError:
            return (str(path),)
        return (str(path), st.st_mtime_ns, st.st_size, st.st_ino)

    def _current_signature(self, rulesets: list[str] | None = None) -> Signature:
        """File identities that a reload depends on; the profile comes first."""
        assert self.data is not None
        paths = [self.data.profile_path(self.profile_name)]
        if rulesets is None:
            rulesets = self._watched
        paths.extend(self.data.ruleset_path(n) for n in rulesets)
        paths.extend(self.data.library().files())  # sub-folders included
        return tuple(self._stat(path) for path in paths)

    async def _watch(self) -> None:
        while True:
            ms = ctx.options.devtest_reload_ms
            await asyncio.sleep(max(ms, MIN_RELOAD_MS) / 1000)
            if ms <= 0:
                continue  # watching turned off while running
            try:
                if self._current_signature() != self._signature:
                    self.reload()
            except OSError:
                continue
            except Exception:  # keep watching whatever one reload does
                logger.exception("reload_failed profile=%s", self.profile_name)

    # ------------------------------------------------------------ hooks

    async def request(self, flow: http.HTTPFlow) -> None:
        if self.engine is None or flow in self.flows or flow.request.stream:
            return
        plan = self.engine.plan  # one plan per request, even across a reload
        view = effects.request_view(flow, BODY_MATCH_LIMIT)
        decision = self.engine.on_request(view, plan)
        state = FlowState(view, decision, plan.version, time.monotonic())
        self.flows[flow] = state
        chosen = decision.effects
        if chosen.delay_before and not await self._wait(flow, state, chosen.delay_before):
            state.applied = True
            self._log(flow, state, "client_closed")
            if flow.killable:
                flow.kill()
            return
        effects.apply_headers(flow.request.headers, chosen.request_headers)
        terminal = chosen.terminal if chosen.terminal_phase == "request" else None
        if terminal is None:
            return
        state.upstream_called = False
        if isinstance(terminal, Respond):
            flow.response = effects.respond(terminal, flow.request)
        elif isinstance(terminal, Redirect):
            flow.response = effects.redirect(terminal, flow.request)
        elif isinstance(terminal, Timeout):
            # Logged when the client gives up too, not only once the full time has passed: the
            # client got its timeout, and its retries must not be logged before it.
            await self._wait(flow, state, terminal.seconds)
            state.applied = True
            self._log(flow, state, "timeout")
            if flow.killable:
                flow.kill()
        elif isinstance(terminal, Disconnect):
            state.applied = True
            self._disconnect(flow, state, terminal)

    @staticmethod
    async def _wait(flow: http.HTTPFlow, state: FlowState, seconds: float) -> bool:
        """Wait ``seconds``; False as soon as the client has closed its side.

        mitmproxy takes a client's FIN as "not interested any more" too, but tells the flow
        only after the hook that is waiting here returns.
        """
        deadline = time.monotonic() + seconds
        while not (left := _client_left(flow)):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            await asyncio.sleep(min(remaining, CLIENT_POLL_SECONDS))
        state.client_left = left
        return not left

    def responseheaders(self, flow: http.HTTPFlow) -> None:
        """Pass a response on as it arrives when no rule can change it, so that event streams
        and slow downloads behave as they do without the proxy."""
        state = self.flows.get(flow)
        response = flow.response
        if state is None or response is None or state.applied or not state.upstream_called:
            return
        if response.stream or not effects.has_body(flow.request, response):
            return
        if ctx.options.body_size_limit:
            return  # mitmproxy applies the limit only to whole bodies
        decision = state.decision
        if decision.effects.touches_response or any(
            rule.may_match_response(state.request) for rule in decision.plan.response_rules
        ):
            return
        assert self.requests is not None
        state.upstream_status = response.status_code
        state.streamed = effects.StreamedBody(self.requests.options.body_limit)
        response.stream = state.streamed

    async def response(self, flow: http.HTTPFlow) -> None:
        state = self.flows.get(flow)
        if state is None or state.applied or flow.response is None:
            return
        state.applied = True
        if state.streamed is not None:
            self._log(flow, state, "response")
            return
        if flow.response.stream:
            state.skipped.append("response:streamed")
            self._log(flow, state, "response")
            return
        state.upstream_status = flow.response.status_code if state.upstream_called else None
        assert self.engine is not None
        decision = state.decision
        if state.upstream_called and decision.plan.response_rules:
            decision = self.engine.on_response(
                state.request, effects.response_view(flow.response, BODY_MATCH_LIMIT), decision
            )
            state.decision = decision
        chosen = decision.effects
        if chosen.terminal_phase == "response":
            terminal = chosen.terminal
            if isinstance(terminal, Disconnect):
                self._disconnect(flow, state, terminal)
                return
            if isinstance(terminal, Respond):
                flow.response = effects.respond(terminal, flow.request)
        response = flow.response
        effects.apply_headers(response.headers, chosen.response_headers)
        notes = effects.BodyNotes(state.skipped)
        truncate = chosen.truncate
        if effects.has_body(flow.request, response):
            effects.patch_json(response, chosen.patch_json, notes)
            if chosen.malform is not None:
                effects.malform(response, chosen.malform)
            if truncate is not None:
                effects.truncate(response, truncate)
        else:
            for name, present in (
                ("patch_json", chosen.patch_json),
                ("malform", chosen.malform),
                ("truncate", truncate),
                ("slow_body", chosen.slow_body),
            ):
                if present:
                    notes.skip(name, "no_body")
            truncate = None
        if chosen.delay_after and not await self._wait(flow, state, chosen.delay_after):
            self._log(flow, state, "client_closed")
            return
        slow = chosen.slow_body if effects.has_body(flow.request, response) else None
        close = truncate is not None and truncate.mode == "close"
        if slow is not None or close:
            # Last step of the hook: mitmproxy writes the response right after it returns.
            shaped = mitm_compat.shape_next_response(
                flow,
                bytes_per_second=slow.bytes_per_second if slow else None,
                first_byte_delay=slow.first_byte_delay if slow else 0.0,
                close_after=close,
                on_sent=lambda delivered: self._log(
                    flow, state, "response" if delivered else "client_closed"
                ),
            )
            if shaped:
                return  # logged once the shaped response has gone out
            notes.skip("slow_body" if slow else "truncate", "unavailable")
        # A client that left during the hook (for example during delay_after) gets nothing.
        gone = flow.client_conn.timestamp_end is not None
        self._log(flow, state, "client_closed" if gone else "response")

    def error(self, flow: http.HTTPFlow) -> None:
        state = self.flows.get(flow)
        if state is not None and not state.logged:
            self._log(flow, state, "client_closed" if _client_left(flow) else "error")

    def _disconnect(self, flow: http.HTTPFlow, state: FlowState, action: Disconnect) -> None:
        if action.mode == "reset":
            state.reset_sent = mitm_compat.reset(flow)
            self._log(flow, state, "reset" if state.reset_sent else "closed")
        else:
            self._log(flow, state, "closed")
            if flow.killable:
                flow.kill()

    # ------------------------------------------------------------ request log

    def _log(self, flow: http.HTTPFlow, state: FlowState, outcome: str) -> None:
        if state.logged or self.requests is None:
            return
        state.logged = True
        try:
            entry = self._entry(flow, state, outcome)
        except Exception as exc:  # a log line must never break the proxy
            logger.exception("request_log_failed flow=%s", flow.id)
            entry = {
                "ts": reqlog.timestamp(time.time()),
                "id": flow.id,
                "profile": self.profile_name,
                "outcome": outcome,
                "log_error": repr(exc),
            }
        try:
            self.requests.write(entry)
        except Exception:
            logger.exception("request_log_failed flow=%s", flow.id)

    def _entry(self, flow: http.HTTPFlow, state: FlowState, outcome: str) -> dict[str, Any]:
        assert self.requests is not None
        limit = self.requests.options.body_limit
        request = flow.request
        response = flow.response if outcome in ("response", "client_closed") else None
        host, port = flow.client_conn.peername[:2]
        entry: dict[str, Any] = {
            "ts": reqlog.timestamp(request.timestamp_start),
            "id": flow.id,
            "profile": self.profile_name,
            "mode": state.request.mode,
            "client": f"[{host}]:{port}" if ":" in host else f"{host}:{port}",
            "method": request.method,
            "url": request.pretty_url,
            **reqlog.decision_summary(state.decision),
            "status": response.status_code if outcome == "response" and response else None,
            "outcome": outcome,
            "duration_ms": round((time.monotonic() - state.started) * 1000, 1),
            "upstream_called": state.upstream_called,
            "upstream_status": state.upstream_status,
            "plan_version": state.plan_version,
            "skipped": state.skipped,
        }
        if outcome == "error" and flow.error is not None:
            entry["error"] = flow.error.msg
        if state.client_left:
            entry["client_left"] = True
        entry["req_headers"] = reqlog.headers_for_log(_latin1(request.headers.fields))
        entry["req_body"] = reqlog.body_for_log(effects.decoded_body(request, limit), limit)
        entry["req_bytes"] = len(request.raw_content or b"")
        if response is not None:
            entry["resp_headers"] = reqlog.headers_for_log(_latin1(response.headers.fields))
            if state.streamed is not None:
                body, size = state.streamed.decoded(response, limit), state.streamed.size
            else:
                body = effects.decoded_body(response, limit)
                size = len(response.raw_content or b"")
            entry["resp_body"] = reqlog.body_for_log(body, limit)
            entry["resp_bytes"] = size
        return entry


def _client_left(flow: http.HTTPFlow) -> bool:
    return not flow.client_conn.state & ConnectionState.CAN_READ


def _latin1(fields: Any) -> list[tuple[str, str]]:
    return [(name.decode("latin-1"), value.decode("latin-1")) for name, value in fields]
