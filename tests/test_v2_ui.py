"""The UI's HTTP API (spec §8, §10, §12): every endpoint through aiohttp's test client."""

from __future__ import annotations

import asyncio
import json
import socket
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from test_v2_procman import MITMDUMP, alive, make_data, run_dir, status_of  # noqa: F401
from test_v2_proxy import pool_port, upstream  # noqa: F401

from devtest.loader import DataDir
from devtest.procman import ProcessManager
from devtest.ui.app import Settings, create_app

RULES = (
    "version: 2\nrules:\n  - id: r\n    match: {path: /fail}\n"
    "    sequence: [{action: respond, status: 503}]\n    after_sequence: repeat_last\n"
)


class UI:
    def __init__(self, client: TestClient, data: DataDir, procs: ProcessManager, port: int):
        self.client = client
        self.data = data
        self.procs = procs
        self.port = port

    async def call(self, method: str, path: str, body: Any = None, status: int = 200) -> Any:
        if body is None and method == "GET":
            response = await self.client.request(method, path)
        else:
            response = await self.client.request(method, path, json={} if body is None else body)
        text = await response.text()
        assert response.status == status, text
        if response.content_type != "application/json":
            return text  # aiohttp's own answer, such as a 404 for an unknown route
        return json.loads(text)


async def open_ui(data: DataDir, run: Path, **settings: Any) -> tuple[TestClient, Any]:
    procs = ProcessManager(
        data, run_dir=run, confdir=data.root / "ca", launcher=MITMDUMP, stop_timeout=5
    )
    app = create_app(Settings(data=data.root, run_dir=run, poll=0.05, **settings), procs)
    client = TestClient(TestServer(app))
    await client.start_server()
    return client, procs


@pytest.fixture
async def ui(tmp_path, run_dir, upstream):  # noqa: F811
    port = pool_port()
    data = make_data(tmp_path, upstream.url, {"a": [port]})
    (data.rules / "main.yaml").write_text(RULES)
    client, procs = await open_ui(data, run_dir)
    yield UI(client, data, procs, port)
    await client.close()


async def sse(response, wanted: str, *, wait: float = 10.0) -> list[tuple[str, str]]:
    """Read events until one of type ``wanted`` arrives; returns (event, data) pairs."""
    events: list[tuple[str, str]] = []
    event, data = "", []

    async def read() -> None:
        nonlocal event, data
        while True:
            line = (await response.content.readline()).decode().rstrip("\n")
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                data.append(line[6:])
            elif line == "" and event:
                events.append((event, "\n".join(data)))
                if event == wanted:
                    return
                event, data = "", []

    await asyncio.wait_for(read(), wait)
    return events


# ---------------------------------------------------------------- guard


async def test_only_local_host_names_and_same_origin_json_changes(ui):
    response = await ui.client.get("/api/profiles", headers={"Host": "evil.example"})
    assert response.status == 403
    response = await ui.client.get("/api/profiles", headers={"Host": "localhost:8000"})
    assert response.status == 200
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    response = await ui.client.get("/api/profiles", headers={"Host": "[::1]:8000"})
    assert response.status == 200
    # A form post from another page cannot be JSON without a CORS preflight.
    response = await ui.client.post("/api/rulesets", data="name=x")
    assert response.status == 415
    response = await ui.client.post(
        "/api/rulesets", json={"name": "x"}, headers={"Origin": "http://evil.example"}
    )
    assert response.status == 403
    assert not (ui.data.rules / "x.yaml").exists()
    host = f"{ui.client.host}:{ui.client.port}"
    response = await ui.client.post(
        "/api/rulesets", json={"name": "x"}, headers={"Origin": f"http://{host}"}
    )
    assert response.status == 201


async def test_an_allowed_host_name(tmp_path, run_dir):  # noqa: F811
    data = make_data(tmp_path, "http://127.0.0.1:1", {})
    client, _ = await open_ui(data, run_dir, allowed_hosts=("devtest.internal",))
    try:
        response = await client.get("/api/profiles", headers={"Host": "devtest.internal:8000"})
        assert response.status == 200
        response = await client.get("/api/profiles", headers={"Host": "other.internal"})
        assert response.status == 403
    finally:
        await client.close()


async def test_bad_bodies(ui):
    response = await ui.client.post(
        "/api/rulesets", data=b"{", headers={"Content-Type": "application/json"}
    )
    assert response.status == 400
    assert (await ui.call("POST", "/api/rulesets", ["x"], status=400))["error"]
    body = await ui.call("POST", "/api/rulesets", {"name": "x", "extra": 1}, status=400)
    assert body["error"] == "unknown fields: extra"
    await ui.call("POST", "/api/rulesets", {"name": "../x"}, status=400)
    body = await ui.call("PUT", "/api/rulesets/main", {"text": "x", "data": {}}, status=400)
    assert body["error"] == "give exactly one of text, data"
    await ui.call("PUT", "/api/rulesets/main", {"text": RULES}, status=400)  # no version
    response = await ui.client.post("/api/rulesets", json={"name": "x" * 3_000_000})
    assert response.status == 413


# ---------------------------------------------------------------- profiles


async def test_templates_and_creating_profiles(ui):
    templates = await ui.call("GET", "/api/templates")
    assert [t["name"] for t in templates] == [
        "reverse-single",
        "reverse-multi",
        "forward-http",
        "forward-https",
        "log-only",
    ]
    assert all(t["text"].startswith("name:") or "modes" in t["text"] for t in templates)
    created = await ui.call(
        "POST",
        "/api/profiles",
        {"template": "reverse-single", "name": "orders", "origins": ["http://orders:8080"]},
        status=201,
    )
    assert created["ruleset"] == "orders" and created["ruleset_existed"] is False
    profile = await ui.call("GET", "/api/profiles/orders")
    assert profile["version"] == created["version"]
    assert profile["data"]["modes"][0]["reverse"] == "http://orders:8080"
    assert profile["status"]["state"] == "stopped"
    assert "--mode reverse:http://orders:8080@" in profile["command"]
    assert "listen_host=127.0.0.1" in profile["command"]
    body = await ui.call(
        "POST", "/api/profiles", {"template": "reverse-single", "name": "orders"}, status=409
    )
    assert "exists" in body["error"]
    await ui.call("POST", "/api/profiles", {"template": "nope", "name": "x"}, status=400)
    await ui.call("POST", "/api/profiles", {"template": "log-only"}, status=400)
    names = [p["name"] for p in await ui.call("GET", "/api/profiles")]
    assert names == ["a", "orders"]


async def test_a_new_profile_does_not_take_over_old_rules_unasked(ui):
    new = {"template": "reverse-single", "name": "x", "origins": ["http://up:1"]}
    await ui.call("POST", "/api/profiles", new, status=201)
    empty = await ui.call("GET", "/api/rulesets/x")
    text = "version: 2\nrules:\n  - id: old\n    sequence: [{action: respond, status: 503}]\n"
    await ui.call("PUT", "/api/rulesets/x", {"text": text, "version": empty["version"]})

    async def delete(name: str) -> None:
        profile = await ui.call("GET", f"/api/profiles/{name}")
        await ui.call("DELETE", f"/api/profiles/{name}", {"version": profile["version"]})

    await delete("x")
    asked = await ui.call("POST", "/api/profiles", new, status=409)
    assert asked["existing_rules"] == 1
    await ui.call("GET", "/api/profiles/x", status=404)
    fresh = await ui.call("POST", "/api/profiles", {**new, "rules": "new"}, status=201)
    assert (fresh["ruleset"], fresh["ruleset_existed"]) == ("x-2", False)
    assert (await ui.call("GET", "/api/profiles/x"))["data"]["rulesets"] == ["x-2"]
    assert (await ui.call("GET", "/api/rulesets/x"))["text"] == text  # nothing is lost
    await delete("x")
    kept = await ui.call("POST", "/api/profiles", {**new, "rules": "keep"}, status=201)
    assert (kept["ruleset"], kept["ruleset_existed"]) == ("x", True)
    await ui.call("POST", "/api/profiles", {**new, "name": "y", "rules": "?"}, status=400)
    # A profile without rules has nothing to take over; an unreadable ruleset still asks.
    await delete("x")
    (ui.data.rules / "x.yaml").write_text("rules: [\n")
    assert (await ui.call("POST", "/api/profiles", new, status=409))["existing_rules"] is None
    await ui.call("POST", "/api/profiles", {**new, "template": "log-only"}, status=201)


async def test_profile_edit_check_and_delete(ui):
    profile = await ui.call("GET", "/api/profiles/a")
    assert profile["problems"] == []
    text = profile["text"].replace("rulesets: [main]", "rulesets: [missing]")
    check = await ui.call("POST", "/api/profiles/a/check", {"text": text})
    assert check["problems"] and check["data"]["rulesets"] == ["missing"]
    await ui.call("PUT", "/api/profiles/a", {"text": text, "version": profile["version"]}, 422)
    bad = await ui.call("POST", "/api/profiles/a/check", {"text": "name: a\nmodes: [\n"})
    assert bad["data"] is None and bad["problems"][0]["line"] is not None
    data = dict(profile["data"], mitmdump_args=["--set", "connection_strategy=lazy"])
    saved = await ui.call("PUT", "/api/profiles/a", {"data": data, "version": profile["version"]})
    assert saved["restart_needed"] is False
    assert "connection_strategy=lazy" in (ui.data.profiles / "a.yaml").read_text()
    # A stale version is refused: someone else changed the file meanwhile.
    await ui.call("PUT", "/api/profiles/a", {"data": data, "version": profile["version"]}, 409)
    await ui.call("DELETE", "/api/profiles/a", {"version": profile["version"]}, 409)
    await ui.call("DELETE", "/api/profiles/a", {"version": saved["version"]})
    await ui.call("GET", "/api/profiles/a", status=404)
    await ui.call("GET", "/api/profiles/..", status=404)


# ---------------------------------------------------------------- rulesets


async def test_rulesets(ui):
    listed = await ui.call("GET", "/api/rulesets")
    assert listed == [{"name": "main", "rules": 1, "profiles": ["a"], "problems": []}]
    main = await ui.call("GET", "/api/rulesets/main")
    assert main["rules"][0]["id"] == "r" and main["data"]["rules"][0]["id"] == "r"
    check = await ui.call("POST", "/api/rulesets/main/check", {"text": "version: 2\nrules: 7\n"})
    assert check["rules"] is None and check["problems"][0]["line"] == 2
    expanded = await ui.call(
        "POST",
        "/api/rulesets/main/check",
        {"data": {"version": 2, "rules": [{"id": "x", "use": "combo/fail-twice-then-ok"}]}},
    )
    assert expanded["problems"] == [] and expanded["rules"][0]["sequence"][0]["repeat"] == 2
    body = await ui.call(
        "PUT",
        "/api/rulesets/main",
        {"text": "version: 2\nrules: 7\n", "version": main["version"]},
        422,
    )
    assert body["problems"][0]["file"] == "rules/main.yaml"
    assert (ui.data.rules / "main.yaml").read_text() == RULES  # unchanged
    created = await ui.call("POST", "/api/rulesets", {"name": "extra"}, status=201)
    await ui.call("POST", "/api/rulesets", {"name": "extra"}, status=409)
    await ui.call("DELETE", "/api/rulesets/main", {"version": main["version"]}, 409)  # used by a
    await ui.call("DELETE", "/api/rulesets/extra", {"version": created["version"]})
    await ui.call("GET", "/api/rulesets/extra", status=404)


# ---------------------------------------------------------------- snippets and scripts


async def test_snippets(ui):
    listed = await ui.call("GET", "/api/snippets")
    entry = {
        "name": "503-retry-after",
        "folder": "",
        "source": "builtin",
        "replaces_builtin": False,
    }
    assert entry in listed["action"]
    builtin = await ui.call("GET", "/api/snippets/action/503-retry-after")
    assert builtin["source"] == "builtin" and builtin["version"] is None
    text = "action: respond\nstatus: 503\njson_body: {error: busy}\n"
    check = await ui.call("POST", "/api/snippets/action/503-retry-after/check", {"text": text})
    assert check["problems"] == []
    bad = await ui.call(
        "POST", "/api/snippets/action/503-retry-after/check", {"text": "action: nope\n"}
    )
    assert bad["problems"]
    saved = await ui.call(
        "PUT", "/api/snippets/action/503-retry-after", {"text": text, "version": None}
    )
    assert saved["reloaded"] == []
    listed = await ui.call("GET", "/api/snippets")
    entry = {"name": "503-retry-after", "folder": "", "source": "user", "replaces_builtin": True}
    assert entry in listed["action"]
    path = "/api/snippets/action/503-retry-after"
    assert (await ui.call("GET", path))["source"] == "user"
    await ui.call("DELETE", path, {"version": saved["version"]})
    await ui.call("DELETE", path, {"version": None}, 404)  # builtin
    await ui.call("GET", "/api/snippets/thing/503", status=404)
    await ui.call("GET", "/api/snippets/action/nope", status=404)


async def test_snippets_in_sub_folders(ui):
    text = "action: respond\nstatus: 503\n"
    path = "/api/snippets/action/elvin/retry-503"
    check = await ui.call("POST", f"{path}/check", {"text": text})
    assert check["problems"] == []
    saved = await ui.call("PUT", path, {"text": text, "version": None})
    assert (ui.data.snippets / "action" / "elvin" / "retry-503.yaml").read_text() == text
    listed = await ui.call("GET", "/api/snippets")
    entry = {"name": "elvin/retry-503", "folder": "elvin", "source": "user"}
    assert {**entry, "replaces_builtin": False} in listed["action"]
    shown = await ui.call("GET", path)
    assert shown["name"] == "elvin/retry-503" and shown["source"] == "user"
    # Rules reference it by its path; a change that would break them is refused.
    (ui.data.rules / "main.yaml").write_text(
        "version: 2\nrules:\n  - id: r\n    sequence: [{use: action/elvin/retry-503}]\n"
    )
    await ui.call("DELETE", path, {"version": saved["version"]}, 422)
    (ui.data.rules / "main.yaml").write_text("version: 2\nrules: []\n")
    # A preset may itself be called "check": only POST .../check means checking.
    await ui.call("PUT", "/api/snippets/action/elvin/deep/check", {"text": text, "version": None})
    assert (await ui.call("GET", "/api/snippets/action/elvin/deep/check"))[
        "name"
    ] == "elvin/deep/check"
    ids = [s["id"] for s in await ui.call("GET", "/api/scripts")]
    assert "snippets/user/action/elvin/retry-503.yaml" in ids
    # Deleting the last preset of a folder removes the empty folders, not the kind folder.
    await ui.call("DELETE", path, {"version": saved["version"]})
    shown = await ui.call("GET", "/api/snippets/action/elvin/deep/check")
    await ui.call("DELETE", "/api/snippets/action/elvin/deep/check", {"version": shown["version"]})
    assert not (ui.data.snippets / "action" / "elvin").exists()
    assert (ui.data.snippets / "action").is_dir()


@pytest.mark.parametrize(
    "name",
    [
        "..%2F..%2Frules%2Fmain",
        "%2E%2E/%2E%2E/rules/main",
        "elvin/%2E%2E/%2E%2E/%2E%2E/rules/main",
        "%2Fetc%2Fpasswd",
        "a/b/c/d/too-deep",
        "x.yaml/y",
        ".hidden/x",
        "a%5Cb",
    ],
)
async def test_snippet_paths_cannot_leave_the_snippets_folder(ui, name):
    before = sorted(p for p in ui.data.root.rglob("*") if p.is_file())
    body = {"text": "action: respond\nstatus: 500\n", "version": None}
    response = await ui.client.request("PUT", f"/api/snippets/action/{name}", json=body)
    assert response.status == 404, await response.text()
    response = await ui.client.request("GET", f"/api/snippets/action/{name}")
    assert response.status == 404
    assert sorted(p for p in ui.data.root.rglob("*") if p.is_file()) == before


async def test_a_symlinked_snippet_folder_cannot_be_written_through(ui, tmp_path):
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (ui.data.snippets / "action").mkdir(parents=True, exist_ok=True)
    (ui.data.snippets / "action" / "linked").symlink_to(outside, target_is_directory=True)
    body = {"text": "action: respond\nstatus: 500\n", "version": None}
    await ui.call("PUT", "/api/snippets/action/linked/x", body, 404)
    assert list(outside.iterdir()) == []


async def test_a_snippet_change_that_breaks_a_ruleset_is_refused(ui):
    (ui.data.rules / "main.yaml").write_text(
        "version: 2\nrules:\n  - id: r\n    match: {path: /x}\n    sequence: [{use: action/mine}]\n"
    )
    text = "action: respond\nstatus: 500\n"
    saved = await ui.call("PUT", "/api/snippets/action/mine", {"text": text, "version": None})
    body = await ui.call(
        "PUT",
        "/api/snippets/action/mine",
        {"text": "match: {path: /x}\n", "version": saved["version"]},
        422,
    )
    assert body["problems"]
    await ui.call("DELETE", "/api/snippets/action/mine", {"version": saved["version"]}, 422)


async def test_scripts_are_read_only_and_listed_by_id(ui):
    (ui.data.snippets / "match").mkdir(parents=True)
    (ui.data.snippets / "match" / "mine.yaml").write_text("path: /mine\n")
    ids = [s["id"] for s in await ui.call("GET", "/api/scripts")]
    assert ids[0] == "addon/fault.py"
    assert "devtest/engine.py" in ids and "snippets/builtin/action/503-retry-after.yaml" in ids
    assert "snippets/user/match/mine.yaml" in ids
    script = await ui.call("GET", "/api/scripts/addon/fault.py")
    assert "DevtestAddon" in script["text"]
    await ui.call("GET", "/api/scripts/..%2F..%2Fetc%2Fpasswd", status=404)
    await ui.call("GET", "/api/scripts/devtest/nope.py", status=404)
    await ui.call("PUT", "/api/scripts/addon/fault.py", {"text": ""}, 405)


# ---------------------------------------------------------------- processes


async def test_browser_demo_sends_only_synthetic_requests_and_verifies_a_round(ui):
    await ui.call("POST", "/api/demo/send", status=409)
    await ui.call("POST", "/api/demo/start", {"origin": "http://localhost"}, status=400)
    assert await ui.call("POST", "/api/demo/start") == {"name": "devtest-demo"}
    await ui.call("POST", "/api/demo/send", {"url": "/private"}, status=400)
    assert await ui.call("POST", "/api/demo/send") == {"status": 200}
    profile = "devtest-demo"
    path = "/demo/orders"
    baseline = (await ui.call("GET", f"/api/requests?profile={profile}"))[0]
    assert json.loads(baseline["resp_body"]) == {
        "demo": True,
        "orders": [{"id": "demo-001", "status": "ready"}],
    }
    ruleset = f"/api/rulesets/{profile}"
    rules = {
        "version": 2,
        "rules": [
            {
                "id": "retry-1",
                "match": {"methods": ["GET"], "path_regex": path},
                "sequence": [{"action": "respond", "status": 503, "repeat": 2}],
                "after_sequence": "passthrough",
            }
        ],
    }
    version = (await ui.call("GET", ruleset))["version"]
    await ui.call("PUT", ruleset, {"data": rules, "version": version})
    # The round starts when the proxy reset the counters, on its clock.
    reset = await ui.call("POST", f"/api/profiles/{profile}/reset", {"rule": "retry-1"})
    since = reset["at"]
    assert datetime.fromisoformat(since) <= datetime.now(UTC)
    assert [(await ui.call("POST", "/api/demo/send"))["status"] for _ in range(3)] == [
        503,
        503,
        200,
    ]
    result = await ui.call(
        "POST",
        "/api/verify",
        {
            "profile": profile,
            "path": path,
            "method": "GET",
            "since": since,
            "statuses": "503,503,200",
        },
    )
    assert result["matched"] is True
    await ui.call("POST", f"/api/profiles/{profile}/stop")
    await ui.call("POST", "/api/demo/send", status=409)


async def test_browser_demo_refuses_a_repurposed_profile(ui):
    await ui.call(
        "POST",
        "/api/profiles",
        {"name": "devtest-demo", "template": "reverse-single", "origins": ["http://127.0.0.1:9"]},
        status=201,
    )
    await ui.call("POST", "/api/demo/start", status=409)
    await ui.call("POST", "/api/profiles/devtest-demo/start")
    await ui.call("POST", "/api/demo/send", status=409)


async def test_browser_demo_keeps_a_demo_profile_made_over_either_loopback_family(ui):
    # Made while the browser reached the UI over IPv6; now it comes over IPv4, same UI port.
    port = ui.client.server.port
    await ui.call(
        "POST",
        "/api/profiles",
        {"name": "devtest-demo", "template": "reverse-single", "origins": [f"http://[::1]:{port}"]},
        status=201,
    )
    assert await ui.call("POST", "/api/demo/start") == {"name": "devtest-demo"}
    await ui.call("POST", "/api/profiles/devtest-demo/stop")
    # Another port is another upstream: still refused.
    other = {"origins": [f"http://[::1]:{port + 1}"], "template": "reverse-single"}
    await ui.call("POST", "/api/profiles", {"name": "demo-other", **other}, status=201)
    profile = ui.data.profile_path("devtest-demo")
    profile.write_text(
        ui.data.profile_path("demo-other").read_text().replace("demo-other", "devtest-demo")
    )
    await ui.call("POST", "/api/demo/start", status=409)


async def test_request_log_names_the_rule_that_answered_a_retry_scene(ui):
    """The request page writes a scene's rule first, and warns from ``rule``, ``actions`` and
    ``shadowed`` when another rule answered a request of the round (spec §3.3)."""
    await ui.call("POST", "/api/demo/start")
    ruleset = "/api/rulesets/devtest-demo"
    earlier = {
        "id": "earlier",
        "match": {"path": "/demo/*"},
        "sequence": [{"action": "respond", "status": 500}],
        "after_sequence": "repeat_last",
    }
    scene = {
        "id": "retry-1",
        "match": {"methods": ["GET"], "path_regex": "/demo/orders"},
        "sequence": [{"action": "respond", "status": 503, "repeat": 2}],
        "after_sequence": "passthrough",
    }
    seen = 0

    async def round_with(rules: list[dict[str, Any]]) -> list[tuple[int, str, list[str], list]]:
        nonlocal seen
        version = (await ui.call("GET", ruleset))["version"]
        await ui.call("PUT", ruleset, {"data": {"version": 2, "rules": rules}, "version": version})
        await ui.call("POST", "/api/profiles/devtest-demo/reset")
        for _ in range(3):
            await ui.call("POST", "/api/demo/send")
        seen += 3
        for _ in range(100):
            log = await ui.call("GET", "/api/requests?profile=devtest-demo")
            if len(log) >= seen:
                break
            await asyncio.sleep(0.05)
        return [(e["status"], e["rule"], e["actions"], e["shadowed"]) for e in log[seen - 3 : seen]]

    # Appended after an earlier rule for the same request, the scene's rule never answers: its
    # failures are shadowed, and once it passes requests through there is nothing to shadow.
    shadowed = [{"rule": "retry-1", "ruleset": "devtest-demo"}]
    assert await round_with([earlier, scene]) == [
        (500, "earlier", ["respond"], shadowed),
        (500, "earlier", ["respond"], shadowed),
        (500, "earlier", ["respond"], []),
    ]
    # First, it answers its failures; once it passes requests through, the later rule answers.
    assert await round_with([scene, earlier]) == [
        (503, "retry-1", ["respond"], [{"rule": "earlier", "ruleset": "devtest-demo"}]),
        (503, "retry-1", ["respond"], [{"rule": "earlier", "ruleset": "devtest-demo"}]),
        (500, "earlier", ["respond"], []),
    ]
    await ui.call("POST", "/api/profiles/devtest-demo/stop")


async def test_start_requests_state_reload_verify_logs_and_stop(ui):
    events = await ui.client.get("/api/events?profile=a")
    assert events.headers["Content-Type"] == "text/event-stream"
    first = await sse(events, "status")
    assert json.loads(first[-1][1])["state"] == "stopped"

    started = await ui.call("POST", "/api/profiles/a/start")
    assert started["state"] == "running" and alive(started["pid"])
    await ui.call("POST", "/api/profiles/a/start", status=409)  # already running
    profiles = await ui.call("GET", "/api/profiles")
    assert profiles[0]["status"]["state"] == "running"
    await ui.call("DELETE", "/api/profiles/a", {"version": None}, 409)

    assert await status_of(ui.port, "/fail") == 503
    assert await status_of(ui.port, "/ok") == 200
    seen = await sse(events, "request")
    request = json.loads(seen[-1][1])
    assert request["status"] == 503 and request["hits"][0]["rule"] == "r"

    rows = await ui.call("GET", "/api/requests?profile=a")
    assert [r["status"] for r in rows] == [503, 200]
    assert [r["status"] for r in await ui.call("GET", "/api/requests?status=5xx")] == [503]
    assert [r["status"] for r in await ui.call("GET", "/api/requests?rule=r")] == [503]
    assert [r["status"] for r in await ui.call("GET", "/api/requests?status=200")] == [200]
    assert len(await ui.call("GET", "/api/requests?limit=1")) == 1
    await ui.call("GET", "/api/requests?limit=x", status=400)
    await ui.call("GET", "/api/requests?profile=..", status=400)

    state = await ui.call("GET", "/api/profiles/a/state")
    assert state["counters"][0]["rule"] == "r" and state["counters"][0]["count"] == 1
    reset = await ui.call("POST", "/api/profiles/a/reset", {"rule": "r"})
    assert reset["removed"] == 1
    await ui.call("POST", "/api/profiles/a/reset", {"rule": 5}, status=400)

    main = await ui.call("GET", "/api/rulesets/main")
    text = RULES.replace("status: 503", "status: 418")
    saved = await ui.call("PUT", "/api/rulesets/main", {"text": text, "version": main["version"]})
    assert [(r["profile"], r["ok"]) for r in saved["reloaded"]] == [("a", True)]
    assert await status_of(ui.port, "/fail") == 418

    result = await ui.call(
        "POST", "/api/verify", {"profile": "a", "count": 2, "statuses": [503, 418], "rule": "r"}
    )
    assert result["matched"] is True
    assert result["command"].endswith("--profile=a --count=2 --statuses=503,418 --rule=r")
    assert f"--data={ui.data.root.resolve()}" in result["command"]
    failed = await ui.call("POST", "/api/verify", {"profile": "a", "statuses": "503"})
    assert failed["matched"] is False
    await ui.call("POST", "/api/verify", {"profile": "a", "statuses": "nope"}, status=400)
    await ui.call("POST", "/api/verify", {"profile": "a"}, status=400)
    await ui.call("POST", "/api/verify", {"profile": "b", "count": 1}, status=404)

    files = {f["name"] for f in await ui.call("GET", "/api/logs/a")}
    assert {"requests.log", "mitmdump.log", "mitmdump.out"} <= files
    log = await ui.call("GET", "/api/logs/a/requests.log")
    assert len(log["lines"]) == 3
    found = await ui.call("GET", "/api/logs/a/requests.log?q=%2Ffail")
    assert len(found["lines"]) == 2 and found["truncated"] is False
    download = await ui.client.get("/api/logs/a/requests.log?download=1")
    assert download.status == 200
    assert 'filename="a-requests.log"' in download.headers["Content-Disposition"]
    assert (await download.text()).count("\n") == 3
    await ui.call("GET", "/api/logs/a/../../etc/passwd", status=404)
    await ui.call("GET", "/api/logs/a/requests.log.11", status=404)

    follow = await ui.client.get("/api/logs/a/requests.log/follow")
    await asyncio.sleep(0.2)
    assert await status_of(ui.port, "/ok") == 200
    line = (await sse(follow, "line"))[-1][1]
    assert json.loads(line)["status"] == 200
    follow.close()

    stopped = await ui.call("POST", "/api/profiles/a/stop")
    assert stopped["state"] == "stopped" and not alive(started["pid"])
    states: list[str] = []
    while "stopped" not in states:  # the stream may still hold earlier changes
        states += [json.loads(d)["state"] for e, d in await sse(events, "status") if e == "status"]
    assert states.index("stopped") > states.index("running") if "running" in states else True
    events.close()
    await ui.call("GET", "/api/profiles/a/state", status=409)


async def test_a_failed_start_shows_why(ui, capsys):
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", ui.port))
        taken.listen()
        body = await ui.call("POST", "/api/profiles/a/start", status=409)
    assert body["error"] == f"port {ui.port} is already in use"
    assert "failed to start" in capsys.readouterr().out
    (ui.data.profiles / "b.yaml").write_text(
        f"name: b\nmodes:\n  - reverse: http://127.0.0.1:1\n    port: {pool_port()}\n"
        "rulesets: []\nmitmdump_args: [--set, body_size_limit=nonsense]\n"
    )
    body = await ui.call("POST", "/api/profiles/b/start", status=409)
    assert "exited during startup" in body["error"] and "body_size_limit" in body["output"]
    assert (await ui.call("GET", "/api/profiles/b"))["status"]["state"] == "exited"
    await ui.call("POST", "/api/profiles/nope/start", status=422)


async def test_the_app_stops_its_processes_when_it_closes(tmp_path, run_dir, upstream):  # noqa: F811
    port = pool_port()
    data = make_data(tmp_path, upstream.url, {"a": [port]})
    client, _ = await open_ui(data, run_dir)
    response = await client.post("/api/profiles/a/start", json={})
    pid = (await response.json())["pid"]
    events = await client.get("/api/events")
    await sse(events, "status")
    await client.close()  # also ends the open event stream
    assert not alive(pid)


# ---------------------------------------------------------------- pages and CA


async def test_index_static_and_ca(ui):
    response = await ui.client.get("/")
    assert response.status == 200 and "<html" in await response.text()
    assert response.headers["Cache-Control"] == "no-cache"
    pem = await ui.client.get("/ca.pem")
    assert pem.status == 200
    assert (await pem.text()).startswith("-----BEGIN CERTIFICATE-----")
    assert (ui.data.root / "ca" / "mitmproxy-ca.pem").exists()  # the processes' confdir
    # Made once at startup: parallel downloads and every mitmdump share one CA.
    texts = [await pem.text()]
    many = await asyncio.gather(*(ui.client.get("/ca.pem") for _ in range(5)))
    texts += [await r.text() for r in many]
    assert (
        len(set(texts)) == 1
        and texts[0] == (ui.data.root / "ca" / "mitmproxy-ca-cert.pem").read_text()
    )
    cer = await ui.client.get("/ca.cer")
    assert cer.status == 200  # the same PEM, named as some Android versions expect
    assert (await cer.text()) == (await pem.text())
    assert (await ui.client.get("/ca.key")).status == 404
    assert (await ui.client.get("/static/../ui/app.py")).status in {403, 404}


def test_the_ui_command_line(monkeypatch, tmp_path):
    from devtest import cli

    seen: dict[str, Any] = {}

    def fake_run(settings: Settings, host: str, port: int) -> None:
        seen.update(settings=settings, host=host, port=port)

    monkeypatch.setattr("devtest.ui.app.run", fake_run)
    run = tmp_path / "run"
    code = cli.main(
        ["ui", "--data", str(tmp_path), "--port", "8100", "--run-dir", str(run)]
        + ["--listen-host", "0.0.0.0", "--allow-host", "devtest.local"]
    )
    assert code == 0 and seen["port"] == 8100 and seen["host"] == "127.0.0.1"
    assert seen["settings"].listen_host == "0.0.0.0"
    assert seen["settings"].allowed_hosts == ("devtest.local",)
    assert run.is_dir()
    assert cli.main(["ui", "--data", str(tmp_path), "--port", "0"]) == 2


def test_app_is_an_aiohttp_application(tmp_path):
    data = DataDir(tmp_path)
    app = create_app(Settings(data=tmp_path, run_dir=tmp_path), None)
    assert isinstance(app, web.Application)
    assert any(r.resource and r.resource.canonical == "/api/events" for r in app.router.routes())
    del data


# ---------------------------------------------------------------- review follow-ups


async def test_bodies_that_used_to_crash(ui):
    response = await ui.client.post(
        "/api/rulesets",
        data=b'{"name": "x"}',
        headers={"Content-Type": "application/json; charset=bogus"},
    )
    assert response.status == 400
    deep = b"[" * 100_000 + b"]" * 100_000
    response = await ui.client.post(
        "/api/rulesets", data=deep, headers={"Content-Type": "application/json"}
    )
    assert response.status == 400
    nested: Any = 1
    for _ in range(3000):
        nested = [nested]
    body = await ui.call("POST", "/api/rulesets/main/check", {"data": nested}, status=400)
    assert body["error"] == "data is nested too deeply"


async def test_a_file_that_is_not_utf8_can_be_replaced_or_removed(ui):
    (ui.data.rules / "bad.yaml").write_bytes(b"version: 2\nrules: []\n# \xff\n")
    bad = await ui.call("GET", "/api/rulesets/bad")
    assert bad["data"] is None and bad["problems"][0]["file"] == "rules/bad.yaml"
    assert bad["version"]
    await ui.call("PUT", "/api/rulesets/bad", {"text": RULES, "version": "0" * 16}, 409)
    saved = await ui.call("PUT", "/api/rulesets/bad", {"text": RULES, "version": bad["version"]})
    assert (ui.data.rules / "bad.yaml").read_text() == RULES
    await ui.call("DELETE", "/api/rulesets/bad", {"version": saved["version"]})
    (ui.data.snippets / "action").mkdir(parents=True)
    (ui.data.snippets / "action" / "big.yaml").write_text("#" * 1_100_000)
    big = await ui.call("GET", "/api/snippets/action/big")
    assert big["problems"][0]["message"] == "file exceeds 1 MiB"
    await ui.call("DELETE", "/api/snippets/action/big", {"version": big["version"]})


async def test_restart_needed_only_for_ports_origins_and_arguments(ui, upstream):  # noqa: F811
    await ui.call("POST", "/api/profiles/a/start")
    profile = await ui.call("GET", "/api/profiles/a")
    (ui.data.rules / "other.yaml").write_text("version: 2\nrules: []\n")
    data: dict[str, Any] = {**profile["data"], "rulesets": ["main", "other"]}
    saved = await ui.call("PUT", "/api/profiles/a", {"data": data, "version": profile["version"]})
    assert saved["restart_needed"] is False
    data["mitmdump_args"] = ["--set", "connection_strategy=lazy"]
    saved = await ui.call("PUT", "/api/profiles/a", {"data": data, "version": saved["version"]})
    assert saved["restart_needed"] is True
    data.pop("mitmdump_args")
    saved = await ui.call("PUT", "/api/profiles/a", {"data": data, "version": saved["version"]})
    assert saved["restart_needed"] is False  # back to what is running
    data["modes"] = [dict(data["modes"][0], port=pool_port())]
    saved = await ui.call("PUT", "/api/profiles/a", {"data": data, "version": saved["version"]})
    assert saved["restart_needed"] is True
    # The list says so too, with the ports that answer until then.
    (listed,) = await ui.call("GET", "/api/profiles")
    assert listed["restart_needed"] is True and listed["modes"] == data["modes"]
    assert [mode["port"] for mode in listed["running_modes"]] == listed["status"]["ports"]
    assert listed["running_modes"] != listed["modes"]
    # A snippet save reloads the running profiles.
    main = await ui.call("GET", "/api/rulesets/main")
    rules = RULES.replace("{action: respond, status: 503}", "{use: action/mine}")
    text = "action: respond\nstatus: 501\n"
    await ui.call("PUT", "/api/snippets/action/mine", {"text": text, "version": None})
    await ui.call("PUT", "/api/rulesets/main", {"text": rules, "version": main["version"]})
    mine = await ui.call("GET", "/api/snippets/action/mine")
    text = "action: respond\nstatus: 500\n"
    result = await ui.call(
        "PUT", "/api/snippets/action/mine", {"text": text, "version": mine["version"]}
    )
    assert [(r["profile"], r["ok"]) for r in result["reloaded"]] == [("a", True)]
    assert await status_of(ui.port, "/fail") == 500
    state = await ui.call("GET", "/api/profiles/a/state?rule=r&limit=1")
    assert state["counters_total"] == 1 and len(state["counters"]) == 1
    state = await ui.call("GET", "/api/profiles/a/state?rule=nope")
    assert state["counters_total"] == 0
    await ui.call("POST", "/api/profiles/a/stop")
    (listed,) = await ui.call("GET", "/api/profiles")
    assert listed["restart_needed"] is False and listed["running_modes"] is None


def write_log(path: Path, entries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(e) + "\n" for e in entries))


def entry(ts: str, status: int, rule: str | None = None) -> dict[str, Any]:
    hits = [{"rule": rule, "outcome": "triggered"}] if rule else []
    return {"ts": ts, "outcome": "response", "status": status, "hits": hits}


async def test_the_request_table_reads_back_into_rotated_files(ui):
    folder = ui.data.logs / "a"
    write_log(folder / "requests.log.2", [entry("2026-12-12T01:00:00.000Z", 500, "r")])
    write_log(
        folder / "requests.log.1", [entry(f"2026-12-12T02:00:0{n}.000Z", 200) for n in range(5)]
    )
    write_log(folder / "requests.log", [entry("2026-12-12T03:00:00.000Z", 201)])
    rows = await ui.call("GET", "/api/requests?profile=a&limit=3")
    assert [r["status"] for r in rows] == [200, 200, 201]
    rows = await ui.call("GET", "/api/requests?profile=a&rule=r")
    assert [r["status"] for r in rows] == [500]
    # A deleted profile's history still shows.
    write_log(ui.data.logs / "gone" / "requests.log", [entry("2026-12-12T04:00:00.000Z", 404)])
    rows = await ui.call("GET", "/api/requests?limit=2")
    assert [r["status"] for r in rows] == [201, 404]
    assert await ui.call("GET", "/api/requests?limit=0") == []


async def test_events_for_all_profiles_and_following_only_live_logs(ui):
    events = await ui.client.get("/api/events")
    seen = await sse(events, "status")
    assert json.loads(seen[0][1])["name"] == "a"
    write_log(ui.data.logs / "b" / "requests.log", [])
    await asyncio.sleep(0.2)
    with (ui.data.logs / "b" / "requests.log").open("a") as stream:
        stream.write(json.dumps(entry("2026-12-12T05:00:00.000Z", 204)) + "\n")
    seen = await sse(events, "request")
    assert json.loads(seen[-1][1])["status"] == 204
    events.close()
    write_log(ui.data.logs / "a" / "requests.log.1", [])
    await ui.call("GET", "/api/logs/a/requests.log.1/follow", status=404)
    out = ui.data.logs / "a" / "mitmdump.out"
    out.write_text("")
    follow = await ui.client.get("/api/logs/a/mitmdump.out/follow")
    await asyncio.sleep(0.2)
    with out.open("a") as stream:
        stream.write("one\rtwo\n")
    assert (await sse(follow, "line"))[-1][1] == "one\ntwo"
    follow.close()


def test_the_run_dir_must_be_private(tmp_path):
    from devtest import cli

    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    assert cli.main(["ui", "--data", str(tmp_path), "--run-dir", str(shared)]) == 2
