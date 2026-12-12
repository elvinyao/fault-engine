"""Non-backtracking patterns: Rust regex via pydantic-core, and simple globs."""

from __future__ import annotations

from dataclasses import dataclass, field

from pydantic_core import SchemaError, SchemaValidator, ValidationError, core_schema

REGEX_LENGTH_LIMIT = 4096
UNSUPPORTED = "invalid or unsupported regex; lookaround and backreferences are not supported"


@dataclass(frozen=True, slots=True)
class Regex:
    """A compiled Rust regex. ``full`` anchors the whole input; otherwise it searches."""

    source: str
    full: bool
    _validator: SchemaValidator = field(repr=False, compare=False)

    def matches(self, value: str) -> bool:
        try:
            self._validator.validate_python(value)
        except ValidationError:
            return False
        return True


def compile_regex(pattern: str, *, full: bool = False) -> Regex:
    if len(pattern) > REGEX_LENGTH_LIMIT:
        raise ValueError(f"regex exceeds {REGEX_LENGTH_LIMIT} characters")
    try:
        # Validate the original first so unbalanced groups cannot escape the anchor wrapper.
        SchemaValidator(core_schema.str_schema(pattern=pattern, regex_engine="rust-regex"))
        wrapped = rf"\A(?:{pattern})\z" if full else pattern
        validator = SchemaValidator(
            core_schema.str_schema(pattern=wrapped, regex_engine="rust-regex")
        )
    except SchemaError:
        # The original error echoes the pattern, which may hold secrets.
        raise ValueError(UNSUPPORTED) from None
    return Regex(pattern, full, validator)


@dataclass(frozen=True, slots=True)
class Glob:
    """``*`` matches any run of characters; everything else is literal. Full match.

    Matched with the two-pointer wildcard algorithm: O(len(value) * len(pattern)), no regex.
    """

    source: str
    ignore_case: bool = False

    def matches(self, value: str) -> bool:
        pattern = self.source
        if self.ignore_case:
            pattern, value = pattern.casefold(), value.casefold()
        p = v = 0
        star = -1
        resume = 0
        while v < len(value):
            if p < len(pattern) and pattern[p] != "*" and pattern[p] == value[v]:
                p += 1
                v += 1
            elif p < len(pattern) and pattern[p] == "*":
                star, resume = p, v
                p += 1
            elif star >= 0:
                p = star + 1
                resume += 1
                v = resume
            else:
                return False
        while p < len(pattern) and pattern[p] == "*":
            p += 1
        return p == len(pattern)


def compile_glob(pattern: str, *, ignore_case: bool = False) -> Glob:
    return Glob(pattern, ignore_case)
