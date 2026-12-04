"""`ashigaru pane` against a scripted Desk: no network, no tmux, no real sleeping."""

import json
import subprocess
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from ashigaru.cli import pane
from ashigaru.cli.client import SESSION_ENV, SESSION_HEADER, Desk
from ashigaru.cli.config import Config

QUIET = {"action": None, "watch": False, "private": False}
WATCHED = {"action": None, "watch": True, "private": False}


class Rig:
    """Answers each post from `answers` (an httpx.Response or a dict), records the posts and the
    sleeps and tmux argvs, and ends the loop with SIGINT's exception once the answers run out."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, answers: list[Any], screen: str = "") -> None:
        self.answers = list(answers)
        self.posts: list[httpx.Request] = []
        self.sleeps: list[float] = []
        self.tmux: list[list[str]] = []
        self.screen = screen
        self.fail: Callable[[list[str]], bool] = lambda argv: False
        monkeypatch.setattr(pane, "_sleep", self.sleeps.append)
        monkeypatch.setattr(pane.subprocess, "run", self.run)
        monkeypatch.setenv(SESSION_ENV, "sess-1")
        monkeypatch.delenv("ASHIGARU_PANE_SOCKET", raising=False)
        monkeypatch.delenv("ASHIGARU_PANE_TARGET", raising=False)
        self.desk = Desk(
            Config(url="http://localhost:1", api_key="k"),
            transport=httpx.MockTransport(self.handle),
            fenced=False,
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        replies = {"/v1/me": self.me}
        return replies.get(request.url.path, self.answer)(request)

    def me(self, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"name": "Max 1"})

    def answer(self, request: httpx.Request) -> httpx.Response:
        if not self.answers:
            raise KeyboardInterrupt
        self.posts.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    def run(self, argv: list[str], **_options: Any) -> subprocess.CompletedProcess[str]:
        self.tmux.append(argv)
        if self.fail(argv):
            return subprocess.CompletedProcess(argv, 1, "", "no server\n")
        return subprocess.CompletedProcess(argv, 0, self.screen if "capture-pane" in argv else "", "")

    def bodies(self) -> list[dict[str, Any]]:
        return [json.loads(post.content) for post in self.posts]

    def go(self, seat: str | None = "Max 1", **where: Any) -> int:
        return pane.run(self.desk, seat, **where)


def action(line: str, ident: int = 7) -> dict[str, Any]:
    return QUIET | {"action": {"id": ident, "line": line}}


def test_allowed_line_is_typed_then_enter(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(monkeypatch, [action("/cc seat"), QUIET])
    assert rig.go() == 0
    assert rig.tmux == [
        ["tmux", "send-keys", "-t", "=dev:0", "-l", "/cc seat"],
        ["tmux", "send-keys", "-t", "=dev:0", "Enter"],
    ]
    assert pane.ENTER_PAUSE in rig.sleeps


def test_socket_and_target_from_flags_and_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(monkeypatch, [action("/clear")])
    rig.go(socket="s1", target="=x:1")
    assert rig.tmux[0] == ["tmux", "-L", "s1", "send-keys", "-t", "=x:1", "-l", "/clear"]
    assert rig.tmux[1] == ["tmux", "-L", "s1", "send-keys", "-t", "=x:1", "Enter"]
    rig = Rig(monkeypatch, [action("/cc")])
    monkeypatch.setenv("ASHIGARU_PANE_SOCKET", "env")
    monkeypatch.setenv("ASHIGARU_PANE_TARGET", "=e:2")
    rig.go()
    assert rig.tmux[0] == ["tmux", "-L", "env", "send-keys", "-t", "=e:2", "-l", "/cc"]


@pytest.mark.parametrize("line", ["rm -rf /", "/cc seat\n", "/CC", "/cc ", "/clear; ls", ""])
def test_disallowed_line_is_never_typed(monkeypatch: pytest.MonkeyPatch, line: str) -> None:
    rig = Rig(monkeypatch, [action(line), QUIET])
    rig.go()
    assert rig.tmux == []
    assert rig.bodies()[1]["done"] == {"id": 7, "error": "refused: not an allowed line"}


def test_ack_goes_on_the_next_post_once(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(monkeypatch, [action("/clear", 3), QUIET, QUIET])
    rig.go()
    assert [body["done"] for body in rig.bodies()] == [None, {"id": 3, "error": None}, None]


def test_failed_typing_is_acked_with_the_error(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(monkeypatch, [action("/clear", 4), QUIET])
    rig.fail = lambda argv: "send-keys" in argv
    rig.go()
    assert rig.bodies()[1]["done"] == {"id": 4, "error": "no server"}


def test_ack_survives_a_failed_post(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(monkeypatch, [action("/clear", 5), httpx.Response(503, json={"detail": "down"}), QUIET])
    rig.go()
    assert [body["done"] for body in rig.bodies()[1:]] == [{"id": 5, "error": None}] * 2


def test_watched_pane_is_captured_stripped_and_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(monkeypatch, [WATCHED, WATCHED], screen="\x1b[1;31mred\x1b[0m  \nplain\n\n  \n")
    rig.go()
    first, second = rig.posts
    assert first.url.params["wait"] == str(pane.WAIT)
    assert rig.bodies()[0]["screen"] is None
    assert second.url.params["wait"] == "0"
    assert rig.bodies()[1]["screen"] == "red\nplain"
    assert ["tmux", "capture-pane", "-p", "-J", "-t", "=dev:0"] in rig.tmux
    assert pane.PANE_EVERY in rig.sleeps


def test_screen_is_capped() -> None:
    text = "\n".join(f"line {n}" for n in range(500))
    assert pane.clean(text).splitlines()[0] == "line 300"
    assert len(pane.clean("x" * 50000)) == pane.SCREEN_CHARS


def test_unwatched_posts_wait_and_pause_when_early(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(monkeypatch, [QUIET])
    rig.go()
    assert rig.posts[0].url.params["wait"] == str(pane.WAIT)
    assert rig.sleeps == [pane.IDLE_PAUSE]
    assert rig.tmux == []


@pytest.mark.parametrize(
    ("seat", "answer"),
    [("Max 1", WATCHED | {"private": True}), ("Vertex 2 - Vertex", WATCHED), ("Max 1", {"watch": True})],
)
def test_private_never_captures(monkeypatch: pytest.MonkeyPatch, seat: str, answer: dict[str, Any]) -> None:
    rig = Rig(monkeypatch, [answer, answer, answer], screen="secret")
    rig.go(seat=seat)
    assert not any("capture-pane" in argv for argv in rig.tmux)
    assert all(body["screen"] is None for body in rig.bodies())


def test_backoff_on_unreachable_and_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    down = httpx.ConnectError("refused")
    rig = Rig(monkeypatch, [down, down, down, QUIET, down, QUIET])
    rig.go()
    assert rig.sleeps == [5.0, 10.0, 20.0, pane.IDLE_PAUSE, 5.0, pane.IDLE_PAUSE]


def test_backoff_caps_and_4xx_waits_longer(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(
        monkeypatch,
        [httpx.Response(503, json={"detail": "x"})] * 8 + [httpx.Response(404, json={"detail": "x"})],
    )
    rig.go()
    assert rig.sleeps == [5.0, 10.0, 20.0, 40.0, 80.0, 160.0, 300.0, 300.0, pane.REFUSED_PAUSE]


def test_bad_answer_shapes_are_no_action(monkeypatch: pytest.MonkeyPatch) -> None:
    junk = [[], {"action": "/clear"}, {"action": {"id": "x", "line": "/clear"}}, {"action": {"id": 1}}]
    rig = Rig(monkeypatch, junk)
    assert rig.go() == 0
    assert rig.tmux == []


def test_seat_name_comes_from_me_and_is_quoted(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(monkeypatch, [QUIET])
    rig.go(seat=None)
    assert rig.posts[0].url.raw_path.split(b"?")[0] == b"/v1/seats/Max%201/pane"


def test_no_session_header(monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(monkeypatch, [QUIET])
    rig.go()
    assert SESSION_HEADER not in rig.posts[0].headers
