"""``devtest migrate``: a v1 Fault Engine config becomes a v2 ruleset and profile (spec §11).

- Each v1 service becomes a reverse mode; its rules match on that mode's port (``listener``).
  Ports outside the proxy pool (18000-18099) get the next free pool port.
- ``respond_after``, ``reset_after`` and ``disconnect_after`` make a rule ``phase: response``.
  A rule that mixes them with steps that skip the upstream cannot be one v2 rule.
- ``reset`` becomes ``disconnect`` (mode reset), ``disconnect`` becomes mode close.
- A delayed ``respond`` becomes ``delay_before`` (or ``delay_after``) plus ``respond``.
- ``admin``, ``state``, ``limits``, ``body_limit`` and ``upstream_ca`` have no v2 equivalent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from devtest.loader import SnippetLibrary, parse_profile, parse_ruleset
from devtest.model import PROXY_PORTS
from devtest.plan import compile_plan
from devtest.yamlio import ConfigError, Document, dump
from fault_engine.config import Config
from fault_engine.config import Rule as V1Rule
from fault_engine.matching import compile_path_pattern

AFTER = {"respond_after", "reset_after", "disconnect_after"}
REQUEST_ONLY = {"respond", "delay_before", "timeout", "reset", "disconnect"}
TERMINAL = {"respond", "respond_after", "timeout", "reset", "disconnect"} | AFTER
REGEX_META = set("\\.+*?()|[]{}^$#&-~")
# v2 needs a positive base delay; a v1 delay of 0 with jitter gets this.
MIN_DELAY = 0.001


@dataclass
class Migration:
    name: str
    ruleset: dict[str, Any]
    profile: dict[str, Any]
    ports: list[tuple[str, int, int]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def ruleset_text(self) -> str:
        return dump(self.ruleset)

    def profile_text(self) -> str:
        return dump(self.profile)


def v1_location(location: tuple[str | int, ...]) -> str:
    """Schema field names and indices only; never user-supplied mapping keys."""
    schema = Config.model_json_schema()
    definitions = schema.get("$defs", {})
    node = schema
    safe = []
    for part in location:
        while "$ref" in node:
            node = definitions[node["$ref"].rsplit("/", 1)[-1]]
        if isinstance(part, int) and node.get("type") == "array":
            safe.append(str(part))
            node = node["items"]
        elif isinstance(part, str) and part in node.get("properties", {}):
            safe.append(part)
            node = node["properties"][part]
        elif part in node.get("discriminator", {}).get("mapping", {}):
            safe.append(str(part))
            node = {"$ref": node["discriminator"]["mapping"][part]}
        else:
            break
    return ".".join(safe) or "<root>"


def escape_regex(text: str) -> str:
    return "".join("\\" + ch if ch in REGEX_META else ch for ch in text)


def _ports(config: Config, first_port: int, problems: list[str]) -> dict[str, int]:
    taken: set[int] = set()
    chosen: dict[str, int] = {}
    pending = []
    for service in config.services:
        if service.port in PROXY_PORTS and service.port not in taken:
            chosen[service.id] = service.port
            taken.add(service.port)
        else:
            pending.append(service.id)
    free = (p for p in [*range(first_port, 18100), *range(18000, first_port)] if p not in taken)
    for service_id in pending:
        port = next(free, None)
        if port is None:
            problems.append("more services than free ports in 18000-18099")
            break
        chosen[service_id] = port
        taken.add(port)
    return chosen


def _delay(kind: str, seconds: float, jitter: float, notes: list[str], rule: str) -> dict:
    action: dict[str, Any] = {"action": kind, "seconds": seconds}
    if seconds <= 0:
        action["seconds"] = MIN_DELAY
        notes.append(f"{rule}: a delay of 0 with jitter now waits at least {MIN_DELAY} s")
    if jitter:
        action["jitter"] = jitter
    return action


def _respond(step: Any) -> dict[str, Any]:
    action: dict[str, Any] = {"action": "respond", "status": step.status}
    if step.headers:
        action["headers"] = dict(step.headers)
    for name in ("body", "json_body", "body_base64"):
        if name in step.model_fields_set:
            action[name] = getattr(step, name)
    return action


def _step(rule: V1Rule, step: Any, notes: list[str]) -> dict[str, Any]:
    kind = step.action
    actions: list[dict[str, Any]]
    if kind == "passthrough":
        actions = [{"action": "passthrough"}]
    elif kind in {"respond", "respond_after"}:
        actions = []
        if step.delay_seconds or step.jitter_seconds:
            delay = "delay_before" if kind == "respond" else "delay_after"
            actions.append(_delay(delay, step.delay_seconds, step.jitter_seconds, notes, rule.id))
        actions.append(_respond(step))
    elif kind in {"delay_before", "delay_after"}:
        actions = [_delay(kind, step.seconds, step.jitter_seconds, notes, rule.id)]
    elif kind == "timeout":
        if step.jitter_seconds:
            notes.append(f"{rule.id}: timeout has no jitter in v2; it was dropped")
        actions = [{"action": "timeout", "seconds": step.seconds}]
    else:
        mode = "reset" if kind in {"reset", "reset_after"} else "close"
        actions = [{"action": "disconnect", "mode": mode}]
    if len(actions) == 1:
        result = actions[0]
        if step.repeat != 1:
            result = {**result, "repeat": step.repeat}
        return result
    result = {"actions": actions}
    if step.repeat != 1:
        result = {"repeat": step.repeat, **result}
    return result


def _rule(rule: V1Rule, port: int, notes: list[str], problems: list[str]) -> dict[str, Any] | None:
    kinds = [step.action for step in rule.sequence]
    after = sorted({k for k in kinds if k in AFTER})
    early = sorted({k for k in kinds if k in REQUEST_ONLY})
    if after and early:
        problems.append(
            f"{rule.id}: mixes request-only steps ({', '.join(early)}) with steps after the "
            f"upstream ({', '.join(after)}); split it into two rules by hand"
        )
        return None
    out: dict[str, Any] = {"id": rule.id}
    if after:
        out["phase"] = "response"
    match: dict[str, Any] = {"listener": [port]}
    m = rule.match
    if m.methods:
        match["methods"] = list(m.methods)
    if m.path is not None:
        if "*" in m.path:  # literal in v1, a wildcard in v2
            match["path_regex"] = escape_regex(m.path)
        else:
            match["path"] = m.path
    if m.path_regex is not None:
        match["path_regex"] = m.path_regex
    if m.query:
        match["query"] = dict(m.query)
    if m.headers:
        match["headers"] = dict(m.headers)
    out["match"] = match
    if rule.scope != "global":
        out["scope"] = f"header:{rule.scope}"
    trigger: dict[str, Any] = {}
    if rule.start_at != 1:
        trigger["start_at"] = rule.start_at
    if rule.probability != 1:
        trigger["probability"] = rule.probability
        notes.append(
            f"{rule.id}: a hit that is not sampled no longer advances the sequence "
            "(in v1 it did), and the same seed samples different hits"
        )
    if rule.seed:
        trigger["seed"] = rule.seed
    if trigger:
        out["trigger"] = trigger
    out["sequence"] = [_step(rule, step, notes) for step in rule.sequence]
    if rule.after_sequence != "passthrough":
        out["after_sequence"] = rule.after_sequence
    return out


def migrate(config: Config, *, name: str, first_port: int = 18001) -> Migration:
    if first_port not in PROXY_PORTS:
        raise ValueError("first port must be within 18000-18099")
    problems: list[str] = []
    notes: list[str] = []
    ports = _ports(config, first_port, problems)
    profile: dict[str, Any] = {
        "name": name,
        "modes": [
            {"reverse": s.upstream, "port": ports[s.id]} for s in config.services if s.id in ports
        ],
        "rulesets": [name],
    }
    rules = []
    for rule in config.rules:
        if rule.service not in ports:
            continue
        converted = _rule(rule, ports[rule.service], notes, problems)
        if converted is not None:
            rules.append(converted)
    warnings = overlaps(config)
    if any(rule.scope != "global" for rule in config.rules):
        notes.append("a request without the scope header now counts as global (v1 answered 400)")
        notes.append(
            "the scope header now reaches the upstream (v1 removed it); add a remove_header "
            "with target: request if the upstream must not see it"
        )
    if any(step.action in AFTER for rule in config.rules for step in rule.sequence):
        notes.append(
            "rules with *_after steps are phase: response; they count only requests that got "
            "an upstream response (v1 counted every matching request)"
        )
    if any(m != m.upper() for rule in config.rules for m in rule.match.methods or ()):
        notes.append("methods now match regardless of case")
    if any(rule.match.headers for rule in config.rules):
        notes.append("a repeated header now matches if any one of its lines matches")
    if any(s.host != "127.0.0.1" for s in config.services):
        notes.append(
            "the listen address is not part of a profile; see devtest command --listen-host"
        )
    dropped = [
        key
        for key in ("admin", "state", "limits", "body_limit", "upstream_ca")
        if key in config.model_fields_set
    ]
    if dropped:
        notes.append(f"not used in v2: {', '.join(dropped)}")
    result = Migration(
        name,
        {"version": 2, "rules": rules},
        profile,
        [(s.id, s.port, ports[s.id]) for s in config.services if s.id in ports],
        notes,
        problems,
        warnings,
    )
    if not problems:
        result.problems.extend(check(result))
    return result


def _disjoint(a: Any, b: Any) -> bool:
    """True only when no request can match both v1 match blocks."""
    if a.path is not None and b.path is not None and a.path != b.path:
        return True
    for literal, pattern in ((a, b), (b, a)):
        if literal.path is not None and pattern.path_regex is not None:
            if not compile_path_pattern(pattern.path_regex).fullmatch(literal.path):
                return True
    if (
        a.methods
        and b.methods
        and not {m.upper() for m in a.methods} & {m.upper() for m in b.methods}
    ):
        return True
    return any(k in b.headers and b.headers[k] != v for k, v in a.headers.items()) or any(
        k in b.query and b.query[k] != v for k, v in a.query.items()
    )


def overlaps(config: Config) -> list[str]:
    """v1 used only the first matching rule of a service; v2 applies every matching rule:
    all count, and the first terminal wins. Name each pair that may meet one request."""
    warnings = []
    for index, later in enumerate(config.rules):
        for earlier in config.rules[:index]:
            if earlier.service != later.service or _disjoint(earlier.match, later.match):
                continue
            stops = not any(step.action in TERMINAL for step in earlier.sequence)
            effect = (
                f"{later.id}'s action now applies where {earlier.id} let requests through"
                if stops and any(step.action in TERMINAL for step in later.sequence)
                else "both now count, and their actions combine"
            )
            warnings.append(
                f"{earlier.id} and {later.id} can match the same request: v1 used only "
                f"{earlier.id}; {effect}"
            )
    return warnings


def check(migration: Migration) -> list[str]:
    """Load the generated files as the add-on would; problems are located in them."""
    try:
        ruleset = parse_ruleset(
            Document(migration.ruleset_text(), f"rules/{migration.name}.yaml"), SnippetLibrary()
        )
        profile = parse_profile(
            Document(migration.profile_text(), f"profiles/{migration.name}.yaml")
        )
        compile_plan(profile, [(migration.name, rule) for rule in ruleset.rules])
    except ConfigError as exc:
        return [str(problem) for problem in exc.problems]
    except (ValueError, ValidationError) as exc:
        return [str(exc)]
    return []
