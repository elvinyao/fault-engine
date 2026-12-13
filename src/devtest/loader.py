"""The data directory, snippet expansion (``use:``) and loading of rulesets and profiles.

Layout (all optional except what a profile references)::

    <data>/rules/<ruleset>.yaml
    <data>/profiles/<profile>.yaml
    <data>/snippets/{match,action,combo}/<name>.yaml   (user snippets win over built-ins)
    <data>/snippets/{match,action,combo}/<folder>/.../<name>.yaml   (up to 3 folders deep)
    <data>/logs/<profile>/
"""

from __future__ import annotations

import copy
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from importlib import resources
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from devtest import yamlio
from devtest.model import NAME, Match, Profile, Rule, Ruleset, Step
from devtest.yamlio import ConfigError, Document, DocumentView, Problem

SNIPPET_KINDS = ("match", "action", "combo")
SNIPPET_SEGMENT = r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}"
SNIPPET_FOLDERS = 3  # how deep user snippets may sit below snippets/<kind>/
# The name of a snippet within its kind: optional folders, then the file name without .yaml.
SNIPPET_PATH = re.compile(rf"(?:{SNIPPET_SEGMENT}/){{0,{SNIPPET_FOLDERS}}}{SNIPPET_SEGMENT}")
SNIPPET_NAME = re.compile(rf"(match|action|combo)/({SNIPPET_PATH.pattern})")
_SEGMENT = re.compile(SNIPPET_SEGMENT)
MAX_EXPANDED_STEPS = 1000
MAX_MATCHES = 64
COMBO_KEYS = frozenset({"scope", "trigger", "sequence", "after_sequence"})


def builtin_snippets() -> Path:
    return Path(str(resources.files("devtest") / "presets" / "snippets"))


def _folder_name(segment: str) -> bool:
    # A folder named like a snippet file would make "a.yaml" both a file and a folder.
    return bool(_SEGMENT.fullmatch(segment)) and not segment.endswith(".yaml")


def valid_snippet_name(name: str) -> bool:
    """Whether ``name`` (within a kind, e.g. ``elvin/retry-503``) is a usable snippet name."""
    if not SNIPPET_PATH.fullmatch(name):
        return False
    return all(_folder_name(folder) for folder in name.split("/")[:-1])


def split_snippet(full: str) -> tuple[str, str] | None:
    """``kind/name`` split into its kind and name, or None when it is not a snippet name."""
    found = SNIPPET_NAME.fullmatch(full)
    if not found or not valid_snippet_name(found.group(2)):
        return None
    return found.group(1), found.group(2)


def snippet_file(root: Path, kind: str, name: str) -> Path | None:
    """Where ``kind/name`` lives under ``root``; None when the name is invalid or the path
    leads out of ``root`` (through a symlink)."""
    if kind not in SNIPPET_KINDS or not valid_snippet_name(name):
        return None
    candidate = root / kind / f"{name}.yaml"
    try:
        inside = candidate.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):  # unreadable link, symlink loop
        return None
    return candidate if inside else None


def snippet_files(root: Path, kind: str) -> dict[str, Path]:
    """``kind/name`` → file for every snippet under ``root/kind``, sub-folders included."""
    found: dict[str, Path] = {}

    def walk(folder: Path, prefix: str, depth: int) -> None:
        try:
            entries = sorted(folder.iterdir())
        except OSError:
            return
        for entry in entries:
            if entry.is_dir():
                if depth < SNIPPET_FOLDERS and _folder_name(entry.name):
                    walk(entry, f"{prefix}{entry.name}/", depth + 1)
            elif entry.suffix == ".yaml" and _SEGMENT.fullmatch(entry.stem) and entry.is_file():
                name = f"{prefix}{entry.stem}"
                if snippet_file(root, kind, name) is not None:
                    found[f"{kind}/{name}"] = entry

    if (root / kind).is_dir():
        walk(root / kind, "", 0)
    return found


@dataclass
class SnippetLibrary:
    """Looks snippets up by ``kind/name``: user directories first, then built-ins.

    A name may hold folders (``action/elvin/retry-503`` is
    ``snippets/action/elvin/retry-503.yaml``); a user snippet replaces a built-in of the
    same full name only."""

    roots: list[Path] = field(default_factory=list)

    def path(self, name: str) -> Path | None:
        found = split_snippet(name)
        if not found:
            return None
        for root in self.roots:
            candidate = snippet_file(root, *found)
            if candidate is not None and candidate.is_file():
                return candidate
        return None

    def names(self, kind: str) -> list[str]:
        seen: dict[str, Path] = {}
        for root in self.roots:
            for name, path in snippet_files(root, kind).items():
                seen.setdefault(name, path)
        return sorted(seen)

    def raw(self, name: str) -> Any:
        path = self.path(name)
        if path is None:
            raise KeyError(name)
        return yamlio.load(path, name).data

    def files(self) -> Iterable[Path]:
        for root in self.roots:
            for kind in SNIPPET_KINDS:
                yield from snippet_files(root, kind).values()


class _Expansion:
    """Expands ``use:`` in one rule, remembering where expanded steps came from."""

    def __init__(self, library: SnippetLibrary, problems: list[Problem], file: str, doc: Document):
        self.library = library
        self.problems = problems
        self.file = file
        self.doc = doc
        self.cache: dict[str, Any] = {}

    def fail(self, path: tuple[str | int, ...], message: str) -> None:
        self.problems.append(Problem(self.file, path, self.doc.line(path), message))

    def snippet(self, name: object, kind: str, path: tuple[str | int, ...]) -> Any:
        if not isinstance(name, str) or not name.startswith(f"{kind}/"):
            self.fail(path, f"use must name a {kind} snippet like {kind}/<name>")
            return None
        try:
            if name not in self.cache:
                self.cache[name] = self.library.raw(name)
            return copy.deepcopy(self.cache[name])
        except KeyError:
            self.fail(path, f"unknown snippet {name}")
        except OSError:
            self.fail(path, f"snippet {name} cannot be read")
        except ConfigError as exc:
            self.fail(path, f"snippet {name} is invalid: {exc.problems[0].message}")
        return None

    def rule(self, raw: Any, path: tuple[str | int, ...]) -> tuple[Any, Origins]:
        """Expand one rule; also return, per list field, where each item came from."""
        origins = Origins()
        if not isinstance(raw, dict):
            return raw, origins
        rule = dict(raw)
        if "use" in rule:
            combo = self.snippet(rule.pop("use"), "combo", (*path, "use"))
            if combo is not None and (
                not isinstance(combo, dict)
                or not set(combo) <= COMBO_KEYS
                or "sequence" not in combo
            ):
                self.fail(
                    (*path, "use"),
                    "a combo snippet holds sequence and optionally trigger, scope, after_sequence",
                )
                combo = None
            if isinstance(combo, dict):
                if "trigger" not in rule:
                    origins.from_combo.add("trigger")
                for key, value in combo.items():
                    if key == "trigger" and isinstance(value, dict):
                        local = rule.get("trigger")
                        rule["trigger"] = (
                            _merge(value, local)
                            if isinstance(local, dict)
                            else (local if "trigger" in rule else value)
                        )
                    elif key not in rule:
                        rule[key] = value
                        origins.from_combo.add(key)
        if "match" in rule:
            rule["match"], origins.items["match"] = self.match(rule["match"], (*path, "match"))
        if isinstance(rule.get("sequence"), list):
            rule["sequence"], origins.items["sequence"] = self.sequence(
                rule["sequence"], (*path, "sequence")
            )
        return rule, origins

    def match(self, raw: Any, path: tuple[str | int, ...]) -> tuple[Any, list[tuple[int, ...]]]:
        listed = isinstance(raw, list)
        items = raw if listed else [raw]
        out: list[Any] = []
        origins: list[tuple[int, ...]] = []
        for index, item in enumerate(items):
            where = (*path, index) if listed else path
            origin = (index,) if listed else ()
            if not isinstance(item, dict) or "use" not in item:
                out.append(item)
                origins.append(origin)
                continue
            local = {k: v for k, v in item.items() if k != "use"}
            names = item["use"] if isinstance(item["use"], list) else [item["use"]]
            if len(out) + len(names) > MAX_MATCHES:
                self.fail((*where, "use"), f"match expands to more than {MAX_MATCHES} entries")
                return out, origins
            for name in names:
                base = self.snippet(name, "match", (*where, "use"))
                if isinstance(base, dict):
                    out.append(_merge(base, local))
                    origins.append(origin)
        return out, origins

    def action(self, raw: Any, path: tuple[str | int, ...]) -> Any:
        if not isinstance(raw, dict) or "use" not in raw:
            return raw
        base = self.snippet(raw["use"], "action", (*path, "use"))
        if base is None:
            return raw
        if not (isinstance(base, dict) and "action" in base) or "repeat" in base:
            self.fail(path, "only a single-action snippet without repeat can be used in actions")
            return raw
        return _overlay(base, {k: v for k, v in raw.items() if k != "use"})

    def sequence(
        self, raw: list, path: tuple[str | int, ...]
    ) -> tuple[list, list[tuple[int, ...]]]:
        steps: list[Any] = []
        origins: list[tuple[int, ...]] = []
        for index, item in enumerate(raw):
            where = (*path, index)
            if isinstance(item, dict) and "use" in item:
                base = self.snippet(item["use"], "action", (*where, "use"))
                overrides = {k: v for k, v in item.items() if k not in {"use", "repeat"}}
                if isinstance(base, dict) and "steps" in base:
                    if overrides:
                        self.fail(where, "a multi-step snippet cannot take field overrides")
                    repeat = item.get("repeat", 1)
                    if type(repeat) is not int or not 1 <= repeat <= MAX_EXPANDED_STEPS:
                        self.fail((*where, "repeat"), "repeat must be a positive integer")
                        repeat = 1
                    block = base["steps"] if isinstance(base["steps"], list) else []
                    if len(steps) + len(block) * repeat > MAX_EXPANDED_STEPS:
                        self.fail(path, f"sequence expands to more than {MAX_EXPANDED_STEPS} steps")
                        return steps, origins
                    for _ in range(repeat):
                        steps.extend(copy.deepcopy(block))
                        origins.extend([(index,)] * len(block))
                elif isinstance(base, dict) and "actions" in base:
                    if overrides:
                        self.fail(where, "a combined-step snippet cannot take field overrides")
                    step = dict(base)
                    if "repeat" in item:
                        step["repeat"] = item["repeat"]
                    steps.append(step)
                    origins.append((index,))
                elif isinstance(base, dict):
                    action = _overlay({k: v for k, v in base.items() if k != "repeat"}, overrides)
                    step: dict[str, Any] = {"actions": [action]}
                    if "repeat" in item or "repeat" in base:
                        step["repeat"] = item.get("repeat", base.get("repeat"))
                    steps.append(step)
                    origins.append((index,))
                continue
            if isinstance(item, dict) and isinstance(item.get("actions"), list):
                item = {
                    **item,
                    "actions": [
                        self.action(a, (*where, "actions", i))
                        for i, a in enumerate(item["actions"])
                    ],
                }
            steps.append(item)
            origins.append((index,))
        if len(steps) > MAX_EXPANDED_STEPS:
            self.fail(path, f"sequence expands to more than {MAX_EXPANDED_STEPS} steps")
        return steps, origins


@dataclass
class Origins:
    """Where expanded parts of one rule came from in the file."""

    items: dict[str, list[tuple[int, ...]]] = field(default_factory=dict)
    from_combo: set[str] = field(default_factory=set)


# Setting one field of a group drops the others inherited from the snippet.
EXCLUSIVE_FIELDS = (
    frozenset({"body", "json_body", "body_base64"}),
    frozenset({"after_bytes", "after_percent"}),
    frozenset({"location", "loop"}),
    frozenset({"path", "path_regex"}),
    frozenset({"fail_for", "cycle"}),
)
MERGED_BY_KEY = frozenset({"query"})
MERGED_RECURSIVELY = frozenset({"response", "trigger"})


def _merge(base: dict, local: dict) -> dict:
    """Overlay ``local`` on a snippet: local fields win.

    ``headers`` merge by case-insensitive name and ``query`` by parameter, with each local
    condition replacing the inherited one whole. ``response`` and ``trigger`` merge the
    same way one level down. Every other field is replaced whole.
    """
    merged = dict(base)
    for key, value in local.items():
        for group in EXCLUSIVE_FIELDS:
            if key in group:
                for sibling in group - {key}:
                    merged.pop(sibling, None)
        inherited = merged.get(key)
        if isinstance(value, dict) and isinstance(inherited, dict):
            if key == "headers":
                names = {name.lower() for name in value if isinstance(name, str)}
                kept = {
                    k: v
                    for k, v in inherited.items()
                    if not (isinstance(k, str) and k.lower() in names)
                }
                merged[key] = {**kept, **value}
            elif key in MERGED_RECURSIVELY:
                merged[key] = _merge(inherited, value)
            elif key in MERGED_BY_KEY:
                merged[key] = {**inherited, **value}
            else:
                merged[key] = value
        else:
            merged[key] = value
    return merged


def _overlay(base: dict, local: dict) -> dict:
    """Override an action snippet; naming another action starts from that action alone."""
    if "action" in local and local["action"] != base.get("action"):
        return dict(local)
    return _merge(base, local)


def _remap(origins_by_rule: dict[int, Origins]) -> Callable[[tuple], tuple]:
    """Map a location in the expanded data back to the item written in the file."""

    def remap(path: tuple) -> tuple:
        if len(path) < 3 or path[0] != "rules" or path[1] not in origins_by_rule:
            return path
        rule = origins_by_rule[path[1]]
        if path[2] in rule.from_combo:
            return (*path[:2], "use")
        items = rule.items.get(path[2], [])
        if len(path) >= 4 and isinstance(path[3], int) and path[3] < len(items):
            return (*path[:3], *items[path[3]], *path[4:])
        return path

    return remap


def parse_ruleset(doc: Document, library: SnippetLibrary) -> Ruleset:
    """Validate a ruleset document after expanding its snippets."""
    problems: list[Problem] = []
    data = doc.data
    if data is None:
        data = {"version": 2, "rules": []}
    if not isinstance(data, dict):
        raise ConfigError([Problem(doc.file, (), 1, "a ruleset must be a mapping")])
    expanded = dict(data)
    origins: dict[int, Origins] = {}
    raw_rules = data.get("rules")
    if isinstance(raw_rules, list):
        expansion = _Expansion(library, problems, doc.file, doc)
        rules = []
        for index, raw in enumerate(raw_rules):
            rule, origin = expansion.rule(raw, ("rules", index))
            rules.append(rule)
            origins[index] = origin
        expanded["rules"] = rules
    if problems:
        raise ConfigError(problems)
    try:
        return Ruleset.model_validate(expanded)
    except ValidationError as exc:
        raise ConfigError(doc.problems(exc, expanded, _remap(origins))) from None


def check_snippet(doc: Document, kind: str, library: SnippetLibrary) -> None:
    """Validate one snippet document on its own; raise ConfigError with located problems."""
    data = doc.data

    def fail(path: tuple[str | int, ...], message: str) -> ConfigError:
        return ConfigError([Problem(doc.file, path, doc.line(path), message)])

    if kind == "match":
        if isinstance(data, dict) and "use" in data:
            raise fail(("use",), "snippets cannot use other snippets")
        try:
            Match.model_validate(data)
        except ValidationError as exc:
            raise ConfigError(doc.problems(exc)) from None
    elif kind == "action":
        if isinstance(data, dict) and "steps" in data:
            steps = data["steps"]
            if set(data) != {"steps"} or not isinstance(steps, list) or not steps:
                raise fail((), "a multi-step snippet holds only a nonempty steps list")
            for index, step in enumerate(steps):
                try:
                    Step.model_validate(step)
                except ValidationError as exc:
                    raise ConfigError(
                        [
                            Problem(
                                doc.file,
                                ("steps", index, *p.path),
                                doc.line(("steps", index, *p.path)),
                                p.message,
                            )
                            for p in doc.problems(exc, step)
                        ]
                    ) from None
        else:
            try:
                Step.model_validate(data)
            except ValidationError as exc:
                raise ConfigError(doc.problems(exc)) from None
    elif kind == "combo":
        if not isinstance(data, dict) or not set(data) <= COMBO_KEYS or "sequence" not in data:
            raise fail(
                (), "a combo snippet holds sequence and optionally trigger, scope, after_sequence"
            )
        try:
            parse_ruleset(
                DocumentView(
                    doc, {"version": 2, "rules": [{"id": "snippet", **data}]}, ("rules", 0)
                ),
                library,
            )
        except ConfigError as exc:
            raise ConfigError(
                [
                    Problem(
                        p.file,
                        p.path[2:] if p.path[:2] == ("rules", 0) else p.path,
                        p.line,
                        p.message,
                    )
                    for p in exc.problems
                ]
            ) from None
    else:
        raise ValueError(f"unknown snippet kind {kind}")


@dataclass
class DataDir:
    root: Path

    @property
    def rules(self) -> Path:
        return self.root / "rules"

    @property
    def profiles(self) -> Path:
        return self.root / "profiles"

    @property
    def snippets(self) -> Path:
        return self.root / "snippets"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    def library(self) -> SnippetLibrary:
        return SnippetLibrary([self.snippets, builtin_snippets()])

    def ruleset_path(self, name: str) -> Path:
        if not NAME.fullmatch(name):
            raise ValueError("invalid ruleset name")
        return self.rules / f"{name}.yaml"

    def profile_path(self, name: str) -> Path:
        if not NAME.fullmatch(name):
            raise ValueError("invalid profile name")
        return self.profiles / f"{name}.yaml"

    def load_ruleset(self, name: str) -> Ruleset:
        path = self.ruleset_path(name)
        if not path.is_file():
            raise ConfigError([Problem(f"rules/{name}.yaml", (), None, "ruleset not found")])
        return parse_ruleset(yamlio.load(path, f"rules/{name}.yaml"), self.library())

    def load_profile(self, name: str) -> Profile:
        path = self.profile_path(name)
        if not path.is_file():
            raise ConfigError([Problem(f"profiles/{name}.yaml", (), None, "profile not found")])
        doc = yamlio.load(path, f"profiles/{name}.yaml")
        profile = parse_profile(doc)
        if profile.name != name:
            # Logs and the control socket are keyed by name, so it must match the file.
            message = f"name must match the file name ({name})"
            raise ConfigError([Problem(doc.file, ("name",), doc.line(("name",)), message)])
        return profile

    def profile_rules(self, profile: Profile) -> list[tuple[str, Rule]]:
        """All rules of a profile in evaluation order: ruleset order, then file order."""
        problems: list[Problem] = []
        rules: list[tuple[str, Rule]] = []
        owner: dict[str, str] = {}
        for name in profile.rulesets:
            try:
                ruleset = self.load_ruleset(name)
            except ConfigError as exc:
                problems.extend(exc.problems)
                continue
            for rule in ruleset.rules:
                if rule.id in owner:
                    problems.append(
                        Problem(
                            f"rules/{name}.yaml",
                            ("rules",),
                            None,
                            f"rule id {rule.id} is also used in ruleset {owner[rule.id]}",
                        )
                    )
                owner[rule.id] = name
                rules.append((name, rule))
        if problems:
            raise ConfigError(problems)
        return rules

    def watched_files(self, profile: Profile) -> list[Path]:
        files = [self.ruleset_path(n) for n in profile.rulesets]
        files.extend(self.library().files())
        return files


def parse_profile(doc: Document) -> Profile:
    try:
        return Profile.model_validate(doc.data)
    except ValidationError as exc:
        raise ConfigError(doc.problems(exc)) from None
