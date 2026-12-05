"""`ashigaru hook pre-push before|after` against a fake Desk (tests/fake_desk.py) and a real git repo."""

import io
import json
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
REPORT = "/v1/items/a7/report"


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


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No waits between the after stage's asks, and the queue under tmp_path."""
    monkeypatch.setattr(prepush, "BACKOFF", (0.0, 0.0))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)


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


def queued(state: dict[str, str] | None = None) -> list[dict[str, str]]:
    path = prepush.queue_path(state or {})
    return [json.loads(text) for text in path.read_text().splitlines()] if path.exists() else []


def test_after_asks_again_when_the_desk_does_not_answer_and_records_once(repo: Path, desk: FakeDesk) -> None:
    answers = [(503, {"detail": "busy"}), (201, {})]
    replies = iter(answers)
    desk.on("POST", PUSHES, lambda seen: next(replies))
    assert run("after", line(commit(repo), "fix/a7-x"), env(desk)) == 0
    assert len(desk.calls("POST", PUSHES)) == len(answers)
    assert queued() == []


def test_a_desk_timeout_in_after_still_ends_with_the_push_recorded_before_done(
    repo: Path, desk: FakeDesk, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(prepush, "SECONDS", 0.1)
    desk.delay = 0.3
    desk.on("POST", PUSHES, (201, {}))
    desk.on("POST", REPORT, (200, {"id": "a7", "task": "t", "mode": "auto", "state": "review"}))
    sha = commit(repo)
    assert run("after", line(sha, "fix/a7-x"), env(desk)) == 0
    assert len(desk.calls("POST", PUSHES)) == 1 + len(prepush.BACKOFF)
    assert queued() == [{"url": desk.url, "session": SESSION, "item": "a7", "sha": sha}]
    assert "queued the pass for a7" in capsys.readouterr().err
    desk.delay = 0.0
    desk.seen.clear()
    for name, value in env(desk).items():
        monkeypatch.setenv(name, value)
    assert main(["report", "a7", "DONE", "--text", "PR #1"]) == 0
    assert [(s.method, s.path, s.body) for s in desk.seen][:2] == [
        ("POST", PUSHES, {"sha": sha, "result": "pass"}),
        ("POST", REPORT, {"verb": "DONE", "text": "PR #1"}),
    ]
    assert desk.seen[0].headers["X-Ashigaru-Session"] == SESSION
    assert queued() == []


def test_a_4xx_in_after_is_not_queued(repo: Path, desk: FakeDesk) -> None:
    desk.on("POST", PUSHES, (404, {"detail": "Not Found"}))
    assert run("after", line(commit(repo), "fix/a7-x"), env(desk)) == 0
    assert len(desk.calls("POST", PUSHES)) == 1
    assert queued() == []


def test_the_hooks_next_run_replays_the_queue_first(repo: Path, desk: FakeDesk) -> None:
    desk.on("POST", PUSHES, (503, {}))
    old = commit(repo)
    run("after", line(old, "fix/a7-x"), env(desk))
    desk.seen.clear()
    desk.on("POST", PUSHES, (201, {}))
    desk.on("GET", HOLDER, (200, {}))
    assert run("before", line(commit(repo), "fix/a7-x"), env(desk)) == 0
    assert [(s.path, s.body) for s in desk.seen] == [(PUSHES, {"sha": old, "result": "pass"}), (HOLDER, None)]
    assert queued() == []


def test_replay_sends_only_this_desks_and_sessions_rows_and_keeps_what_got_no_answer(
    desk: FakeDesk, capsys: pytest.CaptureFixture[str]
) -> None:
    rows = [
        {"url": "https://other.example", "session": SESSION, "item": "a7", "sha": "1" * 40},
        {"url": desk.url, "session": "ended", "item": "a7", "sha": "2" * 40},
        {"url": desk.url, "session": SESSION, "item": "a7", "sha": "3" * 40},
        {"url": desk.url, "session": SESSION, "item": "a8", "sha": "4" * 40},
        {"url": desk.url, "session": SESSION, "item": "a9", "sha": "5" * 40},
    ]
    path = prepush.queue_path({})
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))
    desk.on("POST", PUSHES, (409, {"detail": "taken", "code": "not-holder"}))
    desk.on("POST", "/v1/items/a8/pushes", (502, {}))
    client = prepush.Desk(prepush.load({"ASHIGARU_URL": desk.url, "ASHIGARU_API_KEY": "k"}), session=SESSION)
    try:
        prepush.replay(client, desk.url, SESSION, {})
    finally:
        client.close()
    assert [s.path for s in desk.seen] == [PUSHES, "/v1/items/a8/pushes"]
    assert queued() == [rows[0], rows[3], rows[4]]
    err = capsys.readouterr().err
    assert "its session ended" in err and "refused the queued pass for a7" in err


def test_a_queue_that_cannot_be_written_says_how_to_record_the_push(
    repo: Path, desk: FakeDesk, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".local").write_text("a file where the state directory goes")
    desk.on("POST", PUSHES, (503, {}))
    assert run("after", line(commit(repo), "fix/a7-x"), env(desk)) == 0
    assert "rerun 'ashigaru hook pre-push after'" in capsys.readouterr().err


def test_a_queue_that_cannot_be_opened_never_stops_the_command(
    desk: FakeDesk, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = prepush.queue_path({})
    path.parent.mkdir(parents=True)
    (path.parent / "elsewhere").write_text("")
    path.symlink_to(path.parent / "elsewhere")  # refused: the queue is opened without following one
    desk.on("POST", REPORT, (200, {"id": "a7", "task": "t", "mode": "auto", "state": "working"}))
    for name, value in env(desk).items():
        monkeypatch.setenv(name, value)
    assert main(["report", "a7", "WORKING", "--text", "on it"]) == 0
    assert [s.path for s in desk.seen] == [REPORT]
    assert "the queued pushes wait for the next call" in capsys.readouterr().err


def test_replay_drops_queue_lines_that_are_not_rows_and_sends_the_rest(
    desk: FakeDesk, capsys: pytest.CaptureFixture[str]
) -> None:
    row = {"url": desk.url, "session": SESSION, "item": "a7", "sha": "3" * 40}
    path = prepush.queue_path({})
    path.parent.mkdir(parents=True)
    path.write_text('{"url": "cut sh\n[1, 2]\n{"item": "a7"}\n' + json.dumps(row) + "\n")
    desk.on("POST", PUSHES, (201, {}))
    client = prepush.Desk(prepush.load({"ASHIGARU_URL": desk.url, "ASHIGARU_API_KEY": "k"}), session=SESSION)
    try:
        prepush.replay(client, desk.url, SESSION, {})
    finally:
        client.close()
    assert [s.body for s in desk.seen] == [{"sha": row["sha"], "result": "pass"}]
    assert queued() == []
    assert "dropped an unreadable queued push" in capsys.readouterr().err
