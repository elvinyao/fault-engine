"""The mitmproxy add-on: loads a profile, decides each flow with the engine, applies effects.

Use it with standard mitmdump::

    mitmdump -s addons/fault.py --set devtest_profile=/data/profiles/orders.yaml \
        --mode reverse:https://api.example.com@18001 --set http2=false

Rule files are watched; a valid change replaces the plan whole, an invalid one keeps the old
plan and is reported. Each request uses the plan it started with (spec §10).
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import weakref
from dataclasses import dataclass, field
from pathlib import Path

from mitmproxy import ctx, exceptions, http

from devtest import effects, mitm_compat
from devtest.bodymatch import BODY_MATCH_LIMIT
from devtest.engine import Decision, Engine
from devtest.loader import DataDir
from devtest.model import Disconnect, ForwardMode, Profile, Redirect, Respond, Timeout
from devtest.plan import Plan, Request, compile_plan
from devtest.yamlio import ConfigError

logger = logging.getLogger("devtest")

DEFAULT_RELOAD_MS = 500
MIN_RELOAD_MS = 50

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


@dataclass
class ReloadStatus:
    plan_version: int = 0
    loaded_at: float = 0.0
    error: str | None = None
    error_at: float | None = None
    restart_required: bool = False


def mitmproxy_modes(profile: Profile) -> list[str]:
    """The ``--mode`` values that run this profile."""
    return [
        f"regular@{mode.port}"
        if isinstance(mode, ForwardMode)
        else f"reverse:{mode.reverse}@{mode.port}"
        for mode in profile.modes
    ]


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
        found = mitm_compat.problems()
        if found:
            raise exceptions.OptionsError("devtest cannot run here: " + "; ".join(found))

    def configure(self, updated: set[str]) -> None:
        if "devtest_profile" not in updated:
            return
        value = ctx.options.devtest_profile
        if not value:
            if self.engine is not None:
                return  # cleared while running: keep the loaded profile
            raise exceptions.OptionsError("set devtest_profile to <data>/profiles/<name>.yaml")
        path = Path(value)
        if path.suffix != ".yaml":
            raise exceptions.OptionsError("devtest_profile must be a .yaml file")
        data = DataDir(path.resolve().parent.parent)
        name = path.stem
        if self.engine is not None and self.data == data and self.profile_name == name:
            return  # unchanged, e.g. mitmproxy restoring it after another option failed
        previous = (self.data, self.profile_name, self._watched)
        self.data, self.profile_name = data, name
        try:
            self._load()
        except (ConfigError, ValueError, OSError) as exc:
            self.data, self.profile_name, self._watched = previous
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

    def running(self) -> None:
        if ctx.options.http2:
            # One client connection carries many HTTP/2 streams, so pacing or closing it would
            # hit every stream. This version injects faults over HTTP/1.1 only.
            ctx.options.update(http2=False)
            logger.info("http2_disabled reason=faults are injected over HTTP/1.1 only")
        if ctx.options.stream_large_bodies:
            # A streamed body is already on its way before the hooks run, so no rule could
            # change it; flows that still stream are passed through untouched.
            ctx.options.update(stream_large_bodies=None)
            logger.info("streaming_disabled reason=rules need whole bodies")
        if ctx.options.devtest_reload_ms > 0 and self._watcher is None:
            self._watcher = asyncio.get_running_loop().create_task(self._watch())

    def done(self) -> None:
        if self._watcher is not None:
            self._watcher.cancel()
            self._watcher = None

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
        for root in self.data.library().roots:
            if root.is_dir():
                paths.extend(sorted(root.glob("*/*.yaml")))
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
        if chosen.delay_before:
            await asyncio.sleep(chosen.delay_before)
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
            await asyncio.sleep(terminal.seconds)
            state.applied = True
            if flow.killable:
                flow.kill()
        elif isinstance(terminal, Disconnect):
            state.applied = True
            self._disconnect(flow, state, terminal)

    async def response(self, flow: http.HTTPFlow) -> None:
        state = self.flows.get(flow)
        if state is None or state.applied or flow.response is None:
            return
        state.applied = True
        if flow.response.stream:
            state.skipped.append("response:streamed")
            return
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
        if chosen.delay_after:
            await asyncio.sleep(chosen.delay_after)
        slow = chosen.slow_body if effects.has_body(flow.request, response) else None
        close = truncate is not None and truncate.mode == "close"
        if slow is not None or close:
            # Last step of the hook: mitmproxy writes the response right after it returns.
            shaped = mitm_compat.shape_next_response(
                flow,
                bytes_per_second=slow.bytes_per_second if slow else None,
                first_byte_delay=slow.first_byte_delay if slow else 0.0,
                close_after=close,
            )
            if not shaped:
                notes.skip("slow_body" if slow else "truncate", "unavailable")

    def _disconnect(self, flow: http.HTTPFlow, state: FlowState, action: Disconnect) -> None:
        if action.mode == "reset":
            state.reset_sent = mitm_compat.reset(flow)
        elif flow.killable:
            flow.kill()
