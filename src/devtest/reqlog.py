"""The request log: one JSON line per request in ``<data>/logs/<profile>/requests.log``.

Each process writes and rotates its own files (10 MB, ten kept; spec §9). Bodies are cut to
the profile's ``log.body_limit``; a body that is not UTF-8 text is written as ``base64:...``.
Credentials in a few well-known headers are shortened to their first characters.
"""

from __future__ import annotations

import base64
import codecs
import json
import logging
import logging.handlers
import re
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from devtest.engine import Decision, Hit
from devtest.model import LogOptions

MAX_BYTES = 10 * 1024 * 1024
BACKUP_COUNT = 10
SENSITIVE_HEADERS = frozenset({"authorization", "cookie", "set-cookie", "proxy-authorization"})
MASK_KEEP = 6
BASE64_PREFIX = "base64:"
# A byte of a request line that is not UTF-8, as mitmproxy hands it over.
RAW_BYTE = re.compile("[\udc80-\udcff]")
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
REQUESTS_FILE = "requests.log"
MITMDUMP_FILE = "mitmdump.log"


def rotating_handler(path: Path) -> logging.handlers.RotatingFileHandler:
    path.parent.mkdir(parents=True, exist_ok=True)
    return logging.handlers.RotatingFileHandler(
        path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8"
    )


def mask(name: str, value: str) -> str:
    """Credentials keep their first characters; short ones are hidden whole."""
    if name.lower() not in SENSITIVE_HEADERS:
        return value
    return value[:MASK_KEEP] + "…" if len(value) > 2 * MASK_KEEP else "…"


def headers_for_log(fields: Iterable[tuple[str, str]]) -> list[list[str]]:
    """Header pairs in order, with credentials shortened."""
    return [[name, mask(name, value)] for name, value in fields]


def body_for_log(body: bytes | None, limit: int) -> str | None:
    """The first ``limit`` bytes as text, or as ``base64:...`` when they are not text
    (not UTF-8, or holding control characters other than tabs and line breaks)."""
    if body is None:
        return None
    head = body[:limit]
    try:
        # Not final when cut: a character split by the cut does not make the body binary.
        text = codecs.getincrementaldecoder("utf-8")().decode(head, final=len(body) <= limit)
    except UnicodeDecodeError:
        text = None
    if text is None or text.startswith(BASE64_PREFIX) or CONTROL.search(text):
        return BASE64_PREFIX + base64.b64encode(head).decode("ascii")
    return text


def writable(text: str) -> str:
    """``text`` as UTF-8 can hold it: a raw byte (a path in Shift_JIS, say) is written as
    ``%93``, so the request is never lost from the log."""
    text = RAW_BYTE.sub(lambda m: f"%{ord(m.group()) - 0xDC00:02X}", text)
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def hit_for_log(hit: Hit) -> dict[str, Any]:
    return {
        "rule": hit.rule,
        "ruleset": hit.ruleset,
        "phase": hit.phase,
        "scope": hit.scope,
        "count": hit.count,
        "outcome": hit.outcome,
        "step": hit.step,
        "actions": [a.action for a in hit.actions],
    }


def decision_summary(decision: Decision) -> dict[str, Any]:
    """``rule``/``step``: the rule whose terminal won, else the first triggered rule."""
    effects = decision.effects
    triggered = [h for h in decision.hits if h.outcome == "triggered" and h.step is not None]
    lead = next((h for h in triggered if h.rule == effects.terminal_rule), None)
    if lead is None and triggered:
        lead = triggered[0]
    actions = [m.action.action for m in effects.modifiers]
    if effects.terminal is not None:
        actions.insert(0, effects.terminal.action)
    return {
        "rule": lead.rule if lead else None,
        "step": lead.step if lead else None,
        "actions": actions,
        "dropped": [f"{m.rule}:{m.action.action}:{reason}" for m, reason in effects.dropped],
        "hits": [hit_for_log(h) for h in decision.hits],
        # Rules whose terminal action lost to an earlier rule's (spec §3.3): the UI marks them.
        "shadowed": [
            {"rule": h.rule, "ruleset": h.ruleset}
            for h in decision.hits
            if h.rule in effects.shadowed and h.terminal is not None
        ],
    }


def timestamp(seconds: float) -> str:
    moment = datetime.fromtimestamp(seconds, UTC)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class RequestLog:
    """Writes request entries; safe to use from the event loop (writes are small and local)."""

    def __init__(self, directory: Path, options: LogOptions):
        self.options = options
        self.path = directory / REQUESTS_FILE
        self._logger = logging.Logger(f"devtest.requests:{directory}", logging.INFO)
        self._logger.propagate = False
        self._handler = rotating_handler(self.path)
        self._handler.setFormatter(logging.Formatter("%(message)s"))
        self._logger.addHandler(self._handler)

    def write(self, entry: dict[str, Any]) -> None:
        if not self.options.headers:
            entry.pop("req_headers", None)
            entry.pop("resp_headers", None)
        if not self.options.body:
            entry.pop("req_body", None)
            entry.pop("resp_body", None)
        line = json.dumps(entry, ensure_ascii=False, separators=(",", ":"), default=str)
        self._logger.info("%s", writable(line))

    def close(self) -> None:
        self._logger.removeHandler(self._handler)
        self._handler.close()
