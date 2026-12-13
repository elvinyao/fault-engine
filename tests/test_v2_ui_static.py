"""The UI's pages (spec §8, §12): served from the package with no build step, every API path
the script calls exists, and, where node is installed, the pages pass their node tests."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request

from devtest.ui.app import Settings, create_app, static_dir

ROOT = Path(__file__).resolve().parents[1]
STATIC = static_dir()
APP_JS = (STATIC / "app.js").read_text()
SCRIPTS = {
    name: (STATIC / name).read_text()
    for name in ("app.js", "lib.js", "ruleform.js", "i18n.js", "messages.js")
}


@pytest.fixture
async def client(tmp_path):
    run = tmp_path / "run"
    run.mkdir(mode=0o700)
    app = create_app(Settings(data=tmp_path / "data", run_dir=run))
    client = TestClient(TestServer(app))
    await client.start_server()
    yield client
    await client.close()


async def test_index_loads_the_script_and_style(client):
    response = await client.get("/")
    assert response.status == 200
    html = await response.text()
    assert 'src="/static/app.js"' in html and 'type="module"' in html
    assert 'href="/static/app.css"' in html
    for element in ('id="workspace"', 'id="nav"', 'id="main"', 'id="notice"'):
        assert element in html
    assert "default-src 'self'" in response.headers["Content-Security-Policy"]


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("/static/app.js", "javascript"),
        ("/static/lib.js", "javascript"),
        ("/static/ruleform.js", "javascript"),
        ("/static/i18n.js", "javascript"),
        ("/static/messages.js", "javascript"),
        ("/static/app.css", "text/css"),
    ],
)
async def test_static_files_are_served_with_their_types(client, path, kind):
    response = await client.get(path)
    assert response.status == 200
    assert kind in response.headers["Content-Type"]
    assert await response.text() == (STATIC / path.rsplit("/", 1)[1]).read_text()


async def test_static_files_stay_inside_the_folder(client):
    response = await client.get("/static/../app.py")
    assert response.status in (403, 404)
    response = await client.get("/static/%2e%2e/app.py")
    assert response.status in (403, 404)


def _calls() -> list[tuple[str, str]]:
    """(method, path) for every API call, stream and link in app.js; ``${...}`` becomes x."""
    found: list[tuple[str, str]] = []
    literal = r'(`[^`]*`|"[^"]*")'
    for method, raw in re.findall(r'api\(\s*"(GET|POST|PUT|DELETE)",\s*' + literal, APP_JS):
        found.append((method, raw[1:-1]))
    for raw in re.findall(r"(?:EventSource\(|source\(|href: )" + literal, APP_JS):
        if raw[1] == "/":
            found.append(("GET", raw[1:-1]))
    out = []
    for method, raw in found:
        path = re.sub(r"\$\{[^}]*\}", "x", raw).split("?", 1)[0]
        out.append((method, path))
    return out


async def test_the_script_calls_only_routes_that_exist(tmp_path):
    calls = _calls()
    # Every page's main calls are found, so the check below is not vacuous.
    assert len(calls) >= 25
    assert ("GET", "/api/events") in calls
    assert ("POST", "/api/verify") in calls
    app = create_app(Settings(data=tmp_path / "data", run_dir=tmp_path))
    for method, path in calls:
        match = await app.router.resolve(make_mocked_request(method, path, app=app))
        assert match.http_exception is None, (method, path, match.http_exception)


def test_the_script_writes_no_markup_from_data():
    # Log lines, bodies and file contents are untrusted: they go in as text nodes only.
    for name, text in SCRIPTS.items():
        for risky in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
            assert risky not in text, (name, risky)
        # The page's CSP blocks inline style attributes.
        assert 'setAttribute("style"' not in text and "style:" not in text, name


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_pages_pass_their_node_tests():
    # lib, ruleform and i18n: the pure helpers and the languages; pages and pages-i18n:
    # every page on a stand-in DOM, in Chinese and in the default Japanese.
    files = sorted(str(p) for p in (ROOT / "tests" / "js").glob("*.test.mjs"))
    assert len(files) == 5
    result = subprocess.run(
        ["node", "--test", *files],
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
@pytest.mark.parametrize("name", ["app.js", "lib.js", "ruleform.js", "i18n.js", "messages.js"])
def test_scripts_parse(name):
    result = subprocess.run(
        ["node", "--check", str(STATIC / name)], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr


# The fields the page script reads, as tests/js/pages.test.mjs fakes them. When the server's
# answers change shape, this fails before the pages quietly break.
READ_BY_PAGES = {
    "/api/profiles": {"name", "valid", "modes", "rulesets", "status", "command"},
    "/api/profiles/p": {"name", "text", "version", "data", "problems", "status", "command"},
    "/api/templates": {"name", "text", "modes"},
    "/api/rulesets": {"name", "rules", "profiles", "problems"},
    "/api/rulesets/p": {"name", "text", "version", "data", "problems"},
    "/api/snippets/action/slow-3s": {"kind", "name", "source", "text", "version", "problems"},
    "/api/logs/p": set(),
}
STATUS_FIELDS = {"name", "state", "pid", "exit_code", "ports", "started_at", "ended_at", "output"}


async def test_answers_carry_the_fields_the_pages_read(client):
    response = await client.post(
        "/api/profiles",
        json={"template": "reverse-single", "name": "p", "origins": ["http://127.0.0.1:9"]},
    )
    assert response.status == 201, await response.text()
    assert {"name", "version", "ruleset"} <= set(await response.json())
    for path, fields in READ_BY_PAGES.items():
        response = await client.get(path)
        assert response.status == 200, (path, await response.text())
        data = await response.json()
        items = data if isinstance(data, list) else [data]
        for item in items:
            assert fields <= set(item), (path, fields - set(item))
    profile = (await (await client.get("/api/profiles")).json())[0]
    assert STATUS_FIELDS <= set(profile["status"])
    assert {"port"} <= set(profile["modes"][0])
    snippets = await (await client.get("/api/snippets")).json()
    assert set(snippets) == {"match", "action", "combo"}
    assert {"name", "source", "replaces_builtin"} <= set(snippets["action"][0])
    check = await client.post("/api/rulesets/p/check", json={"text": "version: 2\nrules: []\n"})
    assert {"text", "data", "problems"} <= set(await check.json())
    bad = await client.put(
        "/api/rulesets/p", json={"text": "version: 2\nrules: [{}]\n", "version": "x"}
    )
    assert bad.status in (409, 422)
    assert "error" in await bad.json()
