"""The ``devtest`` command line, run as a real subprocess (exit codes 0 / 1 / 2)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from devtest import verify
from devtest.loader import DataDir
from devtest.plan import compile_plan

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "tests" / "fixtures" / "scenarios.yaml"  # the v1 example catalogue


def run(*args: str | Path, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "DEVTEST_DATA"}
    return subprocess.run(
        [sys.executable, "-m", "devtest", *map(str, args)],
        capture_output=True,
        text=True,
        cwd=cwd,
        env=env,
        timeout=60,
    )


def make_data(tmp: Path, rules: str, profile: str | None = None) -> Path:
    data = tmp / "data"
    (data / "rules").mkdir(parents=True)
    (data / "profiles").mkdir()
    (data / "rules" / "main.yaml").write_text("version: 2\n" + rules)
    (data / "profiles" / "p.yaml").write_text(
        profile
        or "name: p\nmodes:\n  - reverse: https://api.test\n    port: 18001\n"
        "  - forward: {}\n    port: 18010\nrulesets: [main]\n"
    )
    return data


RULES = """rules:
  - id: retry
    match: {path: /orders, methods: [POST]}
    scope: header:X-Run
    trigger: {start_at: 2}
    sequence:
      - {action: respond, status: 503, repeat: 2}
  - id: slow
    match: {host: "*.test", path: "/slow*"}
    sequence:
      - actions:
          - {action: delay_before, seconds: 1}
          - {action: set_header, name: X-Slow, value: "1"}
  - id: real-500
    phase: response
    match: {path: /status, response: {status: [200]}}
    sequence:
      - {action: respond, status: 500}
"""


# ---------------------------------------------------------------- validate


def test_validate_counts_a_valid_data_folder(tmp_path: Path):
    data = make_data(tmp_path, RULES)
    (data / "snippets" / "action").mkdir(parents=True)
    (data / "snippets" / "action" / "mine.yaml").write_text("action: respond\nstatus: 418\n")
    result = run("validate", "--data", data)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "valid: 1 profiles, 1 rulesets, 3 rules, 1 snippets"
    # The folder can also come from $DEVTEST_DATA or the working directory.
    assert run("validate", cwd=data).returncode == 0


def test_validate_reports_every_problem_with_its_line(tmp_path: Path):
    data = make_data(tmp_path, RULES)
    (data / "rules" / "bad.yaml").write_text(
        "version: 2\nrules:\n  - id: x\n    sequence:\n      - {action: respond, status: 99}\n"
    )
    (data / "profiles" / "q.yaml").write_text(
        "name: q\nmodes:\n  - forward: {}\n    port: 18020\nrulesets: [missing]\n"
    )
    (data / "snippets" / "match").mkdir(parents=True)
    (data / "snippets" / "match" / "m.yaml").write_text("pathx: /a\n")
    (data / "rules" / "bad name.yaml").write_text("version: 2\n")
    result = run("validate", "--data", data)
    assert result.returncode == 2
    err = result.stderr
    assert "rules/bad.yaml:5: rules.0.sequence.0" in err
    assert "rules/missing.yaml: ruleset not found" in err
    assert "snippets/match/m.yaml:1" in err
    assert "bad name.yaml: file names use" in err
    assert result.stdout == ""


def test_validate_reads_snippet_sub_folders(tmp_path: Path):
    data = make_data(tmp_path, RULES)
    nested = data / "snippets" / "action" / "elvin" / "retry-503.yaml"
    nested.parent.mkdir(parents=True)
    nested.write_text("action: respond\nstatus: 503\n")
    # A sub-folder called "rules" under a snippet kind is still a snippet folder.
    odd = data / "snippets" / "match" / "rules" / "orders.yaml"
    odd.parent.mkdir(parents=True)
    odd.write_text("path: /orders\n")
    (data / "rules" / "uses.yaml").write_text(
        "version: 2\nrules:\n  - id: n\n    match: {use: match/rules/orders}\n"
        "    sequence: [{use: action/elvin/retry-503}]\n"
    )
    result = run("validate", "--data", data)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "valid: 1 profiles, 2 rulesets, 4 rules, 2 snippets"
    assert run("validate", nested).returncode == 0
    assert run("validate", odd).returncode == 0
    deep = data / "snippets" / "action" / "a" / "b" / "c" / "d" / "deep.yaml"
    deep.parent.mkdir(parents=True)
    deep.write_text("action: respond\nstatus: 503\n")
    result = run("validate", "--data", data)
    assert result.returncode == 2
    assert "snippets/action/a/b/c/d/deep.yaml: not loaded" in result.stderr
    result = run("validate", deep)
    assert result.returncode == 2 and "at most 3 folders deep" in result.stderr


def test_validate_single_files_and_v1_hint(tmp_path: Path):
    data = make_data(tmp_path, RULES)
    assert run("validate", data / "rules" / "main.yaml").returncode == 0
    assert run("validate", data / "profiles" / "p.yaml").returncode == 0
    (data / "rules" / "old.yaml").write_text(EXAMPLE.read_text())
    result = run("validate", data / "rules" / "old.yaml")
    assert result.returncode == 2
    assert "devtest migrate" in result.stderr
    stray = tmp_path / "stray.yaml"
    stray.write_text("version: 2\n")
    result = run("validate", stray)
    assert result.returncode == 2 and "put it under rules/" in result.stderr
    result = run("validate", tmp_path / "nowhere")
    assert result.returncode == 2 and "not found" in result.stderr
    result = run("validate", tmp_path)  # a folder that is not a data folder
    assert result.returncode == 2 and "has no rules/" in result.stderr


# ---------------------------------------------------------------- explain


def explain(data: Path, *args: str) -> dict:
    result = run("explain", "--data", data, "p", *args)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def by_rule(result: dict) -> dict[str, dict]:
    return {row["rule"]: row for row in result["candidates"]}


def test_explain_counts_and_scope(tmp_path: Path):
    data = make_data(tmp_path, RULES)
    first = explain(data, "/orders", "--method", "post", "--header", "X-Run: secret-run-1")
    assert first["terminal"] is None
    assert by_rule(first)["retry"]["decision"]["outcome"] == "before_start"
    second = explain(data, "/orders", "--method", "POST", "--ordinal", "2")
    assert second["terminal"] == {"rule": "retry", "action": "respond"}
    assert second["upstream_called"] is False
    assert by_rule(second)["slow"]["failures"] == ["path"]
    # Request values are never echoed.
    result = run("explain", "--data", data, "p", "/orders", "--header", "X-Run: secret-run-1")
    assert "secret-run-1" not in result.stdout


def test_explain_host_from_mode_or_url(tmp_path: Path):
    data = make_data(tmp_path, RULES)
    # A path is sent to the reverse mode, so the host is the reverse origin's.
    slow = by_rule(explain(data, "/slow/x"))["slow"]
    assert slow["matches"] and slow["decision"]["actions"] == ["delay_before", "set_header"]
    # A full URL through the forward port keeps its own host.
    other = by_rule(explain(data, "http://example.com/slow"))["slow"]
    assert other["failures"] == ["host"]
    ok = by_rule(explain(data, "https://a.test/slow?x=1", "--listener", "18010"))["slow"]
    assert ok["matches"]
    # A full URL to the reverse port arrives there; its host becomes the upstream's.
    to_reverse = by_rule(explain(data, "http://127.0.0.1:18001/slow"))["slow"]
    assert to_reverse["matches"]


def test_explain_response_phase(tmp_path: Path):
    data = make_data(tmp_path, RULES)
    without = explain(data, "/status")
    assert "decision" not in by_rule(without)["real-500"]
    hit = explain(data, "/status", "--status", "200", "--response-header", "Content-Type: x/y")
    assert hit["terminal"] == {"rule": "real-500", "action": "respond"}
    assert hit["upstream_called"] is True
    miss = explain(data, "/status", "--status", "503")
    assert by_rule(miss)["real-500"]["failures"] == ["response.status"]


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["/x", "--header", "NoColon"], "Name: value"),
        (["/x", "--method", "CONNECT"], "method"),
        (["ftp://h/x"], "url must be"),
        (["relative"], "url must be"),
        (["/x", "--listener", "18099"], "no mode on port"),
        (["/x", "--ordinal", "0"], "ordinal"),
        (["/x", "--response-body", "x"], "need --status"),
        (["/x", "--status", "42"], "status"),
        (["/x", "--elapsed", "nan"], "elapsed"),
    ],
)
def test_explain_rejects_bad_input(tmp_path: Path, args: list[str], message: str):
    data = make_data(tmp_path, RULES)
    result = run("explain", "--data", data, "p", *args)
    assert result.returncode == 2
    assert message in result.stderr
    assert "Traceback" not in result.stderr


def test_explain_needs_a_listener_with_two_reverse_modes(tmp_path: Path):
    data = make_data(
        tmp_path,
        RULES,
        "name: p\nmodes:\n  - reverse: https://a.test\n    port: 18001\n"
        "  - reverse: https://b.test\n    port: 18002\nrulesets: [main]\n",
    )
    result = run("explain", "--data", data, "p", "/slow")
    assert result.returncode == 2 and "--listener" in result.stderr
    result = run("explain", "--data", data, "p", "http://a.test/slow")
    assert result.returncode == 2 and "--listener" in result.stderr
    assert by_rule(explain(data, "http://localhost:18002/slow"))["slow"]["matches"]
    assert by_rule(explain(data, "/slow", "--listener", "18002"))["slow"]["matches"]
    result = run("explain", "--data", data, "nope", "/slow")
    assert result.returncode == 2 and "profile not found" in result.stderr


# ---------------------------------------------------------------- verify


def entry(ts: str, ident: str, status: int | None, outcome: str = "response", **extra) -> str:
    row = {
        "ts": ts,
        "id": ident,
        "method": "GET",
        "url": "http://api.test/orders?x=1",
        "status": status,
        "outcome": outcome,
        "hits": [{"rule": "retry", "scope": "header:run-1"}],
        **extra,
    }
    return json.dumps(row)


def write_log(folder: Path) -> Path:
    folder.mkdir(parents=True)
    # Rotated files hold older lines; the live file the newest.
    (folder / "requests.log.1").write_text(
        entry("2026-12-12T03:00:00.000Z", "a", 503)
        + "\n"
        + entry("2026-12-12T03:00:01.000Z", "b", 503)
        + "\n"
    )
    (folder / "requests.log").write_text(
        # Written when it finished, so after a request that started later.
        entry("2026-12-12T03:00:03.500Z", "d", None, "timeout")
        + "\n"
        + entry("2026-12-12T03:00:02.000Z", "c", 200)
        + "\n"
        + entry("2026-12-12T03:00:04.000Z", "e", 200, hits=[])
        + "\n"
    )
    return folder


def test_verify_count_statuses_and_intervals(tmp_path: Path):
    logs = write_log(tmp_path / "logs" / "p")
    result = run("verify", logs, "--rule", "retry", "--statuses", "503,503,200,timeout")
    assert result.returncode == 0, result.stdout
    report = json.loads(result.stdout)
    assert report["actual"] == {
        "count": 4,
        "statuses": [503, 503, 200, "timeout"],
        "intervals_seconds": [1.0, 1.0, 1.5],
    }
    assert report["files"] == 2
    ok = run("verify", logs / "requests.log", "--count", "5", "--min-interval", "0.5")
    assert ok.returncode == 0, ok.stdout
    # --profile reads <data>/logs/<profile>.
    assert run("verify", "--data", tmp_path, "--profile", "p", "--count", "5").returncode == 0


def test_verify_mismatch_exits_1(tmp_path: Path):
    logs = write_log(tmp_path / "logs")
    result = run("verify", logs, "--count", "2", "--statuses", "503,200", "--min-interval", "1.2")
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report["failures"] == ["count", "statuses", "min_interval"]
    assert report["matched"] is False


def test_verify_filters(tmp_path: Path):
    logs = write_log(tmp_path / "logs")

    def count(*args: str) -> int:
        result = run("verify", logs, "--count", "0", *args)
        return json.loads(result.stdout)["actual"]["count"]

    assert count("--since", "2026-12-12T03:00:01.5Z") == 3
    assert count("--since", "2026-12-12T12:00:01+09:00") == 4
    assert count("--scope", "header:run-1") == 4
    assert count("--scope", "header:other") == 0
    assert count("--scope", "global") == 0
    assert count("--method", "post") == 0
    assert count("--path", "/orders") == 5
    assert count("--path", "/other") == 0


def test_verify_unusable_lines(tmp_path: Path):
    logs = write_log(tmp_path / "logs")
    with (logs / "requests.log").open("a") as stream:
        stream.write('{"ts": "2026-12-12T03:00:05Z", "id": "f", "outco')  # still being written
    assert run("verify", logs, "--count", "5").returncode == 0
    # A corrupt line, or one written without details, could be any request.
    old = logs / "requests.log.1"
    first, second = old.read_text().splitlines(keepends=True)
    fallback = '{"ts": "2026-12-12T03:00:00.5Z", "log_error": "x"}\n'
    old.write_text("garbage\n" + first + fallback + second)
    result = run("verify", logs, "--count", "5")
    assert result.returncode == 1
    report = json.loads(result.stdout)
    assert report["failures"] == [] and report["incomplete_reasons"] == ["unreadable_lines"]
    assert report["unreadable_lines"] == 2
    # A line counts only if it may hold a request from --since on: the next usable line's
    # request ended after that time.
    later = run("verify", logs, "--count", "3", "--since", "2026-12-12T03:00:01.9Z")
    assert later.returncode == 0, later.stdout
    since = run("verify", logs, "--count", "4", "--since", "2026-12-12T03:00:00.5Z")
    assert json.loads(since.stdout)["unreadable_lines"] == 1


def test_verify_full_rotation_means_history_may_be_lost(tmp_path: Path):
    logs = write_log(tmp_path / "logs")
    for n in range(2, 11):
        (logs / f"requests.log.{n}").write_text("")
    (logs / "requests.log.10").write_text(entry("2026-12-12T02:59:00.000Z", "z", 200) + "\n")
    result = run("verify", logs, "--count", "6")
    assert result.returncode == 1
    assert json.loads(result.stdout)["incomplete_reasons"] == ["history_lost"]
    # Nothing is missing from a start time the oldest file still covers.
    since = run("verify", logs, "--count", "5", "--since", "2026-12-12T03:00:00Z")
    assert since.returncode == 0, since.stdout


def test_verify_waits_for_requests_still_running(tmp_path: Path):
    logs = write_log(tmp_path / "logs")
    env = {k: v for k, v in os.environ.items() if k != "DEVTEST_DATA"}
    process = subprocess.Popen(
        [sys.executable, "-m", "devtest", "verify", str(logs), "--count", "6", "--wait", "20"],
        stdout=subprocess.PIPE,
        text=True,
        env=env,
    )
    time.sleep(1.0)
    with (logs / "requests.log").open("a") as stream:
        stream.write(entry("2026-12-12T03:00:09.000Z", "late", 200) + "\n")
    out, _ = process.communicate(timeout=30)
    assert process.returncode == 0, out
    assert json.loads(out)["actual"]["count"] == 6
    quick = run("verify", logs, "--count", "7", "--wait", "0.3")
    assert quick.returncode == 1
    assert run("verify", logs, "--count", "7", "--wait", "nan").returncode == 2


def test_verify_an_interval_alone_needs_two_requests(tmp_path: Path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "requests.log").write_text("")
    check = ("verify", logs, "--min-interval", "0.5")
    none = run(*check)
    assert none.returncode == 1 and json.loads(none.stdout)["failures"] == ["min_interval"]
    (logs / "requests.log").write_text(entry("2026-12-12T03:00:00.000Z", "a", 503) + "\n")
    assert run(*check).returncode == 1
    # One request is what was asked for: there is no interval that could be too short.
    assert run(*check, "--count", "1").returncode == 0


def test_verify_wait_notices_one_request_too_many(tmp_path: Path):
    logs = write_log(tmp_path / "logs")
    env = {k: v for k, v in os.environ.items() if k != "DEVTEST_DATA"}

    def late(count: int, *args: str) -> tuple[int, dict]:
        """verify starts while the log holds what it wants; another request comes after."""
        process = subprocess.Popen(
            [sys.executable, "-m", "devtest", "verify", str(logs), "--count", str(count), *args],
            stdout=subprocess.PIPE,
            text=True,
            env=env,
        )
        time.sleep(1.5)
        with (logs / "requests.log").open("a") as stream:
            stream.write(entry("2026-12-12T03:00:09.000Z", f"late-{count}", 200) + "\n")
        out, _ = process.communicate(timeout=30)
        return process.returncode, json.loads(out)

    code, report = late(5, "--wait", "3")
    assert code == 1 and report["actual"]["count"] == 6
    # No request expected: the whole of --wait is watched, whatever --settle says.
    code, report = late(0, "--path", "/orders", "--since", "2026-12-12T03:00:08Z", "--wait", "3")
    assert code == 1 and report["failures"] == ["count"]
    assert run("verify", logs, "--count", "5", "--settle", "-1").returncode == 2


def test_verify_settling_decides_when_a_repeated_check_ends():
    def result(matched: bool, count: int = 3) -> dict:
        return {"matched": matched, "actual": {"count": count}}

    settling = verify.Settling(wait=10, settle=1, now=0)
    assert not settling.done(result(False), 0)
    assert not settling.done(result(True), 2)
    assert not settling.done(result(False), 2.5)  # one more came: start over
    assert not settling.done(result(True), 9.5) and settling.done(result(True), 10.5)
    assert verify.Settling(wait=10, settle=1, now=0).done(result(False), 10)
    assert verify.Settling(wait=0, settle=0, now=0).done(result(True), 0)
    none = verify.Settling(wait=10, settle=0, now=0)
    assert not none.done(result(True, 0), 9) and none.done(result(True, 0), 10)


def test_verify_scope_matches_the_engine_key_for_any_value():
    from devtest.engine import scope_of
    from devtest.model import Rule
    from devtest.plan import CompiledRule, Request
    from devtest.verify import scope_filter

    rule = CompiledRule.compile(
        "r",
        Rule.model_validate(
            {"id": "x", "scope": "header:X-Run", "sequence": [{"action": "passthrough"}]}
        ),
    )
    for value in ("run-1", "テスト", "x" * 300):
        # The add-on reads header bytes as Latin-1.
        wire = value.encode("utf-8").decode("latin-1")
        expected = scope_of(rule, Request("GET", "h", "/", headers={"x-run": [wire]}))
        assert scope_filter(f"header:{value}") == expected


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--count", "1", "--statuses", "200,200"], "count entries"),
        (["--statuses", "200,boom"], "one of"),
        (["--count", "1", "--since", "2026-12-12T03:00:00"], "zone"),
        (["--count", "1", "--since", "yesterday"], "ISO 8601"),
        (["--count", "1", "--scope", "tenant"], "scope"),
        (["--count", "1", "--path", "orders"], "path"),
        (["--min-interval", "-1"], "nonnegative"),
        ([], "at least one"),
    ],
)
def test_verify_rejects_bad_input(tmp_path: Path, args: list[str], message: str):
    logs = write_log(tmp_path / "logs")
    result = run("verify", logs, *args)
    assert result.returncode == 2
    assert message in result.stderr


def test_verify_without_a_log(tmp_path: Path):
    result = run("verify", tmp_path / "none", "--count", "1")
    assert result.returncode == 2 and "no request log" in result.stderr
    result = run("verify", "--count", "1")
    assert result.returncode == 2 and "--profile" in result.stderr


# ---------------------------------------------------------------- migrate


def test_migrate_the_v1_examples_loads_as_v2(tmp_path: Path):
    data = tmp_path / "data"
    result = run("migrate", EXAMPLE, "--data", data, "--name", "orders")
    assert result.returncode == 0, result.stderr
    assert "service orders: port 8080 -> 18001" in result.stdout
    assert "service inventory: port 8081 -> 18002" in result.stdout
    assert "sampled-unavailable: a hit that is not sampled" in result.stdout
    assert "not used in v2: admin, state, limits" in result.stdout
    # v1 used the first matching rule; v2 applies them all.
    assert (
        "warning: maintenance-health-exception and maintenance-window can match the same "
        "request: v1 used only maintenance-health-exception; maintenance-window's action now "
        "applies where maintenance-health-exception let requests through"
    ) in result.stdout
    assert "warning: retry-twice" not in result.stdout  # distinct literal paths
    store = DataDir(data)
    profile = store.load_profile("orders")
    plan = compile_plan(profile, store.profile_rules(profile))
    assert len(plan.rules) == 33
    by_id = {r.id: r.rule for r in plan.rules}
    assert [m.model_dump() for m in profile.modes] == [
        {"reverse": "http://127.0.0.1:9000", "port": 18001},
        {"reverse": "http://127.0.0.1:9001", "port": 18002},
    ]
    assert by_id["inventory-cycle"].match[0].listener == [18002]
    assert by_id["tcp-reset"].sequence[0].actions[0].model_dump() == {
        "action": "disconnect",
        "mode": "reset",
    }
    assert by_id["disconnect"].sequence[0].actions[0].model_dump() == {
        "action": "disconnect",
        "mode": "close",
    }
    assert by_id["write-then-error"].phase == "response"
    assert by_id["write-then-reset"].sequence[0].actions[0].model_dump() == {
        "action": "disconnect",
        "mode": "reset",
    }
    slow = [a.action for a in by_id["slow-mock"].sequence[0].actions]
    assert slow == ["delay_before", "respond"]
    assert by_id["retry-twice"].scope == "header:X-Test-Run-ID"
    assert by_id["retry-twice"].sequence[0].repeat == 2
    assert by_id["recovery-cycle"].trigger.start_at == 3
    assert by_id["recovery-cycle"].after_sequence == "cycle"
    assert by_id["sampled-unavailable"].trigger.probability == 0.25
    # The migrated files pass validate, and explain gives the v1 answer.
    assert run("validate", data).returncode == 0
    report = run("explain", "--data", data, "orders", "/retry", "--listener", "18001")
    assert json.loads(report.stdout)["terminal"] == {"rule": "retry-twice", "action": "respond"}


def test_migrate_refuses_to_overwrite(tmp_path: Path):
    data = tmp_path / "data"
    assert run("migrate", EXAMPLE, "--data", data, "--name", "o").returncode == 0
    (data / "rules" / "o.yaml").write_text("version: 2\nrules: []\n")
    again = run("migrate", EXAMPLE, "--data", data, "--name", "o")
    assert again.returncode == 2 and "--force" in again.stderr
    assert (data / "rules" / "o.yaml").read_text() == "version: 2\nrules: []\n"
    assert run("migrate", EXAMPLE, "--data", data, "--name", "o", "--force").returncode == 0
    assert "retry-twice" in (data / "rules" / "o.yaml").read_text()


def test_migrate_dry_run_and_names(tmp_path: Path):
    data = tmp_path / "data"
    result = run("migrate", EXAMPLE, "--data", data, "--dry-run")
    assert result.returncode == 0
    assert "# rules/scenarios.yaml\nversion: 2" in result.stdout
    assert "# profiles/scenarios.yaml\nname: scenarios" in result.stdout
    assert not data.exists()
    bad = run("migrate", EXAMPLE, "--data", data, "--name", "no good")
    assert bad.returncode == 2 and "--name" in bad.stderr
    port = run("migrate", EXAMPLE, "--data", data, "--first-port", "80")
    assert port.returncode == 2 and "18000-18099" in port.stderr


V1 = """version: 1
services:
  - {id: api, port: 18005, upstream: http://127.0.0.1:9000}
  - {id: other, port: 8000, upstream: https://example.com}
rules:
"""


def test_migrate_paths_ports_and_lossy_steps(tmp_path: Path):
    source = tmp_path / "v1.yaml"
    source.write_text(
        V1
        + """  - id: star
    service: other
    match: {path: "/a*b.c", headers: {X-A: "1"}, query: {q: "2"}}
    sequence:
      - {action: timeout, seconds: 2, jitter_seconds: 1}
      - {action: respond, status: 200, jitter_seconds: 0.5}
      - {action: delay_before, seconds: 1, repeat: 3}
  - id: after
    service: api
    sequence:
      - {action: respond_after, status: 502, delay_seconds: 1, body: x, repeat: 2}
      - {action: delay_after, seconds: 1}
"""
    )
    data = tmp_path / "data"
    result = run("migrate", source, "--data", data, "--name", "m")
    assert result.returncode == 0, result.stderr
    # A port already in the pool stays; others take the next free one.
    assert "service api: port 18005 -> 18005" in result.stdout
    assert "service other: port 8000 -> 18001" in result.stdout
    assert "star: timeout has no jitter in v2" in result.stdout
    assert "star: a delay of 0 with jitter" in result.stdout
    store = DataDir(data)
    rules = {r.id: r for _, r in store.profile_rules(store.load_profile("m"))}
    star = rules["star"]
    assert star.match[0].path is None and star.match[0].path_regex == r"/a\*b\.c"
    plan = compile_plan(None, [("m", star)])
    from devtest.plan import Request

    literal = Request("GET", "h", "/a*b.c", 18001, {"q": ["2"]}, {"x-a": ["1"]})
    assert plan.rules[0].failures(literal) == []
    assert plan.rules[0].failures(Request("GET", "h", "/aXb.c", 18001, {"q": ["2"]})) != []
    after = rules["after"]
    assert after.phase == "response"
    step = after.sequence[0]
    assert step.repeat == 2
    assert [a.action for a in step.actions] == ["delay_after", "respond"]


def test_migrate_reports_rules_it_cannot_convert(tmp_path: Path):
    source = tmp_path / "v1.yaml"
    source.write_text(
        V1
        + """  - id: mixed
    service: api
    sequence:
      - {action: respond, status: 503}
      - {action: reset_after}
"""
    )
    result = run("migrate", source, "--data", tmp_path / "data")
    assert result.returncode == 2
    assert "mixed: mixes request-only steps (respond)" in result.stderr
    assert not (tmp_path / "data").exists()


def test_migrate_reports_invalid_v1_without_values(tmp_path: Path):
    source = tmp_path / "v1.yaml"
    source.write_text(
        V1 + "  - id: bad\n    service: api\n    match: {headers: {X-Secret-Name: 1}}\n"
        "    sequence: [{action: respond, status: 200}]\n"
    )
    result = run("migrate", source, "--data", tmp_path / "data")
    assert result.returncode == 2
    assert "v1.yaml: rules.0.match.headers" in result.stderr
    assert "X-Secret-Name" not in result.stderr
    source.write_text("services: [\n")
    result = run("migrate", source, "--data", tmp_path / "data")
    assert result.returncode == 2 and "invalid YAML" in result.stderr
    result = run("migrate", tmp_path / "missing.yaml", "--data", tmp_path / "data")
    assert result.returncode == 2 and "Traceback" not in result.stderr


# ---------------------------------------------------------------- command


def test_command_prints_the_mitmdump_line(tmp_path: Path):
    data = make_data(
        tmp_path,
        RULES,
        "name: p\nmodes:\n  - reverse: https://api.test\n    port: 18001\n"
        "  - forward: {}\n    port: 18010\nrulesets: [main]\n"
        "mitmdump_args: [--set, connection_strategy=lazy]\n",
    )
    result = run("command", "--data", data, "p", "--json", "--control-socket", "/run/p.sock")
    assert result.returncode == 0, result.stderr
    argv = json.loads(result.stdout)
    profile = str((data / "profiles" / "p.yaml").resolve())
    assert argv[:3] == ["mitmdump", "-q", "-s"]
    assert Path(argv[3]).name == "fault.py" and Path(argv[3]).is_file()
    assert argv[4:] == [
        "--set", f"devtest_profile={profile}",
        "--mode", "reverse:https://api.test@18001",
        "--mode", "regular@18010",
        "--set", "listen_host=127.0.0.1",
        "--set", "http2=false",
        "--set", f"confdir={(data / 'mitmproxy').resolve()}",
        "--set", "devtest_control_socket=/run/p.sock",
        "--set", "connection_strategy=lazy",
    ]  # fmt: skip
    line = run("command", data / "profiles" / "p.yaml")
    assert line.returncode == 0
    assert line.stdout.startswith("mitmdump -q -s ")
    assert "--mode reverse:https://api.test@18001 --mode regular@18010" in line.stdout
    wide = run("command", "--data", data, "p", "--listen-host", "0.0.0.0")
    assert "--set listen_host=0.0.0.0" in wide.stdout


def test_command_refuses_a_profile_mitmdump_would_refuse(tmp_path: Path):
    data = make_data(tmp_path, "rules:\n  - id: x\n")
    result = run("command", "--data", data, "p")
    assert result.returncode == 2 and "rules/main.yaml" in result.stderr
    result = run("command", "--data", data, "../p")
    assert result.returncode == 2 and "invalid profile name" in result.stderr
    stray = tmp_path / "p.yaml"
    stray.write_text("name: p\n")
    result = run("command", stray)
    assert result.returncode == 2 and "profiles/" in result.stderr


def test_console_script_is_declared():
    text = (ROOT / "pyproject.toml").read_text()
    assert 'devtest = "devtest.cli:main"' in text
    result = run("--help")
    assert result.returncode == 0
    for name in ("validate", "explain", "verify", "migrate", "command"):
        assert name in result.stdout
