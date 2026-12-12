"""Compiled match conditions for text values and bodies.

Every matcher only answers yes or no; none of them reports the values it looked at.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from devtest.jsonpath import Segment, get, json_equal, parse_path
from devtest.model import BodyCondition, TextCondition
from devtest.patterns import Regex, compile_regex

BODY_MATCH_LIMIT = 1_048_576


@dataclass(frozen=True, slots=True)
class TextMatcher:
    """One condition on a value that may appear zero or more times (a header, a parameter)."""

    equals: str | None
    contains: str | None
    regex: Regex | None
    absent: bool

    @classmethod
    def compile(cls, condition: TextCondition) -> TextMatcher:
        regex = compile_regex(condition.regex) if condition.regex is not None else None
        return cls(condition.equals, condition.contains, regex, bool(condition.absent))

    def matches(self, values: Sequence[str]) -> bool:
        if self.absent:
            return not values
        return any(self._one(value) for value in values)

    def _one(self, value: str) -> bool:
        if self.equals is not None:
            return value == self.equals
        if self.contains is not None:
            return self.contains in value
        if self.regex is not None:
            return self.regex.matches(value)
        return False


@dataclass(frozen=True, slots=True)
class BodyMatcher:
    """``contains`` and ``regex`` read the first 1 MiB as UTF-8; ``json`` needs the whole
    body to be valid JSON within that limit."""

    contains: bytes | None
    regex: Regex | None
    json_paths: tuple[tuple[tuple[Segment, ...], Any], ...] | None

    @classmethod
    def compile(cls, condition: BodyCondition) -> BodyMatcher:
        contains = condition.contains.encode() if condition.contains is not None else None
        regex = compile_regex(condition.regex) if condition.regex is not None else None
        paths = None
        if condition.json_ is not None:
            paths = tuple((parse_path(p), v) for p, v in condition.json_.items())
        return cls(contains, regex, paths)

    def matches(self, body: bytes | None) -> bool:
        head = (body or b"")[:BODY_MATCH_LIMIT]
        if self.contains is not None:
            return self.contains in head
        if self.regex is not None:
            return self.regex.matches(head.decode("utf-8", errors="replace"))
        if self.json_paths is not None:
            if body is None or len(body) > BODY_MATCH_LIMIT:
                return False
            try:
                document = json.loads(body)
            except (ValueError, RecursionError):
                return False
            for path, expected in self.json_paths:
                found, value = get(document, path)
                if not found or not json_equal(value, expected):
                    return False
            return True
        return False
