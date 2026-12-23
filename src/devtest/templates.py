"""Profile templates (spec §7): a new profile starts from one of these.

A template is a profile file under ``presets/profiles``. Creating a profile from it gives
the profile its own name, free pool ports and, when the template uses rules, an empty
ruleset of the same name.
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Literal

from devtest import yamlio
from devtest.loader import DataDir, parse_profile
from devtest.model import NAME, PROXY_PORTS, Profile, ReverseMode
from devtest.yamlio import ConfigError

TEMPLATES = ("reverse-single", "reverse-multi", "forward-http", "forward-https", "log-only")


def templates_dir() -> Path:
    return Path(str(resources.files("devtest") / "presets" / "profiles"))


def load_template(name: str) -> Profile:
    if name not in TEMPLATES:
        raise ValueError(f"unknown template {name}; use one of {', '.join(TEMPLATES)}")
    return parse_profile(yamlio.load(templates_dir() / f"{name}.yaml", f"templates/{name}"))


def ports_in_use(data: DataDir) -> set[int]:
    """Ports of the data folder's profiles (files that do not load are skipped)."""
    used: set[int] = set()
    if not data.profiles.is_dir():
        return used
    for path in sorted(data.profiles.glob("*.yaml")):
        try:
            profile = parse_profile(yamlio.load(path, f"profiles/{path.name}"))
        except (ConfigError, OSError):
            continue
        used.update(mode.port for mode in profile.modes)
    return used


@dataclass(frozen=True)
class Created:
    profile: Path
    ruleset: Path | None  # the ruleset the profile uses, if any
    ruleset_existed: bool  # it was already there, rules included


def _write_new(path: Path, text: str) -> None:
    """Write a file that must not exist yet, whole or not at all."""
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(tmp, path)  # fails when the file exists: never replaces it
    finally:
        os.unlink(tmp)


def leftover_rules(data: DataDir, template: str, name: str) -> int | None:
    """How many rules a new profile ``name`` would take over from a ruleset that is already
    there (its last owner may have been deleted); 0 for none, None when it does not load."""
    if (
        not NAME.fullmatch(name)
        or template not in TEMPLATES
        or not load_template(template).rulesets
    ):
        return 0
    if not data.ruleset_path(name).exists():
        return 0
    try:
        return len(data.load_ruleset(name).rules)
    except (ConfigError, OSError):
        return None


def _free_ruleset(data: DataDir, name: str) -> str:
    """``name``, or ``name-2``, ``name-3``… when a ruleset of that name exists."""
    candidate, n = name, 2
    while data.ruleset_path(candidate).exists():
        candidate = f"{name[:58]}-{n}"
        n += 1
    return candidate


def create_profile(
    data: DataDir,
    template: str,
    name: str,
    *,
    origins: Sequence[str] = (),
    rules: Literal["keep", "new"] = "keep",
) -> Created:
    """Write ``profiles/<name>.yaml`` from a template.

    ``origins`` replace the template's reverse origins in order. Each port keeps the
    template's number when no other profile uses it, else takes the lowest free pool port.
    A ruleset of the same name is used as it is (``rules="keep"``) or left alone for a new,
    empty one with a free name (``"new"``).
    """
    if not NAME.fullmatch(name):
        raise ValueError("profile names use letters, digits, _ . - (up to 64)")
    path = data.profile_path(name)
    if path.exists():
        raise FileExistsError(f"profile {name} already exists")
    profile = load_template(template)
    doc = profile.model_dump(mode="json", exclude_defaults=True)
    reverse = [i for i, mode in enumerate(profile.modes) if isinstance(mode, ReverseMode)]
    if len(origins) > len(reverse):
        raise ValueError(f"template {template} has {len(reverse)} reverse origin(s)")
    for index, origin in zip(reverse, origins, strict=False):
        doc["modes"][index]["reverse"] = origin
    taken = ports_in_use(data)
    for mode in doc["modes"]:
        if mode["port"] in taken:
            mode["port"] = next((p for p in PROXY_PORTS if p not in taken), None)
            if mode["port"] is None:
                raise ValueError("no free port left in 18000-18099")
        taken.add(mode["port"])
    doc["name"] = name
    ruleset_name = _free_ruleset(data, name) if rules == "new" else name
    doc["rulesets"] = [ruleset_name] if profile.rulesets else []
    checked = Profile.model_validate(doc)  # origins given by the caller are checked here
    data.profiles.mkdir(parents=True, exist_ok=True)
    ruleset: Path | None = None
    existed = False
    if checked.rulesets:
        ruleset = data.ruleset_path(ruleset_name)
        existed = ruleset.exists()
        if not existed:
            data.rules.mkdir(parents=True, exist_ok=True)
            try:
                _write_new(ruleset, "version: 2\nrules: []\n")
            except FileExistsError:
                existed = True
    try:
        _write_new(path, yamlio.dump(doc))
    except BaseException as exc:
        if ruleset is not None and not existed:
            ruleset.unlink(missing_ok=True)
        if isinstance(exc, FileExistsError):
            raise FileExistsError(f"profile {name} already exists") from None
        raise
    return Created(path, ruleset, existed)
