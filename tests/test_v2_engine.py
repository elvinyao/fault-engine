"""Engine semantics (spec §3.3, §4, §5) with a fake clock; no network."""

import json
from typing import Any

import pytest

from devtest.engine import Engine, fraction
from devtest.loader import SnippetLibrary, parse_ruleset
from devtest.model import Respond, SetHeader
from devtest.plan import Request, Response, compile_plan
from devtest.yamlio import Document


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def plan_of(text: str):
    ruleset = parse_ruleset(Document("version: 2\n" + text, "rules/t.yaml"), SnippetLibrary())
    return compile_plan(None, [("t", r) for r in ruleset.rules])


def engine_of(text: str, **kwargs):
    clock = Clock()
    return Engine(plan_of(text), clock=clock, **kwargs), clock


def req(path="/v1/orders", method="GET", **kwargs):
    return Request(method=method, host=kwargs.pop("host", "api.example.com"), path=path, **kwargs)


def actions(engine, request=None):
    decision = engine.on_request(request or req())
    effects = decision.effects
    return effects.terminal.action if effects.terminal else "upstream"


def statuses(engine, n, request=None):
    out = []
    for _ in range(n):
        terminal = engine.on_request(request or req()).effects.terminal
        out.append(terminal.status if isinstance(terminal, Respond) else None)
    return out


SEQ = """
rules:
  - id: r
    sequence:
      - {action: respond, status: 503, repeat: 2}
      - {action: respond, status: 500}
"""


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        ("passthrough", [503, 503, 500, None, None, None]),
        ("repeat_last", [503, 503, 500, 500, 500, 500]),
        ("cycle", [503, 503, 500, 503, 503, 500]),
    ],
)
def test_sequence_and_after_sequence(after, expected):
    engine, _ = engine_of(SEQ + f"    after_sequence: {after}\n")
    assert statuses(engine, 6) == expected


def test_start_at_delays_the_sequence():
    engine, _ = engine_of(SEQ + "    trigger: {start_at: 3}\n")
    assert statuses(engine, 5) == [None, None, 503, 503, 500]


def test_every_nth_advances_the_sequence_only_when_triggered():
    engine, _ = engine_of(SEQ + "    trigger: {every_nth: 2}\n")
    assert statuses(engine, 8) == [None, 503, None, 503, None, 500, None, None]


def test_every_nth_counts_from_start_at():
    engine, _ = engine_of(SEQ + "    trigger: {start_at: 2, every_nth: 3}\n")
    assert statuses(engine, 7) == [None, None, None, 503, None, None, 503]


def test_probability_is_deterministic_and_seeded():
    text = SEQ + "    after_sequence: repeat_last\n    trigger: {probability: 0.5, seed: 7}\n"
    a, _ = engine_of(text)
    b, _ = engine_of(text)
    first, second = statuses(a, 200), statuses(b, 200)
    assert first == second
    fired = sum(s is not None for s in first)
    assert 70 < fired < 130
    # The sequence advances only on sampled hits: the first two sampled hits are 503.
    assert [s for s in first if s is not None][:3] == [503, 503, 500]
    other, _ = engine_of(text.replace("seed: 7", "seed: 8"))
    assert statuses(other, 200) != first
    never, _ = engine_of(SEQ + "    trigger: {probability: 0}\n")
    assert statuses(never, 20) == [None] * 20


def test_fraction_is_stable():
    assert fraction(0, "r", "global", 1, "probability") == fraction(
        0, "r", "global", 1, "probability"
    )
    assert 0 <= fraction(1, "r", "s", 2, "x") < 1


def test_fail_for_window_from_first_hit():
    engine, clock = engine_of(
        "rules:\n  - id: r\n    trigger: {window: {fail_for: 30s}}\n"
        "    sequence: [{action: respond, status: 503}]\n    after_sequence: repeat_last\n"
    )
    assert statuses(engine, 2) == [503, 503]
    clock.now += 29.9
    assert statuses(engine, 1) == [503]
    clock.now += 0.2
    assert statuses(engine, 2) == [None, None]


def test_cycle_window():
    engine, clock = engine_of(
        "rules:\n  - id: r\n    trigger: {window: {cycle: {on: 10s, off: 20s}}}\n"
        "    sequence: [{action: respond, status: 503}]\n    after_sequence: repeat_last\n"
    )
    seen = []
    for offset in (0, 5, 10, 25, 30, 35, 41):
        clock.now = 1000.0 + offset
        seen.append(statuses(engine, 1)[0])
    assert seen == [503, 503, None, None, 503, 503, None]


def test_window_off_hits_count_but_do_not_advance():
    engine, clock = engine_of(SEQ + "    trigger: {window: {cycle: {on: 1s, off: 1s}}}\n")
    assert statuses(engine, 1) == [503]
    clock.now += 1.5
    assert statuses(engine, 3) == [None, None, None]
    clock.now += 0.6
    assert statuses(engine, 2) == [503, 500]
    assert engine.snapshot()[0]["count"] == 6 and engine.snapshot()[0]["position"] == 3


def test_scopes_count_separately_and_missing_header_is_global():
    engine, _ = engine_of(SEQ + "    scope: header:X-Test-Run-ID\n")
    run_a = req(headers={"x-test-run-id": ["a"]})
    run_b = req(headers={"x-test-run-id": ["b"]})
    assert statuses(engine, 2, run_a) == [503, 503]
    assert statuses(engine, 1, run_b) == [503]
    assert statuses(engine, 1, run_a) == [500]
    assert statuses(engine, 1, req()) == [503]
    scopes = sorted(row["scope"] for row in engine.snapshot())
    assert scopes == ["global", "header:a", "header:b"]


def test_client_ip_scope_and_long_scope_values_are_hashed():
    engine, _ = engine_of(SEQ + "    scope: client_ip\n")
    assert statuses(engine, 1, req(client_ip="10.0.0.1")) == [503]
    assert statuses(engine, 1, req(client_ip="10.0.0.2")) == [503]
    header_engine, _ = engine_of(SEQ + "    scope: header:X-Run\n")
    header_engine.on_request(req(headers={"x-run": ["x" * 300]}))
    assert header_engine.snapshot()[0]["scope"].startswith("header:sha256:")


def test_modifiers_stack_and_first_terminal_wins():
    engine, _ = engine_of(
        """
rules:
  - id: slow
    sequence:
      - actions:
          - {action: delay_before, seconds: 1}
          - {action: set_header, name: X-A, value: "1"}
  - id: first
    sequence:
      - actions: [{action: delay_before, seconds: 2}, {action: respond, status: 503}]
  - id: second
    sequence:
      - actions:
          - {action: set_header, name: X-B, value: "2"}
          - {action: respond, status: 504}
"""
    )
    decision = engine.on_request(req())
    effects = decision.effects
    assert effects.delay_before == 3.0
    assert effects.terminal_rule == "first" and isinstance(effects.terminal, Respond)
    assert [h.name for h in effects.response_headers if isinstance(h, SetHeader)] == ["X-A", "X-B"]
    assert [h.rule for h in decision.hits] == ["slow", "first", "second"]
    assert effects.shadowed == ["second"]


def test_every_matching_rule_counts_even_when_shadowed():
    engine, _ = engine_of(
        "rules:\n  - id: a\n    sequence: [{action: respond, status: 500}]\n"
        "    after_sequence: repeat_last\n"
        "  - id: b\n    sequence: [{action: respond, status: 501}]\n"
    )
    for _ in range(3):
        engine.on_request(req())
    assert {row["rule"]: row["count"] for row in engine.snapshot()} == {"a": 3, "b": 3}


def test_jitter_is_deterministic_and_bounded():
    text = "rules:\n  - id: r\n    sequence: [{action: delay_before, seconds: 1, jitter: 2}]\n"
    text += "    after_sequence: repeat_last\n"
    a, _ = engine_of(text)
    b, _ = engine_of(text)
    delays = [a.on_request(req()).effects.delay_before for _ in range(20)]
    assert delays == [b.on_request(req()).effects.delay_before for _ in range(20)]
    assert all(1 <= d < 3 for d in delays) and len(set(delays)) > 1


def test_matching_dimensions():
    engine, _ = engine_of(
        """
rules:
  - id: r
    match:
      host: "*.example.com"
      listener: [18001]
      methods: [post]
      path: /v1/orders*
      query: {debug: "1"}
      headers: {X-Tenant: {regex: "^t-"}, X-Skip: {absent: true}}
      body: {json: {"$.user.id": 42}}
    sequence: [{action: respond, status: 503}]
    after_sequence: repeat_last
"""
    )
    body = json.dumps({"user": {"id": 42}}).encode()
    good: dict[str, Any] = dict(
        method="POST",
        host="API.example.com",
        path="/v1/orders/9",
        listener=18001,
        query={"debug": ["0", "1"]},
        headers={"x-tenant": ["t-1"]},
        body=body,
    )
    assert actions(engine, Request(**good)) == "respond"
    changes: list[dict[str, Any]] = [
        {"host": "example.org"},
        {"listener": 18002},
        {"method": "GET"},
        {"path": "/v2/orders"},
        {"query": {"debug": ["0"]}},
        {"headers": {"x-tenant": ["u-1"]}},
        {"headers": {"x-tenant": ["t-1"], "x-skip": ["1"]}},
        {"body": json.dumps({"user": {"id": True}}).encode()},
        {"body": b"not json"},
    ]
    for change in changes:
        assert actions(engine, Request(**(good | change))) == "upstream", change


def test_match_list_is_or():
    engine, _ = engine_of(
        "rules:\n  - id: r\n    match: [{path: /a}, {path: /b}]\n"
        "    sequence: [{action: respond, status: 503}]\n    after_sequence: repeat_last\n"
    )
    assert [actions(engine, req(p)) for p in ("/a", "/b", "/c")] == [
        "respond",
        "respond",
        "upstream",
    ]


def test_body_contains_and_regex_read_only_the_first_mib():
    engine, _ = engine_of(
        "rules:\n  - id: r\n    match: {body: {contains: needle}}\n"
        "    sequence: [{action: respond, status: 503}]\n    after_sequence: repeat_last\n"
    )
    assert actions(engine, req(body=b"hay needle hay")) == "respond"
    assert actions(engine, req(body=b"x" * 1_048_576 + b"needle")) == "upstream"
    regex, _ = engine_of(
        "rules:\n  - id: r\n    match: {body: {regex: 'id=[0-9]+'}}\n"
        "    sequence: [{action: respond, status: 503}]\n    after_sequence: repeat_last\n"
    )
    assert actions(regex, req(body=b"a id=12 b")) == "respond"
    assert actions(regex, req(body=b"\xff\xfe id=x")) == "upstream"


def test_disabled_rules_are_skipped():
    engine, _ = engine_of(SEQ + "    enabled: false\n")
    assert actions(engine) == "upstream" and engine.snapshot() == []


def test_response_phase_and_carried_response_modifiers():
    engine, _ = engine_of(
        """
rules:
  - id: shape
    sequence:
      - actions:
          - {action: slow_body, bytes_per_second: 100}
          - {action: set_header, name: X-Req, value: "1"}
  - id: swap
    phase: response
    match: {response: {status: [2xx], body: {contains: ok}}}
    sequence:
      - actions:
          - {action: delay_after, seconds: 1}
          - {action: respond, status: 500, json_body: {error: injected}}
"""
    )
    request = req()
    first = engine.on_request(request)
    assert first.effects.terminal is None and first.effects.slow_body is not None
    final = engine.on_response(request, Response(200, body=b"all ok"), first)
    effects = final.effects
    assert effects.terminal_rule == "swap" and effects.terminal_phase == "response"
    assert effects.delay_after == 1.0 and effects.slow_body is not None
    assert [h.rule for h in final.hits] == ["shape", "swap"]
    unmatched = engine.on_response(request, Response(404, body=b"ok"), engine.on_request(request))
    assert unmatched.effects.terminal is None


def test_reload_keeps_counters_of_unchanged_rules_only():
    text = (
        "rules:\n  - id: keep\n    sequence: [{action: respond, status: 503}, "
        "{action: respond, status: 500}]\n"
        "  - id: change\n    sequence: [{action: respond, status: 502}]\n"
        "    after_sequence: repeat_last\n"
        "  - id: gone\n    sequence: [{action: passthrough}]\n"
    )
    engine, _ = engine_of(text)
    engine.on_request(req())
    new = text.replace("status: 502", "status: 504").replace(
        "  - id: gone\n    sequence: [{action: passthrough}]\n", ""
    )
    engine.load(plan_of(new))
    assert {r["rule"]: r["count"] for r in engine.snapshot()} == {"keep": 1}
    decision = engine.on_request(req())
    assert decision.effects.terminal_rule == "keep"
    assert (
        isinstance(decision.effects.terminal, Respond) and decision.effects.terminal.status == 500
    )


def test_capacity_evicts_the_least_recently_used(caplog):
    engine, _ = engine_of(SEQ + "    scope: header:X-Run\n", capacity=2)
    for run in ("a", "b", "a", "c"):
        engine.on_request(req(headers={"x-run": [run]}))
    assert sorted(r["scope"] for r in engine.snapshot()) == ["header:a", "header:c"]
    assert "counters_full" in caplog.text


def test_reset_by_rule_and_scope():
    engine, _ = engine_of(SEQ + "    scope: header:X-Run\n")
    for run in ("a", "b"):
        engine.on_request(req(headers={"x-run": [run]}))
    assert engine.reset(rule="r", scope="header:a") == 1
    assert engine.reset() == 1 and engine.snapshot() == []


def test_explain_does_not_change_state_or_echo_values():
    engine, _ = engine_of(
        SEQ
        + "    match: {path: /v1/*, headers: {X-Token: secret-value}}\n"
        + "  - id: other\n    match: {path: /nope}\n    sequence: [{action: passthrough}]\n"
    )
    request = req(headers={"x-token": ["secret-value"]})
    result = engine.explain(request)
    assert engine.snapshot() == []
    assert result["terminal"] == {"rule": "r", "action": "respond"}
    assert result["upstream_called"] is False
    rows = {row["rule"]: row for row in result["candidates"]}
    assert rows["other"]["failures"] == ["path"] and "decision" not in rows["other"]
    assert rows["r"]["decision"]["position"] == 1
    assert "secret" not in json.dumps(result)
    third = engine.explain(request, ordinal=3)
    assert third["candidates"][0]["decision"]["step"] == 1
    with pytest.raises(ValueError):
        engine.explain(request, ordinal=0)


def test_explain_uses_live_counters_and_replays_triggers():
    engine, _ = engine_of(SEQ + "    trigger: {every_nth: 2}\n")
    for _ in range(3):
        engine.on_request(req())
    live = engine.explain(req())["candidates"][0]["decision"]
    assert live["count"] == 4 and live["outcome"] == "triggered" and live["position"] == 2
    replay = engine.explain(req(), ordinal=6)["candidates"][0]["decision"]
    assert replay["position"] == 3 and replay["step"] == 1


def test_explain_skips_response_rules_after_a_request_terminal():
    engine, _ = engine_of(
        "rules:\n  - id: a\n    sequence: [{action: respond, status: 503}]\n"
        "  - id: b\n    phase: response\n    sequence: [{action: respond, status: 500}]\n"
    )
    result = engine.explain(req(), Response(200))
    assert result["terminal"]["rule"] == "a"
    assert "decision" not in result["candidates"][1]  # never reached: no upstream response


# ---------------------------------------------------------------- review follow-ups

MODS = """
rules:
  - id: shape
    sequence:
      - actions:
          - {action: delay_before, seconds: 1}
          - {action: set_header, target: request, name: X-Req, value: "1"}
          - {action: set_header, name: X-Res, value: "1"}
          - {action: patch_json, set: {$.a: 1}}
          - {action: slow_body, bytes_per_second: 100}
          - {action: delay_after, seconds: 2}
  - id: end
    sequence: [%s]
"""


def kinds(mods):
    return sorted(m.action.action for m in mods)


def test_timeout_and_disconnect_drop_every_response_modifier():
    for terminal in ("{action: timeout, seconds: 5}", "{action: disconnect}"):
        engine, _ = engine_of(MODS % terminal)
        effects = engine.on_request(req()).effects
        assert effects.delay_before == 1.0 and len(effects.request_headers) == 1
        assert not effects.touches_response and effects.delay_after == 0
        assert {r for _, r in effects.dropped} == {"no_response"}
        assert kinds(m for m, _ in effects.dropped) == [
            "delay_after",
            "patch_json",
            "set_header",
            "slow_body",
        ]


def test_redirect_keeps_headers_and_delay_but_drops_body_modifiers():
    engine, _ = engine_of(MODS % "{action: redirect, location: /elsewhere}")
    effects = engine.on_request(req()).effects
    assert len(effects.response_headers) == 1 and effects.delay_after == 2.0
    assert effects.slow_body is None and effects.patch_json == []
    assert kinds(m for m, r in effects.dropped if r == "no_body") == ["patch_json", "slow_body"]


def test_respond_keeps_every_modifier():
    engine, _ = engine_of(MODS % "{action: respond, status: 500}")
    effects = engine.on_request(req()).effects
    assert effects.dropped == [] and effects.slow_body is not None
    assert len(effects.patch_json) == 1 and effects.delay_after == 2.0


def test_once_only_modifiers_keep_the_first_and_record_the_rest():
    engine, _ = engine_of(
        "rules:\n"
        "  - id: a\n    sequence: [{action: truncate, after_bytes: 10}]\n"
        "  - id: b\n    sequence: [{action: truncate, after_bytes: 20}]\n"
    )
    effects = engine.on_request(req()).effects
    assert effects.truncate is not None and effects.truncate.after_bytes == 10
    assert [(m.rule, r) for m, r in effects.dropped] == [("b", "duplicate")]


def test_response_phase_is_skipped_after_a_request_terminal_and_runs_once():
    engine, _ = engine_of(
        "rules:\n"
        "  - id: stop\n    match: {path: /stop}\n    sequence: [{action: respond, status: 503}]\n"
        "    after_sequence: repeat_last\n"
        "  - id: late\n    phase: response\n"
        "    sequence: [{action: respond, status: 500}]\n    after_sequence: repeat_last\n"
    )
    request = req(path="/stop")
    first = engine.on_request(request)
    assert engine.on_response(request, Response(503), first) is first
    assert [r["rule"] for r in engine.snapshot()] == ["stop"]
    other = req()
    decided = engine.on_response(other, Response(200), engine.on_request(other))
    assert engine.on_response(other, Response(200), decided) is decided
    assert {r["rule"]: r["count"] for r in engine.snapshot()}["late"] == 1


def test_on_response_does_not_change_the_request_decision():
    engine, _ = engine_of(
        "rules:\n"
        "  - id: a\n    sequence: [{action: delay_after, seconds: 1}]\n"
        "  - id: b\n    phase: response\n    sequence: [{action: delay_after, seconds: 2}]\n"
    )
    request = req()
    first = engine.on_request(request)
    final = engine.on_response(request, Response(200), first)
    assert first.effects.delay_after == 1.0 and final.effects.delay_after == 3.0


def test_request_in_flight_across_reload_keeps_no_counter_for_removed_rules():
    text = "rules:\n  - id: old\n    phase: response\n    sequence: [{action: passthrough}]\n"
    engine, _ = engine_of(text)
    request = req()
    first = engine.on_request(request)
    engine.load(plan_of("rules:\n  - id: new\n    sequence: [{action: passthrough}]\n"))
    final = engine.on_response(request, Response(200), first)
    assert [h.rule for h in final.hits] == ["old"]
    assert engine.snapshot() == []


def test_scope_values_are_prefixed_and_unprintable_ones_hashed():
    engine, _ = engine_of(SEQ + "    scope: header:X-Run\n")
    engine.on_request(req(headers={"x-run": ["global"]}))
    engine.on_request(req(headers={"x-run": ["café"]}))
    engine.on_request(req(headers={"x-run": ["\ud800"]}))
    scopes = sorted(r["scope"] for r in engine.snapshot())
    assert scopes[0] == "header:global"
    assert all(s.startswith("header:sha256:") for s in scopes[1:]) and len(set(scopes)) == 3
    ip, _ = engine_of(SEQ + "    scope: client_ip\n")
    ip.on_request(req(client_ip="10.0.0.1"))
    assert ip.snapshot()[0]["scope"] == "ip:10.0.0.1"


def test_scope_header_name_is_case_insensitive():
    engine, _ = engine_of(SEQ + "    scope: header:X-RUN\n")
    engine.on_request(req(headers={"x-run": ["a"]}))
    assert engine.snapshot()[0]["scope"] == "header:a"


def test_eviction_warning_is_rate_limited(caplog):
    engine, _ = engine_of(SEQ + "    scope: header:X-Run\n", capacity=1)
    for n in range(1003):
        engine.on_request(req(headers={"x-run": [str(n)]}))
    assert caplog.text.count("counters_full") == 2


def test_every_nth_with_probability_samples_only_nth_hits():
    engine, _ = engine_of(
        "rules:\n  - id: r\n    trigger: {every_nth: 3, probability: 0.5, seed: 7}\n"
        "    sequence: [{action: respond, status: 503}]\n    after_sequence: repeat_last\n"
    )
    hits = [engine.on_request(req()).hits[0].outcome for _ in range(60)]
    for n, result in enumerate(hits, start=1):
        if n % 3:
            assert result == "not_nth"
        else:
            assert result in {"triggered", "not_sampled"}
    assert {"triggered", "not_sampled"} <= set(hits)


def test_cycle_repeat_with_start_at():
    engine, _ = engine_of(
        "rules:\n  - id: r\n    trigger: {start_at: 3}\n"
        "    sequence: [{action: respond, status: 503, repeat: 2},\n"
        "               {action: respond, status: 500}]\n"
        "    after_sequence: cycle\n"
    )
    assert statuses(engine, 8) == [None, None, 503, 503, 500, 503, 503, 500]


def test_window_with_start_at():
    engine, clock = engine_of(
        "rules:\n  - id: r\n    trigger: {start_at: 2, window: {fail_for: 1s}}\n"
        "    sequence: [{action: respond, status: 503}]\n    after_sequence: repeat_last\n"
    )
    assert statuses(engine, 2) == [None, 503]
    clock.now += 2
    assert statuses(engine, 1) == [None]


def test_query_and_header_values():
    engine, _ = engine_of(
        "rules:\n  - id: r\n    match: {query: {tag: b}, headers: {X-Mode: {regex: ^t}}}\n"
        "    sequence: [{action: respond, status: 503}]\n    after_sequence: repeat_last\n"
    )
    assert actions(engine, req(query={"tag": ["a", "b"]}, headers={"x-mode": ["test"]})) == (
        "respond"
    )
    assert actions(engine, req(query={"tag": ["a"]}, headers={"x-mode": ["test"]})) == "upstream"
    assert actions(engine, req(query={"tag": ["b"]})) == "upstream"


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (b'{"n": 1}', "respond"),
        (b'{"n": 1.0}', "respond"),
        (b'{"n": true}', "upstream"),
        (b"\xff\xfe", "upstream"),
        (b'{"n": 1, "pad": "' + b"x" * (1 << 20) + b'"}', "upstream"),
    ],
)
def test_json_body_equality(body, expected):
    engine, _ = engine_of(
        "rules:\n  - id: r\n    match: {body: {json: {$.n: 1}}}\n"
        "    sequence: [{action: respond, status: 503}]\n    after_sequence: repeat_last\n"
    )
    assert actions(engine, req(method="POST", body=body)) == expected


def test_explain_ordinal_matches_live_with_probability():
    text = (
        "rules:\n  - id: r\n    trigger: {start_at: 2, every_nth: 2, probability: 0.6, seed: 3}\n"
        "    sequence: [{action: respond, status: 503}, {action: respond, status: 500}]\n"
        "    after_sequence: cycle\n"
    )
    live, _ = engine_of(text)
    replay, _ = engine_of(text)
    for n in range(1, 41):
        expected = live.explain(req())["candidates"][0].get("decision")
        assert replay.explain(req(), ordinal=n)["candidates"][0].get("decision") == expected
        live.on_request(req())


def test_explain_large_ordinal_is_fast_or_refused():
    import time

    text = "rules:\n" + "".join(
        f"  - id: r{i}\n    trigger: {{probability: 0.5}}\n"
        "    sequence: [{action: passthrough}]\n"
        for i in range(10)
    )
    engine, _ = engine_of(text)
    started = time.perf_counter()
    with pytest.raises(ValueError, match="too large"):
        engine.explain(req(), ordinal=100_000)
    assert time.perf_counter() - started < 2
    plain, _ = engine_of(SEQ)
    decision = plain.explain(req(), ordinal=100_000)["candidates"][0]["decision"]
    assert decision["position"] == 100_000 and decision["step"] is None
