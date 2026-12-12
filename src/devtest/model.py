"""Validated v2 models: rulesets, rules, actions, snippets and launch profiles.

These models describe *resolved* documents: ``use:`` references are expanded by
``devtest.loader`` before validation. No network or file I/O happens here.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    JsonValue,
    Tag,
    field_validator,
    model_validator,
)

from devtest.jsonpath import parse_path
from devtest.patterns import REGEX_LENGTH_LIMIT, compile_regex

TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")
IDENTIFIER = r"^[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}$"
NAME = re.compile(IDENTIFIER)
MAX_SECONDS = 3600.0
_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(ms|s|m|h)?\s*$")
_UNITS = {"ms": 0.001, "s": 1.0, "m": 60.0, "h": 3600.0, None: 1.0}
SENSITIVE_SCOPE_HEADERS = frozenset(
    {
        "authorization",
        "cookie",
        "proxy-authorization",
        "host",
        "content-length",
        "transfer-encoding",
        "connection",
        "content-type",
    }
)
FRAMING_HEADERS = frozenset(
    {"content-length", "transfer-encoding", "connection", "trailer", "upgrade", "keep-alive"}
)


def _duration(value: object) -> object:
    """Accept seconds as a number or a string such as ``500ms``, ``30s``, ``2m``, ``1h``."""
    if isinstance(value, bool):
        raise ValueError("duration must be a number of seconds or a string like 30s")
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, str):
        found = _DURATION.match(value)
        if found:
            return float(found.group(1)) * _UNITS[found.group(2)]
    raise ValueError("duration must be a number of seconds or a string like 500ms, 30s, 2m")


Duration = Annotated[float, BeforeValidator(_duration), Field(ge=0, le=MAX_SECONDS)]
PositiveDuration = Annotated[float, BeforeValidator(_duration), Field(gt=0, le=MAX_SECONDS)]
Port = Annotated[int, Field(ge=1, le=65535)]
PROXY_PORTS = range(18000, 18100)


def header_name(value: str) -> str:
    if not TOKEN.fullmatch(value):
        raise ValueError("invalid HTTP header name")
    return value


def header_value(value: str) -> str:
    if any((ord(ch) < 32 and ch != "\t") or ord(ch) == 127 for ch in value):
        raise ValueError("invalid HTTP header value")
    try:
        value.encode("latin-1")
    except UnicodeEncodeError as exc:
        raise ValueError("HTTP header values must be latin-1") from exc
    return value


def _check_regex(value: str) -> str:
    compile_regex(value)
    return value


RegexStr = Annotated[str, Field(max_length=REGEX_LENGTH_LIMIT), BeforeValidator(_check_regex)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


# ---------------------------------------------------------------- matching


class TextCondition(Model):
    """Exactly one of: equals, contains, regex, absent."""

    equals: str | None = None
    contains: str | None = None
    regex: RegexStr | None = None
    absent: Literal[True] | None = None

    @model_validator(mode="before")
    @classmethod
    def shorthand(cls, value: object) -> object:
        return {"equals": value} if isinstance(value, str) else value

    @model_validator(mode="after")
    def exactly_one(self) -> Self:
        chosen = [self.equals, self.contains, self.regex, self.absent]
        if sum(v is not None for v in chosen) != 1:
            raise ValueError("use exactly one of equals, contains, regex, absent")
        return self


class BodyCondition(Model):
    """Exactly one of: contains, regex, json ({JSONPath: value}). Only the first 1 MiB is read."""

    contains: str | None = None
    regex: RegexStr | None = None
    json_: dict[str, JsonValue] | None = Field(default=None, alias="json")

    model_config = ConfigDict(populate_by_name=False)

    @model_validator(mode="after")
    def exactly_one(self) -> Self:
        if sum(v is not None for v in (self.contains, self.regex, self.json_)) != 1:
            raise ValueError("use exactly one of contains, regex, json")
        if self.json_ is not None:
            if not self.json_:
                raise ValueError("json needs at least one path")
            for path in self.json_:
                parse_path(path)
        return self


def _status_spec(value: object) -> object:
    items = value if isinstance(value, list) else [value]
    for item in items:
        if isinstance(item, bool):
            raise ValueError("status must be a code like 200 or a class like 5xx")
        if isinstance(item, int):
            if not 100 <= item <= 599:
                raise ValueError("status codes must be within 100-599")
        elif not (isinstance(item, str) and re.fullmatch(r"[1-5]xx", item)):
            raise ValueError("status must be a code like 200 or a class like 5xx")
    return items


StatusSpec = Annotated[list[int | str], BeforeValidator(_status_spec), Field(min_length=1)]


def _headers(value: dict[str, TextCondition]) -> dict[str, TextCondition]:
    normalized = {header_name(k).lower(): v for k, v in value.items()}
    if len(normalized) != len(value):
        raise ValueError("duplicate case-insensitive header names")
    return normalized


class ResponseMatch(Model):
    status: StatusSpec | None = None
    headers: dict[str, TextCondition] = Field(default_factory=dict)
    body: BodyCondition | None = None

    @field_validator("headers")
    @classmethod
    def normalized_headers(cls, value: dict[str, TextCondition]) -> dict[str, TextCondition]:
        return _headers(value)


class Match(Model):
    host: str | None = Field(default=None, min_length=1, max_length=255)
    listener: list[Port] | None = Field(default=None, min_length=1, max_length=100)
    methods: list[str] | None = Field(default=None, min_length=1, max_length=16)
    path: str | None = Field(default=None, max_length=2048)
    path_regex: RegexStr | None = None
    query: dict[str, TextCondition] = Field(default_factory=dict)
    headers: dict[str, TextCondition] = Field(default_factory=dict)
    body: BodyCondition | None = None
    response: ResponseMatch | None = None

    @field_validator("headers")
    @classmethod
    def normalized_headers(cls, value: dict[str, TextCondition]) -> dict[str, TextCondition]:
        return _headers(value)

    @field_validator("listener")
    @classmethod
    def pooled_listener(cls, value: list[int] | None) -> list[int] | None:
        if value is not None and any(port not in PROXY_PORTS for port in value):
            raise ValueError("listener ports must be within 18000-18099")
        return value

    @field_validator("path")
    @classmethod
    def valid_path(cls, value: str | None) -> str | None:
        if value is not None and (not value.startswith("/") or "?" in value):
            raise ValueError("path must start with / and exclude the query")
        return value

    @field_validator("methods")
    @classmethod
    def valid_methods(cls, value: list[str] | None) -> list[str] | None:
        if value is not None:
            if any(not TOKEN.fullmatch(m) or m.upper() == "CONNECT" for m in value):
                raise ValueError("methods must be HTTP tokens other than CONNECT")
            return [m.upper() for m in value]
        return value

    @model_validator(mode="after")
    def paths(self) -> Self:
        if self.path is not None and self.path_regex is not None:
            raise ValueError("path and path_regex are mutually exclusive")
        if self.path_regex is not None:
            compile_regex(self.path_regex, full=True)
        return self


# ---------------------------------------------------------------- trigger


class FailFor(Model):
    fail_for: PositiveDuration
    then: Literal["recover"] = "recover"


class CycleSpec(Model):
    on: PositiveDuration
    off: PositiveDuration


class Cycle(Model):
    cycle: CycleSpec


def _keyed(kind: str, *keys: str) -> Any:
    """Pick a union member by which of ``keys`` the mapping holds (for clearer errors).

    Tags are ``kind:key`` so they never look like a field name in error locations.
    """

    def pick(value: Any) -> str | None:
        if isinstance(value, dict):
            found = [k for k in keys if k in value]
            return f"{kind}:{found[0]}" if len(found) == 1 else None
        if isinstance(value, BaseModel):
            return next((f"{kind}:{k}" for k in keys if k in type(value).model_fields), None)
        return None

    return Discriminator(
        pick,
        custom_error_type="one_of_keys",
        custom_error_message=f"use exactly one of {', '.join(keys)}",
    )


Window = Annotated[
    Annotated[FailFor, Tag("window:fail_for")] | Annotated[Cycle, Tag("window:cycle")],
    _keyed("window", "fail_for", "cycle"),
]


class Trigger(Model):
    start_at: int = Field(default=1, ge=1, le=1_000_000_000)
    every_nth: int = Field(default=0, ge=0, le=1_000_000)
    probability: float = Field(default=1.0, ge=0, le=1)
    seed: int = Field(default=0, ge=0, le=2_147_483_647)
    window: Window | None = None

    @field_validator("probability", mode="before")
    @classmethod
    def numeric(cls, value: object) -> object:
        return float(value) if type(value) is int else value


# ---------------------------------------------------------------- actions


class Passthrough(Model):
    action: Literal["passthrough"]


class DelayBefore(Model):
    action: Literal["delay_before"]
    seconds: PositiveDuration
    jitter: Duration = 0.0


class DelayAfter(Model):
    action: Literal["delay_after"]
    seconds: PositiveDuration
    jitter: Duration = 0.0


class SetHeader(Model):
    action: Literal["set_header"]
    name: str
    value: str
    target: Literal["response", "request"] = "response"

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        header_name(value)
        if value.lower() in FRAMING_HEADERS:
            raise ValueError("framing headers are managed by the proxy; use truncate instead")
        return value

    @field_validator("value")
    @classmethod
    def valid_value(cls, value: str) -> str:
        return header_value(value)


class RemoveHeader(Model):
    action: Literal["remove_header"]
    name: str
    target: Literal["response", "request"] = "response"

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        header_name(value)
        if value.lower() in FRAMING_HEADERS:
            raise ValueError("framing headers are managed by the proxy")
        return value


JsonType = Literal["string", "number", "boolean", "null", "array", "object"]


class PatchJson(Model):
    action: Literal["patch_json"]
    remove: list[str] = Field(default_factory=list)
    set: dict[str, JsonValue] = Field(default_factory=dict)
    retype: dict[str, JsonType] = Field(default_factory=dict)

    @model_validator(mode="after")
    def paths(self) -> Self:
        if not (self.remove or self.set or self.retype):
            raise ValueError("patch_json needs remove, set or retype")
        for path in [*self.remove, *self.set, *self.retype]:
            if not parse_path(path):
                raise ValueError("patch_json cannot target the document root")
        return self


class SlowBody(Model):
    action: Literal["slow_body"]
    bytes_per_second: int = Field(ge=1, le=1_000_000_000)
    first_byte_delay: Duration = 0.0


class Truncate(Model):
    action: Literal["truncate"]
    after_bytes: int | None = Field(default=None, ge=0)
    after_percent: float | None = Field(default=None, ge=0, le=100)
    mode: Literal["close", "length_mismatch"] = "close"

    @field_validator("after_percent", mode="before")
    @classmethod
    def numeric(cls, value: object) -> object:
        return float(value) if type(value) is int else value

    @model_validator(mode="after")
    def one_limit(self) -> Self:
        if (self.after_bytes is None) == (self.after_percent is None):
            raise ValueError("use exactly one of after_bytes, after_percent")
        return self


class Malform(Model):
    action: Literal["malform"]
    kind: Literal["invalid_json", "empty", "wrong_content_type"]
    content_type: str = "text/html; charset=utf-8"

    @field_validator("content_type")
    @classmethod
    def valid_value(cls, value: str) -> str:
        return header_value(value)

    @model_validator(mode="after")
    def content_type_use(self) -> Self:
        if "content_type" in self.model_fields_set and self.kind != "wrong_content_type":
            raise ValueError("content_type applies only to kind: wrong_content_type")
        return self


class Respond(Model):
    action: Literal["respond"]
    status: int = Field(ge=200, le=599)
    headers: dict[str, str] = Field(default_factory=dict)
    body: str | None = None
    json_body: JsonValue = None
    body_base64: str | None = None

    @model_validator(mode="after")
    def valid(self) -> Self:
        if len({"body", "json_body", "body_base64"} & self.model_fields_set) > 1:
            raise ValueError("choose only one of body, json_body, body_base64")
        try:
            content = self.body_bytes()
        except (ValueError, binascii.Error) as exc:
            raise ValueError("invalid body_base64") from exc
        if self.status in {204, 205, 304} and content:
            raise ValueError("this status cannot have a body")
        seen: set[str] = set()
        for name, value in self.headers.items():
            key = header_name(name).lower()
            if key in seen:
                raise ValueError("duplicate case-insensitive header names")
            seen.add(key)
            if key in FRAMING_HEADERS:
                raise ValueError("framing headers are managed by the proxy")
            header_value(value)
        return self

    def body_bytes(self) -> bytes:
        if self.body_base64 is not None:
            return base64.b64decode(self.body_base64, validate=True)
        if "json_body" in self.model_fields_set:
            return json.dumps(self.json_body, ensure_ascii=False, allow_nan=False).encode()
        return (self.body or "").encode()

    def default_content_type(self) -> str | None:
        if any(k.lower() == "content-type" for k in self.headers):
            return None
        if "json_body" in self.model_fields_set:
            return "application/json"
        if self.body is not None:
            return "text/plain; charset=utf-8"
        return None


class Redirect(Model):
    action: Literal["redirect"]
    status: Literal[301, 302, 303, 307, 308] = 302
    location: str | None = None
    loop: bool = False

    @model_validator(mode="after")
    def target(self) -> Self:
        if (self.location is None) == (not self.loop):
            raise ValueError("use either location or loop: true")
        if self.location is not None:
            header_value(self.location)
            if not self.location:
                raise ValueError("location must not be empty")
        return self


class Timeout(Model):
    action: Literal["timeout"]
    seconds: PositiveDuration


class Disconnect(Model):
    action: Literal["disconnect"]
    mode: Literal["reset", "close"] = "reset"


Action = Annotated[
    Passthrough
    | DelayBefore
    | DelayAfter
    | SetHeader
    | RemoveHeader
    | PatchJson
    | SlowBody
    | Truncate
    | Malform
    | Respond
    | Redirect
    | Timeout
    | Disconnect,
    Field(discriminator="action"),
]

MODIFIERS = frozenset(
    {
        "delay_before",
        "delay_after",
        "set_header",
        "remove_header",
        "patch_json",
        "slow_body",
        "truncate",
        "malform",
    }
)
TERMINALS = frozenset({"respond", "redirect", "timeout", "disconnect"})
REQUEST_ONLY = frozenset({"delay_before", "redirect", "timeout"})


class Step(Model):
    """One sequence position: any number of modifiers plus at most one terminal."""

    repeat: int = Field(default=1, ge=1, le=1_000_000)
    actions: list[Action] = Field(min_length=1, max_length=32)

    @model_validator(mode="before")
    @classmethod
    def shorthand(cls, value: object) -> object:
        # ``{action: respond, status: 503, repeat: 2}`` is a one-action step.
        if isinstance(value, dict) and "action" in value:
            action = {k: v for k, v in value.items() if k != "repeat"}
            step: dict[str, Any] = {"actions": [action]}
            if "repeat" in value:
                step["repeat"] = value["repeat"]
            return step
        return value

    @model_validator(mode="after")
    def composition(self) -> Self:
        kinds = [a.action for a in self.actions]
        if "passthrough" in kinds and len(kinds) > 1:
            raise ValueError("passthrough cannot be combined with other actions")
        if sum(k in TERMINALS for k in kinds) > 1:
            raise ValueError(
                "a step can hold at most one of respond, redirect, timeout, disconnect"
            )
        for once in ("slow_body", "truncate", "malform"):
            if kinds.count(once) > 1:
                raise ValueError(f"a step can hold {once} only once")
        terminal = next((k for k in kinds if k in TERMINALS), None)
        if terminal in {"timeout", "disconnect", "redirect"} and any(
            k in {"slow_body", "truncate", "malform", "patch_json"} for k in kinds
        ):
            raise ValueError(f"{terminal} sends no body, so body modifiers cannot apply")
        if terminal in {"timeout", "disconnect"}:
            for action in self.actions:
                if action.action == "delay_after" or (
                    action.action in {"set_header", "remove_header"}
                    and getattr(action, "target", "response") == "response"
                ):
                    raise ValueError(
                        f"{terminal} sends no response, so response changes cannot apply"
                    )
        return self


# ---------------------------------------------------------------- rules


class Rule(Model):
    id: str = Field(pattern=IDENTIFIER)
    enabled: bool = True
    phase: Literal["request", "response"] = "request"
    match: list[Match] = Field(default_factory=lambda: [Match()], min_length=1, max_length=64)
    scope: str = "global"
    trigger: Trigger = Field(default_factory=Trigger)
    sequence: list[Step] = Field(min_length=1, max_length=1000)
    after_sequence: Literal["passthrough", "repeat_last", "cycle"] = "passthrough"

    @field_validator("match", mode="before")
    @classmethod
    def any_of(cls, value: object) -> object:
        # A mapping is one condition set; a list of mappings is OR.
        return [value] if isinstance(value, dict) else value

    @field_validator("scope")
    @classmethod
    def valid_scope(cls, value: str) -> str:
        if value in {"global", "client_ip"}:
            return value
        if not value.startswith("header:"):
            raise ValueError("scope must be global, client_ip or header:<name>")
        name = header_name(value.removeprefix("header:"))
        if name.lower() in SENSITIVE_SCOPE_HEADERS:
            raise ValueError("use a dedicated, non-sensitive test header for the scope")
        return value

    @model_validator(mode="after")
    def phases(self) -> Self:
        for match in self.match:
            if match.response is not None and self.phase != "response":
                raise ValueError("match.response needs phase: response")
        if self.phase == "response":
            for step in self.sequence:
                for action in step.actions:
                    if action.action in REQUEST_ONLY:
                        raise ValueError(f"{action.action} only works in phase: request")
                    if action.action in {"set_header", "remove_header"} and (
                        getattr(action, "target", "response") == "request"
                    ):
                        raise ValueError("request headers can only change in phase: request")
        return self


class Ruleset(Model):
    version: Literal[2]
    rules: list[Rule] = Field(default_factory=list, max_length=1000)

    @field_validator("version", mode="before")
    @classmethod
    def strict_version(cls, value: object) -> object:
        if type(value) is not int or value != 2:
            raise ValueError("version must be 2; convert older files with devtest migrate")
        return value

    @model_validator(mode="after")
    def unique_ids(self) -> Self:
        seen: set[str] = set()
        for rule in self.rules:
            if rule.id in seen:
                raise ValueError(f"duplicate rule id {rule.id}")
            seen.add(rule.id)
        return self


# ---------------------------------------------------------------- profiles

MITMDUMP_SET_ALLOWLIST = frozenset(
    {
        "anticache",
        "anticomp",
        "body_size_limit",
        "connection_strategy",
        "keep_host_header",
        "ssl_insecure",
        "stream_large_bodies",
        "upstream_cert",
        "validate_inbound_headers",
    }
)


class ReverseMode(Model):
    reverse: str
    port: Port

    @field_validator("reverse")
    @classmethod
    def origin(cls, value: str) -> str:
        try:
            url = urlsplit(value)
            port = url.port
        except ValueError as exc:
            raise ValueError("reverse must be an http(s) origin") from exc
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or url.path not in {"", "/"}
            or url.query
            or url.fragment
            or port == 0
            or any(ch.isspace() or ch in "@,?#" for ch in value)
        ):
            raise ValueError("reverse must be an http(s) origin without credentials or path")
        return value.rstrip("/")


class ForwardSpec(Model):
    pass


class ForwardMode(Model):
    forward: ForwardSpec
    port: Port


Mode = Annotated[
    Annotated[ReverseMode, Tag("mode:reverse")] | Annotated[ForwardMode, Tag("mode:forward")],
    _keyed("mode", "reverse", "forward"),
]


class LogOptions(Model):
    headers: bool = True
    body: bool = True
    body_limit: int = Field(default=4096, ge=0, le=1_048_576)


class Profile(Model):
    name: str = Field(pattern=IDENTIFIER)
    modes: list[Mode] = Field(min_length=1, max_length=32)
    rulesets: list[str] = Field(default_factory=list, max_length=64)
    log: LogOptions = Field(default_factory=LogOptions)
    mitmdump_args: list[str] = Field(default_factory=list, max_length=64)

    @field_validator("modes")
    @classmethod
    def pooled_ports(cls, value: list[Any]) -> list[Any]:
        if any(mode.port not in PROXY_PORTS for mode in value):
            raise ValueError("proxy ports must be within 18000-18099")
        return value

    @field_validator("rulesets")
    @classmethod
    def names(cls, value: list[str]) -> list[str]:
        for name in value:
            if not NAME.fullmatch(name):
                raise ValueError("ruleset names use letters, digits, _ . -")
        if len(set(value)) != len(value):
            raise ValueError("a ruleset is listed twice")
        return value

    @field_validator("mitmdump_args")
    @classmethod
    def allowlisted(cls, value: list[str]) -> list[str]:
        if len(value) % 2:
            raise ValueError("mitmdump_args must be --set key=value pairs")
        for flag, setting in zip(value[::2], value[1::2], strict=True):
            key = setting.split("=", 1)[0]
            if flag != "--set" or "=" not in setting or key not in MITMDUMP_SET_ALLOWLIST:
                allowed = ", ".join(sorted(MITMDUMP_SET_ALLOWLIST))
                raise ValueError(f"only --set key=value for: {allowed}")
            if any(ch.isspace() and ch != " " or ord(ch) < 32 for ch in setting):
                raise ValueError("invalid characters in mitmdump argument")
        return value

    @model_validator(mode="after")
    def ports(self) -> Self:
        ports = [m.port for m in self.modes]
        if len(set(ports)) != len(ports):
            raise ValueError("each mode needs its own port")
        return self
