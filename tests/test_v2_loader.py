"""Data directory loading, snippet expansion and located errors."""

from pathlib import Path

import pytest

from devtest import yamlio
from devtest.loader import (
    DataDir,
    SnippetLibrary,
    check_snippet,
    parse_ruleset,
    snippet_file,
    split_snippet,
)
from devtest.model import Respond, Truncate
from devtest.yamlio import ConfigError, Document


def write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture
def data(tmp_path):
    write(tmp_path, "snippets/match/writes.yaml", "methods: [POST, PUT, PATCH, DELETE]\n")
    write(tmp_path, "snippets/match/json-api.yaml", "headers: {Content-Type: {contains: json}}\n")
    write(
        tmp_path,
        "snippets/action/503-retry-after.yaml",
        "action: respond\nstatus: 503\nheaders: {Retry-After: '1', X-Kind: injected}\n",
    )
    write(
        tmp_path,
        "snippets/action/fail-twice-then-ok.yaml",
        "steps:\n  - {action: respond, status: 503, repeat: 2}\n  - {action: passthrough}\n",
    )
    write(
        tmp_path,
        "snippets/combo/outage-30s.yaml",
        "trigger: {window: {fail_for: 30s}}\nsequence:\n  - {action: respond, status: 503}\n"
        "after_sequence: repeat_last\n",
    )
    return DataDir(tmp_path)


def parse(data: DataDir, text: str):
    if text and not text.startswith("version:"):
        text = "version: 2\n" + text
    return parse_ruleset(Document(text, "rules/t.yaml"), data.library())


def problem(data: DataDir, text: str):
    with pytest.raises(ConfigError) as err:
        parse(data, text)
    return err.value.problems[0]


def test_action_snippet_with_override_merges_headers(data):
    rs = parse(
        data,
        "version: 2\nrules:\n  - id: a\n    sequence:\n"
        "      - {use: action/503-retry-after, repeat: 2, headers: {Retry-After: '5'}}\n",
    )
    step = rs.rules[0].sequence[0]
    assert step.repeat == 2
    assert step.actions[0].headers == {"Retry-After": "5", "X-Kind": "injected"}


def test_multi_step_snippet_expands_inline_with_repeat(data):
    rs = parse(
        data,
        "rules:\n  - id: a\n    sequence:\n      - {use: action/fail-twice-then-ok, repeat: 2}\n"
        "      - {action: timeout, seconds: 1}\n",
    )
    kinds = [s.actions[0].action for s in rs.rules[0].sequence]
    assert kinds == ["respond", "passthrough", "respond", "passthrough", "timeout"]


def test_match_snippets_or_and_local_and(data):
    rs = parse(
        data,
        "rules:\n  - id: a\n    match: {use: [match/writes, match/json-api], path: /v1/*}\n"
        "    sequence: [{action: passthrough}]\n",
    )
    m = rs.rules[0].match
    assert len(m) == 2
    assert m[0].methods == ["POST", "PUT", "PATCH", "DELETE"] and m[0].path == "/v1/*"
    assert m[1].headers["content-type"].contains == "json" and m[1].path == "/v1/*"


def test_combo_snippet_fills_rule_and_local_wins(data):
    rs = parse(
        data,
        "rules:\n  - id: a\n    use: combo/outage-30s\n    trigger: {start_at: 2}\n",
    )
    r = rs.rules[0]
    assert r.trigger.start_at == 2 and r.trigger.window.fail_for == 30.0
    assert r.after_sequence == "repeat_last"


def test_snippet_inside_combined_step(data):
    rs = parse(
        data,
        "rules:\n  - id: a\n    sequence:\n      - actions:\n"
        "          - {action: delay_before, seconds: 1}\n"
        "          - {use: action/503-retry-after}\n",
    )
    assert [a.action for a in rs.rules[0].sequence[0].actions] == ["delay_before", "respond"]


def test_unknown_snippet_is_located(data):
    with pytest.raises(ConfigError) as err:
        parse(data, "rules:\n  - id: a\n    sequence:\n      - {use: action/nope}\n")
    problem = err.value.problems[0]
    assert problem.line == 5 and "unknown snippet action/nope" in problem.message


def test_snippet_name_cannot_traverse(data, tmp_path):
    write(tmp_path, "secret.yaml", "action: passthrough\n")
    with pytest.raises(ConfigError, match="unknown snippet"):
        parse(data, "rules:\n  - id: a\n    sequence:\n      - {use: action/../../secret}\n")


def test_snippets_in_sub_folders_are_used_by_their_path(data, tmp_path):
    write(tmp_path, "snippets/action/elvin/retry-503.yaml", "action: respond\nstatus: 503\n")
    write(tmp_path, "snippets/match/team/api/orders.yaml", "path: /orders\n")
    write(
        tmp_path, "snippets/combo/a/b/c/deep.yaml", "sequence: [{action: respond, status: 504}]\n"
    )
    ruleset = parse(
        data,
        "rules:\n  - id: a\n    match: {use: match/team/api/orders}\n"
        "    sequence: [{use: action/elvin/retry-503}]\n"
        "  - id: b\n    use: combo/a/b/c/deep\n",
    )
    first, second = ruleset.rules
    assert first.match[0].path == "/orders"
    step = first.sequence[0].actions[0]
    assert isinstance(step, Respond) and step.status == 503
    assert second.sequence[0].actions[0].status == 504
    lib = data.library()
    assert "action/elvin/retry-503" in lib.names("action")
    assert "match/team/api/orders" in lib.names("match")
    assert tmp_path / "snippets/action/elvin/retry-503.yaml" in set(lib.files())


def test_a_nested_user_snippet_does_not_replace_a_built_in_of_the_same_file_name(tmp_path):
    builtin, user = tmp_path / "builtin", tmp_path / "user"
    write(builtin, "action/x.yaml", "action: respond\nstatus: 500\n")
    write(user, "action/mine/x.yaml", "action: respond\nstatus: 502\n")
    lib = SnippetLibrary([user, builtin])
    assert lib.raw("action/x")["status"] == 500
    assert lib.raw("action/mine/x")["status"] == 502
    assert lib.names("action") == ["action/mine/x", "action/x"]


@pytest.mark.parametrize(
    "name",
    [
        "action/../secret",
        "action/elvin/../../secret",
        "action/./x",
        "action//x",
        "action/x/",
        "action//etc/passwd",
        "action/.hidden/x",
        "action/a/b/c/d/too-deep",  # four folders
        "action/x.yaml/y",  # a folder named like a snippet file
        "action\\x",
        "action/a b/x",
    ],
)
def test_bad_snippet_paths_are_refused(data, tmp_path, name):
    write(tmp_path, "secret.yaml", "action: passthrough\n")
    write(tmp_path, "snippets/secret.yaml", "action: passthrough\n")
    write(tmp_path, "snippets/action/a/b/c/d/too-deep.yaml", "action: passthrough\n")
    write(tmp_path, "snippets/action/x.yaml/y.yaml", "action: passthrough\n")
    write(tmp_path, "snippets/action/.hidden/x.yaml", "action: passthrough\n")
    assert split_snippet(name) is None
    assert data.library().path(name) is None
    with pytest.raises(ConfigError, match="unknown snippet|must name a action snippet"):
        parse(data, f"rules:\n  - id: a\n    sequence:\n      - {{use: '{name}'}}\n")
    names = data.library().names("action")
    assert not [n for n in names if "too-deep" in n or "hidden" in n or "x.yaml" in n]


def test_snippet_symlinks_out_of_the_snippets_folder_are_ignored(data, tmp_path):
    outside = tmp_path.parent / f"{tmp_path.name}-outside"
    write(outside, "x.yaml", "action: respond\nstatus: 418\n")
    folder = tmp_path / "snippets" / "action" / "linked"
    folder.symlink_to(outside, target_is_directory=True)
    (tmp_path / "snippets" / "action" / "one.yaml").symlink_to(outside / "x.yaml")
    # A link that stays inside the snippets folder is fine.
    (tmp_path / "snippets" / "action" / "alias.yaml").symlink_to(
        tmp_path / "snippets" / "action" / "503-retry-after.yaml"
    )
    lib = data.library()
    assert lib.path("action/linked/x") is None and lib.path("action/one") is None
    assert snippet_file(data.snippets, "action", "linked/x") is None
    assert lib.raw("action/alias")["status"] == 503
    names = lib.names("action")
    assert "action/linked/x" not in names and "action/one" not in names
    assert "action/alias" in names
    assert outside / "x.yaml" not in set(lib.files())


def test_validation_error_line_after_expansion(data):
    text = (
        "rules:\n"
        "  - id: a\n"
        "    sequence:\n"
        "      - {use: action/fail-twice-then-ok}\n"
        "      - {action: respond, status: 99}\n"
    )
    with pytest.raises(ConfigError) as err:
        parse(data, text)
    problem = err.value.problems[0]
    assert problem.line == 6
    assert problem.path[:3] == ("rules", 0, "sequence")
    assert "99" not in problem.message


def test_validation_error_does_not_echo_values(data):
    with pytest.raises(ConfigError) as err:
        parse(
            data,
            "rules:\n  - id: a\n    scope: header:Authorization\n"
            "    sequence: [{action: passthrough}]\n",
        )
    assert err.value.problems[0].line == 4
    with pytest.raises(ConfigError) as err:
        parse(
            data,
            "rules:\n  - id: a\n    match: {path_regex: '(?=topsecret)'}\n"
            "    sequence: [{action: passthrough}]\n",
        )
    assert "topsecret" not in str(err.value)


def test_yaml_problems_are_located(data):
    with pytest.raises(ConfigError) as err:
        parse(data, "rules:\n  - id: a\n    id: b\n")
    assert err.value.problems[0].line == 4 and "duplicate key" in err.value.problems[0].message
    with pytest.raises(ConfigError) as err:
        parse(data, "rules: [\n")
    assert err.value.problems[0].line is not None


def test_empty_file_is_an_empty_ruleset(data):
    assert parse(data, "").rules == []


def test_profile_rules_order_and_cross_ruleset_ids(data, tmp_path):
    write(
        tmp_path,
        "rules/common.yaml",
        "version: 2\nrules:\n  - {id: c1, sequence: [{action: passthrough}]}\n",
    )
    write(
        tmp_path,
        "rules/orders.yaml",
        "version: 2\nrules:\n  - {id: o1, sequence: [{action: passthrough}]}\n",
    )
    write(
        tmp_path,
        "profiles/orders.yaml",
        "name: orders\nmodes: [{forward: {}, port: 18010}]\nrulesets: [common, orders]\n",
    )
    profile = data.load_profile("orders")
    assert [(n, r.id) for n, r in data.profile_rules(profile)] == [
        ("common", "c1"),
        ("orders", "o1"),
    ]
    write(
        tmp_path,
        "rules/orders.yaml",
        "version: 2\nrules:\n  - {id: c1, sequence: [{action: passthrough}]}\n",
    )
    with pytest.raises(ConfigError, match="also used in ruleset common"):
        data.profile_rules(profile)
    write(
        tmp_path,
        "profiles/bad.yaml",
        "name: bad\nmodes: [{forward: {}, port: 18010}]\nrulesets: [missing]\n",
    )
    with pytest.raises(ConfigError, match="ruleset not found"):
        data.profile_rules(data.load_profile("bad"))


def test_user_snippets_shadow_builtins(tmp_path):
    builtin = tmp_path / "builtin"
    user = tmp_path / "user"
    write(builtin, "action/x.yaml", "action: respond\nstatus: 500\n")
    write(builtin, "action/y.yaml", "action: respond\nstatus: 501\n")
    write(user, "action/x.yaml", "action: respond\nstatus: 502\n")
    lib = SnippetLibrary([user, builtin])
    assert lib.raw("action/x")["status"] == 502
    assert lib.names("action") == ["action/x", "action/y"]


def test_check_snippet(data, tmp_path):
    lib = data.library()
    for kind, name in (
        ("match", "writes"),
        ("action", "fail-twice-then-ok"),
        ("combo", "outage-30s"),
    ):
        path = tmp_path / "snippets" / kind / f"{name}.yaml"
        check_snippet(yamlio.load(path), kind, lib)
    bad = write(tmp_path, "b/a.yaml", "steps:\n  - {action: respond}\n")
    with pytest.raises(ConfigError) as err:
        check_snippet(yamlio.load(bad), "action", lib)
    assert err.value.problems[0].line == 2
    bad_combo = write(tmp_path, "b/c.yaml", "sequence:\n  - {action: respond, status: 1}\n")
    with pytest.raises(ConfigError) as err:
        check_snippet(yamlio.load(bad_combo), "combo", lib)
    assert err.value.problems[0].path[0] == "sequence" and err.value.problems[0].line == 2


def test_atomic_write_and_size_limit(tmp_path):
    target = tmp_path / "rules" / "x.yaml"
    yamlio.atomic_write(target, "rules: []\n")
    assert target.read_text() == "rules: []\n"
    assert not list(target.parent.glob(".*tmp"))
    big = tmp_path / "big.yaml"
    big.write_bytes(b"#" * (yamlio.FILE_BYTE_LIMIT + 1))
    with pytest.raises(ConfigError, match="1 MiB"):
        yamlio.load(big)


def test_shorthand_step_error_points_at_the_field(data):
    p = problem(
        data, "rules:\n  - id: a\n    sequence:\n      - action: respond\n        status: 99\n"
    )
    assert p.path == ("rules", 0, "sequence", 0, "status") and p.line == 6


def test_unknown_action_name_is_not_echoed(data):
    p = problem(data, "rules:\n  - id: a\n    sequence: [{action: SECRET_TOKEN_123}]\n")
    assert "SECRET" not in p.message and p.message == "unknown action name"


def test_mapping_match_error_points_at_the_field(data):
    p = problem(
        data,
        "rules:\n  - id: a\n    match:\n      path: nope\n    sequence: [{action: passthrough}]\n",
    )
    assert p.line == 5 and p.path == ("rules", 0, "match", "path")


def test_match_list_error_maps_back_past_expanded_snippets(data):
    p = problem(
        data,
        "rules:\n  - id: a\n    match:\n      - {use: [match/writes, match/json-api]}\n"
        "      - {path: /ok, methods: [CONNECT]}\n    sequence: [{action: passthrough}]\n",
    )
    assert p.path[:4] == ("rules", 0, "match", 1) and p.line == 6


def test_overrides_replace_alternatives_and_headers_case_insensitively(tmp_path, data):
    write(tmp_path, "snippets/action/half.yaml", "action: truncate\nafter_percent: 50\n")
    write(tmp_path, "snippets/action/text.yaml", "action: respond\nstatus: 500\nbody: x\n")
    write(tmp_path, "snippets/match/v1.yaml", "path: /v1/*\nbody: {contains: a}\n")
    rs = parse(
        data,
        "rules:\n  - id: a\n    match: {use: match/v1, path_regex: '/v2/.*', body: {regex: b}}\n"
        "    sequence:\n"
        "      - {use: action/503-retry-after, headers: {retry-after: '9'}}\n"
        "      - {use: action/text, json_body: {e: 1}}\n"
        "      - actions: [{use: action/half, after_bytes: 10}, {action: respond, status: 200}]\n",
    )
    r = rs.rules[0]
    assert r.match[0].path is None and r.match[0].path_regex == "/v2/.*"
    assert r.match[0].body is not None and r.match[0].body.regex == "b"
    first, second, third = (s.actions[0] for s in r.sequence)
    assert isinstance(first, Respond) and isinstance(second, Respond)
    assert isinstance(third, Truncate)
    assert first.headers == {"X-Kind": "injected", "retry-after": "9"}
    assert second.body is None and second.json_body == {"e": 1}
    assert third.after_bytes == 10 and third.after_percent is None


def test_step_shaped_snippets(tmp_path, data):
    write(
        tmp_path,
        "snippets/action/slow-503.yaml",
        "actions:\n  - {action: delay_before, seconds: 1}\n  - {action: respond, status: 503}\n",
    )
    write(tmp_path, "snippets/action/twice.yaml", "action: respond\nstatus: 500\nrepeat: 2\n")
    rs = parse(
        data,
        "rules:\n  - id: a\n    sequence:\n      - {use: action/slow-503, repeat: 3}\n"
        "      - {use: action/twice}\n      - {use: action/twice, repeat: 1}\n",
    )
    assert [(s.repeat, len(s.actions)) for s in rs.rules[0].sequence] == [(3, 2), (2, 1), (1, 1)]
    p = problem(
        data,
        "rules:\n  - id: a\n    sequence:\n      - actions: [{use: action/twice}]\n",
    )
    assert "without repeat" in p.message


def test_combo_with_bad_trigger_is_a_config_error(tmp_path, data):
    write(tmp_path, "snippets/combo/bad.yaml", "trigger: nope\nsequence: [{action: passthrough}]\n")
    rs = parse(data, "rules:\n  - id: a\n    use: combo/bad\n    trigger: {start_at: 2}\n")
    assert rs.rules[0].trigger.start_at == 2
    p = problem(data, "rules:\n  - id: a\n    use: combo/bad\n")
    assert p.path == ("rules", 0, "use") and p.line == 4
    write(
        tmp_path,
        "snippets/combo/phase.yaml",
        "phase: response\nsequence: [{action: passthrough}]\n",
    )
    p = problem(data, "rules:\n  - id: a\n    use: combo/phase\n")
    assert p.line == 4 and "combo snippet holds" in p.message


def test_expansion_limit_checked_before_copying(tmp_path, data):
    steps = "".join("  - {action: passthrough}\n" for _ in range(600))
    write(tmp_path, "snippets/action/many.yaml", "steps:\n" + steps)
    p = problem(
        data, "rules:\n  - id: a\n    sequence:\n      - {use: action/many, repeat: 1000}\n"
    )
    assert "more than 1000 steps" in p.message


def test_deep_nesting_and_aliases_are_config_errors(data):
    with pytest.raises(ConfigError, match="too deep"):
        Document("[" * 5000, "x.yaml")
    bomb = "a: &a [1, 1]\nb: &b [*a, *a]\nc: [*b, *b]\n"
    with pytest.raises(ConfigError, match="anchors and aliases"):
        Document(bomb, "x.yaml")


def test_profile_name_must_match_file(tmp_path, data):
    write(tmp_path, "profiles/a.yaml", "name: b\nmodes: [{forward: {}, port: 18010}]\n")
    with pytest.raises(ConfigError, match="match the file name"):
        data.load_profile("a")


def test_union_sibling_errors_name_the_real_field(data, tmp_path):
    write(tmp_path, "profiles/p.yaml", "name: p\nmodes:\n  - reverse: http://a\n    port: 0\n")
    with pytest.raises(ConfigError) as err:
        data.load_profile("p")
    assert err.value.problems[0].path == ("modes", 0, "port") and err.value.problems[0].line == 4
    p = problem(
        data,
        "rules:\n  - id: a\n    trigger:\n      window: {fail_for: 5, then: x}\n"
        "    sequence: [{action: passthrough}]\n",
    )
    assert p.path == ("rules", 0, "trigger", "window", "then")


def test_overriding_the_action_kind_starts_fresh(data):
    rs = parse(
        data,
        "rules:\n  - id: a\n    sequence:\n"
        "      - {use: action/503-retry-after, action: timeout, seconds: 1}\n",
    )
    assert rs.rules[0].sequence[0].actions[0].action == "timeout"


def test_unsupported_yaml_tag_is_not_echoed():
    with pytest.raises(ConfigError) as err:
        Document("a: !secret-value-here x\n", "x.yaml")
    assert "secret" not in str(err.value.problems[0].message)


def test_yaml_12_booleans():
    doc = Document("a: {on: 1, off: 2}\nb: [yes, no, true, False]\n", "x.yaml")
    assert doc.data == {"a": {"on": 1, "off": 2}, "b": ["yes", "no", True, False]}
    with pytest.raises(ConfigError, match="mapping keys must be strings"):
        Document("1: a\n", "x.yaml")


def test_yaml_11_boolean_words_are_not_booleans_for_enabled():
    with pytest.raises(Exception, match="enabled"):
        parse_ruleset(
            Document(
                "version: 2\nrules:\n  - id: r\n    enabled: yes\n"
                "    sequence: [{action: passthrough}]\n",
                "rules/t.yaml",
            ),
            SnippetLibrary(),
        )
