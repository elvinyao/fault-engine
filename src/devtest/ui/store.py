"""Reading and saving the data folder for the UI: rulesets, profiles and user snippets.

Every save is checked first and written atomically, so the add-on's hot reload only ever
sees valid files (spec §10). A save carries the ``version`` it was based on (a hash of the
file as the editor read it); a file changed since then is not overwritten. A change to a
ruleset or snippet is also refused when it would break a profile that loads today.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from devtest import yamlio
from devtest.loader import (
    SNIPPET_KINDS,
    DataDir,
    SnippetLibrary,
    builtin_snippets,
    check_snippet,
    parse_profile,
    parse_ruleset,
    snippet_file,
    split_snippet,
    valid_snippet_name,
)
from devtest.model import NAME, Profile, Ruleset
from devtest.plan import compile_plan
from devtest.yamlio import FILE_BYTE_LIMIT, ConfigError, Document, Problem


class NotFound(Exception):
    pass


class Conflict(Exception):
    """The file changed since the editor read it, or it is in use."""


class Invalid(Exception):
    def __init__(self, problems: list[Problem]):
        super().__init__("; ".join(str(p) for p in problems))
        self.problems = problems


def version_of(text: str | bytes | None) -> str | None:
    """A file's version: a hash of its bytes (UTF-8 for text), None for no file."""
    if text is None:
        return None
    raw = text.encode() if isinstance(text, str) else text
    return hashlib.sha256(raw).hexdigest()[:16]


def _file_version(path: Path) -> str | None:
    """The version of the bytes on disk, readable or not, so even a file that is too big or
    not UTF-8 can be replaced or removed from the UI."""
    try:
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()[:16]
    except FileNotFoundError:
        return None


def problem_json(problem: Problem) -> dict[str, Any]:
    return {
        "file": problem.file,
        "path": list(problem.path),
        "line": problem.line,
        "message": problem.message,
    }


def _name(name: str, what: str) -> str:
    if not NAME.fullmatch(name):
        raise NotFound(f"invalid {what} name")
    return name


@dataclass
class _Shown:
    text: str
    version: str | None
    problems: list[Problem]  # the file could not be read as text


def _show(path: Path, display: str) -> _Shown | None:
    version = _file_version(path)
    if version is None:
        return None
    try:
        text = yamlio.read_text(path)
    except FileNotFoundError:
        return None
    except ConfigError as exc:
        problems = [Problem(display, (), None, p.message) for p in exc.problems]
        return _Shown("", version, problems)
    return _Shown(text, version, [])


def _document(text: str, file: str) -> Document:
    if len(text.encode()) > FILE_BYTE_LIMIT:
        raise ConfigError([Problem(file, (), None, "file exceeds 1 MiB")])
    return Document(text, file)


# ---------------------------------------------------------------- pending changes


class _Library(SnippetLibrary):
    """A snippet library with unsaved user snippets laid over it (None: removed)."""

    def __init__(self, roots: list[Path], user: Path, changes: dict[str, str | None]):
        super().__init__(roots)
        self.user = user
        self.changes = changes

    def raw(self, name: str) -> Any:
        if name in self.changes:
            text = self.changes[name]
            if text is not None:
                return _document(text, name).data
            found = split_snippet(name)
            for root in self.roots:
                if root == self.user or found is None:
                    continue
                candidate = snippet_file(root, *found)
                if candidate is not None and candidate.is_file():
                    return yamlio.load(candidate, name).data
            raise KeyError(name)
        return super().raw(name)


@dataclass
class _Pending(DataDir):
    """The data folder as it would be after unsaved ruleset and snippet changes."""

    ruleset_changes: dict[str, str | None] = field(default_factory=dict)
    snippet_changes: dict[str, str | None] = field(default_factory=dict)

    def library(self) -> SnippetLibrary:
        return _Library([self.snippets, builtin_snippets()], self.snippets, self.snippet_changes)

    def load_ruleset(self, name: str) -> Ruleset:
        if name in self.ruleset_changes:
            text = self.ruleset_changes[name]
            if text is None:
                raise ConfigError([Problem(f"rules/{name}.yaml", (), None, "ruleset not found")])
            return parse_ruleset(_document(text, f"rules/{name}.yaml"), self.library())
        return super().load_ruleset(name)


def _profile_problems(data: DataDir, profile: Profile) -> list[Problem]:
    try:
        compile_plan(profile, data.profile_rules(profile))
    except ConfigError as exc:
        return exc.problems
    except ValueError as exc:
        return [Problem(f"profiles/{profile.name}.yaml", (), None, str(exc))]
    return []


# ---------------------------------------------------------------- the store


class Store:
    def __init__(self, data: DataDir):
        self.data = data

    # ------------------------------------------------------------ shared

    def _check_version(self, current: str | None, version: str | None) -> None:
        """``current``: the version of the file on disk."""
        if current != version:
            if current is None:
                raise Conflict("the file was removed since it was read")
            if version is None:
                raise Conflict("the file already exists")
            raise Conflict("the file changed since it was read; reload it first")

    def profiles(self) -> list[tuple[str, Profile | None]]:
        out: list[tuple[str, Profile | None]] = []
        if not self.data.profiles.is_dir():
            return out
        for path in sorted(self.data.profiles.glob("*.yaml")):
            if not NAME.fullmatch(path.stem):
                continue
            try:
                out.append((path.stem, self.data.load_profile(path.stem)))
            except (ConfigError, OSError):
                out.append((path.stem, None))
        return out

    def _breaks(self, pending: _Pending) -> list[Problem]:
        """Problems a pending change brings to profiles that load today."""
        found: list[Problem] = []
        for _, profile in self.profiles():
            if profile is None or _profile_problems(self.data, profile):
                continue
            found.extend(_profile_problems(pending, profile))
        return found

    # ------------------------------------------------------------ rulesets

    def ruleset_names(self) -> list[str]:
        if not self.data.rules.is_dir():
            return []
        return sorted(p.stem for p in self.data.rules.glob("*.yaml") if NAME.fullmatch(p.stem))

    def rulesets(self) -> list[dict[str, Any]]:
        users: dict[str, list[str]] = {}
        for name, profile in self.profiles():
            for ruleset in profile.rulesets if profile else []:
                users.setdefault(ruleset, []).append(name)
        out = []
        for name in self.ruleset_names():
            try:
                rules = len(self.data.load_ruleset(name).rules)
                problems: list[Problem] = []
            except ConfigError as exc:
                rules, problems = None, exc.problems
            except OSError as exc:
                rules, problems = None, [Problem(f"rules/{name}.yaml", (), None, str(exc))]
            out.append(
                {
                    "name": name,
                    "rules": rules,
                    "profiles": users.get(name, []),
                    "problems": [problem_json(p) for p in problems],
                }
            )
        return out

    def ruleset(self, name: str) -> dict[str, Any]:
        _name(name, "ruleset")
        shown = _show(self.data.ruleset_path(name), f"rules/{name}.yaml")
        if shown is None:
            raise NotFound(f"ruleset {name} not found")
        text = shown.text
        result: dict[str, Any] = {"name": name, "text": text, "version": shown.version}
        if shown.problems:
            problems = [problem_json(p) for p in shown.problems]
            return {**result, "data": None, "rules": None, "problems": problems}
        try:
            doc = _document(text, f"rules/{name}.yaml")
            result["data"] = doc.data
            ruleset = parse_ruleset(doc, self.data.library())
            result["rules"] = ruleset.model_dump(mode="json", by_alias=True)["rules"]
            result["problems"] = []
        except ConfigError as exc:
            result.setdefault("data", None)
            result["rules"] = None
            result["problems"] = [problem_json(p) for p in exc.problems]
        return result

    def check_ruleset(self, name: str, text: str) -> Ruleset:
        _name(name, "ruleset")
        try:
            ruleset = parse_ruleset(_document(text, f"rules/{name}.yaml"), self.data.library())
        except ConfigError as exc:
            raise Invalid(exc.problems) from None
        broken = self._breaks(_Pending(self.data.root, ruleset_changes={name: text}))
        if broken:
            raise Invalid(broken)
        return ruleset

    def save_ruleset(self, name: str, text: str, version: str | None) -> str | None:
        self.check_ruleset(name, text)
        path = self.data.ruleset_path(name)
        self._check_version(_file_version(path), version)
        yamlio.atomic_write(path, text)
        return version_of(text)

    def delete_ruleset(self, name: str, version: str | None) -> None:
        _name(name, "ruleset")
        path = self.data.ruleset_path(name)
        current = _file_version(path)
        if current is None:
            raise NotFound(f"ruleset {name} not found")
        self._check_version(current, version)
        users = [p for p, prof in self.profiles() if prof and name in prof.rulesets]
        if users:
            raise Conflict(f"ruleset {name} is used by {', '.join(users)}")
        path.unlink()

    # ------------------------------------------------------------ profiles

    def profile(self, name: str) -> dict[str, Any]:
        _name(name, "profile")
        shown = _show(self.data.profile_path(name), f"profiles/{name}.yaml")
        if shown is None:
            raise NotFound(f"profile {name} not found")
        text = shown.text
        result: dict[str, Any] = {"name": name, "text": text, "version": shown.version}
        if shown.problems:
            problems = [problem_json(p) for p in shown.problems]
            return {**result, "data": None, "profile": None, "problems": problems}
        try:
            result["data"] = _document(text, f"profiles/{name}.yaml").data
        except ConfigError:
            result["data"] = None
        try:
            profile = self.check_profile(name, text)
            result["profile"] = profile.model_dump(mode="json")
            result["problems"] = []
        except Invalid as exc:
            result["profile"] = None
            result["problems"] = [problem_json(p) for p in exc.problems]
        return result

    def check_profile(self, name: str, text: str) -> Profile:
        _name(name, "profile")
        file = f"profiles/{name}.yaml"
        try:
            doc = _document(text, file)
            profile = parse_profile(doc)
        except ConfigError as exc:
            raise Invalid(exc.problems) from None
        if profile.name != name:
            line = doc.line(("name",))
            message = f"name must match the file name ({name})"
            raise Invalid([Problem(file, ("name",), line, message)])
        problems = _profile_problems(self.data, profile)
        if problems:
            raise Invalid(problems)
        return profile

    def save_profile(self, name: str, text: str, version: str | None) -> str | None:
        self.check_profile(name, text)
        path = self.data.profile_path(name)
        self._check_version(_file_version(path), version)
        yamlio.atomic_write(path, text)
        return version_of(text)

    def delete_profile(self, name: str, version: str | None) -> None:
        _name(name, "profile")
        path = self.data.profile_path(name)
        current = _file_version(path)
        if current is None:
            raise NotFound(f"profile {name} not found")
        self._check_version(current, version)
        path.unlink()

    # ------------------------------------------------------------ snippets

    def _snippet_path(self, kind: str, name: str) -> Path:
        if kind not in SNIPPET_KINDS:
            raise NotFound("unknown snippet kind")
        if not valid_snippet_name(name):
            raise NotFound("invalid snippet name")
        path = snippet_file(self.data.snippets, kind, name)
        if path is None:
            raise NotFound("snippet path leads out of the snippets folder")
        return path

    def snippets(self) -> dict[str, list[dict[str, Any]]]:
        builtin = SnippetLibrary([builtin_snippets()])
        user = SnippetLibrary([self.data.snippets])
        out: dict[str, list[dict[str, Any]]] = {}
        for kind in SNIPPET_KINDS:
            builtins = set(builtin.names(kind))
            users = set(user.names(kind))
            out[kind] = [
                {
                    "name": full.partition("/")[2],
                    # "" at the top of the kind, else e.g. "elvin" or "elvin/http"
                    "folder": full.partition("/")[2].rpartition("/")[0],
                    "source": "user" if full in users else "builtin",
                    "replaces_builtin": full in users and full in builtins,
                }
                for full in sorted(builtins | users)
            ]
        return out

    def snippet(self, kind: str, name: str) -> dict[str, Any]:
        display = f"snippets/{kind}/{name}.yaml"
        shown = _show(self._snippet_path(kind, name), display)
        source = "user"
        builtin = snippet_file(builtin_snippets(), kind, name)
        if shown is None and builtin is not None:
            shown = _show(builtin, display)
            source = "builtin"
        if shown is None:
            raise NotFound(f"snippet {kind}/{name} not found")
        text = shown.text
        result: dict[str, Any] = {
            "kind": kind,
            "name": name,
            "source": source,
            "text": text,
            # The version of the user file: a builtin one is not there yet.
            "version": shown.version if source == "user" else None,
        }
        if shown.problems:
            return {**result, "data": None, "problems": [problem_json(p) for p in shown.problems]}
        try:
            doc = _document(text, f"{kind}/{name}")
            result["data"] = doc.data
            check_snippet(doc, kind, self.data.library())
            result["problems"] = []
        except ConfigError as exc:
            result.setdefault("data", None)
            result["problems"] = [problem_json(p) for p in exc.problems]
        return result

    def check_snippet(self, kind: str, name: str, text: str | None) -> None:
        pending = _Pending(self.data.root, snippet_changes={f"{kind}/{name}": text})
        if text is not None:
            try:
                check_snippet(
                    _document(text, f"snippets/{kind}/{name}.yaml"), kind, pending.library()
                )
            except ConfigError as exc:
                raise Invalid(exc.problems) from None
        broken = self._breaks(pending)
        for ruleset in self.ruleset_names():  # rulesets no profile uses yet
            try:
                self.data.load_ruleset(ruleset)
            except (ConfigError, OSError):
                continue
            try:
                pending.load_ruleset(ruleset)
            except ConfigError as exc:
                broken.extend(exc.problems)
        if broken:
            raise Invalid(list(dict.fromkeys(broken)))

    def save_snippet(self, kind: str, name: str, text: str, version: str | None) -> str | None:
        path = self._snippet_path(kind, name)
        self.check_snippet(kind, name, text)
        self._check_version(_file_version(path), version)
        yamlio.atomic_write(path, text)  # creates the sub-folders it needs
        return version_of(text)

    def delete_snippet(self, kind: str, name: str, version: str | None) -> None:
        path = self._snippet_path(kind, name)
        current = _file_version(path)
        if current is None:
            raise NotFound(f"user snippet {kind}/{name} not found")
        self._check_version(current, version)
        self.check_snippet(kind, name, None)
        path.unlink()
        # Folders that only held this snippet go too; the kind folder stays.
        top = self.data.snippets / kind
        folder = path.parent
        while folder != top and top in folder.parents:
            try:
                folder.rmdir()
            except OSError:  # not empty
                break
            folder = folder.parent
