"""v2 rule, action and profile models (resolved documents, no snippets)."""

import pytest
from pydantic import ValidationError

from devtest.jsonpath import get, json_equal, parse_path, remove, retype, set_value
from devtest.model import DelayBefore, Profile, Respond, ReverseMode, Rule, Ruleset, Step, Timeout
from devtest.patterns import compile_glob, compile_regex


def rule(**fields):
    base = {"id": "r1", "sequence": [{"action": "respond", "status": 503}]}
    return Rule.model_validate(base | fields)


def test_minimal_rule_defaults():
    r = rule()
    assert r.enabled and r.phase == "request" and r.scope == "global"
    assert r.trigger.start_at == 1 and r.trigger.every_nth == 0 and r.trigger.probability == 1.0
    assert r.after_sequence == "passthrough"
    assert len(r.match) == 1 and r.match[0].path is None
    assert r.sequence[0].repeat == 1 and r.sequence[0].actions[0].action == "respond"


def test_step_shorthand_and_combined_step():
    s = Step.model_validate({"action": "timeout", "seconds": "10s", "repeat": 3})
    timeout = s.actions[0]
    assert s.repeat == 3 and isinstance(timeout, Timeout) and timeout.seconds == 10.0
    combined = Step.model_validate(
        {
            "actions": [
                {"action": "delay_before", "seconds": 2},
                {"action": "respond", "status": 503},
            ]
        }
    )
    assert [a.action for a in combined.actions] == ["delay_before", "respond"]


@pytest.mark.parametrize(
    ("value", "seconds"), [("500ms", 0.5), ("30s", 30.0), ("2m", 120.0), ("1h", 3600.0), (1.5, 1.5)]
)
def test_durations(value, seconds):
    action = Step.model_validate({"action": "delay_before", "seconds": value}).actions[0]
    assert isinstance(action, DelayBefore) and action.seconds == seconds


@pytest.mark.parametrize("value", ["2 hours", "-1s", "0", True, "3601s"])
def test_bad_durations(value):
    with pytest.raises(ValidationError):
        Step.model_validate({"action": "timeout", "seconds": value})


@pytest.mark.parametrize(
    "actions",
    [
        [{"action": "respond", "status": 500}, {"action": "disconnect"}],
        [{"action": "passthrough"}, {"action": "delay_before", "seconds": 1}],
        [{"action": "timeout", "seconds": 1}, {"action": "slow_body", "bytes_per_second": 10}],
        [{"action": "truncate", "after_bytes": 1}, {"action": "truncate", "after_bytes": 2}],
    ],
)
def test_step_composition_rules(actions):
    with pytest.raises(ValidationError):
        Step.model_validate({"actions": actions})


def test_modifiers_stack_with_a_terminal():
    step = Step.model_validate(
        {
            "actions": [
                {"action": "delay_before", "seconds": 1},
                {"action": "set_header", "name": "Retry-After", "value": "5"},
                {"action": "slow_body", "bytes_per_second": 100},
                {"action": "respond", "status": 503, "json_body": {"e": 1}},
            ]
        }
    )
    assert len(step.actions) == 4


def test_response_phase_restrictions():
    with pytest.raises(ValidationError, match="phase: request"):
        rule(phase="response", sequence=[{"action": "timeout", "seconds": 1}])
    with pytest.raises(ValidationError, match="phase: response"):
        rule(match={"response": {"status": "5xx"}})
    ok = rule(phase="response", match={"response": {"status": ["2xx", 404]}})
    assert ok.match[0].response.status == ["2xx", 404]


def test_match_list_is_or_and_mapping_is_one():
    r = rule(match=[{"path": "/a"}, {"path": "/b*"}])
    assert [m.path for m in r.match] == ["/a", "/b*"]


@pytest.mark.parametrize(
    "match",
    [
        {"path": "a"},
        {"path": "/a?x=1"},
        {"path": "/a", "path_regex": "/a"},
        {"path_regex": "(?=x)"},
        {"methods": ["CONNECT"]},
        {"headers": {"X-A": "1", "x-a": "2"}},
        {"headers": {"X-A": {"equals": "1", "contains": "2"}}},
        {"body": {"json": {"user.id": 1}}},
        {"body": {}},
        {"listener": [0]},
    ],
)
def test_invalid_matches(match):
    with pytest.raises(ValidationError):
        rule(match=match)


def test_text_condition_shorthand_and_methods_upper():
    r = rule(
        match={"methods": ["post"], "headers": {"X-Tenant": {"regex": "^t-"}}, "query": {"a": "1"}}
    )
    m = r.match[0]
    assert m.methods == ["POST"]
    assert m.headers["x-tenant"].regex == "^t-"
    assert m.query["a"].equals == "1"


@pytest.mark.parametrize(
    "scope", ["header:Authorization", "header:cookie", "header:bad name", "tenant", "header:"]
)
def test_invalid_scopes(scope):
    with pytest.raises(ValidationError):
        rule(scope=scope)


def test_valid_scopes():
    assert rule(scope="client_ip").scope == "client_ip"
    assert rule(scope="header:X-Test-Run-ID").scope == "header:X-Test-Run-ID"


def test_trigger_window_forms():
    a = rule(trigger={"window": {"fail_for": "30s"}})
    assert a.trigger.window.fail_for == 30.0
    b = rule(trigger={"window": {"cycle": {"on": "10s", "off": "20s"}}, "every_nth": 3})
    assert b.trigger.window.cycle.off == 20.0
    with pytest.raises(ValidationError):
        rule(trigger={"window": {"fail_for": "30s", "cycle": {"on": 1, "off": 1}}})


@pytest.mark.parametrize(
    "action",
    [
        {"action": "respond", "status": 204, "body": "x"},
        {"action": "respond", "status": 503, "headers": {"Content-Length": "1"}},
        {"action": "respond", "status": 503, "body": "a", "json_body": 1},
        {"action": "respond", "status": 503, "body_base64": "%%%"},
        {"action": "redirect"},
        {"action": "redirect", "location": "/x", "loop": True},
        {"action": "redirect", "status": 200, "loop": True},
        {"action": "truncate"},
        {"action": "truncate", "after_bytes": 1, "after_percent": 50},
        {"action": "patch_json"},
        {"action": "patch_json", "remove": ["$"]},
        {"action": "set_header", "name": "Transfer-Encoding", "value": "x"},
        {"action": "set_header", "name": "X", "value": "a\nb"},
        {"action": "slow_body", "bytes_per_second": 0},
        {"action": "explode"},
    ],
)
def test_invalid_actions(action):
    with pytest.raises(ValidationError):
        Step.model_validate(action)


def test_respond_bodies():
    s = Step.model_validate({"action": "respond", "status": 500, "json_body": {"error": "x"}})
    a = s.actions[0]
    assert isinstance(a, Respond)
    assert a.body_bytes() == b'{"error": "x"}' and a.default_content_type() == "application/json"
    b = Step.model_validate({"action": "respond", "status": 500, "body_base64": "AAE="}).actions[0]
    assert isinstance(b, Respond)
    assert b.body_bytes() == b"\x00\x01" and b.default_content_type() is None


def test_ruleset_version_and_unique_ids():
    Ruleset.model_validate({"version": 2, "rules": []})
    for bad in ({"version": "2"}, {"version": 1}, {"rules": []}):
        with pytest.raises(ValidationError):
            Ruleset.model_validate(bad)
    with pytest.raises(ValidationError, match="duplicate rule id"):
        Ruleset.model_validate(
            {"version": 2, "rules": [{"id": "a", "sequence": [{"action": "passthrough"}]}] * 2}
        )


def test_profile_validation():
    p = Profile.model_validate(
        {
            "name": "orders",
            "modes": [
                {"reverse": "https://api.example.com/", "port": 18001},
                {"forward": {}, "port": 18010},
            ],
            "rulesets": ["common", "orders-api"],
            "mitmdump_args": ["--set", "connection_strategy=lazy"],
        }
    )
    mode = p.modes[0]
    assert isinstance(mode, ReverseMode) and mode.reverse == "https://api.example.com"
    assert p.log.body_limit == 4096
    for bad in (
        {"modes": [{"reverse": "https://u:p@x", "port": 18000}]},
        {"modes": [{"reverse": "https://x/path", "port": 18000}]},
        {"modes": [{"forward": {}, "port": 18000}, {"forward": {}, "port": 18000}]},
        {"modes": []},
        {"modes": [{"forward": {}, "port": 18000}], "mitmdump_args": ["-s", "evil.py"]},
        {"modes": [{"forward": {}, "port": 18000}], "mitmdump_args": ["--set", "scripts=x.py"]},
        {"modes": [{"forward": {}, "port": 18000}], "rulesets": ["../x"]},
    ):
        with pytest.raises(ValidationError):
            Profile.model_validate({"name": "p"} | bad)


def test_jsonpath_subset():
    assert parse_path("$.a['b c'][0].d") == ("a", "b c", 0, "d")
    for bad in ("a.b", "$..a", "$.a[*]", "$.a[x]", "$['a"):
        with pytest.raises(ValueError):
            parse_path(bad)
    doc = {"a": {"b": [1, {"c": True}]}}
    assert get(doc, parse_path("$.a.b[1].c")) == (True, True)
    assert get(doc, parse_path("$.a.x")) == (False, None)
    assert json_equal(True, True) and not json_equal(True, 1) and json_equal(1, 1.0)
    assert remove(doc, parse_path("$.a.b[0]")) and doc["a"]["b"] == [{"c": True}]
    assert set_value(doc, parse_path("$.a.n"), 5) and doc["a"]["n"] == 5
    assert not set_value(doc, parse_path("$.missing.n"), 5)
    assert retype(42, "string") == "42" and retype("7", "number") == 7.0
    assert retype(1, "array") == [1] and retype(None, "object") == {"value": None}


def test_patterns():
    g = compile_glob("/v1/orders*")
    assert g.matches("/v1/orders") and g.matches("/v1/orders/9") and not g.matches("/v2/orders")
    assert compile_glob("*.example.com", ignore_case=True).matches("API.Example.com")
    assert not compile_glob("a*a*a*a*b").matches("a" * 5000)  # no catastrophic backtracking
    r = compile_regex("^t-")
    assert r.matches("t-1") and not r.matches("x-t-1")
    assert compile_regex("/a/[0-9]+", full=True).matches("/a/12")
    assert not compile_regex("/a/[0-9]+", full=True).matches("/a/12/x")
    with pytest.raises(ValueError, match="lookaround"):
        compile_regex("(?=secret)")


def test_null_conditions_are_rejected():
    for match in ({"headers": {"X-A": {"equals": None}}}, {"body": {"contains": None}}):
        with pytest.raises(ValidationError, match="exactly one"):
            rule(match=match)


def test_out_of_pool_ports_and_window_errors_are_single():
    with pytest.raises(ValidationError, match="18000-18099"):
        Profile.model_validate({"name": "p", "modes": [{"forward": {}, "port": 8080}]})
    with pytest.raises(ValidationError) as err:
        rule(trigger={"window": {"fail_for": 0}})
    assert len(err.value.errors()) == 1
    with pytest.raises(ValidationError, match="exactly one of fail_for, cycle"):
        rule(trigger={"window": {}})


@pytest.mark.parametrize(
    "actions",
    [
        [{"action": "delay_after", "seconds": 1}, {"action": "timeout", "seconds": 1}],
        [{"action": "set_header", "name": "X", "value": "1"}, {"action": "disconnect"}],
    ],
)
def test_response_changes_need_a_response(actions):
    with pytest.raises(ValidationError, match="sends no response"):
        Step.model_validate({"actions": actions})


def test_request_header_change_with_timeout_is_fine():
    Step.model_validate(
        {
            "actions": [
                {"action": "set_header", "name": "X", "value": "1", "target": "request"},
                {"action": "timeout", "seconds": 1},
            ]
        }
    )


def test_malform_content_type_only_for_wrong_content_type():
    with pytest.raises(ValidationError, match="wrong_content_type"):
        Step.model_validate({"action": "malform", "kind": "empty", "content_type": "x/y"})


def test_retype_never_produces_non_finite_numbers():
    assert retype("nan", "number") == 0 and retype("inf", "number") == 0
