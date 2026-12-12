"""Run the M0 spike against a real mitmdump subprocess and print a JSON report.

bash .agent/run.sh uv run python spikes/m0/run_spike.py
"""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import socket
import ssl
import sys
import tempfile
import time
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

HERE = Path(__file__).parent
TMP = Path(tempfile.mkdtemp(prefix="spike-"))
RULES = TMP / "rules.json"
CALLS: dict[str, int] = {}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def upstream_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, name: str):
    try:
        while True:
            head = await reader.readuntil(b"\r\n\r\n")
            line = head.split(b"\r\n", 1)[0].decode()
            path = line.split(" ")[1]
            CALLS[name] = CALLS.get(name, 0) + 1
            n = 4000
            if "n=" in path:
                n = int(path.split("n=")[1].split("&")[0])
            body = (b"0123456789" * (n // 10 + 1))[:n]
            writer.write(
                b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nX-Upstream: "
                + name.encode()
                + b"\r\nContent-Length: %d\r\n\r\n" % len(body)
                + body
            )
            await writer.drain()
    except (asyncio.IncompleteReadError, ConnectionError):
        pass
    finally:
        writer.close()


def make_cert() -> tuple[Path, Path]:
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
            x509.SubjectAlternativeName(
                [x509.IPAddress(__import__("ipaddress").ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    c, k = TMP / "up.crt", TMP / "up.key"
    c.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    k.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return c, k


async def read_response(reader: asyncio.StreamReader, timeout: float = 10.0) -> dict:
    t0 = time.monotonic()
    out: dict = {}
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {getattr(e, 'errno', '')} {e}"[:200]
        out["t_total"] = round(time.monotonic() - t0, 3)
        return out
    out["t_first"] = round(time.monotonic() - t0, 3)
    lines = head.decode().split("\r\n")
    out["status"] = lines[0]
    headers = {
        l.split(":", 1)[0].lower(): l.split(":", 1)[1].strip() for l in lines[1:] if ":" in l
    }
    out["headers"] = {
        k: v
        for k, v in headers.items()
        if k in ("content-length", "connection", "x-spike-version", "x-upstream")
    }
    cl = int(headers.get("content-length", "0"))
    body = b""
    try:
        while len(body) < cl:
            chunk = await asyncio.wait_for(reader.read(65536), timeout)
            if not chunk:
                out["eof_after"] = len(body)
                break
            body += chunk
    except TimeoutError:
        out["timeout_after"] = len(body)
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: errno={getattr(e, 'errno', '')}"
    out["body_len"] = len(body)
    out["body"] = body
    out["t_total"] = round(time.monotonic() - t0, 3)
    return out


def req(path: str, host: str, spike: str = "", extra: str = "") -> bytes:
    h = f"GET {path} HTTP/1.1\r\nHost: {host}\r\n"
    if spike:
        h += f"X-Spike: {spike}\r\n"
    return (h + extra + "\r\n").encode()


async def main() -> int:
    u1, u2, u3 = free_port(), free_port(), free_port()
    p1, p2, p3 = free_port(), free_port(), free_port()
    crt, key = make_cert()
    sctx = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    sctx.load_cert_chain(crt, key)
    servers = [
        await asyncio.start_server(lambda r, w: upstream_handler(r, w, "u1"), "127.0.0.1", u1),
        await asyncio.start_server(lambda r, w: upstream_handler(r, w, "u2"), "127.0.0.1", u2),
        await asyncio.start_server(
            lambda r, w: upstream_handler(r, w, "u3"), "127.0.0.1", u3, ssl=sctx
        ),
    ]
    confdir = TMP / "mitm"
    RULES.write_text(json.dumps({"version": 0}))
    log = open(TMP / "mitmdump.log", "w")
    proc = await asyncio.create_subprocess_exec(
        str(Path(sys.executable).parent / "mitmdump"),
        "-s", str(HERE / "spike_addon.py"),
        "--mode", f"reverse:http://127.0.0.1:{u1}@127.0.0.1:{p1}",
        "--mode", f"reverse:http://127.0.0.1:{u2}@127.0.0.1:{p2}",
        "--mode", f"regular@127.0.0.1:{p3}",
        "--set", f"confdir={confdir}",
        "--set", "ssl_insecure=true",
        "--set", "http2=false",
        env={**os.environ, "SPIKE_RULES": str(RULES)},
        stdout=log, stderr=log,
    )  # fmt: skip
    report: dict = {}
    try:
        for _ in range(100):
            try:
                for p in (p1, p2, p3):
                    socket.create_connection(("127.0.0.1", p), 0.2).close()
                break
            except OSError:
                await asyncio.sleep(0.1)
        else:
            raise RuntimeError("mitmdump did not start")

        async def one(port, data, *, timeout=10.0, tls_host=None):
            r, w = await asyncio.open_connection("127.0.0.1", port)
            if tls_host:
                w.write(f"CONNECT {tls_host} HTTP/1.1\r\nHost: {tls_host}\r\n\r\n".encode())
                await r.readuntil(b"\r\n\r\n")
                cctx = ssl.create_default_context(cafile=str(confdir / "mitmproxy-ca-cert.pem"))
                await w.start_tls(cctx, server_hostname="127.0.0.1")
            w.write(data)
            res = await read_response(r, timeout)
            res["_conn"] = (r, w)
            return res

        def clean(res):
            r = {k: v for k, v in res.items() if k not in ("body", "_conn")}
            return r

        # 1. multiple modes in one process
        a = await one(p1, req("/", "x", "where"))
        b = await one(p2, req("/", "x", "where"))
        c = await one(p3, req(f"http://127.0.0.1:{u1}/", f"127.0.0.1:{u1}", "where"))
        report["multi_mode"] = [json.loads(x["body"]) for x in (a, b, c)]
        d = await one(p2, req("/?n=10", "x"))
        report["multi_mode_routing_p2_upstream"] = d["headers"].get("x-upstream")

        # 2. slow body, plain HTTP, then a second fast response on the same connection
        s = await one(p1, req("/?n=4000", "x", "slow", "X-Bps: 2000\r\n"))
        report["slow_plain"] = clean(s) | {"body_ok": s["body"] == (b"0123456789" * 400)}
        r, w = s["_conn"]
        w.write(req("/?n=4000", "x"))
        s2 = await read_response(r)
        report["slow_plain_next_on_same_conn"] = clean(s2)
        w.close()

        # 3. slow body over intercepted HTTPS (forward proxy)
        t = await one(
            p3,
            req("/?n=4000", f"127.0.0.1:{u3}", "slow", "X-Bps: 2000\r\n"),
            tls_host=f"127.0.0.1:{u3}",
        )
        report["slow_tls"] = clean(t) | {"body_ok": t["body"] == (b"0123456789" * 400)}

        # 4/5. truncation
        report["trunc_close"] = clean(await one(p1, req("/?n=4000", "x", "trunc-close")))
        report["trunc_mismatch"] = clean(
            await one(p1, req("/?n=4000", "x", "trunc-mismatch"), timeout=2)
        )
        report["trunc_close_tls"] = clean(
            await one(
                p3, req("/?n=4000", f"127.0.0.1:{u3}", "trunc-close"), tls_host=f"127.0.0.1:{u3}"
            )
        )

        # 6. RST before upstream, after upstream, and under TLS
        before = CALLS.get("u1", 0)
        report["rst_request"] = clean(await one(p1, req("/", "x", "rst"))) | {
            "upstream_called": CALLS.get("u1", 0) - before
        }
        before = CALLS.get("u1", 0)
        report["rst_response"] = clean(await one(p1, req("/", "x", "rst-after"))) | {
            "upstream_called": CALLS.get("u1", 0) - before
        }
        report["rst_tls"] = clean(
            await one(p3, req("/", f"127.0.0.1:{u3}", "rst"), tls_host=f"127.0.0.1:{u3}")
        )
        report["timeout_kill"] = clean(await one(p1, req("/", "x", "timeout")))

        # 7. hot reload under concurrent load
        stop = asyncio.Event()

        async def flip():
            v = 0
            while not stop.is_set():
                v += 1
                tmp = TMP / "rules.json.tmp"
                tmp.write_text(json.dumps({"version": v}))
                os.replace(tmp, RULES)
                await asyncio.sleep(0.01)
            return v

        flipper = asyncio.create_task(flip())
        sem = asyncio.Semaphore(20)

        async def vreq(i):
            async with sem:
                x = await one(p1, req("/?n=10", "x", "version-body"))
                x["_conn"][1].close()
                return x

        results = await asyncio.gather(*(vreq(i) for i in range(300)))
        stop.set()
        versions = await flipper
        bad = [
            clean(x)
            for x in results
            if x.get("error") or json.loads(x["body"])["v"] != int(x["headers"]["x-spike-version"])
        ]
        seen = sorted({json.loads(x["body"])["v"] for x in results if not x.get("error")})
        report["hot_reload"] = {
            "requests": len(results),
            "inconsistent_or_failed": bad[:5],
            "n_bad": len(bad),
            "distinct_versions_seen": len(seen),
            "versions_written": versions,
        }
    finally:
        if proc.returncode is None:
            proc.terminate()
        await proc.wait()
        for s in servers:
            s.close()
        log.close()
        report["mitmdump_log_tail"] = (TMP / "mitmdump.log").read_text()[-1500:]
    print(json.dumps(report, indent=1, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
