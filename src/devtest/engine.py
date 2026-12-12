"""Counting, triggers and step selection; combining the chosen steps into one set of effects.

Everything here is synchronous and runs on the mitmproxy event loop, so a request's counter
updates happen atomically. Nothing here touches the network.

Per spec §3.3 and §5:
- every enabled matching rule counts +1 for its scope;
- a hit is triggered when the window is on, the count reached ``start_at``, it is an
  ``every_nth`` hit and it is sampled by ``probability``; only triggered hits advance the
  sequence (an unsampled hit is a passthrough and uses up no step);
- modifiers from all hits stack in rule order; the first terminal wins.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Literal

from devtest.model import (
    TERMINALS,
    Action,
    Cycle,
    DelayAfter,
    DelayBefore,
    FailFor,
    Malform,
    PatchJson,
    RemoveHeader,
    SetHeader,
    SlowBody,
    Truncate,
)
from devtest.plan import CompiledRule, Plan, Request, Response

logger = logging.getLogger(__name__)

DEFAULT_CAPACITY = 10_000
MAX_SCOPE_LENGTH = 256
MAX_EXPLAIN_ORDINAL = 100_000

Outcome = Literal["window_off", "before_start", "not_nth", "not_sampled", "triggered"]
DropReason = Literal["no_response", "no_body", "duplicate"]
BODY_MODIFIERS = frozenset({"patch_json", "malform", "truncate", "slow_body"})
ONCE = frozenset({"malform", "truncate", "slow_body"})
EXPLAIN_SAMPLE_BUDGET = 200_000
EVICTION_LOG_EVERY = 1000


@dataclass(frozen=True, slots=True)
class Hit:
    """One matching rule's decision for one request."""

    rule: str
    ruleset: str
    phase: str
    scope: str
    count: int
    outcome: Outcome
    seed: int = 0
    position: int | None = None  # sequence position, when triggered
    step: int | None = None  # step index, or None for passthrough
    actions: tuple[Action, ...] = ()

    @property
    def terminal(self) -> Action | None:
        return next((a for a in self.actions if a.action in TERMINALS), None)


@dataclass(frozen=True, slots=True)
class Mod:
    """One modifier action with the rule that chose it and, for delays, the seconds to wait."""

    rule: str
    phase: str
    action: Action
    seconds: float = 0.0

    @property
    def changes_response(self) -> bool:
        kind = self.action.action
        if kind in {"set_header", "remove_header"}:
            return getattr(self.action, "target", "response") == "response"
        return kind == "delay_after" or kind in BODY_MODIFIERS


@dataclass
class Effects:
    """Everything chosen for one request, in rule order.

    What the winning terminal leaves room for:
    - ``timeout`` / ``disconnect``: no response is sent, so response modifiers are dropped;
    - ``redirect``: a bodiless 3xx, so body modifiers are dropped;
    - ``respond`` (either phase): every response modifier applies to the new response.
    ``malform``, ``truncate`` and ``slow_body`` apply once; later ones are dropped.
    """

    modifiers: list[Mod] = field(default_factory=list)
    dropped: list[tuple[Mod, DropReason]] = field(default_factory=list)
    terminal: Action | None = None
    terminal_rule: str | None = None
    terminal_phase: str | None = None
    shadowed: list[str] = field(default_factory=list)  # rules whose terminal lost

    def copy(self) -> Effects:
        return Effects(
            list(self.modifiers),
            list(self.dropped),
            self.terminal,
            self.terminal_rule,
            self.terminal_phase,
            list(self.shadowed),
        )

    def _actions(self, kind: str) -> list[Action]:
        return [m.action for m in self.modifiers if m.action.action == kind]

    def _headers(self, target: str) -> list[SetHeader | RemoveHeader]:
        return [
            m.action
            for m in self.modifiers
            if isinstance(m.action, SetHeader | RemoveHeader) and m.action.target == target
        ]

    @property
    def delay_before(self) -> float:
        return sum(m.seconds for m in self.modifiers if m.action.action == "delay_before")

    @property
    def delay_after(self) -> float:
        return sum(m.seconds for m in self.modifiers if m.action.action == "delay_after")

    @property
    def request_headers(self) -> list[SetHeader | RemoveHeader]:
        return self._headers("request")

    @property
    def response_headers(self) -> list[SetHeader | RemoveHeader]:
        return self._headers("response")

    @property
    def patch_json(self) -> list[PatchJson]:
        return [a for a in self._actions("patch_json") if isinstance(a, PatchJson)]

    @property
    def malform(self) -> Malform | None:
        return next((a for a in self._actions("malform") if isinstance(a, Malform)), None)

    @property
    def truncate(self) -> Truncate | None:
        return next((a for a in self._actions("truncate") if isinstance(a, Truncate)), None)

    @property
    def slow_body(self) -> SlowBody | None:
        return next((a for a in self._actions("slow_body") if isinstance(a, SlowBody)), None)

    @property
    def touches_response(self) -> bool:
        return any(m.changes_response for m in self.modifiers)

    def add(self, hit: Hit) -> None:
        terminal = hit.terminal
        if terminal is not None:
            if self.terminal is None:
                self.terminal = terminal
                self.terminal_rule = hit.rule
                self.terminal_phase = hit.phase
            else:
                self.shadowed.append(hit.rule)
        for index, action in enumerate(hit.actions):
            kind = action.action
            if kind in TERMINALS:
                continue
            seconds = 0.0
            if isinstance(action, DelayBefore | DelayAfter):
                seconds = action.seconds
                jitter = getattr(action, "jitter", 0.0)
                if jitter:
                    channel = f"{kind}:{index}"
                    seconds += jitter * fraction(hit.seed, hit.rule, hit.scope, hit.count, channel)
            mod = Mod(hit.rule, hit.phase, action, seconds)
            if kind in ONCE and self._actions(kind):
                self.dropped.append((mod, "duplicate"))
            else:
                self.modifiers.append(mod)

    def settle(self) -> None:
        """Drop the modifiers that the winning terminal leaves no room for."""
        kind = self.terminal.action if self.terminal is not None else None
        if kind in {"timeout", "disconnect"}:
            reason: DropReason = "no_response"
            doomed = [m for m in self.modifiers if m.changes_response]
        elif kind == "redirect":
            reason = "no_body"
            doomed = [m for m in self.modifiers if m.action.action in BODY_MODIFIERS]
        else:
            return
        self.dropped.extend((m, reason) for m in doomed)
        self.modifiers = [m for m in self.modifiers if m not in doomed]


def fold(hits: Iterable[Hit], effects: Effects) -> Effects:
    for hit in hits:
        effects.add(hit)
    effects.settle()
    return effects


@dataclass(frozen=True, slots=True)
class Decision:
    plan: Plan
    hits: tuple[Hit, ...]
    effects: Effects
    responded: bool = False  # the response phase has been decided

    @property
    def upstream_called(self) -> bool:
        return self.effects.terminal is None or self.effects.terminal_phase == "response"


@dataclass
class Counter:
    count: int = 0
    position: int = 0
    first_seen: float = 0.0


CounterKey = tuple[str, str, str]  # (rule id, rule digest, scope)


def fraction(seed: int, rule: str, scope: str, count: int, channel: str) -> float:
    """A stateless, replayable number in [0, 1) for one hit and one purpose."""
    material = json.dumps(
        ["devtest-sample-v1", seed, rule, scope, count, channel],
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode()
    value = int.from_bytes(hashlib.sha256(material).digest()[:8], "big") >> 11
    return value / (1 << 53)


def scope_of(rule: CompiledRule, request: Request) -> str:
    """``global``, ``ip:<address>`` or ``header:<value>``; a missing header counts as global.

    Values that are long or not printable ASCII are replaced by a short hash.
    """
    kind = rule.rule.scope
    if kind == "global":
        return "global"
    if kind == "client_ip":
        prefix, value = "ip:", request.client_ip
    else:
        values = request.headers.get(kind.removeprefix("header:").lower(), ())
        prefix, value = "header:", values[0] if values else ""
    return scope_key(prefix, value)


def scope_key(prefix: str, value: str) -> str:
    """The counter key for a scope value; ``prefix`` is ``ip:`` or ``header:``."""
    if not value:
        return "global"
    if len(value) > MAX_SCOPE_LENGTH or not (value.isascii() and value.isprintable()):
        digest = hashlib.sha256(value.encode("utf-8", "surrogatepass")).hexdigest()[:16]
        return f"{prefix}sha256:{digest}"
    return prefix + value


def window_on(rule: CompiledRule, elapsed: float) -> bool:
    window = rule.rule.trigger.window
    if isinstance(window, FailFor):
        return elapsed < window.fail_for
    if isinstance(window, Cycle):
        period = window.cycle.on + window.cycle.off
        return elapsed % period < window.cycle.on
    return True


def outcome(rule: CompiledRule, scope: str, count: int, elapsed: float) -> Outcome:
    """Whether hit number ``count`` triggers. Pure: depends on nothing but its arguments."""
    trigger = rule.rule.trigger
    if not window_on(rule, elapsed):
        return "window_off"
    if count < trigger.start_at:
        return "before_start"
    if trigger.every_nth and (count - trigger.start_at + 1) % trigger.every_nth:
        return "not_nth"
    if trigger.probability < 1 and not (
        trigger.probability > 0
        and fraction(trigger.seed, rule.id, scope, count, "probability") < trigger.probability
    ):
        return "not_sampled"
    return "triggered"


def hit_for(
    rule: CompiledRule, scope: str, count: int, position_before: int, elapsed: float
) -> Hit:
    """The decision for one hit, given the sequence position reached so far."""
    result = outcome(rule, scope, count, elapsed)
    seed = rule.rule.trigger.seed
    base = (rule.id, rule.ruleset, rule.rule.phase, scope, count, result, seed)
    if result != "triggered":
        return Hit(*base)
    position = position_before + 1
    chosen = rule.step(position)
    if chosen is None:
        return Hit(*base, position)
    index, step = chosen
    actions = tuple(a for a in step.actions if a.action != "passthrough")
    return Hit(*base, position, index, actions)


class Engine:
    def __init__(
        self,
        plan: Plan,
        *,
        clock: Callable[[], float] = time.monotonic,
        capacity: int = DEFAULT_CAPACITY,
    ):
        self.plan = plan
        self._clock = clock
        self._capacity = capacity
        self._counters: OrderedDict[CounterKey, Counter] = OrderedDict()
        self._evictions = 0

    # ------------------------------------------------------------ plan swap

    def load(self, plan: Plan) -> None:
        """Swap in a new plan. Counters survive only for rules whose content is unchanged."""
        kept = plan.keys
        for key in [k for k in self._counters if (k[0], k[1]) not in kept]:
            del self._counters[key]
        self.plan = plan

    # ------------------------------------------------------------ live decisions

    def _counter(self, rule: CompiledRule, scope: str, now: float) -> Counter:
        key = (rule.id, rule.digest, scope)
        counter = self._counters.get(key)
        if counter is not None:
            self._counters.move_to_end(key)
            return counter
        counter = Counter(first_seen=now)
        if (rule.id, rule.digest) not in self.plan.keys:
            # A request that began before a reload, for a rule the reload removed or changed:
            # decide it, but keep no counter for a rule that no longer exists.
            return counter
        if len(self._counters) >= self._capacity:
            evicted, _ = self._counters.popitem(last=False)
            if self._evictions % EVICTION_LOG_EVERY == 0:
                logger.warning(
                    "counters_full capacity=%s evictions=%s rule=%s",
                    self._capacity,
                    self._evictions + 1,
                    evicted[0],
                )
            self._evictions += 1
        self._counters[key] = counter
        return counter

    def _hits(
        self, rules: tuple[CompiledRule, ...], request: Request, response: Response | None
    ) -> list[Hit]:
        now = self._clock()
        hits = []
        for rule in rules:
            if rule.failures(request, response):
                continue
            scope = scope_of(rule, request)
            counter = self._counter(rule, scope, now)
            counter.count += 1
            hit = hit_for(rule, scope, counter.count, counter.position, now - counter.first_seen)
            if hit.outcome == "triggered":
                counter.position += 1
            hits.append(hit)
        return hits

    def on_request(self, request: Request, plan: Plan | None = None) -> Decision:
        """Decide the request phase; keep the Decision for :meth:`on_response`."""
        plan = plan or self.plan
        hits = self._hits(plan.request_rules, request, None)
        return Decision(plan, tuple(hits), fold(hits, Effects()))

    def on_response(self, request: Request, response: Response, earlier: Decision) -> Decision:
        """Decide the response phase for the real upstream response.

        Returns ``earlier`` unchanged when no upstream was called (the request phase chose a
        terminal, whose synthetic response still reaches the response hook) or when the
        response phase was already decided. Response rules see the unmodified request.
        """
        if earlier.responded or not earlier.upstream_called:
            return earlier
        hits = self._hits(earlier.plan.response_rules, request, response)
        effects = fold(hits, earlier.effects.copy())
        return Decision(earlier.plan, (*earlier.hits, *hits), effects, responded=True)

    # ------------------------------------------------------------ inspection

    def explain(
        self,
        request: Request,
        response: Response | None = None,
        *,
        ordinal: int | None = None,
        elapsed: float = 0.0,
    ) -> dict:
        """What would happen to ``request`` now, or at hit number ``ordinal`` of every rule.

        Reads counters but never changes them. Request values are never included.
        """
        if ordinal is not None and (
            type(ordinal) is not int or not 1 <= ordinal <= MAX_EXPLAIN_ORDINAL
        ):
            raise ValueError(f"ordinal must be an integer from 1 to {MAX_EXPLAIN_ORDINAL}")
        plan = self.plan
        now = self._clock()
        budget = [EXPLAIN_SAMPLE_BUDGET]
        candidates: list[dict] = []
        hits: list[Hit] = []
        for rule in plan.rules:
            phase = rule.rule.phase
            failures = rule.failures(request, response)
            candidates.append(
                {
                    "rule": rule.id,
                    "ruleset": rule.ruleset,
                    "phase": phase,
                    "enabled": rule.rule.enabled,
                    "matches": not failures,
                    "failures": failures,
                }
            )
            if failures or not rule.rule.enabled or (phase == "response" and response is None):
                continue
            scope = scope_of(rule, request)
            if ordinal is None:
                counter = self._counters.get((rule.id, rule.digest, scope)) or Counter(
                    first_seen=now
                )
                hit = hit_for(
                    rule, scope, counter.count + 1, counter.position, now - counter.first_seen
                )
            else:
                position = replay_position(rule, scope, ordinal, elapsed, budget)
                hit = hit_for(rule, scope, ordinal, position, elapsed)
            hits.append(hit)
        applied = [h for h in hits if h.phase == "request"]
        effects = fold(applied, Effects())
        if effects.terminal is None:
            response_hits = [h for h in hits if h.phase == "response"]
            effects = fold(response_hits, effects.copy())
            applied.extend(response_hits)
        dropped: dict[str, list[str]] = {}
        for mod, reason in effects.dropped:
            dropped.setdefault(mod.rule, []).append(f"{mod.action.action}:{reason}")
        by_rule = {h.rule: h for h in applied}
        for row in candidates:
            hit = by_rule.get(row["rule"])
            if hit is not None:
                row["decision"] = describe(hit) | {
                    "shadowed": hit.rule in effects.shadowed,
                    "dropped": dropped.get(hit.rule, []),
                }
        return {
            "plan_version": plan.version,
            "candidates": candidates,
            "terminal": (
                {"rule": effects.terminal_rule, "action": effects.terminal.action}
                if effects.terminal is not None
                else None
            ),
            "upstream_called": effects.terminal is None or effects.terminal_phase == "response",
        }

    def snapshot(self, *, rule_id: str | None = None, limit: int | None = None) -> list[dict]:
        """The counters (of one rule, at most ``limit``), each with what its next hit would do
        if it came now."""
        now = self._clock()
        rules = {(r.id, r.digest): r for r in self.plan.rules}
        rows: list[dict] = []
        for key, c in self._counters.items():
            if rule_id is not None and key[0] != rule_id:
                continue
            if limit is not None and len(rows) >= limit:
                break
            rule = rules.get((key[0], key[1]))
            age = now - c.first_seen
            following = (
                describe(hit_for(rule, key[2], c.count + 1, c.position, age))
                if rule is not None
                else None
            )
            rows.append(
                {
                    "rule": key[0],
                    "scope": key[2],
                    "count": c.count,
                    "position": c.position,
                    "age_seconds": round(age, 3),
                    "next": following,
                }
            )
        return rows

    def counter_total(self, rule_id: str | None = None) -> int:
        if rule_id is None:
            return len(self._counters)
        return sum(1 for key in self._counters if key[0] == rule_id)

    def reset(self, *, rule: str | None = None, scope: str | None = None) -> int:
        keys = [
            k
            for k in self._counters
            if (rule is None or k[0] == rule) and (scope is None or k[2] == scope)
        ]
        for key in keys:
            del self._counters[key]
        return len(keys)


def replay_position(
    rule: CompiledRule, scope: str, count: int, elapsed: float, budget: list[int] | None = None
) -> int:
    """The sequence position reached before hit ``count`` if every hit came at ``elapsed``.

    Without sampling this is arithmetic. With sampling only the hits that pass ``start_at``
    and ``every_nth`` are sampled, within a ``budget`` shared by one explain call.
    """
    trigger = rule.rule.trigger
    if not window_on(rule, elapsed) or count <= trigger.start_at or trigger.probability <= 0:
        return 0
    step = trigger.every_nth or 1
    candidates = range(trigger.start_at + step - 1, count, step)
    if trigger.probability >= 1:
        return len(candidates)
    if budget is not None:
        budget[0] -= len(candidates)
        if budget[0] < 0:
            raise ValueError("ordinal is too large to replay these rules; use a smaller one")
    return sum(
        fraction(trigger.seed, rule.id, scope, n, "probability") < trigger.probability
        for n in candidates
    )


def describe(hit: Hit) -> dict:
    """A value-free summary of a hit for explain output and logs."""
    return {
        "scope_kind": hit.scope.split(":", 1)[0],
        "count": hit.count,
        "outcome": hit.outcome,
        "position": hit.position,
        "step": hit.step,
        "actions": [a.action for a in hit.actions],
    }
