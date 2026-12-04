"""`ashigaru pane`: the seat's side of the Desk's pane buttons.

The Desk cannot reach a seat, so a long-running poller inside the seat container asks it, over
POST /v1/seats/{name}/pane, for what Scott pressed on the seat's page, and types it into the seat's
tmux pane. While Scott has the page open it also sends a text snapshot of the pane.

  - Only LINES are ever typed. Anything else the Desk hands over is acked with a refusal and never
    reaches the pane: free text typed into a Claude Code pane would be a remote shell.
  - A typed action is acked on the next post (`done`), one pending ack at most.
  - The screen goes out only while the Desk says the page is watched, and never for a private seat:
    when the answer says so, or the seat is a " - Vertex" one, whose Red Hat work must not leave
    the enclave. Both are checked; the capture does not even run.
  - The requests carry no X-Ashigaru-Session: the poller outlives every Claude Code session.

It runs until SIGTERM or SIGINT, then exits 0. A failure goes to stderr, one line, and the poller
backs off and tries again; it never crashes on a bad answer.
"""

import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Mapping
from http import HTTPStatus
from typing import Any
from urllib.parse import quote

from .client import Desk, DeskError, Send, Unreachable

# The only lines that ever reach the pane.
LINES = frozenset({"/cc", "/cc seat", "/clear"})
REFUSED = "refused: not an allowed line"
# Seat names ending so are Red Hat work: no screen leaves for them.
PRIVATE_SUFFIX = " - Vertex"
# The pane when nothing says otherwise: the `dev` session's window 0, Claude Code.
DEFAULT_TARGET = "=dev:0"
# How long the Desk may hold a post with nothing to say, and the slack past it before we give up.
WAIT = 55
GRACE = 10.0
# Between posts while the page is watched, and after an early empty answer, so it never spins.
PANE_EVERY = 3.0
IDLE_PAUSE = 1.0
# Between the typed line and its Enter, so Claude Code takes the line before the key.
ENTER_PAUSE = 0.3
# Every tmux call is bounded.
TMUX_SECONDS = 10.0
# The snapshot's size cap.
SCREEN_LINES = 200
SCREEN_CHARS = 20000
# Backoff after Unreachable, 5xx or 429: first, last; any other 4xx waits REFUSED_PAUSE.
BACKOFF_FIRST = 5.0
BACKOFF_LAST = 300.0
REFUSED_PAUSE = 180.0
# CSI sequences, OSC strings (to BEL or ST) and two-byte escapes.
ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _tmux(socket: str | None, *args: str) -> list[str]:
    return ["tmux", *(["-L", socket] if socket else []), *args]


def _call(argv: list[str]) -> tuple[str | None, str]:
    """(error, stdout) of one tmux call: the error is None on success, else why it failed."""
    try:
        done = subprocess.run(
            argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TMUX_SECONDS, check=False
        )
    except (OSError, subprocess.SubprocessError) as error:
        return f"{type(error).__name__}: {error}", ""
    if done.returncode != 0:
        return done.stderr.strip() or f"exit {done.returncode}", ""
    return None, done.stdout


def type_line(line: str, socket: str | None, target: str) -> str | None:
    """Type `line` and Enter into the pane: None once typed, else why not. A line outside LINES is
    refused here too, whoever calls."""
    if line not in LINES:
        return REFUSED
    error, _ = _call(_tmux(socket, "send-keys", "-t", target, "-l", line))
    if error:
        return error
    _sleep(ENTER_PAUSE)
    return _call(_tmux(socket, "send-keys", "-t", target, "Enter"))[0]


def clean(text: str) -> str:
    """The pane as plain text: escapes gone, trailing blanks off, the last SCREEN_LINES lines and
    SCREEN_CHARS characters."""
    lines = [line.rstrip() for line in ANSI.sub("", text).splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines[-SCREEN_LINES:])[-SCREEN_CHARS:]


def capture(socket: str | None, target: str) -> str | None:
    """The pane's text, or None when tmux would not give it."""
    error, out = _call(_tmux(socket, "capture-pane", "-p", "-J", "-t", target))
    return None if error else clean(out)


def _say(message: str) -> None:
    print(f"ashigaru pane: {message}", file=sys.stderr)


def _action(answer: Any) -> tuple[int, str] | None:
    """(id, line) of the answer's action, None for no action or one of a shape we cannot ack."""
    action = answer.get("action") if isinstance(answer, dict) else None
    if not isinstance(action, dict):
        return None
    ident, line = action.get("id"), action.get("line")
    if isinstance(ident, int) and not isinstance(ident, bool) and isinstance(line, str):
        return ident, line
    return None


def run(
    desk: Desk,
    seat: str | None,
    socket: str | None = None,
    target: str | None = None,
    env: Mapping[str, str] | None = None,
) -> int:
    """Poll the Desk until SIGTERM or SIGINT; 0. `socket` and `target` come from the flags, else
    ASHIGARU_PANE_SOCKET and ASHIGARU_PANE_TARGET in `env` (the process's), else the default tmux
    server and DEFAULT_TARGET."""
    state = os.environ if env is None else env
    socket = socket or state.get("ASHIGARU_PANE_SOCKET") or None
    target = target or state.get("ASHIGARU_PANE_TARGET") or DEFAULT_TARGET
    previous = signal.signal(signal.SIGTERM, signal.default_int_handler)  # SIGTERM ends it as SIGINT does
    try:
        _loop(desk, seat, socket, target)
    except KeyboardInterrupt:
        _say("stopped")  # SIGTERM or SIGINT: the poller's only way out
    finally:
        signal.signal(signal.SIGTERM, previous)
    return 0


def _loop(desk: Desk, seat: str | None, socket: str | None, target: str) -> None:
    ack: dict[str, Any] | None = None
    screen: str | None = None
    watching = False
    backoff = BACKOFF_FIRST
    while True:
        started = time.monotonic()
        try:
            if seat is None:
                name = (desk.get("/v1/me") or {}).get("name")
                seat = name if isinstance(name, str) and name else None
                if seat is None:
                    raise DeskError(HTTPStatus.NOT_FOUND, "the Desk did not name this seat")
            wait = 0 if watching else WAIT
            answer = desk.request(
                "POST",
                f"/v1/seats/{quote(seat, safe='')}/pane",
                params={"wait": wait},
                body={"screen": screen, "done": ack},
                send=Send(timeout=wait + GRACE),
            )
        except Unreachable as error:
            _say(f"the Desk is unreachable: {error}")
            _sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_LAST)
            continue
        except DeskError as error:
            _say(str(error))
            if (
                error.status >= HTTPStatus.INTERNAL_SERVER_ERROR
                or error.status == HTTPStatus.TOO_MANY_REQUESTS
            ):
                _sleep(backoff)
                backoff = min(backoff * 2, BACKOFF_LAST)
            else:
                _sleep(REFUSED_PAUSE)
            continue
        backoff = BACKOFF_FIRST
        ack = None
        answered = answer if isinstance(answer, dict) else {}
        action = _action(answered)
        if action:
            ident, line = action
            ack = {"id": ident, "error": type_line(line, socket, target)}
        private = answered.get("private") is not False or seat.endswith(PRIVATE_SUFFIX)
        watching = answered.get("watch") is True and not private
        screen = capture(socket, target) if watching else None
        if watching:
            _sleep(PANE_EVERY)
        elif not action and time.monotonic() - started < WAIT:
            _sleep(IDLE_PAUSE)
