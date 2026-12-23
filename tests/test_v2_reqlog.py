"""Request log lines, credential masking, body cuts and rotation."""

from __future__ import annotations

import base64
import json

from devtest import reqlog
from devtest.engine import Engine
from devtest.loader import SnippetLibrary, parse_ruleset
from devtest.model import LogOptions
from devtest.plan import Request, compile_plan
from devtest.yamlio import Document


def test_credentials_keep_only_their_first_characters():
    assert reqlog.mask("Authorization", "Bearer abcdefghijklmnop") == "Bearer…"
    assert reqlog.mask("COOKIE", "session=0123456789abcdef") == "sessio…"
    assert reqlog.mask("set-cookie", "a=1") == "…"  # too short to show any of it
    assert reqlog.mask("X-Other", "Bearer abcdefghijklmnop") == "Bearer abcdefghijklmnop"
    pairs = reqlog.headers_for_log(
        [("Proxy-Authorization", "Basic dXNlcjpwYXNzd29yZA=="), ("A", "b")]
    )
    assert pairs == [["Proxy-Authorization", "Basic …"], ["A", "b"]]


def test_bodies_are_cut_and_binary_ones_marked():
    assert reqlog.body_for_log(None, 10) is None
    assert reqlog.body_for_log(b"hello", 10) == "hello"
    assert reqlog.body_for_log(b"hello world", 5) == "hello"
    assert reqlog.body_for_log("aé".encode() * 3, 4) == "aéa"  # the cut splits a character
    binary = bytes(range(256))
    assert reqlog.body_for_log(binary, 8) == "base64:" + base64.b64encode(binary[:8]).decode()
    assert reqlog.body_for_log(b"\xff", 8) == "base64:/w=="  # invalid even though not cut
    tricky = b"base64:not really"
    assert reqlog.body_for_log(tricky, 100) == "base64:" + base64.b64encode(tricky).decode()
    assert reqlog.body_for_log(b"", 0) == ""
    assert reqlog.body_for_log(b"a\tb\r\nc", 10) == "a\tb\r\nc"


def test_timestamps_are_utc_with_milliseconds():
    assert reqlog.timestamp(0.25) == "1970-01-01T00:00:00.250Z"


def _decision():
    text = """
version: 2
rules:
  - id: slow
    sequence: [{action: delay_before, seconds: 1}]
  - id: never
    trigger: {start_at: 5}
    sequence: [{action: respond, status: 500}]
  - id: fail
    sequence:
      - actions: [{action: respond, status: 503}, {action: set_header, name: X-A, value: "1"}]
"""
    ruleset = parse_ruleset(Document(text, "rules/main.yaml"), SnippetLibrary())
    engine = Engine(compile_plan(None, [("main", r) for r in ruleset.rules]))
    return engine.on_request(Request("GET", "h", "/", 18001))


def test_the_summary_names_the_winning_rule_and_every_hit():
    summary = reqlog.decision_summary(_decision())
    assert summary["rule"] == "fail" and summary["step"] == 0
    assert summary["actions"] == ["respond", "delay_before", "set_header"]
    assert [(h["rule"], h["outcome"]) for h in summary["hits"]] == [
        ("slow", "triggered"),
        ("never", "before_start"),
        ("fail", "triggered"),
    ]


def test_the_summary_names_rules_whose_terminal_lost():
    assert reqlog.decision_summary(_decision())["shadowed"] == []
    text = """
version: 2
rules:
  - id: first
    sequence: [{action: respond, status: 503}]
  - id: second
    sequence: [{action: timeout, seconds: 1}]
  - id: modifier
    sequence: [{action: delay_before, seconds: 1}]
"""
    ruleset = parse_ruleset(Document(text, "rules/main.yaml"), SnippetLibrary())
    engine = Engine(compile_plan(None, [("main", r) for r in ruleset.rules]))
    summary = reqlog.decision_summary(engine.on_request(Request("GET", "h", "/", 18001)))
    assert summary["rule"] == "first"
    assert summary["shadowed"] == [{"rule": "second", "ruleset": "main"}]


def test_lines_rotate_at_the_size_limit_and_keep_ten(tmp_path, monkeypatch):
    monkeypatch.setattr(reqlog, "MAX_BYTES", 2000)
    log = reqlog.RequestLog(tmp_path / "p", LogOptions())
    for n in range(400):
        log.write({"n": n, "pad": "x" * 100})
    log.close()
    names = {p.name for p in (tmp_path / "p").iterdir()}
    assert names == {"requests.log"} | {f"requests.log.{i}" for i in range(1, 11)}
    for path in (tmp_path / "p").iterdir():
        assert path.stat().st_size <= 2000
        for line in path.read_text().splitlines():
            json.loads(line)  # never a line split across files
    last = [json.loads(x)["n"] for x in (tmp_path / "p" / "requests.log").read_text().splitlines()]
    assert last[-1] == 399


def test_profile_options_drop_headers_or_bodies(tmp_path):
    log = reqlog.RequestLog(tmp_path, LogOptions(headers=False, body=False))
    log.write({"a": 1, "req_headers": [], "resp_headers": [], "req_body": "x", "resp_body": "y"})
    log.options = LogOptions()
    log.write({"a": 2, "req_body": "x"})
    log.close()
    lines = [json.loads(x) for x in (tmp_path / "requests.log").read_text().splitlines()]
    assert lines == [{"a": 1}, {"a": 2, "req_body": "x"}]


def test_a_url_that_is_not_utf8_is_logged_with_its_bytes_escaped(tmp_path):
    log = reqlog.RequestLog(tmp_path, LogOptions())
    raw = "/日本".encode("shift_jis").decode("utf-8", "surrogateescape")
    log.write({"url": f"http://a{raw}", "note": "日本 \ud800"})
    log.close()
    (line,) = (tmp_path / "requests.log").read_text(encoding="utf-8").splitlines()
    assert json.loads(line) == {"url": "http://a/%93%FA%96{", "note": "日本 \ud800"}
