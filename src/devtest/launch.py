"""The mitmdump command line that runs a profile (shown by ``devtest command``, used by the UI)."""

from __future__ import annotations

import shlex
from collections.abc import Sequence
from importlib import resources
from pathlib import Path

from devtest.model import ForwardMode, Profile, ReverseMode


def addon_script() -> Path:
    """The packaged ``fault.py`` script for ``mitmdump -s``."""
    # In a folder of its own: mitmproxy leaves a script's folder on sys.path.
    return Path(str(resources.files("devtest") / "_mitmdump" / "fault.py"))


def mode_spec(mode: ForwardMode | ReverseMode) -> str:
    if isinstance(mode, ForwardMode):
        return f"regular@{mode.port}"
    return f"reverse:{mode.reverse}@{mode.port}"


def mitmproxy_modes(profile: Profile) -> list[str]:
    """The ``--mode`` values that run this profile."""
    return [mode_spec(mode) for mode in profile.modes]


def mitmdump_argv(
    profile_path: Path,
    profile: Profile,
    *,
    confdir: Path,
    addon: Path | None = None,
    control_socket: str | None = None,
    listen_host: str = "127.0.0.1",
    program: str = "mitmdump",
    extra: Sequence[str] = (),
) -> list[str]:
    """Quiet (``-q``): mitmdump writes only startup failures to stdout; the add-on logs to
    files. HTTP/2 is off because pacing one stream would pace the whole connection."""
    argv = [
        program,
        "-q",
        "-s",
        str(addon or addon_script()),
        "--set",
        f"devtest_profile={profile_path}",
    ]
    for mode in mitmproxy_modes(profile):
        argv += ["--mode", mode]
    argv += [
        "--set",
        f"listen_host={listen_host}",
        "--set",
        "http2=false",
        "--set",
        f"confdir={confdir}",
    ]
    if control_socket:
        argv += ["--set", f"devtest_control_socket={control_socket}"]
    argv += [*profile.mitmdump_args, *extra]
    return argv


def shell_line(argv: Sequence[str]) -> str:
    return shlex.join(argv)
