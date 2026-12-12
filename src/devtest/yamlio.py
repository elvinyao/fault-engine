"""YAML in and out: size limits, duplicate-key rejection, and error locations by line."""

from __future__ import annotations

import os
import re
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
import yaml.constructor
import yaml.resolver
from pydantic import ValidationError

FILE_BYTE_LIMIT = 1_048_576


@dataclass(frozen=True)
class Problem:
    """One located problem. ``line`` is 1-based, or None when it cannot be located."""

    file: str
    path: tuple[str | int, ...]
    line: int | None
    message: str

    def __str__(self) -> str:
        where = self.file + (f":{self.line}" if self.line else "")
        field = ".".join(str(p) for p in self.path)
        return f"{where}: {field + ': ' if field else ''}{self.message}"


class ConfigError(Exception):
    def __init__(self, problems: Sequence[Problem]):
        self.problems = list(problems)
        super().__init__("\n".join(str(p) for p in self.problems))


OWN_PROBLEMS = frozenset({"duplicate key", "mapping keys must be strings"})


class _Loader(yaml.SafeLoader):
    """Reject duplicate keys instead of silently replacing earlier ones."""


def _mapping(loader: _Loader, node: yaml.MappingNode) -> dict:
    loader.flatten_mapping(node)
    result: dict = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=True)
        if not isinstance(key, str):
            raise yaml.constructor.ConstructorError(
                None, None, "mapping keys must be strings", key_node.start_mark
            )
        if key in result:
            raise yaml.constructor.ConstructorError(
                None, None, "duplicate key", key_node.start_mark
            )
        result[key] = loader.construct_object(value_node, deep=True)
    return result


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)

# YAML 1.2 booleans only: ``on``, ``off``, ``yes`` and ``no`` stay strings, so keys such as
# ``cycle: {on: 10s, off: 20s}`` and header values such as ``no`` read as written.
_BOOL = "tag:yaml.org,2002:bool"
_Loader.yaml_implicit_resolvers = {
    first: [(tag, regexp) for tag, regexp in resolvers if tag != _BOOL]
    for first, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Loader.add_implicit_resolver(
    _BOOL, re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"), list("tTfF")
)


MAX_NODES = 200_000


def _reject_aliases(root: yaml.Node | None, file: str) -> None:
    """Anchors and aliases are refused: they can expand a small file into a huge value."""
    seen: set[int] = set()
    stack = [root] if root is not None else []
    while stack:
        node = stack.pop()
        if id(node) in seen:
            line = node.start_mark.line + 1
            raise ConfigError(
                [Problem(file, (), line, "YAML anchors and aliases are not supported")]
            )
        seen.add(id(node))
        if len(seen) > MAX_NODES:
            raise ConfigError([Problem(file, (), None, "the file holds too many YAML values")])
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                stack.extend((key, value))
        elif isinstance(node, yaml.SequenceNode):
            stack.extend(node.value)


class Document:
    """Parsed YAML plus its node tree, so validation errors map back to lines."""

    def __init__(self, text: str, file: str):
        self.file = file
        self.text = text
        try:
            self.node = yaml.compose(text, Loader=_Loader)
            _reject_aliases(self.node, file)
            self.data: Any = yaml.load(text, Loader=_Loader)
        except yaml.YAMLError as exc:
            mark = getattr(exc, "problem_mark", None)
            line = mark.line + 1 if mark is not None else None
            if isinstance(exc, yaml.constructor.ConstructorError) and (
                exc.problem not in OWN_PROBLEMS
            ):
                problem = "unsupported YAML value or tag"
            else:
                problem = str(getattr(exc, "problem", None) or "invalid YAML")[:120]
            raise ConfigError([Problem(file, (), line, problem)]) from None
        except RecursionError:
            raise ConfigError([Problem(file, (), None, "YAML nesting is too deep")]) from None

    def line(self, path: Sequence[str | int]) -> int | None:
        node = self.node
        best = node.start_mark.line + 1 if node is not None else None
        for part in path:
            if isinstance(node, yaml.MappingNode) and isinstance(part, int):
                continue  # a shorthand form pydantic wrapped in a list
            if isinstance(node, yaml.MappingNode):
                for key_node, value_node in node.value:
                    if key_node.value == part:
                        best = key_node.start_mark.line + 1
                        node = value_node
                        break
                else:
                    return best
            elif isinstance(node, yaml.SequenceNode) and isinstance(part, int):
                if 0 <= part < len(node.value):
                    node = node.value[part]
                    best = node.start_mark.line + 1
                else:
                    return best
            else:
                return best
        return best

    def problems(
        self, error: ValidationError, validated: Any = None, remap: Any = None
    ) -> list[Problem]:
        """Turn a pydantic error into located problems. Input values are never echoed.

        ``validated`` is the data that was validated (after snippet expansion); it lets us
        drop the union tags pydantic inserts into locations. ``remap`` maps a location in
        that data back to a location in this document.
        """
        found = []
        data = self.data if validated is None else validated
        for item in error.errors(include_url=False, include_input=False, include_context=False):
            path = _data_path(item["loc"], data, keep_last=item["type"] == "missing")
            source = (remap(path) if remap else path)[:MAX_SHOWN_PATH]
            message = FIXED_MESSAGES.get(item["type"]) or item["msg"].removeprefix("Value error, ")
            found.append(Problem(self.file, source, self.line(source), message))
        return found


class DocumentView(Document):
    """Another document's text and lines over different data.

    Locations under ``prefix`` in the new data map to the same location without the prefix
    in the original file; anything else maps to the top of the file.
    """

    def __init__(self, doc: Document, data: Any, prefix: tuple[str | int, ...]):
        self.file, self.text, self.node, self.data = doc.file, doc.text, doc.node, data
        self.prefix = prefix

    def line(self, path: Sequence[str | int]) -> int | None:
        size = len(self.prefix)
        inner = tuple(path[size:]) if tuple(path[:size]) == self.prefix else ()
        return super().line(inner)


# pydantic messages that would quote the input are replaced by fixed text.
FIXED_MESSAGES = {
    "union_tag_invalid": "unknown action name",
    "union_tag_not_found": "missing action",
    "recursion_loop": "value nesting is too deep",
}
MAX_SHOWN_PATH = 24


def _data_path(
    loc: Sequence[str | int], data: Any, *, keep_last: bool = False
) -> tuple[str | int, ...]:
    """Keep only location parts that exist in the data.

    pydantic adds union tags (string parts that are not keys) and, for shorthand forms, list
    indexes into mappings. A last part that is not in the data is kept only when it names a
    missing field.
    """
    path: list[str | int] = []
    node = data
    parts = list(loc)
    for index, part in enumerate(parts):
        last = index == len(parts) - 1
        if isinstance(node, dict) and isinstance(part, str) and part in node:
            node = node[part]
            path.append(part)
        elif isinstance(node, list) and isinstance(part, int) and 0 <= part < len(node):
            node = node[part]
            path.append(part)
        elif isinstance(node, dict) and isinstance(part, int):
            continue
        elif isinstance(part, str) and not (last and keep_last):
            continue
        else:
            path.append(part)
            node = None
    return tuple(path)


def read_text(path: Path) -> str:
    with path.open("rb") as stream:
        raw = stream.read(FILE_BYTE_LIMIT + 1)
    if len(raw) > FILE_BYTE_LIMIT:
        raise ConfigError([Problem(str(path), (), None, "file exceeds 1 MiB")])
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ConfigError([Problem(str(path), (), None, "file must be UTF-8")]) from None


def load(path: Path, display: str | None = None) -> Document:
    return Document(read_text(path), display or str(path))


def atomic_write(path: Path, text: str) -> None:
    """Write via a temp file in the same directory and rename, so readers never see half."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def dump(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
