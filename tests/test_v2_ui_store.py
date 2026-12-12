"""The UI's file store: checks before saving, version checks, what a change would break."""

from __future__ import annotations

import pytest

from devtest.loader import DataDir
from devtest.ui.store import Conflict, Invalid, NotFound, Store, version_of

RULES = "version: 2\nrules:\n  - id: r\n    match: {path: /x}\n    sequence: [{use: action/mine}]\n"


@pytest.fixture
def store(tmp_path) -> Store:
    data = DataDir(tmp_path)
    for folder in (data.rules, data.profiles, data.snippets / "action"):
        folder.mkdir(parents=True)
    (data.snippets / "action" / "mine.yaml").write_text("action: respond\nstatus: 500\n")
    (data.rules / "main.yaml").write_text(RULES)
    (data.profiles / "p.yaml").write_text(
        "name: p\nmodes:\n  - reverse: http://127.0.0.1:1\n    port: 18050\nrulesets: [main]\n"
    )
    return Store(data)


def test_versions(store):
    assert version_of(None) is None
    assert version_of("a") == version_of("a") != version_of("b")
    current = store.ruleset("main")["version"]
    with pytest.raises(Conflict, match="already exists"):
        store.save_ruleset("main", RULES, None)
    with pytest.raises(Conflict, match="changed since"):
        store.save_ruleset("main", RULES, "0" * 16)
    assert store.save_ruleset("main", RULES, current) == current
    store.data.ruleset_path("main").unlink()
    with pytest.raises(Conflict, match="removed since"):
        store.save_ruleset("main", RULES, current)


def test_a_ruleset_change_that_breaks_a_working_profile_is_refused(store):
    broken = RULES.replace("action/mine", "action/missing")
    with pytest.raises(Invalid) as caught:
        store.check_ruleset("main", broken)
    assert caught.value.problems
    # Two rules with the same id across one profile's rulesets break its plan.
    (store.data.rules / "other.yaml").write_text("version: 2\nrules: []\n")
    other = store.ruleset("other")
    profile = store.profile("p")
    text = profile["text"].replace("[main]", "[main, other]")
    store.save_profile("p", text, profile["version"])
    with pytest.raises(Invalid):
        store.save_ruleset("other", RULES, other["version"])
    assert store.ruleset("other")["text"] == "version: 2\nrules: []\n"


def test_a_profile_already_broken_does_not_block_other_changes(store):
    profile = store.data.profile_path("p")
    profile.write_text(profile.read_text().replace("[main]", "[missing]"))
    listed = dict(store.profiles())
    assert listed["p"] is not None  # it loads; its plan does not compile
    current = store.ruleset("main")["version"]
    store.save_ruleset("main", RULES.replace("/x", "/y"), current)
    assert store.profile("p")["problems"]


def test_profile_checks(store):
    profile = store.profile("p")
    assert profile["problems"] == [] and profile["data"]["name"] == "p"
    renamed = profile["text"].replace("name: p", "name: q")
    with pytest.raises(Invalid) as caught:
        store.check_profile("p", renamed)
    assert caught.value.problems[0].line == 1
    with pytest.raises(Invalid):
        store.check_profile("p", "name: p\nmodes: [\n")
    store.data.profile_path("p").write_text("name: [\n")
    assert store.profile("p")["data"] is None and store.profile("p")["profile"] is None
    assert dict(store.profiles())["p"] is None
    with pytest.raises(NotFound):
        store.profile("nope")
    with pytest.raises(NotFound):
        store.profile("../p")
    with pytest.raises(NotFound):
        store.delete_profile("nope", None)


def test_rulesets_listing_and_deleting(store):
    (store.data.rules / "bad.yaml").write_text("version: 2\nrules: 7\n")
    listed = {r["name"]: r for r in store.rulesets()}
    assert listed["main"]["profiles"] == ["p"] and listed["main"]["rules"] == 1
    assert listed["bad"]["rules"] is None and listed["bad"]["problems"]
    bad = store.ruleset("bad")
    assert bad["rules"] is None and bad["data"] == {"version": 2, "rules": 7}
    store.delete_ruleset("bad", bad["version"])
    with pytest.raises(NotFound):
        store.delete_ruleset("bad", None)
    with pytest.raises(NotFound):
        store.ruleset("bad")


def test_snippet_changes_are_checked_against_rulesets(store):
    mine = store.snippet("action", "mine")
    assert mine["source"] == "user" and mine["problems"] == []
    with pytest.raises(Invalid):  # not an action
        store.save_snippet("action", "mine", "path: /x\n", mine["version"])
    with pytest.raises(Invalid):  # main uses it
        store.delete_snippet("action", "mine", mine["version"])
    # A ruleset no profile uses is protected too.
    profile = store.profile("p")
    store.save_profile("p", profile["text"].replace("[main]", "[]"), profile["version"])
    with pytest.raises(Invalid):
        store.delete_snippet("action", "mine", mine["version"])
    # A user snippet that replaces a built-in falls back to it when deleted.
    text = "action: respond\nstatus: 503\n"
    saved = store.save_snippet("action", "503-retry-after", text, None)
    assert store.snippet("action", "503-retry-after")["source"] == "user"
    store.delete_snippet("action", "503-retry-after", saved)
    assert store.snippet("action", "503-retry-after")["source"] == "builtin"
    with pytest.raises(NotFound):
        store.snippet("thing", "x")
    with pytest.raises(NotFound):
        store.snippet("action", "nope")


def test_a_broken_user_snippet_shows_its_problems(store):
    (store.data.snippets / "action" / "bad.yaml").write_text("action: [\n")
    bad = store.snippet("action", "bad")
    assert bad["data"] is None and bad["problems"]
