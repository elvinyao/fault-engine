"""A small, safe JSONPath subset: ``$``, ``.name``, ``['name']``, ``["name"]``, ``[index]``.

No wildcards, filters or recursion: every path addresses at most one value.
"""

from __future__ import annotations

import json
import math
import re
from typing import Any

Segment = str | int
_NAME = re.compile(r"[A-Za-z_$][A-Za-z0-9_$-]*")
_MISSING = object()
MAX_PATH = 512


def parse_path(path: str) -> tuple[Segment, ...]:
    if not isinstance(path, str) or len(path) > MAX_PATH or not path.startswith("$"):
        raise ValueError("JSONPath must start with $ (for example $.user.id or $.items[0])")
    segments: list[Segment] = []
    i = 1
    while i < len(path):
        if path[i] == ".":
            found = _NAME.match(path, i + 1)
            if not found:
                raise ValueError("invalid JSONPath name after '.'")
            segments.append(found.group())
            i = found.end()
        elif path.startswith("['", i) or path.startswith('["', i):
            quote = path[i + 1]
            end = path.find(quote + "]", i + 2)
            if end < 0:
                raise ValueError("unterminated JSONPath ['name']")
            segments.append(path[i + 2 : end])
            i = end + 2
        elif path[i] == "[":
            end = path.find("]", i)
            text = path[i + 1 : end] if end > 0 else ""
            if not re.fullmatch(r"-?\d{1,9}", text):
                raise ValueError("JSONPath index must be an integer")
            segments.append(int(text))
            i = end + 1
        else:
            raise ValueError("invalid JSONPath; use $.a.b, $['a'] or $.a[0]")
    return tuple(segments)


def _step(node: Any, segment: Segment) -> Any:
    if isinstance(segment, int):
        if isinstance(node, list) and -len(node) <= segment < len(node):
            return node[segment]
        return _MISSING
    if isinstance(node, dict) and segment in node:
        return node[segment]
    return _MISSING


def get(document: Any, path: tuple[Segment, ...]) -> tuple[bool, Any]:
    node = document
    for segment in path:
        node = _step(node, segment)
        if node is _MISSING:
            return False, None
    return True, node


def json_equal(left: Any, right: Any) -> bool:
    """Equality that keeps true/1 and false/0 apart, as JSON does."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, int | float) and isinstance(right, int | float):
        return left == right
    if type(left) is not type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(map(json_equal, left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(json_equal(left[k], right[k]) for k in left)
    return left == right


def remove(document: Any, path: tuple[Segment, ...]) -> bool:
    found, parent = get(document, path[:-1])
    last = path[-1]
    if not found:
        return False
    if isinstance(last, int) and isinstance(parent, list) and -len(parent) <= last < len(parent):
        del parent[last]
        return True
    if isinstance(last, str) and isinstance(parent, dict) and last in parent:
        del parent[last]
        return True
    return False


def set_value(document: Any, path: tuple[Segment, ...], value: Any) -> bool:
    """Set an existing parent's key or list item; missing parents are not created."""
    found, parent = get(document, path[:-1])
    last = path[-1]
    if not found:
        return False
    if isinstance(last, int) and isinstance(parent, list) and -len(parent) <= last < len(parent):
        parent[last] = value
        return True
    if isinstance(last, str) and isinstance(parent, dict):
        parent[last] = value
        return True
    return False


def retype(value: Any, kind: str) -> Any:
    """Turn a value into another JSON type while keeping it recognisable."""
    if kind == "string":
        return value if isinstance(value, str) else _json_text(value)
    if kind == "number":
        if isinstance(value, bool):
            return int(value)
        if isinstance(value, int | float):
            return value
        try:
            number = float(value) if isinstance(value, str) else 0.0
        except ValueError:
            return 0
        return number if math.isfinite(number) else 0
    if kind == "boolean":
        return bool(value)
    if kind == "null":
        return None
    if kind == "array":
        return value if isinstance(value, list) else [value]
    if kind == "object":
        return value if isinstance(value, dict) else {"value": value}
    raise ValueError(f"unknown JSON type {kind}")


def _json_text(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))
