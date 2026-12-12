"""Built-in snippets and profile templates (spec §6, §7), the snippets under a real mitmdump."""

from __future__ import annotations

import asyncio
import errno
import json
import time
from pathlib import Path

import pytest
from test_v2_proxy import Proxy, get, raw, running, send, upstream  # noqa: F401

from devtest import templates, yamlio
from devtest.loader import DataDir, SnippetLibrary, builtin_snippets, check_snippet
from devtest.model import ReverseMode
from devtest.templates import TEMPLATES, create_profile, load_template, templates_dir

MATCH = {"any", "json-api", "writes", "has-test-id"}
ACTION = {
    "400-bad-request",
    "401-unauthorized",
    "403-forbidden",
    "404-not-found",
    "409-conflict",
    "422-validation",
    "429-retry-after",
    "500-internal",
    "502-bad-gateway",
    "503-retry-after",
    "504-gateway-timeout",
    "hang-30s",
    "slow-3s",
    "slow-body-1kbps",
    "truncate-half",
    "invalid-json",
    "empty-body",
    "html-instead-of-json",
    "drop-field",
    "redirect-loop",
    "disconnect",
}
COMBO = {
    "fail-twice-then-ok",
    "429-then-ok",
    "outage-30s",
    "every-3rd-500",
    "flaky-25pct",
    "slow-then-timeout",
}
RESPONDS = {
    "400-bad-request": (400, "bad_request"),
    "401-unauthorized": (401, "unauthorized"),
    "403-forbidden": (403, "forbidden"),
    "404-not-found": (404, "not_found"),
    "409-conflict": (409, "conflict"),
    "422-validation": (422, "validation_failed"),
    "429-retry-after": (429, "too_many_requests"),
    "500-internal": (500, "internal_error"),
    "502-bad-gateway": (502, "bad_gateway"),
    "503-retry-after": (503, "service_unavailable"),
    "504-gateway-timeout": (504, "gateway_timeout"),
}


# ---------------------------------------------------------------- the files


def test_the_built_in_snippets_are_the_spec_list():
    library = SnippetLibrary([builtin_snippets()])
    assert library.names("match") == sorted(f"match/{n}" for n in MATCH)
    assert library.names("action") == sorted(f"action/{n}" for n in ACTION)
    assert library.names("combo") == sorted(f"combo/{n}" for n in COMBO)


@pytest.mark.parametrize(
    ("kind", "name"),
    [("match", n) for n in sorted(MATCH)]
    + [("action", n) for n in sorted(ACTION)]
    + [("combo", n) for n in sorted(COMBO)],
)
def test_every_built_in_snippet_is_valid(kind, name):
    path = builtin_snippets() / kind / f"{name}.yaml"
    check_snippet(yamlio.load(path, f"{kind}/{name}"), kind, SnippetLibrary([builtin_snippets()]))


def test_a_user_snippet_replaces_a_built_in_one(tmp_path):
    data = DataDir(tmp_path)
    (data.snippets / "action").mkdir(parents=True)
    (data.snippets / "action" / "500-internal.yaml").write_text("action: respond\nstatus: 599\n")
    (data.rules).mkdir()
    (data.rules / "r.yaml").write_text(
        "version: 2\nrules:\n  - id: a\n    use: combo/every-3rd-500\n"
    )
    rule = data.load_ruleset("r").rules[0]
    assert rule.trigger.every_nth == 3
    assert rule.sequence[0].actions[0].model_dump()["status"] == 599


def test_every_template_is_a_valid_profile():
    assert sorted(p.stem for p in templates_dir().glob("*.yaml")) == sorted(TEMPLATES)
    kinds = {name: [type(m).__name__ for m in load_template(name).modes] for name in TEMPLATES}
    assert kinds == {
        "reverse-single": ["ReverseMode"],
        "reverse-multi": ["ReverseMode", "ReverseMode"],
        "forward-http": ["ForwardMode"],
        "forward-https": ["ForwardMode"],
        "log-only": ["ReverseMode"],
    }
    assert load_template("log-only").rulesets == []
    with pytest.raises(ValueError, match="unknown template"):
        load_template("nope")


def test_create_profile_from_a_template(tmp_path):
    data = DataDir(tmp_path)
    created = create_profile(data, "reverse-single", "orders", origins=["http://127.0.0.1:9000"])
    assert created.profile == data.profile_path("orders")
    assert (created.ruleset, created.ruleset_existed) == (data.ruleset_path("orders"), False)
    profile = data.load_profile("orders")
    assert profile.name == "orders"
    assert profile.rulesets == ["orders"]
    mode = profile.modes[0]
    assert isinstance(mode, ReverseMode)
    assert (mode.reverse, mode.port) == ("http://127.0.0.1:9000", 18001)
    assert data.load_ruleset("orders").rules == []
    # Ports another profile holds move to the lowest free pool port.
    create_profile(data, "reverse-multi", "multi")
    ports = [m.port for m in data.load_profile("multi").modes]
    assert ports == [18000, 18002]
    # The rules of an existing ruleset are kept.
    (data.rules / "logs.yaml").write_text(
        "version: 2\nrules:\n  - id: x\n    sequence: [{action: passthrough}]\n"
    )
    assert create_profile(data, "forward-https", "logs").ruleset_existed
    assert [r.id for r in data.load_ruleset("logs").rules] == ["x"]
    assert create_profile(data, "log-only", "quiet").ruleset is None
    assert data.load_profile("quiet").rulesets == []
    assert not data.ruleset_path("quiet").exists()


def test_create_profile_refusals(tmp_path):
    data = DataDir(tmp_path)
    create_profile(data, "forward-http", "a")
    before = data.profile_path("a").read_text()
    with pytest.raises(FileExistsError):
        create_profile(data, "reverse-single", "a")
    assert data.profile_path("a").read_text() == before
    assert not list(data.profiles.glob(".*.tmp"))
    with pytest.raises(ValueError, match="profile names"):
        create_profile(data, "forward-http", "../x")
    with pytest.raises(ValueError, match="reverse origin"):
        create_profile(data, "forward-http", "b", origins=["http://x"])
    with pytest.raises(ValueError):
        create_profile(data, "reverse-single", "c", origins=["ftp://x/path"])
    assert not data.profile_path("c").exists()
    with pytest.raises(ValueError, match="unknown template"):
        create_profile(data, "nope", "d")


def test_a_profile_written_meanwhile_is_kept(tmp_path, monkeypatch):
    data = DataDir(tmp_path)
    real = templates._write_new

    def racing(path: Path, text: str) -> None:
        if path == data.profile_path("a"):
            path.write_text("someone else's")  # appears after the first check
        real(path, text)

    monkeypatch.setattr(templates, "_write_new", racing)
    with pytest.raises(FileExistsError, match="profile a already exists"):
        create_profile(data, "reverse-single", "a")
    assert data.profile_path("a").read_text() == "someone else's"
    assert not data.ruleset_path("a").exists()  # the ruleset it made is taken back
    assert not list(data.profiles.glob(".*.tmp"))


def test_create_profile_runs_out_of_ports(tmp_path):
    data = DataDir(tmp_path)
    data.profiles.mkdir()
    for first in range(18000, 18100, 25):
        modes = "".join(f"  - forward: {{}}\n    port: {p}\n" for p in range(first, first + 25))
        (data.profiles / f"p{first}.yaml").write_text(f"name: p{first}\nmodes:\n{modes}")
    (data.profiles / "broken.yaml").write_text("name: [\n")  # skipped, not fatal
    with pytest.raises(ValueError, match="no free port"):
        create_profile(data, "forward-http", "more")


# ---------------------------------------------------------------- under mitmdump


def _rule(rule_id: str, match: str, sequence: str, extra: str = "") -> str:
    return (
        f"  - id: {rule_id}\n    match: {match}\n    sequence: {sequence}\n"
        f"    after_sequence: repeat_last\n{extra}"
    )


def _action_rules() -> str:
    out = ""
    for name in sorted(ACTION):
        match = f"{{path: /a/{name}}}"
        if name in {"drop-field", "invalid-json", "empty-body", "html-instead-of-json"}:
            match = f"{{path: /json, query: {{p: {name}}}}}"
        if name in {"truncate-half", "slow-body-1kbps"}:
            match = f"{{path: /bytes, query: {{p: {name}}}}}"
        out += _rule(f"a-{name}", match, f"[{{use: action/{name}}}]")
    return out


def _match_rules() -> str:
    hit = "[{action: respond, status: 299, body: hit}]"
    return "".join(
        _rule(f"m-{name}", f"{{use: match/{name}, path: /m/{name}}}", hit) for name in sorted(MATCH)
    )


def _combo_rules() -> str:
    out = ""
    for name in sorted(COMBO):
        out += f"  - id: c-{name}\n    match: {{path: /c/{name}}}\n    use: combo/{name}\n"
    # The preset's window, shortened so the test can see it recover.
    out += (
        "  - id: c-outage-short\n    match: {path: /c/outage-short}\n    use: combo/outage-30s\n"
        "    trigger: {window: {fail_for: 1s}}\n"
    )
    return out


async def _stalls(proxy: Proxy, path: str, wait: float = 1.0) -> float:
    """Send a request and check no response starts within ``wait``; return the time taken."""
    started = time.monotonic()
    reader, writer = await asyncio.open_connection("127.0.0.1", proxy.reverse)
    try:
        writer.write(raw("GET", path))
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(reader.read(1), wait)
    finally:
        writer.close()
    return time.monotonic() - started


async def _check_responds(proxy: Proxy, name: str) -> None:
    status, error = RESPONDS[name]
    result = await get(proxy, f"/a/{name}")
    assert result.status == status, name
    assert result.json()["error"] == error
    assert result.headers["content-type"] == "application/json"
    if name in {"429-retry-after", "503-retry-after"}:
        assert result.headers["retry-after"] == "1"
    if name == "401-unauthorized":
        assert result.headers["www-authenticate"] == 'Bearer error="invalid_token"'
    if name == "422-validation":
        assert result.json()["fields"][0]["field"] == "name"


async def _check_actions(proxy: Proxy) -> None:
    async def slow() -> None:
        result = await get(proxy, "/a/slow-3s")
        assert result.status == 200
        assert result.elapsed >= 2.9

    async def slow_body() -> None:
        result = await get(proxy, "/bytes?n=1500&p=slow-body-1kbps")
        assert (result.status, len(result.body)) == (200, 1500)
        assert result.elapsed >= 1.2

    async def hang() -> None:
        assert await _stalls(proxy, "/a/hang-30s", 1.5) >= 1.5

    async def others() -> None:
        for name in sorted(RESPONDS):
            await _check_responds(proxy, name)
        truncated = await get(proxy, "/bytes?n=4000&p=truncate-half")
        assert truncated.headers["content-length"] == "4000"
        assert (len(truncated.body), truncated.eof) == (2000, True)
        invalid = await get(proxy, "/json?p=invalid-json")
        with pytest.raises(json.JSONDecodeError):
            json.loads(invalid.body)
        empty = await get(proxy, "/json?p=empty-body")
        assert (empty.status, empty.body) == (200, b"")
        html = await get(proxy, "/json?p=html-instead-of-json")
        assert html.headers["content-type"].startswith("text/html")
        dropped = (await get(proxy, "/json?p=drop-field")).json()
        assert "id" not in dropped and dropped["name"] == "devtest"
        loop = await get(proxy, "/a/redirect-loop")
        assert (loop.status, loop.headers["location"]) == (302, "/a/redirect-loop")
        assert (await get(proxy, "/a/disconnect")).error == errno.ECONNRESET

    await asyncio.gather(slow(), slow_body(), hang(), others())


async def _check_matches(proxy: Proxy) -> None:
    async def status(method: str, path: str, *headers: tuple[str, str]) -> int | None:
        body = b"{}" if method != "GET" else b""
        result = await send(proxy.reverse, raw(method, path, headers=headers, body=body))
        if result.writer is not None:
            result.writer.close()
        return result.status

    assert await status("GET", "/m/any") == 299
    json_type = ("Content-Type", "application/json; charset=utf-8")
    assert await status("POST", "/m/json-api", json_type) == 299
    assert await status("POST", "/m/json-api", ("Content-Type", "application/problem+json")) == 299
    assert await status("POST", "/m/json-api", ("Content-Type", "text/plain")) == 200
    assert await status("GET", "/m/json-api") == 200
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        assert await status(method, "/m/writes") == 299
    assert await status("GET", "/m/writes") == 200
    assert await status("GET", "/m/has-test-id", ("X-Test-Run-ID", "run-1")) == 299
    assert await status("GET", "/m/has-test-id", ("X-Test-Run-ID", "")) == 200
    assert await status("GET", "/m/has-test-id") == 200


async def _statuses(proxy: Proxy, path: str, count: int) -> list[int | None]:
    return [(await get(proxy, path)).status for _ in range(count)]


async def _check_combos(proxy: Proxy) -> None:
    async def sequences() -> None:
        assert await _statuses(proxy, "/c/fail-twice-then-ok", 4) == [503, 503, 200, 200]
        assert await _statuses(proxy, "/c/429-then-ok", 3) == [429, 200, 200]
        assert await _statuses(proxy, "/c/every-3rd-500", 6) == [200, 200, 500, 200, 200, 500]
        assert await _statuses(proxy, "/c/outage-30s", 3) == [503, 503, 503]
        flaky = await _statuses(proxy, "/c/flaky-25pct", 40)
        assert set(flaky) == {200, 500}
        assert 3 <= flaky.count(500) <= 18

    async def outage() -> None:
        assert await _statuses(proxy, "/c/outage-short", 2) == [503, 503]
        await asyncio.sleep(1.2)
        assert await _statuses(proxy, "/c/outage-short", 2) == [200, 200]

    async def slow_then_timeout() -> None:
        first = await get(proxy, "/c/slow-then-timeout")
        assert (first.status, first.elapsed >= 2.9) == (200, True)
        await _stalls(proxy, "/c/slow-then-timeout", 1.0)
        assert (await get(proxy, "/c/slow-then-timeout")).status == 200

    await asyncio.gather(sequences(), outage(), slow_then_timeout())


async def test_every_built_in_snippet_under_mitmdump(tmp_path: Path, upstream):  # noqa: F811
    rules = "rules:\n" + _action_rules() + _match_rules() + _combo_rules()
    async with running(tmp_path, upstream, rules) as proxy:
        await asyncio.gather(_check_actions(proxy), _check_matches(proxy), _check_combos(proxy))
        # Rules that answer by themselves never reach the upstream.
        for name in RESPONDS:
            assert f"/a/{name}" not in upstream.calls
        assert "/a/slow-3s" in upstream.calls
