"""A frozen execution plan: the profile's rules compiled for fast, read-only matching.

The add-on takes one plan reference per request; hot reload swaps the reference whole.
"""

from __future__ import annotations

import hashlib
import itertools
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from devtest.bodymatch import BodyMatcher, TextMatcher
from devtest.model import Match, Profile, ResponseMatch, Rule, Step
from devtest.patterns import Glob, Regex, compile_glob, compile_regex

_versions = itertools.count(1)


@dataclass(frozen=True, slots=True)
class Request:
    """What matching needs from a request, as the add-on must build it.

    - ``host``: the request host without the port.
    - ``path``: the path without the query string.
    - ``query``: every value of each parameter, in order.
    - ``headers``: lower-case names; one entry per header line, values not split on commas.
    - ``body``: the decoded body (content encoding removed), or None when there is none.
    - ``listener``: the port the client connected to; ``mode``: the mode's full spec.
    The same, unmodified Request is passed to the response phase.
    """

    method: str
    host: str
    path: str
    listener: int | None = None
    query: Mapping[str, Sequence[str]] = field(default_factory=dict)
    headers: Mapping[str, Sequence[str]] = field(default_factory=dict)
    body: bytes | None = None
    client_ip: str = ""
    mode: str = ""


@dataclass(frozen=True, slots=True)
class Response:
    """The real upstream response, before any change; same conventions as :class:`Request`."""

    status: int
    headers: Mapping[str, Sequence[str]] = field(default_factory=dict)
    body: bytes | None = None


@dataclass(frozen=True, slots=True)
class CompiledResponseMatch:
    codes: frozenset[int]
    classes: frozenset[int]
    headers: tuple[tuple[str, TextMatcher], ...]
    body: BodyMatcher | None

    @classmethod
    def compile(cls, match: ResponseMatch) -> CompiledResponseMatch:
        codes = frozenset(s for s in match.status or [] if isinstance(s, int))
        classes = frozenset(int(s[0]) for s in match.status or [] if isinstance(s, str))
        return cls(
            codes,
            classes,
            tuple((k, TextMatcher.compile(v)) for k, v in match.headers.items()),
            BodyMatcher.compile(match.body) if match.body else None,
        )

    def failures(self, response: Response) -> list[str]:
        failed = []
        if (self.codes or self.classes) and not (
            response.status in self.codes or response.status // 100 in self.classes
        ):
            failed.append("response.status")
        if any(not m.matches(response.headers.get(k, ())) for k, m in self.headers):
            failed.append("response.headers")
        if self.body is not None and not self.body.matches(response.body):
            failed.append("response.body")
        return failed


@dataclass(frozen=True, slots=True)
class CompiledMatch:
    host: Glob | None
    listener: frozenset[int] | None
    methods: frozenset[str] | None
    path: Glob | None
    path_regex: Regex | None
    query: tuple[tuple[str, TextMatcher], ...]
    headers: tuple[tuple[str, TextMatcher], ...]
    body: BodyMatcher | None
    response: CompiledResponseMatch | None

    @classmethod
    def compile(cls, match: Match) -> CompiledMatch:
        return cls(
            compile_glob(match.host, ignore_case=True) if match.host else None,
            frozenset(match.listener) if match.listener else None,
            frozenset(match.methods) if match.methods else None,
            compile_glob(match.path) if match.path is not None else None,
            compile_regex(match.path_regex, full=True) if match.path_regex else None,
            tuple((k, TextMatcher.compile(v)) for k, v in match.query.items()),
            tuple((k, TextMatcher.compile(v)) for k, v in match.headers.items()),
            BodyMatcher.compile(match.body) if match.body else None,
            CompiledResponseMatch.compile(match.response) if match.response else None,
        )

    def request_failures(self, request: Request) -> list[str]:
        """Names of the dimensions that did not match; never their values."""
        failed = []
        if self.host is not None and not self.host.matches(request.host):
            failed.append("host")
        if self.listener is not None and request.listener not in self.listener:
            failed.append("listener")
        if self.methods is not None and request.method.upper() not in self.methods:
            failed.append("method")
        if (self.path is not None and not self.path.matches(request.path)) or (
            self.path_regex is not None and not self.path_regex.matches(request.path)
        ):
            failed.append("path")
        if any(not m.matches(request.query.get(k, ())) for k, m in self.query):
            failed.append("query")
        if any(not m.matches(request.headers.get(k, ())) for k, m in self.headers):
            failed.append("headers")
        if self.body is not None and not self.body.matches(request.body):
            failed.append("body")
        return failed

    def failures(self, request: Request, response: Response | None) -> list[str]:
        failed = self.request_failures(request)
        if self.response is not None:
            if response is None:
                failed.append("response")
            else:
                failed.extend(self.response.failures(response))
        return failed


def rule_hash(rule: Rule) -> str:
    """Content hash used to keep a rule's counters across reloads only while it is unchanged.

    ``enabled`` is left out, so switching a rule off and on again keeps its counters.
    """
    data = rule.model_dump_json(by_alias=True, exclude={"enabled"})
    return hashlib.sha256(data.encode()).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class CompiledRule:
    rule: Rule
    ruleset: str
    digest: str
    matches: tuple[CompiledMatch, ...]
    cumulative: tuple[int, ...]  # cumulative[i] = total repeats of steps 0..i

    @property
    def id(self) -> str:
        return self.rule.id

    @property
    def total(self) -> int:
        return self.cumulative[-1]

    @classmethod
    def compile(cls, ruleset: str, rule: Rule) -> CompiledRule:
        return cls(
            rule,
            ruleset,
            rule_hash(rule),
            tuple(CompiledMatch.compile(m) for m in rule.match),
            tuple(itertools.accumulate(step.repeat for step in rule.sequence)),
        )

    def failures(self, request: Request, response: Response | None = None) -> list[str]:
        """Empty when any OR branch matches; otherwise the failures of the closest branch."""
        best: list[str] | None = None
        for match in self.matches:
            failed = match.failures(request, response)
            if not failed:
                return []
            if best is None or len(failed) < len(best):
                best = failed
        return best or []

    def may_match_response(self, request: Request) -> bool:
        """Whether some response to ``request`` could match this rule."""
        return any(not match.request_failures(request) for match in self.matches)

    def step(self, position: int) -> tuple[int, Step] | None:
        """The step at a 1-based sequence position, or None for passthrough."""
        index = position - 1
        if index < 0:
            return None
        if index >= self.total:
            after = self.rule.after_sequence
            if after == "passthrough":
                return None
            if after == "repeat_last":
                return len(self.rule.sequence) - 1, self.rule.sequence[-1]
            index %= self.total
        step_index = bisect_right(self.cumulative, index)
        return step_index, self.rule.sequence[step_index]


@dataclass(frozen=True, slots=True)
class Plan:
    profile: Profile | None
    rules: tuple[CompiledRule, ...]
    request_rules: tuple[CompiledRule, ...]
    response_rules: tuple[CompiledRule, ...]
    keys: frozenset[tuple[str, str]]
    version: int


def compile_plan(profile: Profile | None, rules: Sequence[tuple[str, Rule]]) -> Plan:
    compiled = tuple(CompiledRule.compile(ruleset, rule) for ruleset, rule in rules)
    ids = [r.id for r in compiled]
    if len(set(ids)) != len(ids):
        raise ValueError("rule ids must be unique within a profile")
    enabled = [r for r in compiled if r.rule.enabled]
    return Plan(
        profile,
        compiled,
        tuple(r for r in enabled if r.rule.phase == "request"),
        tuple(r for r in enabled if r.rule.phase == "response"),
        frozenset((r.id, r.digest) for r in compiled),
        next(_versions),
    )
