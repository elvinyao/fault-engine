"""Synchronous changes to mitmproxy requests and responses for the chosen effects.

Network behaviour (pacing, closing, resets) lives in :mod:`devtest.mitm_compat`; this module
only rewrites messages, so it can be tested without a proxy.
"""

from __future__ import annotations

import json
import zlib
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

import brotli
import zstandard
from mitmproxy import http

from devtest.jsonpath import get, parse_path, remove, retype, set_value
from devtest.model import Malform, PatchJson, Redirect, RemoveHeader, Respond, SetHeader, Truncate
from devtest.plan import Request, Response

BODYLESS_STATUS = frozenset({204, 304})
SERVER_HEADER = "devtest"


def request_view(flow: http.HTTPFlow, body_limit: int | None = None) -> Request:
    """The :class:`Request` that matching sees (see its docstring for the conventions)."""
    request = flow.request
    query: dict[str, list[str]] = {}
    for key, value in request.query.fields:
        query.setdefault(key, []).append(value)
    return Request(
        method=request.method,
        host=request.host,
        path=request.path.split("?", 1)[0],
        listener=flow.client_conn.sockname[1],
        query=query,
        headers=_headers(request.headers.fields),
        body=decoded_body(request, body_limit),
        client_ip=flow.client_conn.peername[0],
        mode=flow.client_conn.proxy_mode.full_spec,
    )


def response_view(response: http.Response, body_limit: int | None = None) -> Response:
    return Response(
        response.status_code,
        _headers(response.headers.fields),
        decoded_body(response, body_limit),
    )


def decoded_body(message: http.Message, limit: int | None = None) -> bytes | None:
    """The body without its content encoding, at most ``limit + 1`` bytes when limited.

    Decoding stops at the limit, so a small compressed body cannot expand without bound.
    An encoding that does not decode gives the raw bytes, as mitmproxy does.
    """
    raw = message.raw_content
    if raw is None:
        return None
    if limit is None:
        return message.get_content(strict=False)
    return _decode(raw, message.headers.get("content-encoding", ""), limit + 1)


def _decode(raw: bytes, encoding: str, size: int) -> bytes:
    """At most ``size`` decoded bytes; ``raw`` may be only the start of a body."""
    encoding = encoding.strip().lower()
    try:
        if encoding in ("gzip", "x-gzip"):
            body = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw, size)
        elif encoding == "deflate":
            try:
                body = zlib.decompressobj(zlib.MAX_WBITS).decompress(raw, size)
            except zlib.error:
                body = zlib.decompressobj(-zlib.MAX_WBITS).decompress(raw, size)
        elif encoding == "br":
            body = brotli.Decompressor().process(raw, output_buffer_limit=size)
        elif encoding == "zstd":
            with zstandard.ZstdDecompressor().stream_reader(raw) as reader:
                body = b""
                while len(body) < size:
                    chunk = reader.read(size - len(body))
                    if not chunk:
                        break
                    body += chunk
        else:
            body = raw
    except (zlib.error, brotli.error, zstandard.ZstdError):
        body = raw
    return body[:size]


class StreamedBody:
    """Passes a response body through unchanged (``response.stream``) and keeps its start for
    the request log."""

    SLACK = 4096  # room for the encoding's own overhead, so ``limit`` decoded bytes fit

    def __init__(self, limit: int):
        self.size = 0
        self._head = bytearray()
        self._keep = limit + self.SLACK

    def __call__(self, chunk: bytes) -> bytes:
        self.size += len(chunk)
        if len(self._head) < self._keep:
            self._head += chunk[: self._keep - len(self._head)]
        return chunk

    def decoded(self, response: http.Response, limit: int) -> bytes:
        encoding = response.headers.get("content-encoding", "")
        return _decode(bytes(self._head), encoding, limit + 1)


def _headers(fields: Iterable[tuple[bytes, bytes]]) -> dict[str, list[str]]:
    headers: dict[str, list[str]] = {}
    for name, value in fields:
        key = name.decode("latin-1").lower()
        headers.setdefault(key, []).append(value.decode("latin-1"))
    return headers


def apply_headers(headers: http.Headers, changes: Iterable[SetHeader | RemoveHeader]) -> None:
    for change in changes:
        if isinstance(change, SetHeader):
            headers[change.name] = change.value.encode("latin-1")
        else:
            headers.pop(change.name, None)


def respond(action: Respond, request: http.Request | None = None) -> http.Response:
    """The configured response, sent as is: rule headers replace defaults by name, and the
    body is never re-encoded, so a ``Content-Encoding`` header describes ``body_base64``."""
    headers = http.Headers(Server=SERVER_HEADER)
    content_type = action.default_content_type()
    if content_type:
        headers["Content-Type"] = content_type
    for name, value in action.headers.items():
        headers[name] = value.encode("latin-1")
    response = http.Response.make(action.status, b"", headers)
    body = action.body_bytes()
    # mitmproxy writes a set body even for HEAD, which would break keep-alive framing.
    head = request is not None and request.method.upper() == "HEAD"
    response.raw_content = b"" if head else body
    response.headers["Content-Length"] = str(len(body))
    return response


def redirect(action: Redirect, request: http.Request) -> http.Response:
    location = request.path if action.loop else action.location
    assert location is not None  # the model requires location or loop
    return http.Response.make(action.status, b"", {"Server": SERVER_HEADER, "Location": location})


@dataclass
class BodyNotes:
    """Body changes that could not be made, for the request log."""

    skipped: list[str]

    def skip(self, action: str, reason: str) -> None:
        self.skipped.append(f"{action}:{reason}")


def has_body(request: http.Request, response: http.Response) -> bool:
    return (
        request.method.upper() != "HEAD"
        and response.status_code >= 200
        and response.status_code not in BODYLESS_STATUS
    )


def patch_json(response: http.Response, patches: list[PatchJson], notes: BodyNotes) -> None:
    if not patches:
        return
    try:
        document: Any = json.loads(
            response.get_content(strict=True) or b"", parse_constant=_reject_constant
        )
    except (ValueError, RecursionError):
        notes.skip("patch_json", "not_json")
        return
    for patch in patches:
        for path in patch.remove:
            remove(document, parse_path(path))
        for path, value in patch.set.items():
            set_value(document, parse_path(path), value)
        for path, kind in patch.retype.items():
            parsed = parse_path(path)
            found, value = get(document, parsed)
            if found:
                set_value(document, parsed, retype(value, kind))
    try:
        encoded = json.dumps(document, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, RecursionError):
        notes.skip("patch_json", "not_json")
        return
    response.content = encoded


def _reject_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def malform(response: http.Response, action: Malform) -> None:
    if action.kind == "empty":
        response.headers.pop("Content-Encoding", None)
        response.content = b""
    elif action.kind == "wrong_content_type":
        response.headers["Content-Type"] = action.content_type
    else:
        response.content = invalid_json(response.get_content(strict=False) or b"")


def invalid_json(body: bytes) -> bytes:
    """The body cut in half, or an unterminated object when half of it still parses."""
    half = body[: len(body) // 2]
    try:
        json.loads(half)
    except ValueError:
        if half:
            return half
    return b'{"'


def truncate(response: http.Response, action: Truncate) -> tuple[int, int]:
    """Keep part of the encoded body and declare more. Returns (sent, declared) bytes."""
    raw = response.raw_content or b""
    if action.after_bytes is not None:
        cut = min(action.after_bytes, len(raw))
    else:
        cut = int(len(raw) * (action.after_percent or 0.0) / 100)
    declared = len(raw) if cut < len(raw) else len(raw) + 1
    response.headers.pop("Transfer-Encoding", None)
    response.raw_content = raw[:cut]
    response.headers["Content-Length"] = str(declared)
    return cut, declared
