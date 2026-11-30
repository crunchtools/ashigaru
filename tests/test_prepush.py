"""`ashigaru hook pre-push before|after` against a fake Desk (tests/fake_desk.py) and a real git repo."""

import io
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from fake_desk import FakeDesk, serve

from ashigaru.cli import prepush
from ashigaru.cli.__main__ import main
from ashigaru.desk import intake

SESSION = "s1"
ZERO = "0" * 40
HOLDER = "/v1/items/a7/holder"
PUSHES = "/v1/items/a7/pushes"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A repo with one commit on main, which origin has, and the cwd a hook runs in."""
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "t@example.com")
    git(path, "config", "user.name", "t")
    git(path, "commit", "-q", "--allow-empty", "-m", "base")
    git(path, "update-ref", "refs/remotes/origin/main", "HEAD")
    monkeypatch.chdir(path)
    return path


@pytest.fixture
def desk(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[FakeDesk]:
    monkeypatch.setenv("HOME", str(tmp_path))
    with serve() as fake:
        yield fake


def env(desk: FakeDesk, **more: str) -> dict[str, str]:
    found = {"ASHIGARU_URL": desk.url, "ASHIGARU_API_KEY": "ash_k1_s", "CLAUDE_CODE_SESSION_ID": SESSION}
    return found | more


def commit(repo: Path, message: str = "work") -> str:
    git(repo, "commit", "-q", "--allow-empty", "-m", message)
    return git(repo, "rev-parse", "HEAD").strip()


def line(sha: str, branch: str, remote: str = ZERO) -> str:
    return f"refs/heads/{branch} {sha} refs/heads/{branch} {remote}\n"


def run(stage: str, text: str, environ: dict[str, str]) -> int:
    return prepush.run(stage, io.StringIO(text), environ)


def test_before_asks_the_desk_whether_this_session_holds_the_branchs_item(repo: Path, desk: FakeDesk) -> None:
    desk.on("GET", HOLDER, (200, {"item_id": "a7", "seat": "Max 1", "epoch": 3}))
    assert run("before", line(commit(repo), "fix/a7-thing"), env(desk)) == 0
    (call,) = desk.calls("GET", HOLDER)
    assert call.headers["X-Ashigaru-Session"] == SESSION
    assert call.headers["Authorization"] == "Bearer ash_k1_s"


@pytest.mark.parametrize("code", ["not-holder", "stale-session"])
def test_before_refuses_the_push_of_a_seat_that_no_longer_holds_the_item(
    repo: Path, desk: FakeDesk, code: str, capsys: pytest.CaptureFixture[str]
) -> None:
    desk.on("GET", HOLDER, (409, {"detail": "a7 is not held by Max 1", "code": code}))
    assert run("before", line(commit(repo), "feat/a7/thing"), env(desk)) == prepush.REFUSED
    err = capsys.readouterr().err
    assert "push refused: a7 is not held by Max 1" in err and "no longer holds a7" in err


def test_after_records_a_pass_at_the_pushed_commit(
    repo: Path, desk: FakeDesk, capsys: pytest.CaptureFixture[str]
) -> None:
    desk.on("POST", PUSHES, (201, {}))
    sha = commit(repo)
    assert run("after", line(sha, "fix/a7-thing"), env(desk)) == 0
    (call,) = desk.calls("POST", PUSHES)
    assert call.body == {"sha": sha, "result": "pass"}
    assert call.headers["X-Ashigaru-Session"] == SESSION
    assert capsys.readouterr().err == f"ashigaru: recorded pass for a7 at {sha[:7]}\n"


def test_after_refuses_when_the_seat_lost_the_item_while_sdlc_ran(repo: Path, desk: FakeDesk) -> None:
    desk.on("POST", PUSHES, (409, {"detail": "taken", "code": "stale-session"}))
    assert run("after", line(commit(repo), "fix/a7-thing"), env(desk)) == prepush.REFUSED


def test_the_newest_pushed_trailer_wins_over_the_branch(repo: Path, desk: FakeDesk) -> None:
    desk.on("GET", "/v1/items/a9/holder", (200, {}))
    commit(repo, "first\n\nAshigaru-Item: a8")
    sha = commit(repo, "second\n\nAshigaru-Item: a9")
    assert run("before", line(sha, "fix/a7-thing"), env(desk)) == 0
    assert [s.path for s in desk.seen] == ["/v1/items/a9/holder"]


def test_a_trailer_on_a_commit_the_remote_has_is_not_read(repo: Path, desk: FakeDesk) -> None:
    desk.on("GET", HOLDER, (200, {}))
    old = commit(repo, "old\n\nAshigaru-Item: a9")
    sha = commit(repo, "new")
    assert run("before", line(sha, "fix/a7-thing", remote=old), env(desk)) == 0
    assert [s.path for s in desk.seen] == [HOLDER]


def test_a_trailer_names_the_item_on_any_branch(repo: Path, desk: FakeDesk) -> None:
    desk.on("GET", HOLDER, (200, {}))
    assert run("before", line(commit(repo, "x\n\nAshigaru-Item: A7"), "main"), env(desk)) == 0
    assert [s.path for s in desk.seen] == [HOLDER]


@pytest.mark.parametrize(
    ("stdin", "drop"),
    [
        ("", None),  # nothing pushed
        ("refs/heads/fix/a7-x {sha} refs/heads/fix/a7-x " + ZERO + "\n", "ASHIGARU_URL"),
        ("refs/heads/fix/a7-x {sha} refs/heads/fix/a7-x " + ZERO + "\n", "CLAUDE_CODE_SESSION_ID"),
        ("refs/heads/fix/a7-x {sha} refs/heads/fix/a7-x " + ZERO + "\n", "ASHIGARU_API_KEY"),
        ("refs/heads/main {sha} refs/heads/main " + ZERO + "\n", None),  # names no item
        ("(delete) " + ZERO + " refs/heads/fix/a7-x {sha}\n", None),  # a deletion
        ("refs/tags/a7-x {sha} refs/tags/a7-x " + ZERO + "\n", None),  # not a branch
    ],
)
def test_it_does_nothing_without_a_desk_a_key_a_session_or_an_item(
    repo: Path, desk: FakeDesk, stdin: str, drop: str | None
) -> None:
    environ = {k: v for k, v in env(desk).items() if k != drop}
    for stage in prepush.STAGES:
        assert run(stage, stdin.format(sha=commit(repo)), environ) == 0
    assert desk.seen == []


@pytest.mark.parametrize("answer", [(500, {"detail": "boom"}), (404, {"detail": "Not Found"}), (401, {})])
def test_a_desk_that_cannot_say_never_blocks_a_push(
    repo: Path, desk: FakeDesk, answer: tuple[int, object], capsys: pytest.CaptureFixture[str]
) -> None:
    desk.on("GET", HOLDER, answer)
    desk.on("POST", PUSHES, answer)
    sha = commit(repo)
    assert run("before", line(sha, "fix/a7-x"), env(desk)) == 0
    assert run("after", line(sha, "fix/a7-x"), env(desk)) == 0
    assert "pushing anyway" in capsys.readouterr().err


def test_an_unreachable_desk_never_blocks_a_push(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    environ = {"ASHIGARU_URL": "http://127.0.0.1:9", "ASHIGARU_API_KEY": "k", "CLAUDE_CODE_SESSION_ID": "s"}
    assert run("before", line(commit(repo), "fix/a7-x"), environ) == 0
    assert "unreachable" in capsys.readouterr().err


def test_each_ref_naming_an_item_is_checked_and_one_refusal_refuses_the_push(
    repo: Path, desk: FakeDesk
) -> None:
    desk.on("GET", HOLDER, (200, {}))
    desk.on("GET", "/v1/items/a8/holder", (409, {"detail": "no", "code": "not-holder"}))
    sha = commit(repo)
    stdin = line(sha, "fix/a7-x") + line(sha, "fix/a8-y")
    assert run("before", stdin, env(desk)) == prepush.REFUSED
    assert sorted(s.path for s in desk.seen) == ["/v1/items/a7/holder", "/v1/items/a8/holder"]


def test_an_unknown_stage_is_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert prepush.run("during", io.StringIO("")) == prepush.REFUSED


def test_main_takes_the_stage_and_gits_arguments(
    repo: Path, desk: FakeDesk, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.on("GET", HOLDER, (200, {}))
    for name, value in env(desk).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("sys.stdin", io.StringIO(line(commit(repo), "fix/a7-x")))
    assert main(["hook", "pre-push", "before", "origin", "git@example.com:o/r.git"]) == 0
    assert len(desk.calls("GET", HOLDER)) == 1


@pytest.mark.parametrize("branch", ["fix/a7-x", "a7-x", "a7/x", "chore/A7-x", "fix/a7", "fix/b/a7-x", "a77x"])
def test_the_branch_rule_is_intakes(branch: str) -> None:
    ours = prepush.BRANCH.match(branch)
    theirs = intake.BRANCH.match(branch)
    assert (ours and ours.group(1)) == (theirs and theirs.group(1))
