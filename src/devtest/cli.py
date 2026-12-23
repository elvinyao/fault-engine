"""``devtest``: check rules and profiles, explain a request, verify the request log, migrate a
v1 config and print the mitmdump command for a profile.

Exit codes: 0 success; 1 ``verify`` did not match; 2 invalid input or configuration.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import yaml
from pydantic import ValidationError

from devtest import yamlio
from devtest.engine import MAX_EXPLAIN_ORDINAL, Engine
from devtest.launch import mitmdump_argv, mode_spec, shell_line
from devtest.loader import SNIPPET_FOLDERS, SNIPPET_KINDS, DataDir, check_snippet, snippet_files
from devtest.model import NAME, TOKEN, ForwardMode, Profile, ReverseMode, header_name
from devtest.plan import Request, Response, compile_plan
from devtest.yamlio import ConfigError, Problem

VERIFY_POLL = 0.1
DEFAULT_SETTLE = 3.0  # with verify --wait
SECTIONS = ("rules", "profiles", "snippets")


class UsageError(ValueError):
    pass


# ---------------------------------------------------------------- validate


class Report:
    def __init__(self) -> None:
        self.problems: dict[str, None] = {}  # ordered, without repeats
        self.counts = {"profiles": 0, "rulesets": 0, "rules": 0, "snippets": 0}

    def add(self, problems: Sequence[Problem]) -> None:
        for problem in problems:
            self.problems[str(problem)] = None


def _profile(data: DataDir, name: str, report: Report) -> None:
    try:
        profile = data.load_profile(name)
        compile_plan(profile, data.profile_rules(profile))
    except ConfigError as exc:
        report.add(exc.problems)
        return
    except ValueError as exc:
        report.add([Problem(f"profiles/{name}.yaml", (), None, str(exc))])
        return
    report.counts["profiles"] += 1


def _ruleset(data: DataDir, name: str, report: Report) -> None:
    try:
        ruleset = data.load_ruleset(name)
    except ConfigError as exc:
        report.add(exc.problems)
        return
    report.counts["rulesets"] += 1
    report.counts["rules"] += len(ruleset.rules)


def _snippet(data: DataDir, name: str, path: Path, report: Report) -> None:
    """``name`` is the full snippet name, e.g. ``action/elvin/retry-503``."""
    kind = name.partition("/")[0]
    display = f"snippets/{name}.yaml"
    try:
        check_snippet(yamlio.load(path, display), kind, data.library())
    except ConfigError as exc:
        report.add(exc.problems)
        return
    report.counts["snippets"] += 1


SKIPPED = (
    "not loaded: names use letters, digits, _ . - (up to 64), at most "
    f"{SNIPPET_FOLDERS} folders deep, inside the snippets folder"
)


def _named(folder: Path, display: str, report: Report) -> list[Path]:
    files = []
    for path in sorted(folder.glob("*.yaml")) if folder.is_dir() else []:
        if NAME.fullmatch(path.stem):
            files.append(path)
        else:
            message = "file names use letters, digits, _ . - (up to 64)"
            report.add([Problem(f"{display}/{path.name}", (), None, message)])
    return files


def validate_dir(root: Path, report: Report) -> None:
    if not any((root / section).is_dir() for section in SECTIONS):
        raise UsageError(f"{root} has no rules/, profiles/ or snippets/ folder")
    data = DataDir(root)
    for path in _named(data.rules, "rules", report):
        _ruleset(data, path.stem, report)
    for path in _named(data.profiles, "profiles", report):
        _profile(data, path.stem, report)
    for kind in SNIPPET_KINDS:
        found = snippet_files(data.snippets, kind)
        for name, path in found.items():
            _snippet(data, name, path, report)
        # Files the library skips: bad names, too deep, or leading out through a symlink.
        folder = data.snippets / kind
        listed = {path.resolve() for path in found.values()}
        for path in sorted(folder.rglob("*.yaml")) if folder.is_dir() else []:
            if path.is_file() and path.resolve() not in listed:
                report.add(
                    [Problem(f"snippets/{path.relative_to(data.snippets)}", (), None, SKIPPED)]
                )


def _snippet_of(path: Path) -> tuple[DataDir, str] | None:
    """The data folder and full snippet name of a file under snippets/<kind>/..., if any."""
    for kind_folder in path.parents:
        if kind_folder.name in SNIPPET_KINDS and kind_folder.parent.name == "snippets":
            relative = path.relative_to(kind_folder).with_suffix("").as_posix()
            return DataDir(kind_folder.parent.parent), f"{kind_folder.name}/{relative}"
    return None


def validate_file(path: Path, report: Report) -> None:
    path = path.resolve()
    folder, parent = path.parent.name, path.parent.parent
    if path.suffix != ".yaml" or not NAME.fullmatch(path.stem):
        raise UsageError(f"{path.name}: expected <name>.yaml (letters, digits, _ . -)")
    # Snippets first: a sub-folder of a snippet kind may itself be called rules or profiles.
    if snippet := _snippet_of(path):
        data, name = snippet
        if name not in snippet_files(data.snippets, name.partition("/")[0]):
            raise UsageError(f"{path.name}: {SKIPPED}")
        _snippet(data, name, path, report)
    elif folder == "rules":
        _ruleset(DataDir(parent), path.stem, report)
    elif folder == "profiles":
        _profile(DataDir(parent), path.stem, report)
    else:
        raise UsageError(
            f"{path.name}: put it under rules/, profiles/ or snippets/<match|action|combo>/"
        )


def cmd_validate(args: argparse.Namespace) -> int:
    report = Report()
    for target in args.paths or [args.data]:
        path = Path(target)
        if path.is_dir():
            validate_dir(path, report)
        elif path.is_file():
            validate_file(path, report)
        else:
            raise UsageError(f"{target}: not found")
    if report.problems:
        for line in report.problems:
            print(line, file=sys.stderr)
        return 2
    c = report.counts
    print(
        f"valid: {c['profiles']} profiles, {c['rulesets']} rulesets, {c['rules']} rules, "
        f"{c['snippets']} snippets"
    )
    return 0


# ---------------------------------------------------------------- profile lookup


def _load_profile(data: Path, target: str) -> tuple[DataDir, Path, Profile]:
    """``target`` is a profile name in ``<data>/profiles`` or a path to its YAML file."""
    if target.endswith(".yaml"):
        path = Path(target).resolve()
        if path.parent.name != "profiles":
            raise UsageError("a profile file lives in <data>/profiles/")
        store = DataDir(path.parent.parent)
    else:
        store = DataDir(data.resolve())
        path = store.profile_path(target)
    profile = store.load_profile(path.stem)
    return store, path, profile


# ---------------------------------------------------------------- explain


def _fields(entries: list[str], what: str) -> dict[str, list[str]]:
    fields: dict[str, list[str]] = {}
    for entry in entries:
        name, separator, value = entry.partition(":")
        if not separator:
            raise UsageError(f"{what} must use 'Name: value'")
        try:
            key = header_name(name.strip()).lower()
        except ValueError as exc:
            raise UsageError(f"{what}: {exc}") from None
        if any(ord(ch) < 32 and ch != "\t" or ord(ch) == 127 for ch in value):
            raise UsageError(f"{what}: invalid value")
        fields.setdefault(key, []).append(value.strip(" \t"))
    return fields


def _body(text: str | None, file: str | None) -> bytes | None:
    if file is not None:
        return Path(file).read_bytes()
    return text.encode() if text is not None else None


def _mode_for(profile: Profile, listener: int | None, url_port: int | None, absolute: bool):
    """The mode the request arrives on: ``--listener``, else the URL's port, else the only
    forward mode (full URL) or the only reverse mode (path)."""
    port = listener if listener is not None else url_port
    if port is not None:
        found = [m for m in profile.modes if m.port == port]
        if found:
            return found[0]
        if listener is not None:
            raise UsageError(f"the profile has no mode on port {listener}")
    wanted = ForwardMode if absolute else ReverseMode
    candidates = [m for m in profile.modes if isinstance(m, wanted)]
    if len(candidates) == 1:
        return candidates[0]
    kind = "full URL" if absolute else "path-only URL"
    raise UsageError(f"a {kind} needs --listener to pick the mode it arrives on")


def build_request(profile: Profile, args: argparse.Namespace) -> Request:
    method = args.method.upper()
    if not TOKEN.fullmatch(method) or method == "CONNECT":
        raise UsageError("method must be an HTTP token other than CONNECT")
    try:
        url = urlsplit(args.url)
        url_port = url.port
    except ValueError:
        raise UsageError("url is not valid") from None
    absolute = bool(url.scheme)
    if absolute and (url.scheme not in {"http", "https"} or not url.hostname):
        raise UsageError("url must be http(s)://host/path or a path starting with /")
    if not absolute and not args.url.startswith("/"):
        raise UsageError("url must be http(s)://host/path or a path starting with /")
    mode = _mode_for(profile, args.listener, url_port, absolute)
    host = url.hostname or ""
    if isinstance(mode, ReverseMode):
        # mitmproxy rewrites a reverse request to the upstream before the add-on sees it.
        host = urlsplit(mode.reverse).hostname or ""
    query: dict[str, list[str]] = {}
    for key, value in parse_qsl(url.query, keep_blank_values=True):
        query.setdefault(key, []).append(value)
    return Request(
        method=method,
        host=host,
        path=url.path or "/",
        listener=mode.port,
        query=query,
        headers=_fields(args.header, "--header"),
        body=_body(args.body, args.body_file),
        client_ip=args.client_ip,
        mode=mode_spec(mode),
    )


def cmd_explain(args: argparse.Namespace) -> int:
    store, _, profile = _load_profile(args.data, args.profile)
    plan = compile_plan(profile, store.profile_rules(profile))
    request = build_request(profile, args)
    response = None
    if args.status is not None:
        if not 100 <= args.status <= 599:
            raise UsageError("status must be 100-599")
        response = Response(
            args.status,
            _fields(args.response_header, "--response-header"),
            _body(args.response_body, None),
        )
    elif args.response_header or args.response_body is not None:
        raise UsageError("--response-header and --response-body need --status")
    if not math.isfinite(args.elapsed) or args.elapsed < 0:
        raise UsageError("elapsed must be a nonnegative number of seconds")
    result = Engine(plan).explain(request, response, ordinal=args.ordinal, elapsed=args.elapsed)
    result.pop("plan_version", None)
    print(json.dumps({"ordinal": args.ordinal, **result}, indent=2, ensure_ascii=False))
    return 0


# ---------------------------------------------------------------- verify


def cmd_verify(args: argparse.Namespace) -> int:
    from devtest import verify

    if args.log is not None:
        source = Path(args.log)
    elif args.profile is not None:
        if not NAME.fullmatch(args.profile):
            raise UsageError("invalid profile name")
        source = DataDir(Path(args.data)).logs / args.profile
    else:
        raise UsageError("give a log file or folder, or --profile")
    statuses = verify.parse_statuses(args.statuses) if args.statuses is not None else None
    if not math.isfinite(args.wait) or args.wait < 0:
        raise UsageError("wait must be a nonnegative number of seconds")
    settle = args.settle if args.settle is not None else (DEFAULT_SETTLE if args.wait else 0.0)
    if not math.isfinite(settle) or settle < 0:
        raise UsageError("settle must be a nonnegative number of seconds")
    settling = verify.Settling(args.wait, settle, time.monotonic())
    while True:
        # A request is logged when it ends, so one still running is not there yet.
        result = verify.verify(
            verify.read_log(source),
            count=args.count,
            statuses=statuses,
            min_interval=args.min_interval,
            rule=args.rule,
            scope=args.scope,
            method=args.method,
            path=args.path,
            since=args.since,
        )
        if settling.done(result, time.monotonic()):
            break
        time.sleep(VERIFY_POLL)
    print(json.dumps(result, indent=2))
    return 0 if result["matched"] else 1


# ---------------------------------------------------------------- migrate


def cmd_migrate(args: argparse.Namespace) -> int:
    from devtest.migrate import migrate, v1_location
    from devtest.v1.config import load_config

    source = Path(args.config)
    name = args.name or source.stem
    if not NAME.fullmatch(name):
        raise UsageError(f"{name!r} is not a valid name; pass --name")
    try:
        config = load_config(source)
    except ValidationError as exc:
        for error in exc.errors(include_input=False, include_context=False, include_url=False):
            location = v1_location(error["loc"])
            print(f"{source.name}: {location or '<root>'}: {error['msg']}", file=sys.stderr)
        return 2
    except yaml.YAMLError:
        raise UsageError(f"{source.name}: invalid YAML") from None
    result = migrate(config, name=name, first_port=args.first_port)
    if result.problems:
        for problem in result.problems:
            print(problem, file=sys.stderr)
        return 2
    data = DataDir(Path(args.data))
    targets = [
        (data.ruleset_path(name), result.ruleset_text()),
        (data.profile_path(name), result.profile_text()),
    ]
    if args.dry_run:
        for path, text in targets:
            print(f"# {path.parent.name}/{path.name}\n{text}")
    else:
        existing = [p for p, _ in targets if p.exists()]
        if existing and not args.force:
            shown = ", ".join(f"{p.parent.name}/{p.name}" for p in existing)
            raise UsageError(f"{shown} already exists; pass --force to replace")
        for path, text in targets:
            yamlio.atomic_write(path, text)
            print(f"wrote {path}")
    for service, old, new in result.ports:
        print(f"service {service}: port {old} -> {new}")
    for warning in result.warnings:
        print(f"warning: {warning}")
    for note in result.notes:
        print(f"note: {note}")
    return 0


# ---------------------------------------------------------------- command


def cmd_command(args: argparse.Namespace) -> int:
    store, path, profile = _load_profile(args.data, args.profile)
    compile_plan(profile, store.profile_rules(profile))  # refuse what mitmdump would refuse
    argv = mitmdump_argv(
        path,
        profile,
        confdir=Path(args.confdir).resolve() if args.confdir else store.root / "mitmproxy",
        addon=Path(args.addon).resolve() if args.addon else None,
        control_socket=args.control_socket,
        listen_host=args.listen_host,
    )
    print(json.dumps(argv) if args.json else shell_line(argv))
    return 0


# ---------------------------------------------------------------- ui


def cmd_ui(args: argparse.Namespace) -> int:
    import tempfile

    from devtest.ui.app import Settings, run

    if not 1 <= args.port <= 65535:
        raise UsageError("--port must be from 1 to 65535")
    if args.run_dir is None:
        run_dir = Path(tempfile.mkdtemp(prefix="devtest-run-"))  # private, 0700
    else:
        run_dir = args.run_dir
        run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        st = run_dir.lstat()
        # pid files and control sockets live here: nobody else may write to it.
        if run_dir.is_symlink() or st.st_uid != os.getuid() or st.st_mode & 0o022:
            raise UsageError(f"--run-dir {run_dir}: use a folder only you can write to")
    settings = Settings(
        data=args.data,
        run_dir=run_dir,
        listen_host=args.listen_host,
        allowed_hosts=tuple(args.allow_host),
    )
    run(settings, args.host, args.port)
    return 0


# ---------------------------------------------------------------- main


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="devtest", description=__doc__.split("\n\n")[0])
    data = argparse.ArgumentParser(add_help=False)
    data.add_argument(
        "--data",
        type=Path,
        default=os.environ.get("DEVTEST_DATA", "."),
        help="data folder with rules/, profiles/, snippets/ (default: $DEVTEST_DATA or .)",
    )
    sub = root.add_subparsers(dest="command", required=True)

    validate = sub.add_parser("validate", parents=[data], help="Check rules, profiles, snippets")
    validate.add_argument("paths", nargs="*", help="data folders or files (default: --data)")
    validate.set_defaults(run=cmd_validate)

    explain = sub.add_parser("explain", parents=[data], help="What a request would get")
    explain.add_argument("profile", help="profile name or profiles/<name>.yaml")
    explain.add_argument("url", help="http(s)://host/path?query, or /path?query")
    explain.add_argument("--method", default="GET")
    explain.add_argument("--header", action="append", default=[], help="'Name: value'")
    body = explain.add_mutually_exclusive_group()
    body.add_argument("--body")
    body.add_argument("--body-file")
    explain.add_argument("--listener", type=int, help="the port the client connects to")
    explain.add_argument("--client-ip", default="127.0.0.1")
    explain.add_argument(
        "--ordinal",
        type=int,
        default=1,
        help=f"as the n-th matching request of every rule (1-{MAX_EXPLAIN_ORDINAL})",
    )
    explain.add_argument("--elapsed", type=float, default=0.0, help="seconds since the first")
    explain.add_argument("--status", type=int, help="upstream status, for response rules")
    explain.add_argument("--response-header", action="append", default=[])
    explain.add_argument("--response-body")
    explain.set_defaults(run=cmd_explain)

    verify = sub.add_parser("verify", parents=[data], help="Check requests in the request log")
    verify.add_argument("log", nargs="?", help="requests.log or its folder")
    verify.add_argument("--profile", help="read <data>/logs/<profile>/ instead")
    verify.add_argument("--count", type=int)
    verify.add_argument("--statuses", help="e.g. 503,503,200 or timeout,reset,200")
    verify.add_argument("--min-interval", type=float, help="seconds between request starts")
    verify.add_argument("--since", help="only requests from this time, e.g. 2026-12-12T03:00Z")
    verify.add_argument("--rule")
    verify.add_argument("--scope", help="global, header:<value> or ip:<address>")
    verify.add_argument("--method")
    verify.add_argument("--path", help="exact path, without the query")
    verify.add_argument(
        "--wait",
        type=float,
        default=0.0,
        help="seconds to keep reading until it matches (requests are logged when they end)",
    )
    verify.add_argument(
        "--settle",
        type=float,
        help="seconds a match must hold, to catch one request too many "
        f"(default: {DEFAULT_SETTLE:g} with --wait, else 0)",
    )
    verify.set_defaults(run=cmd_verify)

    migrate = sub.add_parser("migrate", parents=[data], help="Convert a v1 config")
    migrate.add_argument("config", help="v1 YAML config")
    migrate.add_argument("--name", help="ruleset and profile name (default: file name)")
    migrate.add_argument("--first-port", type=int, default=18001)
    migrate.add_argument("--force", action="store_true", help="replace existing files")
    migrate.add_argument("--dry-run", action="store_true", help="print instead of writing")
    migrate.set_defaults(run=cmd_migrate)

    command = sub.add_parser("command", parents=[data], help="The mitmdump command")
    command.add_argument("profile", help="profile name or profiles/<name>.yaml")
    command.add_argument("--control-socket")
    command.add_argument(
        "--listen-host",
        default="127.0.0.1",
        help="address the proxy ports listen on (default 127.0.0.1; 0.0.0.0 in a container)",
    )
    command.add_argument("--confdir", help="mitmproxy CA folder (default: <data>/mitmproxy)")
    command.add_argument("--addon", help="fault add-on script (default: the packaged one)")
    command.add_argument("--json", action="store_true", help="print the argv as JSON")
    command.set_defaults(run=cmd_command)

    ui = sub.add_parser("ui", parents=[data], help="Run the web UI that manages mitmdump")
    ui.add_argument("--host", default="127.0.0.1", help="address the UI listens on")
    ui.add_argument("--port", type=int, default=8000)
    ui.add_argument(
        "--run-dir", type=Path, help="pid files and control sockets (default: a temp dir)"
    )
    ui.add_argument(
        "--listen-host",
        default="127.0.0.1",
        help="address the proxy ports listen on (default 127.0.0.1; 0.0.0.0 in a container)",
    )
    ui.add_argument(
        "--allow-host",
        action="append",
        default=[],
        help="another host name the UI answers to (default: localhost names only)",
    )
    ui.set_defaults(run=cmd_ui)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        return args.run(args)
    except ConfigError as exc:
        for problem in exc.problems:
            print(problem, file=sys.stderr)
    except (UsageError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
