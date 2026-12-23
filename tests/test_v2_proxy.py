"""The add-on under a real mitmdump subprocess, observed with raw sockets (spec §6, §10, §11.1)."""

from __future__ import annotations

import asyncio
import datetime
import errno
import gzip
import ipaddress
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

import aiohttp
import pytest
from aiohttp import web
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

ROOT = Path(__file__).resolve().parent.parent
ADDON = ROOT / "addons" / "fault.py"
JSON_DOC = {"id": 7, "name": "devtest", "items": [1, 2], "nested": {"flag": True}}


def pool_port() -> int:
    """A free port in the proxy pool (profiles only accept 18000-18099)."""
    ports = list(range(18000, 18100))
    start = os.getpid() % len(ports)
    for port in ports[start:] + ports[:start]:
        if port in _used:
            continue
        with socket.socket() as sock:
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
        _used.add(port)
        return port
    raise RuntimeError("no free port in 18000-18099")


_used: set[int] = set()


# ---------------------------------------------------------------- upstream


@dataclass
class Upstream:
    url: str
    calls: list[str] = field(default_factory=list)
    tls_url: str = ""


def _cert(tmp: Path) -> ssl.SSLContext:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    crt, pem = tmp / "up.crt", tmp / "up.key"
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    pem.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(crt, pem)
    # mitmproxy offers the client what the upstream accepts; with HTTP/2 left on it would
    # offer h2 here and this HTTP/1.1-only server would pick it.
    context.set_alpn_protocols(["h2", "http/1.1"])
    return context


@pytest.fixture
async def upstream(tmp_path):
    record = Upstream("")

    async def handler(request: web.Request) -> web.StreamResponse:
        record.calls.append(request.path)
        if request.path == "/json":
            body = json.dumps(JSON_DOC).encode()
            headers = {"Content-Type": "application/json"}
            if request.query.get("gzip"):
                body = gzip.compress(body)
                headers["Content-Encoding"] = "gzip"
            return web.Response(body=body, headers=headers)
        if request.path == "/bytes":
            n = int(request.query.get("n", "4000"))
            return web.Response(body=(b"0123456789" * (n // 10 + 1))[:n])
        if request.path == "/ok":
            return web.Response(text="all ok")
        if request.path == "/cookie":
            return web.Response(text="c", headers={"Set-Cookie": "session=0123456789abcdefghij"})
        if request.path == "/missing":
            return web.Response(status=404, text="nope")
        payload = {"path": request.path_qs, "headers": dict(request.headers)}
        return web.json_response(payload, headers={"X-Upstream": "yes", "X-Drop": "1"})

    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    record.url = f"http://127.0.0.1:{runner.addresses[0][1]}"
    tls = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=_cert(tmp_path))
    await tls.start()
    record.tls_url = f"https://127.0.0.1:{runner.addresses[1][1]}"
    try:
        yield record
    finally:
        await runner.cleanup()


# ---------------------------------------------------------------- mitmdump


@dataclass
class Proxy:
    data: Path
    reverse: int
    forward: int
    log: Path
    confdir: Path
    process: asyncio.subprocess.Process
    control: Path

    @property
    def logs(self) -> Path:
        return self.data / "logs" / "p"

    def requests(self) -> list[dict]:
        path = self.logs / "requests.log"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    async def wait_for_requests(self, count: int, wait: float = 5.0) -> list[dict]:
        deadline = time.monotonic() + wait
        while len(lines := self.requests()) < count and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        return lines

    async def call(self, method: str, path: str, **kwargs) -> tuple[int, dict]:
        connector = aiohttp.UnixConnector(path=str(self.control))
        async with aiohttp.ClientSession(connector=connector) as client:
            async with client.request(method, "http://devtest" + path, **kwargs) as response:
                return response.status, await response.json()

    def write_rules(self, text: str) -> None:
        target = self.data / "rules" / "main.yaml"
        tmp = target.with_suffix(".tmp")
        tmp.write_text("version: 2\n" + text)
        os.replace(tmp, target)

    def log_text(self) -> str:
        return self.log.read_text(errors="replace")


def mitmdump_command(*args: str) -> list[str]:
    return [sys.executable, "-c", "from mitmproxy.tools.main import mitmdump; mitmdump()", *args]


@asynccontextmanager
async def running(tmp: Path, upstream: Upstream, rules: str = "rules: []\n", *, tls=False):
    data = tmp / "data"
    for sub in ("rules", "profiles", "snippets"):
        (data / sub).mkdir(parents=True, exist_ok=True)
    reverse, forward = pool_port(), pool_port()
    origin = upstream.tls_url if tls else upstream.url
    (data / "profiles" / "p.yaml").write_text(
        f"name: p\nmodes:\n  - reverse: {origin}\n    port: {reverse}\n"
        f"  - forward: {{}}\n    port: {forward}\nrulesets: [main]\n"
    )
    (data / "rules" / "main.yaml").write_text("version: 2\n" + rules)
    log = tmp / "mitmdump.out"  # stdout and stderr; the add-on's own log is under data/logs
    confdir = tmp / "conf"
    # Unix socket paths are limited to 107 bytes, longer than some pytest tmp paths.
    sockets = Path(tempfile.mkdtemp(prefix="dtp", dir="/tmp"))
    control = sockets / "p.sock"
    with log.open("wb") as out:
        process = await asyncio.create_subprocess_exec(
            *mitmdump_command(
                "-s", str(ADDON),
                "--set", f"devtest_profile={data / 'profiles' / 'p.yaml'}",
                "--set", "devtest_reload_ms=100",
                "--mode", f"reverse:{origin}@{reverse}",
                "--mode", f"regular@{forward}",
                "--set", "listen_host=127.0.0.1",
                "--set", f"confdir={confdir}",
                "--set", "ssl_insecure=true",
                "--set", f"devtest_control_socket={control}",
            ),
            stdout=out,
            stderr=out,
        )  # fmt: skip
    proxy = Proxy(data, reverse, forward, log, confdir, process, control)
    try:
        deadline = time.monotonic() + 30
        while True:
            if process.returncode is not None:
                raise AssertionError("mitmdump exited:\n" + proxy.log_text())
            try:
                for port in (reverse, forward):
                    socket.create_connection(("127.0.0.1", port), 0.2).close()
                await asyncio.sleep(0.3)  # startup errors stop mitmdump just after it listens
                if process.returncode is None:
                    break
            except OSError:
                if time.monotonic() > deadline:
                    raise AssertionError("mitmdump did not start:\n" + proxy.log_text()) from None
                await asyncio.sleep(0.1)
        try:
            yield proxy
        except BaseException:
            print("---- mitmdump output ----\n" + proxy.log_text())
            process_log = proxy.logs / "mitmdump.log"
            if process_log.exists():
                print("---- mitmdump.log ----\n" + process_log.read_text(errors="replace"))
            raise
    finally:
        if process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 10)
            except TimeoutError:
                process.kill()
                await process.wait()
        shutil.rmtree(sockets, ignore_errors=True)


# ---------------------------------------------------------------- client


@dataclass
class Result:
    status: int | None = None
    headers: dict[str, str] = field(default_factory=dict)
    body: bytes = b""
    error: int | None = None  # errno
    eof: bool = False  # the connection ended before the declared body
    stalled: bool = False  # declared body never finished arriving, connection still open
    first_byte: float = 0.0
    elapsed: float = 0.0
    body_span: float = 0.0  # from the first to the last body chunk
    alpn: str | None = None
    reader: asyncio.StreamReader | None = None
    writer: asyncio.StreamWriter | None = None

    def json(self):
        return json.loads(self.body)


def raw(method: str, target: str, host: str = "service", headers=(), body: bytes = b"") -> bytes:
    lines = [f"{method} {target} HTTP/1.1", f"Host: {host}"]
    lines.extend(f"{k}: {v}" for k, v in headers)
    if body:
        lines.append(f"Content-Length: {len(body)}")
    return ("\r\n".join(lines) + "\r\n\r\n").encode() + body


async def read_response(
    reader: asyncio.StreamReader, wait: float, *, bodyless: bool = False
) -> Result:
    result = Result()
    started = time.monotonic()
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), wait)
    except (ConnectionError, OSError) as exc:
        result.error = exc.errno
        return result
    except asyncio.IncompleteReadError:
        result.eof = True
        result.elapsed = time.monotonic() - started
        return result
    result.first_byte = time.monotonic() - started
    lines = head.decode("latin-1").split("\r\n")
    result.status = int(lines[0].split(" ")[1])
    for line in lines[1:]:
        if ":" in line:
            name, value = line.split(":", 1)
            result.headers[name.strip().lower()] = value.strip()
    length = 0 if bodyless else int(result.headers.get("content-length", "0"))
    body = bytearray()
    body_started = None
    try:
        while len(body) < length:
            chunk = await asyncio.wait_for(reader.read(65536), wait)
            if not chunk:
                result.eof = True
                break
            now = time.monotonic()
            body_started = body_started or now
            result.body_span = now - body_started
            body += chunk
    except TimeoutError:
        result.stalled = True
    except (ConnectionError, OSError) as exc:
        result.error = exc.errno
    result.body = bytes(body)
    result.elapsed = time.monotonic() - started
    return result


async def send(
    port: int,
    data: bytes,
    *,
    wait: float = 10.0,
    connect: str | None = None,
    cafile=None,
    alpn: list[str] | None = None,
    bodyless: bool = False,
) -> Result:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    negotiated = None
    if connect:
        writer.write(f"CONNECT {connect} HTTP/1.1\r\nHost: {connect}\r\n\r\n".encode())
        await reader.readuntil(b"\r\n\r\n")
        context = ssl.create_default_context(cafile=str(cafile))
        if alpn:
            context.set_alpn_protocols(alpn)
        await writer.start_tls(context, server_hostname="127.0.0.1")
        negotiated = writer.get_extra_info("ssl_object").selected_alpn_protocol()
    writer.write(data)
    result = await read_response(reader, wait, bodyless=bodyless)
    result.reader, result.writer, result.alpn = reader, writer, negotiated
    return result


async def get(proxy: Proxy, path: str, **kwargs) -> Result:
    headers = kwargs.pop("headers", ())
    result = await send(proxy.reverse, raw("GET", path, headers=headers), **kwargs)
    if result.writer is not None:
        result.writer.close()
    return result


def rule(rule_id: str, sequence: str, extra: str = "") -> str:
    return f"  - id: {rule_id}\n{extra}    sequence: {sequence}\n"


ALWAYS = "    after_sequence: repeat_last\n"


# ---------------------------------------------------------------- tests


async def test_passthrough_in_reverse_and_forward_modes(tmp_path, upstream):
    async with running(tmp_path, upstream) as proxy:
        reverse = await get(proxy, "/echo?x=1")
        assert reverse.status == 200 and reverse.json()["path"] == "/echo?x=1"
        host = upstream.url.removeprefix("http://")
        forward = await send(proxy.forward, raw("GET", f"{upstream.url}/echo", host=host))
        assert forward.status == 200 and forward.json()["path"] == "/echo"
        assert upstream.calls == ["/echo", "/echo"]


async def test_rules_tell_listeners_apart_and_run_a_sequence(tmp_path, upstream):
    rules = "rules:\n" + rule(
        "seq",
        "[{action: respond, status: 503, repeat: 2}, {action: passthrough}]",
        "    match: {listener: [__PORT__], path: /echo}\n",
    )
    async with running(tmp_path, upstream, "rules: []\n") as proxy:
        proxy.write_rules(rules.replace("__PORT__", str(proxy.reverse)))
        await asyncio.sleep(0.5)
        host = upstream.url.removeprefix("http://")
        forward = await send(proxy.forward, raw("GET", f"{upstream.url}/echo", host=host))
        assert forward.status == 200
        assert [(await get(proxy, "/echo")).status for _ in range(3)] == [503, 503, 200]
        assert upstream.calls == ["/echo", "/echo"]


async def test_respond_redirect_and_header_changes(tmp_path, upstream):
    rules = (
        "rules:\n"
        + rule(
            "fake",
            "[{action: respond, status: 418, json_body: {error: teapot}, "
            "headers: {Retry-After: '5'}}]",
            "    match: {path: /fake}\n" + ALWAYS,
        )
        + rule(
            "moved",
            "[{action: redirect, status: 307, location: /echo}]",
            "    match: {path: /moved}\n" + ALWAYS,
        )
        + rule("loop", "[{action: redirect, loop: true}]", "    match: {path: /loop}\n" + ALWAYS)
        + rule(
            "shape",
            "[{actions: [{action: delay_before, seconds: 0.3}, "
            "{action: set_header, target: request, name: X-Injected, value: yes}, "
            "{action: set_header, name: X-Fault, value: on}, "
            "{action: remove_header, name: X-Drop}]}]",
            "    match: {path: /echo}\n" + ALWAYS,
        )
    )
    async with running(tmp_path, upstream, rules) as proxy:
        fake = await get(proxy, "/fake")
        assert fake.status == 418 and fake.json() == {"error": "teapot"}
        assert fake.headers["content-type"] == "application/json"
        assert fake.headers["retry-after"] == "5"
        moved = await get(proxy, "/moved")
        assert moved.status == 307 and moved.headers["location"] == "/echo"
        loop = await get(proxy, "/loop?a=1")
        assert loop.status == 302 and loop.headers["location"] == "/loop?a=1"
        shaped = await get(proxy, "/echo")
        assert shaped.first_byte >= 0.3
        assert shaped.json()["headers"]["X-Injected"] == "yes"
        assert shaped.headers["x-fault"] == "on" and "x-drop" not in shaped.headers
        assert upstream.calls == ["/echo"]


async def test_timeout_and_disconnect(tmp_path, upstream):
    rules = (
        "rules:\n"
        + rule("hang", "[{action: timeout, seconds: 0.5}]", "    match: {path: /hang}\n" + ALWAYS)
        + rule("rst", "[{action: disconnect}]", "    match: {path: /rst}\n" + ALWAYS)
        + rule(
            "close", "[{action: disconnect, mode: close}]", "    match: {path: /close}\n" + ALWAYS
        )
        + rule(
            "rst-late",
            "[{action: disconnect}]",
            "    phase: response\n    match: {path: /ok}\n" + ALWAYS,
        )
    )
    async with running(tmp_path, upstream, rules) as proxy:
        hang = await get(proxy, "/hang")
        assert hang.eof and hang.status is None and 0.5 <= hang.elapsed < 5
        assert (await get(proxy, "/rst")).error == errno.ECONNRESET
        closed = await get(proxy, "/close")
        assert closed.eof and closed.error is None
        assert upstream.calls == []
        assert (await get(proxy, "/ok")).error == errno.ECONNRESET
        assert upstream.calls == ["/ok"]


async def test_response_phase_replaces_a_real_response(tmp_path, upstream):
    rules = "rules:\n" + rule(
        "swap",
        "[{action: respond, status: 500, json_body: {error: injected}}]",
        "    phase: response\n"
        "    match: {response: {status: [2xx], body: {contains: ok}}}\n" + ALWAYS,
    )
    async with running(tmp_path, upstream, rules) as proxy:
        swapped = await get(proxy, "/ok")
        assert swapped.status == 500 and swapped.json() == {"error": "injected"}
        assert (await get(proxy, "/missing")).status == 404
        assert upstream.calls == ["/ok", "/missing"]


async def test_body_changes(tmp_path, upstream):
    rules = (
        "rules:\n"
        + rule(
            "patch",
            "[{action: patch_json, remove: [$.name], set: {'$.items[0]': 9}, "
            "retype: {$.id: string}}]",
            "    match: {path: /json}\n" + ALWAYS,
        )
        + rule(
            "broken",
            "[{action: malform, kind: invalid_json}, {action: malform, kind: empty}, "
            "{action: malform, kind: wrong_content_type}]",
            "    match: {path: /echo}\n",
        )
    )
    async with running(tmp_path, upstream, rules) as proxy:
        expected = {"id": "7", "items": [9, 2], "nested": {"flag": True}}
        assert (await get(proxy, "/json")).json() == expected
        zipped = await get(proxy, "/json?gzip=1", headers=[("Accept-Encoding", "gzip")])
        assert zipped.headers["content-encoding"] == "gzip"
        assert json.loads(gzip.decompress(zipped.body)) == expected
        invalid = await get(proxy, "/echo")
        with pytest.raises(ValueError):
            invalid.json()
        empty = await get(proxy, "/echo")
        assert empty.status == 200 and empty.body == b""
        html = await get(proxy, "/echo")
        assert html.headers["content-type"] == "text/html; charset=utf-8"
        assert html.json()["path"] == "/echo"


async def test_truncate_modes(tmp_path, upstream):
    rules = (
        "rules:\n"
        + rule(
            "cut",
            "[{action: truncate, after_percent: 50}]",
            "    match: {path: /bytes, query: {mode: close}}\n" + ALWAYS,
        )
        + rule(
            "lie",
            "[{action: truncate, after_bytes: 1000, mode: length_mismatch}]",
            "    match: {path: /bytes, query: {mode: lie}}\n" + ALWAYS,
        )
    )
    async with running(tmp_path, upstream, rules) as proxy:
        cut = await get(proxy, "/bytes?n=4000&mode=close")
        assert cut.headers["content-length"] == "4000" and len(cut.body) == 2000 and cut.eof
        lie = await get(proxy, "/bytes?n=4000&mode=lie", wait=1.5)
        assert lie.headers["content-length"] == "4000" and len(lie.body) == 1000 and lie.stalled


async def test_slow_body_paces_one_response_only(tmp_path, upstream):
    rules = "rules:\n" + rule(
        "slow",
        "[{action: slow_body, bytes_per_second: 4000, first_byte_delay: 0.3}]",
        "    match: {path: /bytes, query: {slow: '1'}}\n" + ALWAYS,
    )
    async with running(tmp_path, upstream, rules) as proxy:
        slow = await send(proxy.reverse, raw("GET", "/bytes?n=4000&slow=1"))
        assert slow.first_byte >= 0.3 and slow.body_span >= 0.6
        assert slow.body == (b"0123456789" * 400)
        assert slow.writer is not None and slow.reader is not None
        slow.writer.write(raw("GET", "/bytes?n=4000"))
        fast = await read_response(slow.reader, 10)
        slow.writer.close()
        assert fast.status == 200 and len(fast.body) == 4000 and fast.elapsed < 0.5


async def test_https_through_the_forward_proxy(tmp_path, upstream):
    rules = (
        "rules:\n"
        + rule(
            "slow",
            "[{action: slow_body, bytes_per_second: 4000}]",
            "    match: {path: /bytes}\n" + ALWAYS,
        )
        + rule("rst", "[{action: disconnect}]", "    match: {path: /rst}\n" + ALWAYS)
    )
    async with running(tmp_path, upstream, rules) as proxy:
        target = upstream.tls_url.removeprefix("https://")
        cafile = proxy.confdir / "mitmproxy-ca-cert.pem"
        slow = await send(
            proxy.forward,
            raw("GET", "/bytes?n=4000", host=target),
            connect=target,
            cafile=cafile,
            alpn=["h2", "http/1.1"],
        )
        assert slow.alpn == "http/1.1"  # HTTP/2 is turned off even when the client offers it
        # Pacing happens below TLS, so the body arrives as one record once it is all paced.
        assert slow.body == (b"0123456789" * 400) and slow.elapsed >= 0.8
        reset = await send(
            proxy.forward, raw("GET", "/rst", host=target), connect=target, cafile=cafile
        )
        assert reset.error == errno.ECONNRESET


async def test_hot_reload_swaps_valid_plans_and_keeps_the_last_good_one(tmp_path, upstream):
    first = "rules:\n" + rule("r", "[{action: respond, status: 501}]", ALWAYS)
    async with running(tmp_path, upstream, first) as proxy:
        assert (await get(proxy, "/echo")).status == 501
        proxy.write_rules("rules:\n" + rule("r", "[{action: respond, status: 502}]", ALWAYS))
        await asyncio.sleep(0.6)
        assert (await get(proxy, "/echo")).status == 502
        proxy.write_rules("rules:\n  - id: r\n    sequence: [{action: nope}]\n")
        await asyncio.sleep(0.6)
        assert (await get(proxy, "/echo")).status == 502
        assert "plan_rejected" in proxy.log_text()


async def test_hot_reload_under_concurrent_requests(tmp_path, upstream):
    # The request header goes to the upstream and comes back in its echo; the response
    # header is added after the upstream answers. Equal values mean one plan per request.
    def version(n: int) -> str:
        return (
            "rules:\n"
            + rule(
                "req",
                f"[{{action: set_header, target: request, name: X-Req, value: v{n}}}]",
                ALWAYS,
            )
            + rule(
                "res",
                f"[{{action: set_header, name: X-Res, value: v{n}}}]",
                "    phase: response\n" + ALWAYS,
            )
        )

    async with running(tmp_path, upstream, version(0)) as proxy:
        stop = asyncio.Event()

        async def flip() -> None:
            n = 0
            while not stop.is_set():
                n += 1
                proxy.write_rules(version(n))
                await asyncio.sleep(0.03)

        flipper = asyncio.create_task(flip())
        limit = asyncio.Semaphore(10)

        async def one() -> Result:
            async with limit:
                return await get(proxy, "/echo")

        results: list[Result] = []
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            results += await asyncio.gather(*(one() for _ in range(40)))
            if len(results) >= 120 and len({r.headers["x-res"] for r in results}) >= 3:
                break
        stop.set()
        await flipper
        assert all(r.status == 200 for r in results)
        assert all(r.json()["headers"]["X-Req"] == r.headers["x-res"] for r in results)
        assert len({r.headers["x-res"] for r in results}) >= 3


async def test_slow_body_with_connection_close_and_a_client_that_leaves(tmp_path, upstream):
    rules = "rules:\n" + rule(
        "slow",
        "[{action: slow_body, bytes_per_second: 2000}]",
        "    match: {path: /bytes}\n" + ALWAYS,
    )
    async with running(tmp_path, upstream, rules) as proxy:
        closing = await send(
            proxy.reverse, raw("GET", "/bytes?n=2000", headers=[("Connection", "close")])
        )
        assert len(closing.body) == 2000 and closing.body_span >= 0.5
        assert closing.reader is not None and closing.writer is not None
        assert await asyncio.wait_for(closing.reader.read(), 5) == b""  # closed after the body
        closing.writer.close()

        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.reverse)
        writer.write(raw("GET", "/bytes?n=20000"))
        await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
        writer.transport.abort()  # leaves while the body is still being paced
        await asyncio.sleep(0.5)
        after = await get(proxy, "/ok")
        assert after.status == 200 and after.body == b"all ok"
        assert "Traceback" not in proxy.log_text()


async def test_respond_with_body_changes_and_pacing(tmp_path, upstream):
    rules = (
        "rules:\n"
        + rule(
            "mock",
            "[{actions: [{action: respond, status: 200, json_body: {a: 1, b: 2}},"
            " {action: patch_json, set: {'$.a': 9}},"
            " {action: slow_body, bytes_per_second: 1000, first_byte_delay: 0.3}]}]",
            "    match: {path: /mock}\n" + ALWAYS,
        )
        + rule(
            "head",
            "[{action: respond, status: 200, body: hello}]",
            "    match: {path: /head}\n" + ALWAYS,
        )
        + rule("late", "[{action: delay_after, seconds: 0.4}]", "    match: {path: /ok}\n" + ALWAYS)
    )
    async with running(tmp_path, upstream, rules) as proxy:
        mock = await get(proxy, "/mock")
        assert mock.json() == {"a": 9, "b": 2} and mock.first_byte >= 0.3
        assert upstream.calls.count("/mock") == 0

        head = await send(proxy.reverse, raw("HEAD", "/head"), bodyless=True)
        assert head.status == 200 and head.headers["content-length"] == "5"
        assert head.reader is not None and head.writer is not None
        head.writer.write(raw("GET", "/head"))  # same connection: framing still intact
        follow = await read_response(head.reader, 5)
        head.writer.close()
        assert follow.status == 200 and follow.body == b"hello"

        late = await get(proxy, "/ok")
        assert late.body == b"all ok" and late.first_byte >= 0.4


async def test_an_invalid_profile_stops_mitmdump_at_startup(tmp_path):
    data = tmp_path / "data"
    (data / "profiles").mkdir(parents=True)
    (data / "profiles" / "p.yaml").write_text("name: p\nmodes: []\n")
    process = await asyncio.create_subprocess_exec(
        *mitmdump_command(
            "-s", str(ADDON),
            "--set", f"devtest_profile={data / 'profiles' / 'p.yaml'}",
            "--set", f"confdir={tmp_path / 'conf'}",
            "--mode", f"regular@{pool_port()}",
            "--set", "listen_host=127.0.0.1",
        ),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )  # fmt: skip
    output, _ = await asyncio.wait_for(process.communicate(), 60)
    assert process.returncode == 1
    assert b"devtest profile is invalid" in output and b"modes" in output


async def test_a_client_that_gives_up_first_is_logged_at_once(tmp_path, upstream):
    rules = (
        "rules:\n"
        + rule("hang", "[{action: timeout, seconds: 20}]", "    match: {path: /hang}\n")
        + rule("wait", "[{action: delay_before, seconds: 20}]", "    match: {path: /wait}\n")
        + rule("late", "[{action: delay_after, seconds: 20}]", "    match: {path: /ok}\n")
    )
    async with running(tmp_path, upstream, rules) as proxy:

        async def give_up(path: str) -> None:
            _, writer = await asyncio.open_connection("127.0.0.1", proxy.reverse)
            writer.write(raw("GET", path))
            await asyncio.sleep(0.4)
            writer.close()

        for path in ("/hang", "/wait", "/ok"):
            await give_up(path)
        assert (await get(proxy, "/hang")).status == 200  # the retry
        # A retry sent at once may be logged first: the add-on notices a client that left on
        # its next poll. Readers order entries by when each request started.
        lines = sorted(await proxy.wait_for_requests(4), key=lambda line: line["ts"])
        assert [line["url"].rsplit("/", 1)[-1] for line in lines] == ["hang", "wait", "ok", "hang"]
        hang, wait, late, retry = lines
        assert (hang["outcome"], hang["client_left"]) == ("timeout", True)
        assert (wait["outcome"], wait["client_left"]) == ("client_closed", True)
        assert (late["outcome"], late["client_left"]) == ("client_closed", True)
        assert retry["outcome"] == "response" and "client_left" not in retry
        assert all(line["duration_ms"] < 3000 for line in lines[:3])  # not the full 20 s
        assert upstream.calls == ["/ok", "/hang"]  # nothing is sent for a client that left
        await asyncio.sleep(0.3)
        assert len(proxy.requests()) == 4, "a line was written twice"
        assert "Traceback" not in proxy.log_text()


async def test_responses_no_rule_can_change_are_passed_on_as_they_arrive(tmp_path):
    release = asyncio.Event()

    async def events(request: web.Request) -> web.StreamResponse:
        response = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await response.prepare(request)
        await response.write("data: 一\n\n".encode())
        await release.wait()
        await response.write(b"data: 2\n\n")
        return response

    app = web.Application()
    app.router.add_get("/{tail:.*}", events)
    runner = web.AppRunner(app, shutdown_timeout=0.1)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", 0).start()
    upstream = Upstream(f"http://127.0.0.1:{runner.addresses[0][1]}")
    rules = (
        "rules:\n"
        + rule("cut", "[{action: malform, kind: empty}]", "    match: {path: /cut}\n" + ALWAYS)
        + rule(
            "after",
            "[{action: respond, status: 500}]",
            "    phase: response\n    match: {path: /after, response: {body: {contains: '2'}}}\n"
            + ALWAYS,
        )
    )
    try:
        async with running(tmp_path, upstream, rules) as proxy:
            url = f"http://127.0.0.1:{proxy.reverse}"
            async with aiohttp.ClientSession() as client:
                async with client.get(url + "/events") as response:
                    first = await asyncio.wait_for(response.content.readuntil(b"\n\n"), 5)
                    assert first == "data: 一\n\n".encode()
                    assert proxy.requests() == []  # logged when it ends
                    release.set()
                    assert await response.content.read() == b"data: 2\n\n"
                release.clear()
                # A client that leaves an endless stream has not run into an error.
                left = await client.get(url + "/left")
                await asyncio.wait_for(left.content.readuntil(b"\n\n"), 5)
                left.close()
                await proxy.wait_for_requests(2)
                release.set()
                # Rules that change the response, or have to read it first, still get it whole.
                async with client.get(url + "/cut") as response:
                    assert await response.read() == b""
                async with client.get(url + "/after") as response:
                    assert response.status == 500
            streamed, gone, cut, after = await proxy.wait_for_requests(4)
            assert (streamed["outcome"], streamed["status"]) == ("response", 200)
            assert (
                streamed["resp_body"] == "data: 一\n\ndata: 2\n\n" and streamed["resp_bytes"] == 20
            )
            assert streamed["skipped"] == [] and streamed["upstream_status"] == 200
            assert (gone["outcome"], gone["resp_body"]) == ("client_closed", "data: 一\n\n")
            assert cut["actions"] == ["malform"] and cut["resp_bytes"] == 0
            assert after["rule"] == "after" and after["upstream_status"] == 200
            assert "Traceback" not in proxy.log_text()
    finally:
        release.set()
        await runner.cleanup()


async def test_a_path_that_is_not_utf8_is_logged(tmp_path, upstream):
    rules = "rules:\n" + rule("any", "[{action: respond, status: 200}]", ALWAYS)
    async with running(tmp_path, upstream, rules) as proxy:
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.reverse)
        writer.write(b"GET /caf\xe9 HTTP/1.1\r\nHost: a\r\n\r\n")
        assert (await read_response(reader, 10)).status == 200
        writer.close()
        (line,) = await proxy.wait_for_requests(1)
        assert line["url"].endswith("/caf%E9") and line["status"] == 200


@pytest.mark.parametrize("tls", [False, True])
async def test_slow_body_leaves_the_response_head_alone(tmp_path, upstream, tls):
    rules = "rules:\n" + rule(
        "slow",
        "[{actions: [{action: set_header, name: X-Pad, value: '"
        + "p" * 2000
        + "'}, {action: slow_body, bytes_per_second: 400}]}]",
        "    match: {path: /bytes}\n" + ALWAYS,
    )
    async with running(tmp_path, upstream, rules) as proxy:
        if tls:
            origin = upstream.tls_url.removeprefix("https://")
            slow = await send(
                proxy.forward,
                raw("GET", "/bytes?n=200", host=origin),
                connect=origin,
                cafile=proxy.confdir / "mitmproxy-ca-cert.pem",
            )
        else:
            slow = await send(proxy.reverse, raw("GET", "/bytes?n=200"))
        assert slow.writer is not None
        slow.writer.close()
        assert len(slow.headers["x-pad"]) == 2000 and slow.first_byte < 0.5  # 5 s at that rate
        assert len(slow.body) == 200 and 0.4 <= slow.elapsed < 2


async def test_request_log_and_control_socket(tmp_path, upstream):
    rules = (
        "rules:\n"
        + rule("fail", "[{action: respond, status: 503}]", "    match: {path: /fail}\n" + ALWAYS)
        + rule("hang", "[{action: timeout, seconds: 0.3}]", "    match: {path: /hang}\n" + ALWAYS)
        + rule("rst", "[{action: disconnect}]", "    match: {path: /rst}\n" + ALWAYS)
        + rule(
            "late",
            "[{action: disconnect}]",
            "    phase: response\n    match: {path: /missing}\n" + ALWAYS,
        )
        + rule(
            "cut",
            "[{action: truncate, after_bytes: 100}]",
            "    match: {path: /bytes, query: {cut: '1'}}\n" + ALWAYS,
        )
        + rule(
            "slow",
            "[{action: slow_body, bytes_per_second: 4000}]",
            "    match: {path: /bytes, query: {slow: '1'}}\n" + ALWAYS,
        )
    )
    async with running(tmp_path, upstream, rules) as proxy:
        token = ("Authorization", "Bearer abcdefghijklmnopqrstuvwxyz")
        assert (await get(proxy, "/echo?q=1", headers=[token])).status == 200
        posted = await send(proxy.reverse, raw("POST", "/fail", body=b"hello"))
        assert posted.status == 503 and posted.writer is not None
        posted.writer.close()
        await get(proxy, "/hang")
        await get(proxy, "/rst")
        await get(proxy, "/missing")
        await get(proxy, "/bytes?n=4000&cut=1")
        await get(proxy, "/bytes?n=4000&slow=1")
        await get(proxy, "/cookie")
        reader, writer = await asyncio.open_connection("127.0.0.1", proxy.reverse)
        writer.write(raw("GET", "/bytes?n=20000&slow=1&left=1"))
        await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
        writer.transport.abort()  # leaves while the body is still being paced
        dead = pool_port()  # nothing listens there
        down = await send(proxy.forward, raw("GET", f"http://127.0.0.1:{dead}/down"))
        assert down.status == 502 and down.writer is not None
        down.writer.close()
        await asyncio.sleep(0.5)
        await get(proxy, "/ok")  # last: every earlier line is written by now
        lines = await proxy.wait_for_requests(11)
        await asyncio.sleep(0.3)
        assert proxy.requests() == lines, "a line was written twice"
        assert len(lines) == 11 and len({line["id"] for line in lines}) == 11

        def name(line):
            path, _, query = line["url"].partition("?")
            return path.rsplit("/", 1)[-1] + ("?" + query if path.endswith("/bytes") else "")

        by = {name(line): line for line in lines}
        echo = by["echo"]
        assert echo["status"] == 200 and echo["outcome"] == "response" and echo["rule"] is None
        assert echo["upstream_called"] and echo["upstream_status"] == 200
        assert ["Authorization", "Bearer…"] in echo["req_headers"]
        assert ["Set-Cookie", "sessio…"] in by["cookie"]["resp_headers"]
        assert "abcdefghij" not in json.dumps([x.get("req_headers") for x in lines])
        assert "abcdefghij" not in json.dumps([x.get("resp_headers") for x in lines])
        assert echo["resp_body"].startswith('{"path"') and echo["profile"] == "p"
        assert echo["mode"].startswith("reverse:") and echo["ts"].endswith("Z")
        assert echo["client"].startswith("127.0.0.1:")

        fail = by["fail"]
        assert (fail["status"], fail["rule"], fail["step"], fail["actions"]) == (
            503,
            "fail",
            0,
            ["respond"],
        )
        assert not fail["upstream_called"] and fail["req_body"] == "hello"
        assert fail["hits"][0]["count"] == 1 and fail["hits"][0]["outcome"] == "triggered"

        assert (by["hang"]["outcome"], by["hang"]["status"]) == ("timeout", None)
        assert by["rst"]["outcome"] == "reset"
        late = by["missing"]
        assert (late["outcome"], late["status"], late["upstream_status"]) == ("reset", None, 404)
        cut = by["bytes?n=4000&cut=1"]
        assert cut["outcome"] == "response" and cut["resp_bytes"] == 100
        slow = by["bytes?n=4000&slow=1"]
        assert slow["outcome"] == "response" and slow["duration_ms"] >= 800  # after pacing
        assert by["bytes?n=20000&slow=1&left=1"]["outcome"] == "client_closed"
        assert by["down"]["outcome"] == "error" and by["down"]["error"]
        assert by["down"]["mode"].startswith("regular")

        status, health = await proxy.call("GET", "/health")
        assert status == 200 and health["ok"] and health["profile"] == "p"
        status, state = await proxy.call("GET", "/state")
        counters = {row["rule"]: row for row in state["counters"]}
        assert counters["fail"]["count"] == 1 and state["counters_total"] == len(counters)
        assert counters["fail"]["next"]["actions"] == ["respond"]
        assert state["logs"]["requests"].endswith("requests.log")
        status, one = await proxy.call("GET", "/state?rule=slow&limit=1")
        assert [row["rule"] for row in one["counters"]] == ["slow"]
        logged = proxy.requests()
        status, removed = await proxy.call("POST", "/reset", json={"rule": "fail"})
        assert status == 200 and removed["removed"] == 1 and set(removed) == {"removed", "at"}
        # On the request log's clock and in its format: after every request logged before.
        assert logged and all(entry["ts"] <= removed["at"] for entry in logged)
        status, state = await proxy.call("GET", "/state")
        assert "fail" not in {row["rule"] for row in state["counters"]}

        proxy.write_rules("rules:\n  - id: r\n    sequence: [{action: nope}]\n")
        status, result = await proxy.call("POST", "/reload")
        assert status == 422 and result["error"]
        assert (await proxy.call("GET", "/state"))[1]["reload"]["error"]
        process_log = (proxy.logs / "mitmdump.log").read_text()
        assert "plan_loaded" in process_log and "plan_rejected" in process_log


# ---------------------------------------------------------------- devtest command / verify


def devtest(*args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "devtest", *map(str, args)],
        capture_output=True,
        text=True,
        timeout=60,
    )


async def test_command_line_runs_and_verify_reads_its_log(tmp_path: Path, upstream: Upstream):
    """The printed command starts a working proxy; verify accepts the log it writes."""
    data = tmp_path / "data"
    (data / "rules").mkdir(parents=True)
    (data / "profiles").mkdir()
    port = pool_port()
    (data / "profiles" / "p.yaml").write_text(
        f"name: p\nmodes:\n  - reverse: {upstream.url}\n    port: {port}\nrulesets: [main]\n"
    )
    (data / "rules" / "main.yaml").write_text(
        "version: 2\nrules:\n  - id: retry\n    match: {path: /ok}\n    scope: header:X-Run\n"
        "    sequence: [{action: respond, status: 503, repeat: 2}]\n"
    )
    printed = devtest("command", "--data", data, "p", "--json")
    assert printed.returncode == 0, printed.stderr
    argv = json.loads(printed.stdout)
    assert argv[0] == "mitmdump" and "listen_host=127.0.0.1" in argv
    out = tmp_path / "mitmdump.out"
    with out.open("wb") as stream:
        process = await asyncio.create_subprocess_exec(
            *mitmdump_command(*argv[1:]),
            stdout=stream,
            stderr=stream,
        )
    try:
        deadline = time.monotonic() + 30
        while True:
            assert process.returncode is None, out.read_text()
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                assert time.monotonic() < deadline, out.read_text()
                await asyncio.sleep(0.1)
        statuses = []
        async with aiohttp.ClientSession() as session:
            for _ in range(3):
                async with session.get(
                    f"http://127.0.0.1:{port}/ok", headers={"X-Run": "run-7"}
                ) as response:
                    statuses.append(response.status)
                    await response.read()
                await asyncio.sleep(0.05)
        assert statuses == [503, 503, 200]
        log = data / "logs" / "p" / "requests.log"
        deadline = time.monotonic() + 10
        while not log.exists() or len(log.read_text().splitlines()) < 3:
            assert time.monotonic() < deadline
            await asyncio.sleep(0.05)
        args = ["verify", "--data", data, "--profile", "p", "--rule", "retry"]
        ok = devtest(*args, "--scope", "header:run-7", "--statuses", "503,503,200")
        assert ok.returncode == 0, ok.stdout + ok.stderr
        # Log times have millisecond precision.
        assert json.loads(ok.stdout)["actual"]["intervals_seconds"][0] >= 0.049
        miss = devtest(*args, "--statuses", "503,200,200", "--min-interval", "10")
        assert miss.returncode == 1
        assert json.loads(miss.stdout)["failures"] == ["statuses", "min_interval"]
        assert (data / "mitmproxy").is_dir()  # the CA lives in the data folder
    finally:
        if process.returncode is None:
            process.terminate()
            await process.wait()
    # -q: requests are not printed; they are in the request log only.
    assert "/ok" not in out.read_text()
