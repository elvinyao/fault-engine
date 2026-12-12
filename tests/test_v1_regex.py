"""Path patterns in version 1 files, which `devtest migrate` reads."""

import subprocess
import sys

import pytest
from pydantic import ValidationError

from devtest.cli import main
from devtest.v1.config import Match
from devtest.v1.matching import REGEX_LENGTH_LIMIT, compile_path_pattern


@pytest.mark.parametrize(
    "pattern,path,expected",
    [
        (r"/orders/\d+", "/orders/12", True),
        (r"/orders/\d+", "/orders/12/extra", False),
        (r"/orders/\d+", "prefix/orders/12", False),
        (r"/a|/b", "/b", True),
        (r"/a|/b", "/abc", False),
        (r"(?i)/hello", "/HELLO", True),
        (r"(?m)^/hello$", "/hello\n", False),
        (r"/(?P<name>[a-z]+)", "/hello", True),
    ],
)
def test_linear_regex_preserves_fullmatch_contract(pattern, path, expected):
    assert compile_path_pattern(pattern).fullmatch(path) is expected


@pytest.mark.parametrize(
    "pattern",
    [r"/a(?=secret)", r"/(?<=secret)a", r"/(secret)\1", "[", ")|.*(?:", "(?x)/a # tail"],
)
def test_unsupported_regex_rejected_during_configuration(pattern):
    with pytest.raises(ValidationError) as raised:
        Match(path_regex=pattern)
    errors = raised.value.errors(include_input=False, include_context=False)
    assert "unsupported path_regex" in errors[0]["msg"]
    assert "secret" not in errors[0]["msg"]


def test_regex_compilation_length_is_bounded():
    with pytest.raises(ValueError, match="exceeds"):
        compile_path_pattern("a" * (REGEX_LENGTH_LIMIT + 1))


def test_nested_repetition_does_not_backtrack():
    # A subprocess timeout makes this fail safely if backtracking is reintroduced.
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "from devtest.v1.matching import compile_path_pattern; "
            "assert compile_path_pattern('/(a+)+$').fullmatch('/' + 'a' * 10000 + '!') is False; "
            "print('completed')",
        ],
        capture_output=True,
        text=True,
        timeout=10,
        check=True,
    )
    assert result.stdout.strip() == "completed"


def test_migrate_regex_errors_do_not_echo_pattern(tmp_path, capsys):
    config = tmp_path / "scenario.yaml"
    config.write_text(
        "services:\n- id: s\n  port: 8080\n  upstream: http://localhost\n"
        "rules:\n- id: r\n  service: s\n  match:\n    path_regex: '/(?=secret)'\n"
        "  sequence:\n  - action: passthrough\n"
    )
    assert main(["migrate", str(config), "--data", str(tmp_path), "--dry-run"]) == 2
    error = capsys.readouterr().err
    assert "unsupported path_regex" in error
    assert "secret" not in error
