"""Following rotated and truncated log files for the UI."""

from __future__ import annotations

from devtest.ui import tail
from devtest.ui.tail import Follower, last_lines


def test_follower_starts_at_the_end_and_returns_complete_lines(tmp_path):
    path = tmp_path / "requests.log"
    path.write_text("old\n")
    follower = Follower(path)
    assert follower.poll() == []
    with path.open("a") as stream:
        stream.write("one\ntw")
    assert follower.poll() == ["one"]
    with path.open("a") as stream:
        stream.write("o\n")
    assert follower.poll() == ["two"]
    follower.close()


def test_follower_reads_a_file_that_appears_later_from_its_start(tmp_path):
    path = tmp_path / "requests.log"
    follower = Follower(path)
    assert follower.poll() == []
    path.write_text("first\n")
    assert follower.poll() == ["first"]


def test_follower_survives_rotation_and_truncation(tmp_path):
    path = tmp_path / "requests.log"
    path.write_text("")
    follower = Follower(path)
    follower.poll()
    with path.open("a") as stream:
        stream.write("a\nb\n")
    path.rename(tmp_path / "requests.log.1")
    assert follower.poll() == ["a", "b"]  # renamed, not yet replaced
    with (tmp_path / "requests.log.1").open("a") as stream:
        stream.write("c\n")  # the writer finished its line in the old file
    path.write_text("d\nlonger line\n")
    assert follower.poll() == ["c", "d", "longer line"]
    with path.open("r+") as stream:  # truncated in place, then shorter lines
        stream.truncate(0)
        stream.write("e\n")
    assert follower.poll() == ["e"]


def test_follower_drops_an_overlong_line(tmp_path, monkeypatch):
    monkeypatch.setattr(tail, "MAX_LINE", 10)
    monkeypatch.setattr(tail, "CHUNK", 8)
    path = tmp_path / "requests.log"
    follower = Follower(path, from_start=True)
    path.write_text("x" * 50 + "\nok\n")
    assert follower.poll() == ["ok"]


def test_last_lines(tmp_path):
    path = tmp_path / "log"
    assert last_lines(path, 5) == []
    path.write_text("".join(f"line {n}\n" for n in range(100)) + "partial")
    assert last_lines(path, 2) == ["line 98", "line 99"]
    # A window that starts mid-line drops the cut line.
    assert last_lines(path, 50, max_bytes=35) == ["line 97", "line 98", "line 99"]
    assert last_lines(path, 0) == []
