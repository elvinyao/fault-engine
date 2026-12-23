"""The UI's HTTP API (spec §8): profiles and processes, rulesets, snippets, scripts,
requests, verify and logs, plus Server-Sent Events for live requests, process state and
log lines.

There is no login (decision 10A): the UI listens on loopback (published only on the
host's 127.0.0.1). To keep other web pages out, it answers only to local host names, and
every change must be a JSON request from the UI's own origin.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import math
import re
import shlex
import sys
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit

import aiohttp
import yaml
from aiohttp import web

from devtest import reqlog, verify, yamlio
from devtest.launch import addon_script, mitmdump_argv, shell_line
from devtest.loader import (
    SNIPPET_KINDS,
    DataDir,
    builtin_snippets,
    snippet_files,
    valid_snippet_name,
)
from devtest.model import NAME, Profile, ReverseMode
from devtest.procman import ProcessError, ProcessManager
from devtest.templates import (
    TEMPLATES,
    create_profile,
    leftover_rules,
    load_template,
    templates_dir,
)
from devtest.ui.store import Conflict, Invalid, NotFound, Store, problem_json, version_of
from devtest.ui.tail import Follower, last_lines
from devtest.yamlio import FILE_BYTE_LIMIT, ConfigError

logger = logging.getLogger("devtest.ui")

MAX_BODY = 2 * FILE_BYTE_LIMIT
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
POLL = 0.25
HEARTBEAT = 15.0
MAX_REQUESTS = 2000
LOG_FILE = re.compile(r"(requests|mitmdump)\.log(\.([1-9]|10))?|mitmdump\.out")
LOG_WINDOW = 256 * 1024
MAX_MATCHES = 1000
REQUEST_SCAN = 8 * 1024 * 1024
LIVE_LOGS = frozenset({reqlog.REQUESTS_FILE, reqlog.MITMDUMP_FILE, "mitmdump.out"})
DEMO_NAME = "devtest-demo"
DEMO_PATH = "/demo/orders"


@dataclass
class Settings:
    data: Path
    run_dir: Path
    listen_host: str = "127.0.0.1"  # where mitmdump listens; 0.0.0.0 inside the container
    allowed_hosts: tuple[str, ...] = ()  # extra names the UI answers to
    launcher: list[str] | None = None
    stop_timeout: float = 10.0
    poll: float = POLL
    extra: list[str] = field(default_factory=list)


KEY_SETTINGS = web.AppKey("settings", Settings)
KEY_DATA = web.AppKey("data", DataDir)
KEY_STORE = web.AppKey("store", Store)
KEY_PROCS = web.AppKey("procs", ProcessManager)
KEY_CLOSING = web.AppKey("closing", asyncio.Event)
KEY_CA_LOCK = web.AppKey("ca_lock", asyncio.Lock)


class BadRequest(Exception):
    pass


# ---------------------------------------------------------------- helpers


def _json(data: Any, status: int = 200) -> web.Response:
    return web.json_response(data, status=status)


def _error(status: int, message: str, **extra: Any) -> web.Response:
    return _json({"error": message, **extra}, status)


async def _body(request: web.Request, allowed: set[str]) -> dict[str, Any]:
    try:
        body = await request.json() if request.can_read_body else {}
    except (ValueError, LookupError, RecursionError):  # bad JSON, charset or nesting
        raise BadRequest("the body must be JSON") from None
    if not isinstance(body, dict):
        raise BadRequest("the body must be a JSON object")
    unknown = set(body) - allowed
    if unknown:
        raise BadRequest(f"unknown fields: {', '.join(sorted(unknown))}")
    return body


def _text_of(body: dict[str, Any]) -> str:
    """The file text from ``text`` (YAML view) or ``data`` (form editor)."""
    if ("text" in body) == ("data" in body):
        raise BadRequest("give exactly one of text, data")
    if "text" in body:
        if not isinstance(body["text"], str):
            raise BadRequest("text must be a string")
        return body["text"]
    try:
        return yamlio.dump(body["data"])
    except (RecursionError, yaml.YAMLError):
        raise BadRequest("data is nested too deeply") from None


def _version(body: dict[str, Any]) -> str | None:
    if "version" not in body:
        raise BadRequest("version is required (null for a new file)")
    version = body["version"]
    if version is not None and not isinstance(version, str):
        raise BadRequest("version must be a string or null")
    return version


def _optional_str(body: dict[str, Any], key: str) -> str | None:
    value = body.get(key)
    if value is not None and not isinstance(value, str):
        raise BadRequest(f"{key} must be a string")
    return value


def _profile_name(request: web.Request) -> str:
    name = request.match_info["name"]
    if not NAME.fullmatch(name):
        raise NotFound("invalid profile name")
    return name


def _host_of(header: str) -> str | None:
    try:
        host = urlsplit(f"//{header}").hostname
    except ValueError:
        return None
    return host


def _check_text(text: str, kind: str) -> dict[str, Any]:
    """Parse YAML for the editor: data for the form, or problems."""
    try:
        doc = yamlio.Document(text, kind)
    except ConfigError as exc:
        return {"data": None, "problems": [problem_json(p) for p in exc.problems]}
    return {"data": doc.data, "problems": []}


# ---------------------------------------------------------------- middleware


@web.middleware
async def guard(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
) -> web.StreamResponse:
    settings = request.app[KEY_SETTINGS]
    host = _host_of(request.host)
    if host is None or (host not in LOCAL_HOSTS and host not in settings.allowed_hosts):
        return _error(403, "unknown host name")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("Origin")
        if origin is not None and urlsplit(origin).netloc != request.host:
            return _error(403, "cross-origin change refused")
        if request.content_type != "application/json":
            return _error(415, "changes must be sent as application/json")
    try:
        response = await handler(request)
    except BadRequest as exc:
        response = _error(400, str(exc))
    except NotFound as exc:
        response = _error(404, str(exc))
    except Conflict as exc:
        response = _error(409, str(exc))
    except Invalid as exc:
        response = _error(422, "invalid", problems=[problem_json(p) for p in exc.problems])
    except ConfigError as exc:
        response = _error(422, "invalid", problems=[problem_json(p) for p in exc.problems])
    except ProcessError as exc:
        response = _error(409, str(exc), output=exc.output)
    if response.prepared:  # a stream: its headers are already sent
        return response
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault(
        "Content-Security-Policy",
        "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'",
    )
    return response


# ---------------------------------------------------------------- profiles


def _command(request: web.Request, name: str) -> str | None:
    """The equivalent command line, to run the profile without the UI."""
    data = request.app[KEY_DATA]
    try:
        profile = data.load_profile(name)
    except (ConfigError, OSError):
        return None
    argv = mitmdump_argv(
        data.profile_path(name).resolve(),
        profile,
        confdir=request.app[KEY_PROCS].confdir.resolve(),
        listen_host=request.app[KEY_SETTINGS].listen_host,
    )
    return shell_line(argv)


def _running(request: web.Request, name: str, saved: Profile | None) -> dict[str, Any]:
    """What the process runs with, when there is one, and whether the saved file differs.

    The add-on reloads rulesets and log settings itself; ports, origins and mitmdump
    arguments are fixed when mitmdump starts.
    """
    launched = request.app[KEY_PROCS].launched(name)
    if launched is None:
        return {"running_modes": None, "restart_needed": False}
    return {
        "running_modes": launched.model_dump(mode="json")["modes"],
        "restart_needed": saved is not None
        and (launched.modes, launched.mitmdump_args) != (saved.modes, saved.mitmdump_args),
    }


async def list_profiles(request: web.Request) -> web.Response:
    store, procs = request.app[KEY_STORE], request.app[KEY_PROCS]
    out = []
    for name, profile in store.profiles():
        out.append(
            {
                "name": name,
                "valid": profile is not None,
                "modes": profile.model_dump(mode="json")["modes"] if profile else [],
                "rulesets": profile.rulesets if profile else [],
                "status": procs.status(name).to_dict(),
                "command": _command(request, name),
                **_running(request, name, profile),
            }
        )
    return _json(out)


async def get_profile(request: web.Request) -> web.Response:
    name = _profile_name(request)
    result = request.app[KEY_STORE].profile(name)
    result["status"] = request.app[KEY_PROCS].status(name).to_dict()
    result["command"] = _command(request, name)
    return _json(result)


async def check_profile(request: web.Request) -> web.Response:
    name = _profile_name(request)
    text = _text_of(await _body(request, {"text", "data"}))
    result = {"text": text, **_check_text(text, f"profiles/{name}.yaml")}
    if not result["problems"]:
        try:
            request.app[KEY_STORE].check_profile(name, text)
        except Invalid as exc:
            result["problems"] = [problem_json(p) for p in exc.problems]
    return _json(result)


async def put_profile(request: web.Request) -> web.Response:
    name = _profile_name(request)
    body = await _body(request, {"text", "data", "version"})
    version = request.app[KEY_STORE].save_profile(name, _text_of(body), _version(body))
    logger.info("saved profile %s", name)
    running = _running(request, name, request.app[KEY_DATA].load_profile(name))
    return _json({"version": version, "restart_needed": running["restart_needed"]})


async def create_from_template(request: web.Request) -> web.Response:
    body = await _body(request, {"template", "name", "origins", "rules"})
    template, name = body.get("template"), body.get("name")
    origins = body.get("origins", [])
    if not isinstance(template, str) or not isinstance(name, str):
        raise BadRequest("template and name are required strings")
    if not isinstance(origins, list) or not all(isinstance(o, str) for o in origins):
        raise BadRequest("origins must be a list of strings")
    rules = body.get("rules")
    if rules not in (None, "keep", "new"):
        raise BadRequest("rules must be keep or new")
    data = request.app[KEY_DATA]
    if rules is None and NAME.fullmatch(name) and not data.profile_path(name).exists():
        # Rules left by an earlier profile of this name would start to act unasked.
        left = leftover_rules(data, template, name)
        if left != 0:
            return _error(409, f"ruleset {name} already holds rules", existing_rules=left)
    try:
        created = create_profile(data, template, name, origins=origins, rules=rules or "keep")
    except FileExistsError as exc:
        raise Conflict(str(exc)) from None
    except ValueError as exc:  # pydantic's ValidationError is one too
        raise BadRequest(str(exc).splitlines()[0]) from None
    logger.info("created profile %s from %s", name, template)
    text = created.profile.read_text()
    return _json(
        {
            "name": name,
            "version": version_of(text),
            "ruleset": created.ruleset.stem if created.ruleset else None,
            "ruleset_existed": created.ruleset_existed,
        },
        201,
    )


async def delete_profile(request: web.Request) -> web.Response:
    name = _profile_name(request)
    body = await _body(request, {"version"})
    procs = request.app[KEY_PROCS]
    if procs.busy(name):
        raise Conflict(f"stop {name} before deleting it")
    request.app[KEY_STORE].delete_profile(name, _version(body))
    procs.forget(name)
    logger.info("deleted profile %s", name)
    return _json({"deleted": name})


async def start_profile(request: web.Request) -> web.Response:
    name = _profile_name(request)
    await _body(request, set())
    try:
        status = await request.app[KEY_PROCS].start(name)
    except ProcessError as exc:
        # Startup failures also go to stdout, the container's log (spec §9).
        message = f"profile {name} failed to start: {exc}"
        print(message + ("\n" + exc.output.rstrip() if exc.output else ""), flush=True)
        logger.error("%s", message)
        raise
    logger.info("started profile %s (pid %s)", name, status.pid)
    return _json(status.to_dict())


async def stop_profile(request: web.Request) -> web.Response:
    name = _profile_name(request)
    await _body(request, set())
    status = await request.app[KEY_PROCS].stop(name)
    logger.info("stopped profile %s", name)
    return _json(status.to_dict())


async def _control(
    request: web.Request, name: str, method: str, path: str, payload: Any = None
) -> web.Response:
    procs = request.app[KEY_PROCS]
    if procs.status(name).state != "running":
        raise Conflict(f"{name} is not running")
    connector = aiohttp.UnixConnector(path=str(procs.socket_path(name)))
    timeout = aiohttp.ClientTimeout(total=10)
    try:
        async with aiohttp.ClientSession(connector=connector, timeout=timeout) as client:
            async with client.request(method, "http://devtest" + path, json=payload) as response:
                return _json(await response.json(), response.status)
    except (aiohttp.ClientError, OSError, TimeoutError, ValueError) as exc:
        return _error(502, f"{name} did not answer: {type(exc).__name__}")


async def profile_state(request: web.Request) -> web.Response:
    name = _profile_name(request)
    query = {k: request.query[k] for k in ("rule", "limit") if k in request.query}
    suffix = f"?{urlencode(query)}" if query else ""
    return await _control(request, name, "GET", "/state" + suffix)


async def profile_reset(request: web.Request) -> web.Response:
    name = _profile_name(request)
    body = await _body(request, {"rule", "scope"})
    payload = {k: _optional_str(body, k) for k in ("rule", "scope") if body.get(k) is not None}
    return await _control(request, name, "POST", "/reset", payload)


def _demo_origins(request: web.Request) -> tuple[str, str]:
    """This UI over loopback: the family the browser came in on first, then the other one.

    A demo profile made over one family stays the built-in demo when the browser later comes
    in over the other: both name this UI on the same port.
    """
    listener = request.transport.get_extra_info("sockname") if request.transport else None
    if not isinstance(listener, tuple) or len(listener) < 2:
        raise BadRequest("demo requires a TCP UI listener")
    host, port = listener[:2]
    v4, v6 = f"http://127.0.0.1:{port}", f"http://[::1]:{port}"
    return (v6, v4) if ":" in host else (v4, v6)


def _demo_mode(profile: Profile | None, origins: tuple[str, str]) -> ReverseMode:
    if profile and len(profile.modes) == 1 and not profile.mitmdump_args:
        mode = profile.modes[0]
        if isinstance(mode, ReverseMode) and mode.reverse in origins:
            return mode
    raise Conflict("demo profile must use only the built-in demo upstream")


async def start_demo(request: web.Request) -> web.Response:
    await _body(request, set())
    data, procs = request.app[KEY_DATA], request.app[KEY_PROCS]
    origins = _demo_origins(request)
    try:
        create_profile(data, "reverse-single", DEMO_NAME, origins=[origins[0]])
    except FileExistsError:
        pass
    _demo_mode(data.load_profile(DEMO_NAME), origins)
    if procs.status(DEMO_NAME).state != "running":
        await procs.start(DEMO_NAME)
    _demo_mode(procs.launched(DEMO_NAME), origins)
    return _json({"name": DEMO_NAME})


async def send_demo_request(request: web.Request) -> web.Response:
    await _body(request, set())
    procs = request.app[KEY_PROCS]
    if procs.status(DEMO_NAME).state != "running":
        raise Conflict("demo profile is not running")
    mode = _demo_mode(procs.launched(DEMO_NAME), _demo_origins(request))
    try:
        timeout = aiohttp.ClientTimeout(total=5)
        async with aiohttp.ClientSession(
            timeout=timeout, cookie_jar=aiohttp.DummyCookieJar()
        ) as client:
            async with client.get(
                f"http://127.0.0.1:{mode.port}{DEMO_PATH}", allow_redirects=False
            ) as response:
                return _json({"status": response.status})
    except (aiohttp.ClientError, OSError, TimeoutError):
        return _error(502, "demo proxy did not return a response")


async def demo_orders(_: web.Request) -> web.Response:
    return _json({"demo": True, "orders": [{"id": "demo-001", "status": "ready"}]})


async def list_templates(_: web.Request) -> web.Response:
    out = []
    for name in TEMPLATES:
        profile = load_template(name)
        out.append(
            {
                "name": name,
                "text": (templates_dir() / f"{name}.yaml").read_text(),
                "modes": profile.model_dump(mode="json")["modes"],
            }
        )
    return _json(out)


# ---------------------------------------------------------------- rulesets


def _ruleset_name(request: web.Request) -> str:
    name = request.match_info["name"]
    if not NAME.fullmatch(name):
        raise NotFound("invalid ruleset name")
    return name


async def list_rulesets(request: web.Request) -> web.Response:
    return _json(request.app[KEY_STORE].rulesets())


async def get_ruleset(request: web.Request) -> web.Response:
    return _json(request.app[KEY_STORE].ruleset(_ruleset_name(request)))


async def check_ruleset(request: web.Request) -> web.Response:
    name = _ruleset_name(request)
    text = _text_of(await _body(request, {"text", "data"}))
    result: dict[str, Any] = {
        "text": text,
        **_check_text(text, f"rules/{name}.yaml"),
        "rules": None,
    }
    if not result["problems"]:
        try:
            ruleset = request.app[KEY_STORE].check_ruleset(name, text)
            result["rules"] = ruleset.model_dump(mode="json", by_alias=True)["rules"]
        except Invalid as exc:
            result["problems"] = [problem_json(p) for p in exc.problems]
    return _json(result)


async def _reload_users(request: web.Request, ruleset: str | None) -> list[dict[str, Any]]:
    """Ask running profiles to reload now, so the editor sees the result at once."""
    procs, store = request.app[KEY_PROCS], request.app[KEY_STORE]
    results = []
    for name, profile in store.profiles():
        if profile is None or procs.status(name).state != "running":
            continue
        if ruleset is not None and ruleset not in profile.rulesets:
            continue
        try:
            response = await _control(request, name, "POST", "/reload")
        except Conflict:
            continue  # stopped meanwhile: it loads the files when it starts
        body = json.loads(response.body) if isinstance(response.body, bytes) else {}
        results.append({"profile": name, "ok": response.status == 200, "result": body})
    return results


async def put_ruleset(request: web.Request) -> web.Response:
    name = _ruleset_name(request)
    body = await _body(request, {"text", "data", "version"})
    version = request.app[KEY_STORE].save_ruleset(name, _text_of(body), _version(body))
    logger.info("saved ruleset %s", name)
    return _json({"version": version, "reloaded": await _reload_users(request, name)})


async def create_ruleset(request: web.Request) -> web.Response:
    body = await _body(request, {"name"})
    name = body.get("name")
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise BadRequest("name uses letters, digits, _ . - (up to 64)")
    version = request.app[KEY_STORE].save_ruleset(name, "version: 2\nrules: []\n", None)
    logger.info("created ruleset %s", name)
    return _json({"name": name, "version": version}, 201)


async def delete_ruleset(request: web.Request) -> web.Response:
    name = _ruleset_name(request)
    body = await _body(request, {"version"})
    request.app[KEY_STORE].delete_ruleset(name, _version(body))
    logger.info("deleted ruleset %s", name)
    return _json({"deleted": name})


# ---------------------------------------------------------------- snippets


def _snippet_id(request: web.Request) -> tuple[str, str]:
    kind, name = request.match_info["kind"], request.match_info["name"]
    if kind not in SNIPPET_KINDS or not valid_snippet_name(name):
        raise NotFound("unknown snippet")
    return kind, name


async def list_snippets(request: web.Request) -> web.Response:
    return _json(request.app[KEY_STORE].snippets())


async def get_snippet(request: web.Request) -> web.Response:
    return _json(request.app[KEY_STORE].snippet(*_snippet_id(request)))


async def check_snippet_text(request: web.Request) -> web.Response:
    kind, name = _snippet_id(request)
    text = _text_of(await _body(request, {"text", "data"}))
    result = {"text": text, **_check_text(text, f"snippets/{kind}/{name}.yaml")}
    if not result["problems"]:
        try:
            request.app[KEY_STORE].check_snippet(kind, name, text)
        except Invalid as exc:
            result["problems"] = [problem_json(p) for p in exc.problems]
    return _json(result)


async def put_snippet(request: web.Request) -> web.Response:
    kind, name = _snippet_id(request)
    body = await _body(request, {"text", "data", "version"})
    version = request.app[KEY_STORE].save_snippet(kind, name, _text_of(body), _version(body))
    logger.info("saved snippet %s/%s", kind, name)
    return _json({"version": version, "reloaded": await _reload_users(request, None)})


async def delete_snippet(request: web.Request) -> web.Response:
    kind, name = _snippet_id(request)
    body = await _body(request, {"version"})
    request.app[KEY_STORE].delete_snippet(kind, name, _version(body))
    logger.info("deleted snippet %s/%s", kind, name)
    return _json({"deleted": f"{kind}/{name}", "reloaded": await _reload_users(request, None)})


# ---------------------------------------------------------------- scripts


def _scripts(data: DataDir) -> dict[str, Path]:
    """Read-only sources the UI shows, by a stable id (never a client-given path)."""
    found = {"addon/fault.py": addon_script()}
    package = Path(str(resources.files("devtest")))
    for path in sorted(package.rglob("*.py")):
        relative = path.relative_to(package)
        if "_mitmdump" not in relative.parts:
            found[f"devtest/{relative.as_posix()}"] = path
    for root, label in ((builtin_snippets(), "builtin"), (data.snippets, "user")):
        for kind in SNIPPET_KINDS:
            for name, path in snippet_files(root, kind).items():
                found[f"snippets/{label}/{name}.yaml"] = path
    return found


async def list_scripts(request: web.Request) -> web.Response:
    return _json([{"id": key} for key in _scripts(request.app[KEY_DATA])])


async def get_script(request: web.Request) -> web.Response:
    path = _scripts(request.app[KEY_DATA]).get(request.match_info["id"])
    if path is None:
        raise NotFound("unknown script")
    try:
        text = yamlio.read_text(path)
    except ConfigError as exc:
        raise BadRequest(exc.problems[0].message) from None
    return _json({"id": request.match_info["id"], "text": text})


# ---------------------------------------------------------------- requests and verify


def _profile_names(data: DataDir, selected: str | None) -> list[str]:
    if selected is not None:
        if not NAME.fullmatch(selected):
            raise BadRequest("invalid profile name")
        return [selected]
    names = set()
    if data.profiles.is_dir():
        names.update(p.stem for p in data.profiles.glob("*.yaml"))
    if data.logs.is_dir():  # a deleted profile's log is still history
        names.update(p.name for p in data.logs.iterdir() if p.is_dir())
    return sorted(n for n in names if NAME.fullmatch(n))


def _entry_matches(entry: dict[str, Any], rule: str | None, status: str | None) -> bool:
    """``status``: ``503``, ``5xx`` or an outcome such as ``timeout``."""
    if rule is not None:
        hits = entry.get("hits")
        if not isinstance(hits, list) or not any(
            isinstance(h, dict) and h.get("rule") == rule for h in hits
        ):
            return False
    if status is not None:
        actual = str(verify.result_of(entry))
        if status.endswith("xx") and len(status) == 3:
            return isinstance(verify.result_of(entry), int) and actual[0] == status[0]
        return actual == status
    return True


async def recent_requests(request: web.Request) -> web.Response:
    data = request.app[KEY_DATA]
    try:
        limit = int(request.query.get("limit", "200"))
    except ValueError:
        raise BadRequest("limit must be a number") from None
    if not 0 <= limit <= MAX_REQUESTS:
        raise BadRequest(f"limit must be from 0 to {MAX_REQUESTS}")
    rule, status = request.query.get("rule"), request.query.get("status")
    names = _profile_names(data, request.query.get("profile"))
    if not limit:
        return _json([])

    def collect() -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for name in names:
            rows += _recent_entries(data.logs / name, limit, rule, status)
        rows.sort(key=lambda e: str(e.get("ts", "")))
        return rows[-limit:]

    return _json(await asyncio.to_thread(collect))


def _recent_entries(
    folder: Path, limit: int, rule: str | None, status: str | None
) -> list[dict[str, Any]]:
    """Up to ``limit`` matching entries, newest first, reading back into rotated files but
    no more than ``REQUEST_SCAN`` bytes in all."""
    found: list[dict[str, Any]] = []
    budget = REQUEST_SCAN
    files = [reqlog.REQUESTS_FILE] + [
        f"{reqlog.REQUESTS_FILE}.{n}" for n in range(1, reqlog.BACKUP_COUNT + 1)
    ]
    for file in files:
        path = folder / file
        try:
            size = path.stat().st_size
        except OSError:
            continue
        for line in reversed(last_lines(path, 1 << 30, max_bytes=budget)):
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict) and _entry_matches(entry, rule, status):
                found.append(entry)
                if len(found) >= limit:
                    return found
        budget -= size
        if budget <= 0:
            break
    return found


def _statuses(raw: Any) -> list[int | str] | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        return verify.parse_statuses(raw)
    if isinstance(raw, list) and all(isinstance(s, str | int) for s in raw):
        return verify.parse_statuses(",".join(str(s) for s in raw))
    raise ValueError("statuses must be a list or a comma-separated string")


VERIFY_FIELDS = {"profile", "count", "statuses", "min_interval", "since"} | {
    "rule",
    "scope",
    "method",
    "path",
}


async def run_verify(request: web.Request) -> web.Response:
    body = await _body(request, VERIFY_FIELDS)
    profile = body.get("profile")
    if not isinstance(profile, str) or not NAME.fullmatch(profile):
        raise BadRequest("profile is required")
    count = body.get("count")
    if count is not None and (type(count) is not int or count < 0):
        raise BadRequest("count must be a nonnegative integer")
    raw_statuses = body.get("statuses")
    try:
        statuses = _statuses(raw_statuses)
    except ValueError as exc:
        raise BadRequest(str(exc)) from None
    interval = body.get("min_interval")
    if interval is not None and (
        isinstance(interval, bool)
        or not isinstance(interval, int | float)
        or not math.isfinite(interval)
    ):
        raise BadRequest("min_interval must be a number of seconds")
    strings = {k: _optional_str(body, k) for k in ("since", "rule", "scope", "method", "path")}
    folder = request.app[KEY_DATA].logs / profile
    seconds = None if interval is None else float(interval)

    def check() -> dict[str, Any]:  # reads up to 11 files of 10 MB: not on the event loop
        log = verify.read_log(folder)
        return verify.verify(log, count=count, statuses=statuses, min_interval=seconds, **strings)

    try:
        result = await asyncio.to_thread(check)
    except FileNotFoundError:
        raise NotFound(f"no request log for {profile} yet") from None
    except ValueError as exc:
        raise BadRequest(str(exc)) from None
    root = request.app[KEY_DATA].root.resolve()
    argv = ["devtest", "verify", f"--data={root}", f"--profile={profile}"]
    if count is not None:
        argv.append(f"--count={count}")
    if statuses is not None:
        argv.append("--statuses=" + ",".join(str(s) for s in statuses))
    if seconds is not None:
        argv.append(f"--min-interval={seconds!r}")
    for key, value in strings.items():
        if value is not None:
            argv.append(f"--{key}={value}")
    return _json({**result, "command": shlex.join(argv)})


# ---------------------------------------------------------------- logs


def _log_path(request: web.Request) -> Path:
    name = _profile_name(request)
    file = request.match_info["file"]
    if not LOG_FILE.fullmatch(file):
        raise NotFound("unknown log file")
    path = request.app[KEY_DATA].logs / name / file
    if not path.is_file():
        raise NotFound("log file not found")
    return path


async def list_logs(request: web.Request) -> web.Response:
    name = _profile_name(request)
    folder = request.app[KEY_DATA].logs / name
    files = []
    if folder.is_dir():
        for path in sorted(folder.iterdir()):
            if LOG_FILE.fullmatch(path.name) and path.is_file():
                st = path.stat()
                files.append({"name": path.name, "size": st.st_size, "modified": st.st_mtime})
    return _json(files)


async def read_logfile(request: web.Request) -> web.StreamResponse:
    path = _log_path(request)
    if request.query.get("download"):
        return web.FileResponse(
            path,
            headers={
                "Content-Disposition": f'attachment; filename="{path.parent.name}-{path.name}"',
                "Content-Type": "text/plain; charset=utf-8",
            },
        )
    query = request.query.get("q")
    if query:
        needle = query.casefold()

        def search() -> list[str]:
            lines = last_lines(path, 1 << 30, max_bytes=FILE_BYTE_LIMIT * 16)
            return [line for line in lines if needle in line.casefold()]

        matches = await asyncio.to_thread(search)
        return _json({"lines": matches[-MAX_MATCHES:], "truncated": len(matches) > MAX_MATCHES})
    lines = await asyncio.to_thread(last_lines, path, 1 << 30, max_bytes=LOG_WINDOW)
    return _json({"lines": lines, "size": path.stat().st_size})


# ---------------------------------------------------------------- events


class _Stream:
    def __init__(self, response: web.StreamResponse):
        self.response = response
        self.last_write = asyncio.get_running_loop().time()

    async def send(self, event: str, data: str) -> None:
        # A bare CR also ends a line for EventSource: send it as a line break.
        lines = data.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        payload = "".join(f"data: {line}\n" for line in lines)
        await self.response.write(f"event: {event}\n{payload}\n".encode())
        self.last_write = asyncio.get_running_loop().time()

    async def heartbeat(self) -> None:
        if asyncio.get_running_loop().time() - self.last_write >= HEARTBEAT:
            await self.response.write(b": keep-alive\n\n")
            self.last_write = asyncio.get_running_loop().time()


async def _open_stream(request: web.Request) -> _Stream:
    response = web.StreamResponse(
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "X-Content-Type-Options": "nosniff",
        }
    )
    await response.prepare(request)
    return _Stream(response)


async def _run_stream(
    request: web.Request, stream: _Stream, tick: Callable[[], Awaitable[None]]
) -> web.StreamResponse:
    closing = request.app[KEY_CLOSING]
    poll = request.app[KEY_SETTINGS].poll
    try:
        while not closing.is_set():
            await tick()
            await stream.heartbeat()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(closing.wait(), poll)
    except (ConnectionResetError, ConnectionError):
        pass
    return stream.response


async def events(request: web.Request) -> web.StreamResponse:
    """``request`` events (one log line each) and ``status`` events (a profile's process)."""
    data, procs = request.app[KEY_DATA], request.app[KEY_PROCS]
    selected = request.query.get("profile")
    _profile_names(data, selected)  # validates the name
    followers: dict[str, Follower] = {}
    seen: dict[str, dict[str, Any]] = {}
    stream = await _open_stream(request)

    async def tick() -> None:
        names = _profile_names(data, selected)
        for name in names:
            if name not in followers:
                followers[name] = Follower(data.logs / name / reqlog.REQUESTS_FILE)
            for line in followers[name].poll():
                if line.strip():
                    await stream.send("request", line)
        for status in procs.statuses():
            if selected is not None and status.name != selected:
                continue
            current = status.to_dict()
            if seen.get(status.name) != current:
                seen[status.name] = current
                await stream.send("status", json.dumps(current))

    try:
        return await _run_stream(request, stream, tick)
    finally:
        for follower in followers.values():
            follower.close()


async def follow_log(request: web.Request) -> web.StreamResponse:
    path = _log_path(request)
    if path.name not in LIVE_LOGS:
        raise NotFound("only the live log files can be followed")
    follower = Follower(path)
    stream = await _open_stream(request)

    async def tick() -> None:
        for line in follower.poll():
            await stream.send("line", line)

    try:
        return await _run_stream(request, stream, tick)
    finally:
        follower.close()


# ---------------------------------------------------------------- CA and pages


async def ensure_ca(app: web.Application) -> Path:
    """Create mitmproxy's CA once, before any mitmdump starts, so every download and every
    process uses the same one."""
    from mitmproxy.certs import CertStore

    confdir = app[KEY_PROCS].confdir
    async with app[KEY_CA_LOCK]:
        if not (confdir / "mitmproxy-ca-cert.pem").is_file():
            confdir.mkdir(parents=True, exist_ok=True)
            await asyncio.to_thread(CertStore.from_store, confdir, "mitmproxy", 2048)
    return confdir


async def ca_file(request: web.Request) -> web.StreamResponse:
    suffix = request.match_info["suffix"]
    target = (await ensure_ca(request.app)) / f"mitmproxy-ca-cert.{suffix}"
    kind = "application/x-pem-file" if suffix == "pem" else "application/x-x509-ca-cert"
    return web.FileResponse(
        target,
        headers={
            "Content-Type": kind,
            "Content-Disposition": f'attachment; filename="devtest-ca.{suffix}"',
        },
    )


def static_dir() -> Path:
    return Path(str(resources.files("devtest") / "ui" / "static"))


async def index(_: web.Request) -> web.StreamResponse:
    return web.FileResponse(static_dir() / "index.html", headers={"Cache-Control": "no-cache"})


# ---------------------------------------------------------------- the app


def create_app(settings: Settings, procs: ProcessManager | None = None) -> web.Application:
    data = DataDir(settings.data)
    app = web.Application(client_max_size=MAX_BODY, middlewares=[guard])
    app[KEY_SETTINGS] = settings
    app[KEY_DATA] = data
    app[KEY_STORE] = Store(data)
    app[KEY_PROCS] = procs or ProcessManager(
        data,
        run_dir=settings.run_dir,
        listen_host=settings.listen_host,
        launcher=settings.launcher,
        stop_timeout=settings.stop_timeout,
        extra=settings.extra,
    )
    app[KEY_CLOSING] = asyncio.Event()
    app[KEY_CA_LOCK] = asyncio.Lock()

    async def on_startup(app: web.Application) -> None:
        await ensure_ca(app)
        cleaned = await app[KEY_PROCS].cleanup_orphans()
        for name in cleaned:
            logger.warning("stopped mitmdump of %s left from an earlier run", name)

    async def on_shutdown(app: web.Application) -> None:
        app[KEY_CLOSING].set()

    async def on_cleanup(app: web.Application) -> None:
        await app[KEY_PROCS].stop_all()

    app.on_startup.append(on_startup)
    app.on_shutdown.append(on_shutdown)
    app.on_cleanup.append(on_cleanup)

    r = app.router
    r.add_get("/", index)
    r.add_get(DEMO_PATH, demo_orders, allow_head=False)
    r.add_post("/api/demo/start", start_demo)
    r.add_post("/api/demo/send", send_demo_request)
    r.add_get("/ca.{suffix:pem|cer}", ca_file)
    if static_dir().is_dir():
        r.add_static("/static/", static_dir(), follow_symlinks=False)
    r.add_get("/api/templates", list_templates)
    r.add_get("/api/profiles", list_profiles)
    r.add_post("/api/profiles", create_from_template)
    r.add_get("/api/profiles/{name}", get_profile)
    r.add_put("/api/profiles/{name}", put_profile)
    r.add_delete("/api/profiles/{name}", delete_profile)
    r.add_post("/api/profiles/{name}/check", check_profile)
    r.add_post("/api/profiles/{name}/start", start_profile)
    r.add_post("/api/profiles/{name}/stop", stop_profile)
    r.add_get("/api/profiles/{name}/state", profile_state)
    r.add_post("/api/profiles/{name}/reset", profile_reset)
    r.add_get("/api/rulesets", list_rulesets)
    r.add_post("/api/rulesets", create_ruleset)
    r.add_get("/api/rulesets/{name}", get_ruleset)
    r.add_put("/api/rulesets/{name}", put_ruleset)
    r.add_delete("/api/rulesets/{name}", delete_ruleset)
    r.add_post("/api/rulesets/{name}/check", check_ruleset)
    r.add_get("/api/snippets", list_snippets)
    # A name may hold folders (action/elvin/retry-503); /check is POST only, so a snippet
    # that is itself called "check" is still reachable with the other methods.
    r.add_get("/api/snippets/{kind}/{name:.+}", get_snippet)
    r.add_put("/api/snippets/{kind}/{name:.+}", put_snippet)
    r.add_delete("/api/snippets/{kind}/{name:.+}", delete_snippet)
    r.add_post("/api/snippets/{kind}/{name:.+}/check", check_snippet_text)
    r.add_get("/api/scripts", list_scripts)
    r.add_get("/api/scripts/{id:.+}", get_script)
    r.add_get("/api/requests", recent_requests)
    r.add_post("/api/verify", run_verify)
    r.add_get("/api/logs/{name}", list_logs)
    r.add_get("/api/logs/{name}/{file}", read_logfile)
    r.add_get("/api/logs/{name}/{file}/follow", follow_log)
    r.add_get("/api/events", events)
    return app


def configure_logging(data: DataDir) -> None:
    """The UI's own log goes to ``logs/ui.log`` (10 MB x 10), never to stdout."""
    data.logs.mkdir(parents=True, exist_ok=True)
    handler = reqlog.rotating_handler(data.logs / "ui.log")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger("devtest")
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    logging.getLogger("aiohttp").addHandler(handler)


def run(settings: Settings, host: str, port: int) -> None:
    configure_logging(DataDir(settings.data))
    print(f"devtest UI on http://{host}:{port}", file=sys.stderr, flush=True)
    web.run_app(create_app(settings), host=host, port=port, print=None, access_log=None)
