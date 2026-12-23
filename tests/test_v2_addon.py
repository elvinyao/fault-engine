"""Add-on loading and reload, message rewrites and the paced writer, without a proxy."""

from __future__ import annotations

import asyncio
import base64
import gzip
import json
import logging
import logging.handlers
import os
import shutil
import tempfile
import zlib
from pathlib import Path
from typing import Any, cast

import brotli
import pytest
import zstandard
from mitmproxy import exceptions
from mitmproxy.test import taddons, tflow, tutils

from devtest import effects, mitm_compat
from devtest.addon import DevtestAddon
from devtest.launch import mitmproxy_modes
from devtest.model import Malform, PatchJson, Redirect, Respond, Truncate

PROFILE = "name: p\nmodes:\n  - reverse: http://api.test\n    port: 18001\nrulesets: [main]\n"
RULES = "version: 2\nrules:\n  - id: r\n    sequence: [{action: respond, status: %d}]\n"


def data_dir(tmp: Path, rules: str = RULES % 503) -> Path:
    for sub in ("profiles", "rules", "snippets"):
        (tmp / sub).mkdir(parents=True, exist_ok=True)
    (tmp / "profiles" / "p.yaml").write_text(PROFILE)
    (tmp / "rules" / "main.yaml").write_text(rules)
    return tmp / "profiles" / "p.yaml"


@pytest.fixture(autouse=True)
def no_leftover_log_handlers():
    """Configured add-ons put a file handler on the root logger; take it off after each test."""
    root = logging.getLogger()
    before = list(root.handlers)
    yield
    for handler in root.handlers[:]:
        if handler not in before:
            root.removeHandler(handler)
            handler.close()


def touch(path: Path, text: str) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)
    stat = path.stat()
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))


# ---------------------------------------------------------------- compat


def test_pinned_mitmproxy_passes_the_self_check():
    assert mitm_compat.problems() == []


def test_profile_modes_become_mitmdump_modes(tmp_path):
    addon = DevtestAddon()
    with taddons.context(addon) as tctx:
        tctx.configure(addon, devtest_profile=str(data_dir(tmp_path)))
        assert addon.profile is not None
        assert mitmproxy_modes(addon.profile) == ["reverse:http://api.test@18001"]


# ---------------------------------------------------------------- loading


def test_configure_rejects_a_missing_or_invalid_profile(tmp_path):
    addon = DevtestAddon()
    with taddons.context(addon) as tctx:
        with pytest.raises(exceptions.OptionsError, match="set devtest_profile"):
            tctx.configure(addon, devtest_profile="")
        path = data_dir(tmp_path)
        tctx.configure(addon, devtest_profile=str(path))
        with pytest.raises(exceptions.OptionsError, match="profile not found"):
            tctx.configure(addon, devtest_profile=str(tmp_path / "profiles" / "nope.yaml"))
        with pytest.raises(exceptions.OptionsError, match=r"\.yaml"):
            tctx.configure(addon, devtest_profile=str(tmp_path / "p.yml"))
        assert addon.profile is not None and addon.profile.name == "p"


def test_reload_swaps_valid_plans_and_keeps_the_last_good_one(tmp_path):
    path = data_dir(tmp_path)
    addon = DevtestAddon()
    with taddons.context(addon) as tctx:
        tctx.configure(addon, devtest_profile=str(path))
        engine = addon.engine
        assert engine is not None
        first = engine.plan.version
        assert addon._current_signature() == addon._signature  # nothing to reload yet
        touch(tmp_path / "rules" / "main.yaml", RULES % 502)
        assert addon._current_signature() != addon._signature
        assert addon.reload().error is None and engine.plan.version > first
        good = engine.plan.version
        touch(tmp_path / "rules" / "main.yaml", "version: 2\nrules: [{id: r}]\n")
        status = addon.reload()
        assert status.error is not None and "sequence" in status.error
        assert engine.plan.version == good
        assert addon._current_signature() == addon._signature  # no retry until a change


def test_reload_watches_rulesets_a_rejected_profile_adds(tmp_path):
    path = data_dir(tmp_path)
    addon = DevtestAddon()
    with taddons.context(addon) as tctx:
        tctx.configure(addon, devtest_profile=str(path))
        touch(path, PROFILE.replace("[main]", "[main, extra]"))
        assert addon.reload().error is not None  # extra.yaml does not exist yet
        (tmp_path / "rules" / "extra.yaml").write_text(
            "version: 2\nrules:\n  - id: x\n    sequence: [{action: passthrough}]\n"
        )
        assert addon._current_signature() != addon._signature
        assert addon.reload().error is None
        assert addon.engine is not None and [r.id for r in addon.engine.plan.rules] == ["r", "x"]


def test_reload_watches_snippets_in_sub_folders(tmp_path):
    rules = "version: 2\nrules:\n  - id: r\n    sequence: [{use: action/elvin/fail}]\n"
    path = data_dir(tmp_path, rules)
    snippet = tmp_path / "snippets" / "action" / "elvin" / "fail.yaml"
    snippet.parent.mkdir(parents=True)
    snippet.write_text("action: respond\nstatus: 503\n")
    addon = DevtestAddon()
    with taddons.context(addon) as tctx:
        tctx.configure(addon, devtest_profile=str(path))
        assert addon.engine is not None
        first = addon.engine.plan.version
        touch(snippet, "action: respond\nstatus: 502\n")
        assert addon._current_signature() != addon._signature
        assert addon.reload().error is None and addon.engine.plan.version > first


def test_changing_modes_needs_a_restart(tmp_path):
    path = data_dir(tmp_path)
    addon = DevtestAddon()
    with taddons.context(addon) as tctx:
        tctx.configure(addon, devtest_profile=str(path))
        touch(path, PROFILE.replace("18001", "18002"))
        assert addon.reload().restart_required
        touch(path, PROFILE)
        assert not addon.reload().restart_required


# ---------------------------------------------------------------- message rewrites


def test_request_view_follows_the_matching_conventions():
    flow = tflow.tflow()
    flow.request.path = "/v1/x?a=1&a=2&b="
    flow.request.headers.add("X-Multi", "1, 2")
    flow.request.headers.add("x-multi", "3")
    flow.request.content = b"hello"
    view = effects.request_view(flow, 3)
    assert view.path == "/v1/x" and view.query == {"a": ["1", "2"], "b": [""]}
    assert view.headers["x-multi"] == ["1, 2", "3"]
    assert view.body == b"hell"  # one byte past the limit marks it as too long
    assert view.host == flow.request.host and view.client_ip == flow.client_conn.peername[0]


def test_respond_and_redirect():
    response = effects.respond(Respond(action="respond", status=503, json_body={"e": 1}))
    assert response.status_code == 503 and response.headers["content-type"] == "application/json"
    assert json.loads(response.content or b"") == {"e": 1}
    request = tutils.treq(path=b"/a?b=1")
    assert (
        effects.redirect(Redirect(action="redirect", loop=True), request).headers["location"]
        == "/a?b=1"
    )


def test_patch_json_on_encoded_bodies_and_non_json():
    response = tutils.tresp(content=b"")
    response.headers["content-encoding"] = "gzip"
    response.content = json.dumps({"a": 1, "b": [1, 2]}).encode()
    notes = effects.BodyNotes([])
    patch = PatchJson(action="patch_json", set={"$.a": 2}, remove=["$.b[0]"])
    effects.patch_json(response, [patch], notes)
    assert json.loads(gzip.decompress(response.raw_content or b"")) == {"a": 2, "b": [2]}
    plain = tutils.tresp(content=b"<html>")
    effects.patch_json(plain, [patch], notes)
    assert plain.content == b"<html>" and notes.skipped == ["patch_json:not_json"]


@pytest.mark.parametrize(
    ("body", "expected"),
    [(b'{"a": [1, 2, 3]}', b'{"a": [1'), (b"12", b'{"'), (b"", b'{"')],
)
def test_invalid_json_never_parses(body, expected):
    assert effects.invalid_json(body) == expected
    with pytest.raises(ValueError):
        json.loads(effects.invalid_json(body))


def test_malform_kinds():
    response = tutils.tresp(content=b'{"a": 1}')
    effects.malform(response, Malform(action="malform", kind="wrong_content_type"))
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    effects.malform(response, Malform(action="malform", kind="empty"))
    assert response.content == b"" and response.headers["content-length"] == "0"


@pytest.mark.parametrize(
    ("size", "action", "sent", "declared"),
    [
        (4000, {"after_percent": 50}, 2000, 4000),
        (4000, {"after_bytes": 10}, 10, 4000),
        (10, {"after_bytes": 99}, 10, 11),
        (0, {"after_percent": 50}, 0, 1),
    ],
)
def test_truncate_always_declares_more_than_it_sends(size, action, sent, declared):
    response = tutils.tresp(content=b"x" * size)
    response.headers["transfer-encoding"] = "chunked"
    assert effects.truncate(response, Truncate(action="truncate", **action)) == (sent, declared)
    assert len(response.raw_content or b"") == sent
    assert response.headers["content-length"] == str(declared)
    assert "transfer-encoding" not in response.headers


def test_bodyless_responses_skip_body_changes():
    assert not effects.has_body(tutils.treq(method=b"HEAD"), tutils.tresp())
    assert not effects.has_body(tutils.treq(), tutils.tresp(status_code=304))
    assert effects.has_body(tutils.treq(), tutils.tresp())


# ---------------------------------------------------------------- paced writer


class FakeWriter:
    def __init__(self):
        self.chunks: list[tuple[float, bytes]] = []
        self.closed = False
        self.eof = False
        self.loop = asyncio.get_running_loop()

    def write(self, data):
        self.chunks.append((self.loop.time(), bytes(data)))

    def is_closing(self):
        return self.closed

    def close(self):
        self.closed = True

    def write_eof(self):
        self.eof = True

    def can_write_eof(self):
        return True

    async def drain(self):
        return None

    async def wait_closed(self):
        return None

    def get_extra_info(self, name, default=None):
        return default

    @property
    def transport(self):
        return None

    def data(self) -> bytes:
        return b"".join(chunk for _, chunk in self.chunks)


@pytest.mark.parametrize("eager", [False, True])
async def test_paced_writer_paces_one_burst_then_passes_through(eager):
    loop = asyncio.get_running_loop()
    if eager:
        loop.set_task_factory(asyncio.eager_task_factory)
    try:
        inner = FakeWriter()
        done = []
        paced = mitm_compat.PacedWriter(
            cast(Any, inner),
            bytes_per_second=1000,
            first_byte_delay=0.1,
            close_after=False,
            on_done=done.append,
        )
        start = loop.time()
        paced.write(b"h" * 100)
        paced.write(b"b" * 400)  # same synchronous burst
        await asyncio.sleep(0)
        paced.write(b"next")  # a later write, after the burst
        while not done:
            await asyncio.sleep(0.01)
        assert inner.data() == b"h" * 100 + b"b" * 400 + b"next"
        assert inner.chunks[0][0] - start >= 0.1
        assert inner.chunks[-2][0] - start >= 0.1 + 0.4 - 0.05
        assert all(len(chunk) <= 100 for _, chunk in inner.chunks[:-1])
    finally:
        loop.set_task_factory(None)


@pytest.mark.parametrize("eager", [False, True])
async def test_paced_writer_close_after_sends_the_whole_burst_first(eager):
    loop = asyncio.get_running_loop()
    if eager:
        loop.set_task_factory(asyncio.eager_task_factory)
    try:
        inner = FakeWriter()
        done = []
        paced = mitm_compat.PacedWriter(
            cast(Any, inner),
            bytes_per_second=None,
            first_byte_delay=0.0,
            close_after=True,
            on_done=done.append,
        )
        paced.write(b"head")
        paced.write(b"body")
        while not done:
            await asyncio.sleep(0)
        paced.write(b"late")
        assert inner.data() == b"headbody" and inner.closed and paced.is_closing()
        assert done == [True]
    finally:
        loop.set_task_factory(None)


async def test_paced_writer_sends_the_head_at_once_and_paces_only_the_body():
    inner = FakeWriter()
    done = []
    paced = mitm_compat.PacedWriter(
        cast(Any, inner),
        bytes_per_second=100,
        first_byte_delay=0.0,
        close_after=False,
        on_done=done.append,
    )
    start = inner.loop.time()
    paced.write(b"h" * 1000)  # 10 s at the body's rate
    paced.write(b"b" * 30)
    while not done:
        await asyncio.sleep(0.01)
    assert inner.chunks[0][1] == b"h" * 1000 and inner.chunks[0][0] - start < 0.1
    assert inner.data() == b"h" * 1000 + b"b" * 30
    assert 0.25 <= inner.chunks[-1][0] - start < 1.0


async def test_paced_writer_defers_eof_and_close_until_sent():
    inner = FakeWriter()
    done = []
    paced = mitm_compat.PacedWriter(
        cast(Any, inner),
        bytes_per_second=1000,
        first_byte_delay=0.05,
        close_after=False,
        on_done=done.append,
    )
    paced.write(b"x" * 200)
    paced.write_eof()
    paced.close()
    assert not inner.eof and not inner.closed
    while not done:
        await asyncio.sleep(0.01)
    assert inner.eof and inner.closed and inner.data() == b"x" * 200


class StalledWriter(FakeWriter):
    """A client that stops reading: drain never finishes."""

    def __init__(self):
        super().__init__()
        self.aborted = False

    async def drain(self):
        await asyncio.Event().wait()

    @property
    def transport(self):
        writer = self

        class Transport:
            def abort(self):
                writer.aborted = True
                writer.closed = True

        return Transport()


async def test_paced_writer_cuts_off_a_client_that_stops_reading(monkeypatch):
    monkeypatch.setattr(mitm_compat, "STALL_SECONDS", 0.05)
    inner = StalledWriter()
    done = []
    paced = mitm_compat.PacedWriter(
        cast(Any, inner),
        bytes_per_second=1000,
        first_byte_delay=0.0,
        close_after=False,
        on_done=done.append,
    )
    paced.write(b"head")
    paced.write(b"x" * 500)
    while not done:
        await asyncio.sleep(0.01)
    paced.write(b"late")
    assert inner.aborted and inner.data() == b"head" and paced.is_closing()
    assert done == [False]  # not delivered


async def test_paced_writer_closing_before_any_write_passes_through():
    inner = FakeWriter()
    done = []
    paced = mitm_compat.PacedWriter(
        cast(Any, inner),
        bytes_per_second=10,
        first_byte_delay=1.0,
        close_after=False,
        on_done=done.append,
    )
    paced.write_eof()
    paced.write(b"x")
    assert inner.eof and inner.data() == b"x" and done == [False]


async def test_paced_writer_logs_unexpected_errors(caplog):
    class Broken(FakeWriter):
        def write(self, data):
            raise TypeError("boom")

    done = []
    paced = mitm_compat.PacedWriter(
        cast(Any, Broken()),
        bytes_per_second=None,
        first_byte_delay=0.0,
        close_after=False,
        on_done=done.append,
    )
    paced.write(b"x")
    for _ in range(5):
        await asyncio.sleep(0)
    assert done and "paced_writer_failed" in caplog.text and not mitm_compat._pumps


# ---------------------------------------------------------------- robustness


@pytest.mark.parametrize(
    "body", [b'{"a": NaN}', b'{"a": Infinity}', b"[" * 100_000 + b"]" * 100_000]
)
def test_patch_json_skips_bodies_python_cannot_round_trip(body):
    response = tutils.tresp(content=body)
    skipped: list[str] = []
    patch = PatchJson.model_validate({"action": "patch_json", "set": {"$.a": 1}})
    effects.patch_json(response, [patch], effects.BodyNotes(skipped))
    assert skipped == ["patch_json:not_json"] and response.content == body


def test_respond_sends_the_body_as_is():
    gz = gzip.compress(b"hello")
    action = Respond.model_validate(
        {
            "action": "respond",
            "status": 200,
            "body_base64": base64.b64encode(gz).decode(),
            "headers": {"server": "x", "Content-Encoding": "gzip", "X-Name": "café"},
        }
    )
    response = effects.respond(action, tutils.treq())
    assert response.headers.get_all("server") == ["x"]
    assert response.raw_content == gz and response.headers["content-length"] == str(len(gz))
    assert (b"X-Name", b"caf\xe9") in response.headers.fields
    head = effects.respond(action, tutils.treq(method=b"HEAD"))
    assert head.raw_content == b"" and head.headers["content-length"] == str(len(gz))


def test_malform_empty_drops_the_encoding():
    response = tutils.tresp(content=b"")
    response.headers["Content-Encoding"] = "gzip"
    response.content = b'{"a": 1}'
    effects.malform(response, Malform.model_validate({"action": "malform", "kind": "empty"}))
    assert response.raw_content == b"" and "content-encoding" not in response.headers


def _encoded(encoding: str, body: bytes) -> bytes:
    return {
        "gzip": gzip.compress,
        "deflate": zlib.compress,
        "br": brotli.compress,
        "zstd": zstandard.ZstdCompressor().compress,
        "identity": lambda b: b,
    }[encoding](body)


@pytest.mark.parametrize("encoding", ["gzip", "deflate", "br", "zstd", "identity"])
def test_decoded_body_stops_at_the_limit(encoding):
    big = b"a" * 5_000_000
    response = tutils.tresp(content=b"")
    response.headers["Content-Encoding"] = encoding
    response.raw_content = _encoded(encoding, big)
    assert effects.decoded_body(response, 1000) == b"a" * 1001
    small = tutils.tresp(content=b"")
    small.headers["Content-Encoding"] = encoding
    small.raw_content = _encoded(encoding, b"hi")
    assert effects.decoded_body(small, 1000) == b"hi"


def test_decoded_body_falls_back_to_raw_bytes():
    response = tutils.tresp(content=b"")
    response.headers["Content-Encoding"] = "gzip"
    response.raw_content = b"not gzip"
    assert effects.decoded_body(response, 1000) == b"not gzip"
    assert effects.decoded_body(tutils.tresp(content=None), 1000) is None


async def test_flow_state_stays_off_flow_metadata(tmp_path):
    addon = DevtestAddon()
    with taddons.context(addon) as tctx:
        tctx.configure(addon, devtest_profile=str(data_dir(tmp_path)))
        flow = tflow.tflow()
        await addon.request(flow)
        assert flow.metadata == {} and addon.flows[flow].decision is not None
        assert flow.response is not None and flow.response.status_code == 503
        flow.get_state()  # serialisable for -w and replay
        await addon.response(flow)
        assert addon.flows[flow].applied


def test_configure_keeps_the_running_profile_on_a_failed_change(tmp_path):
    addon = DevtestAddon()
    with taddons.context(addon) as tctx:
        path = data_dir(tmp_path)
        tctx.configure(addon, devtest_profile=str(path))
        assert addon.engine is not None
        version = addon.engine.plan.version
        tctx.configure(addon, devtest_profile=str(path))  # unchanged: no reload
        assert addon.engine.plan.version == version
        other = tmp_path / "other"
        (other / "profiles").mkdir(parents=True)
        (other / "profiles" / "q.yaml").write_text("name: q\nmodes: []\n")
        with pytest.raises(exceptions.OptionsError, match="invalid"):
            tctx.configure(addon, devtest_profile=str(other / "profiles" / "q.yaml"))
        assert addon.profile_name == "p" and addon.data is not None
        assert addon.data.root == tmp_path.resolve() and addon.engine.plan.version == version


async def test_the_watcher_survives_a_failing_reload(tmp_path, caplog, monkeypatch):
    addon = DevtestAddon()
    with taddons.context(addon) as tctx:
        tctx.configure(addon, devtest_profile=str(data_dir(tmp_path)), devtest_reload_ms=10)
        calls = []

        def broken(self):
            calls.append(True)
            raise TypeError("boom")

        monkeypatch.setattr(DevtestAddon, "reload", broken)
        addon._signature = ()
        watcher = asyncio.get_running_loop().create_task(addon._watch())
        try:
            while len(calls) < 2:
                await asyncio.sleep(0.02)
        finally:
            watcher.cancel()
        assert "reload_failed" in caplog.text


def test_logs_follow_the_profile_and_refuse_a_second_writer(tmp_path):
    path = data_dir(tmp_path)
    root = logging.getLogger()
    addon = DevtestAddon()
    with taddons.context(addon) as tctx:
        tctx.configure(addon, devtest_profile=str(path))
        assert addon.requests is not None
        assert addon.requests.path == tmp_path.resolve() / "logs" / "p" / "requests.log"

        def ours() -> list[logging.Handler]:
            return [h for h in root.handlers if isinstance(h, logging.handlers.RotatingFileHandler)]

        assert ours() == [addon._process_log]
        other = tmp_path / "elsewhere"
        tctx.configure(addon, devtest_log_dir=str(other))
        assert addon.requests.path == other / "requests.log" and ours() == [addon._process_log]
        assert (tmp_path / "logs" / "p" / "requests.log").exists()

        second = DevtestAddon()
        with taddons.context(second) as tctx2:
            with pytest.raises(exceptions.OptionsError, match="another devtest process"):
                tctx2.configure(second, devtest_profile=str(path), devtest_log_dir=str(other))
        addon.done()
        assert addon.requests is None and ours() == []


async def test_running_and_done_are_synchronous_for_script_reloads(tmp_path):
    # mitmproxy calls these hooks synchronously when fault.py is reloaded or removed.
    sockets = Path(tempfile.mkdtemp(prefix="dta", dir="/tmp"))
    try:
        addon = DevtestAddon()
        with taddons.context(addon) as tctx:
            control = sockets / "p.sock"
            tctx.configure(
                addon,
                devtest_profile=str(data_dir(tmp_path)),
                devtest_control_socket=str(control),
                devtest_reload_ms=0,
            )
            assert not asyncio.iscoroutine(addon.running())
            assert control.exists()
            await asyncio.sleep(0.05)
            assert not asyncio.iscoroutine(addon.done())
            assert not control.exists() and addon.requests is None
            again = DevtestAddon()  # a reloaded script starts cleanly in the same process
            again.configure({"devtest_profile"})
            assert again.requests is not None
            again.done()
    finally:
        shutil.rmtree(sockets, ignore_errors=True)
