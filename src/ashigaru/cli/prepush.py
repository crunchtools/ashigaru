"""`ashigaru hook pre-push before|after`: Ashigaru's step around sdlc's in a seat's git pre-push chain.

The seat image's pre-push hook runs `before`, then the repo's own pre-push (sdlc), then `after`, and
stops at the first that fails. sdlc knows nothing of the Desk; this is the only place a push meets it.

  before   asks the Desk whether this seat holds each item the push names, open, in the session that
           took it (GET /v1/items/{id}/holder). A 409 (not-holder, stale-session) refuses the push:
           a seat the Desk took the item from must not push for it.
  after    reached only when sdlc's hook passed, so it records a pass: POST /v1/items/{id}/pushes
           {sha, result: pass} for each pushed ref's commit. A 409 there refuses the push too: the
           seat lost the item while sdlc ran. A Desk that does not answer, or answers 5xx, is asked
           again after each BACKOFF wait; one still silent leaves the row queued in QUEUE, under the
           seat's state directory, and the push goes on.

Every Desk call the seat makes after that (this hook's next run, or any `ashigaru` command) first
replays the queue (`replay`), so the row lands before the DONE the Desk checks it against. A queued
row is sent only to the Desk it was meant for and only from the session that pushed: one from an
ended session is dropped, since the Desk would refuse it. A 2xx or a 4xx answer ends a row; no answer
or a 5xx keeps it for the next call.

The item a ref names: an `Ashigaru-Item: aN` trailer on the newest pushed commit that has one, else
its branch, `fix/aN-...` (intake's rule: one type prefix or none, then `aN-` or `aN/`). Git gives the
refs on stdin, one `<local ref> <local sha> <remote ref> <remote sha>` per line; a deletion names
nothing.

It does nothing, and exits 0, without ASHIGARU_URL in the environment (a seat's container sets it; a
laptop's config file alone does not make it a seat), without a key, without the Claude Code session
the push runs in (CLAUDE_CODE_SESSION_ID, which the Desk fences on), or when no ref names an item. A
Desk it cannot reach, or that answers anything but a 2xx or a 409, never blocks a push: it warns on
stderr and exits 0. Only a 409 exits 1.
"""

import fcntl
import functools
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from http import HTTPStatus
from pathlib import Path
from typing import TextIO

from .client import SESSION_ENV, Desk, DeskError, Unreachable
from .config import ConfigError, load

STAGES = ("before", "after")
# Each request's bound: the push waits on it.
SECONDS = 5.0
# intake.TRAILER and intake.BRANCH, which the Desk links a subject by; tests hold them equal.
ITEM = re.compile(r"^a\d+$", re.IGNORECASE)
BRANCH = re.compile(r"^(?:[a-z]+/)?(a\d+)[/-]", re.IGNORECASE)
TRAILER = "Ashigaru-Item"
# The most pushed commits read for a trailer.
COMMITS = 200
ZERO = re.compile(r"^0+$")
# A pre-push line: local ref, local sha, remote ref, remote sha.
FIELDS = 4
REFUSED = 1
# The after stage's waits between asks of a Desk that did not answer; then the row is queued.
BACKOFF = (1.0, 3.0)
# The rows the after stage could not send, one JSON object a line, under $XDG_STATE_HOME.
QUEUE = "ashigaru/pushes.jsonl"


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True, timeout=10).stdout


def _trailer(local: str, remote: str) -> str | None:
    """The item the newest pushed commit with an Ashigaru-Item trailer names, or None. The pushed
    commits are those the remote's sha lacks; for a new branch, those on no remote-tracking ref."""
    since = ["--not", "--remotes"] if ZERO.match(remote) else [f"^{remote}"]
    try:
        found = _git(
            "log", f"--max-count={COMMITS}", f"--format=%(trailers:key={TRAILER},valueonly,separator=%x20)",
            local, *since,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return None
    for line in found.splitlines():
        named = [value for value in line.split() if ITEM.match(value)]
        if named:
            return named[-1].lower()
    return None


def _branch(ref: str) -> str | None:
    found = BRANCH.match(ref.removeprefix("refs/heads/")) if ref.startswith("refs/heads/") else None
    return found.group(1).lower() if found else None


def pushed(lines: Sequence[str]) -> list[tuple[str, str]]:
    """(item, sha) for each pushed ref that names an item, in order, once each."""
    found: list[tuple[str, str]] = []
    for line in lines:
        parts = line.split()
        if len(parts) != FIELDS or ZERO.match(parts[1]):
            continue
        local_ref, local, remote_ref, remote = parts
        item = _trailer(local, remote) or _branch(local_ref) or _branch(remote_ref)
        if item and (item, local) not in found:
            found.append((item, local))
    return found


def _warn(stage: str, text: str) -> None:
    print(f"ashigaru hook pre-push {stage}: {text}", file=sys.stderr)


def _silent(error: DeskError | Unreachable) -> bool:
    """No answer, or a 5xx: worth asking again, and worth queuing when asking again did not help."""
    return isinstance(error, Unreachable) or error.status >= HTTPStatus.INTERNAL_SERVER_ERROR


def _post(desk: Desk, item: str, sha: str) -> None:
    """The after stage's row, asked again after each BACKOFF wait while the Desk is silent; the last
    such failure is raised."""
    for wait in (*BACKOFF, None):
        try:
            desk.post(f"/v1/items/{item}/pushes", {"sha": sha, "result": "pass"})
            return
        except (DeskError, Unreachable) as error:
            if wait is None or not _silent(error):
                raise error
        time.sleep(wait)


def _ask(desk: Desk, stage: str, item: str, sha: str, keep: Callable[[str, str], None]) -> bool:
    """One item's check (before) or row (after); False only on a 409, said on stderr. An after row the
    Desk never took goes to `keep`."""
    try:
        if stage == "before":
            desk.get(f"/v1/items/{item}/holder")
        else:
            _post(desk, item, sha)
            # A silent success could not be told from a step that never ran.
            print(f"ashigaru: recorded pass for {item} at {sha[:7]}", file=sys.stderr)
    except DeskError as error:
        if error.status == HTTPStatus.CONFLICT:
            _warn(stage, f"push refused: {error.detail}")
            _warn(stage, f"this seat no longer holds {item} ({error.code}): stop work on it; do not push")
            return False
        _warn(stage, f"the Desk did not answer for {item} ({error}); pushing anyway")
        if stage == "after" and _silent(error):
            keep(item, sha)
    except Unreachable as error:
        _warn(stage, f"the Desk is unreachable ({error}); pushing anyway")
        if stage == "after":
            keep(item, sha)
    return True


def queue_path(state: Mapping[str, str]) -> Path:
    """Where the after stage queues the rows it could not send: QUEUE under the environment `state`'s
    XDG_STATE_HOME, else under its HOME's .local/state, else the caller's."""
    base = state.get("XDG_STATE_HOME") or str(Path(state.get("HOME") or Path.home()) / ".local/state")
    return Path(base) / QUEUE


def _locked(path: Path) -> int:
    """The queue file, created 0600, opened and exclusively locked; closing the descriptor unlocks it."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    fcntl.flock(descriptor, fcntl.LOCK_EX)
    return descriptor


def _keep(state: Mapping[str, str], url: str, session: str, item: str, sha: str) -> None:
    """Queue one row the after stage could not send, for `replay` to send on the next Desk call."""
    row = {"url": url, "session": session, "item": item, "sha": sha}
    try:
        descriptor = _locked(queue_path(state))
        try:
            os.lseek(descriptor, 0, os.SEEK_END)
            os.write(descriptor, (json.dumps(row) + "\n").encode())
        finally:
            os.close(descriptor)
    except OSError as error:
        _warn("after", f"could not queue the pass for {item} ({error}); rerun 'ashigaru hook pre-push after'")
        return
    _warn("after", f"queued the pass for {item} at {sha[:7]}; the seat's next Desk call sends it")


def replay(desk: Desk, url: str, session: str | None, state: Mapping[str, str] | None = None) -> None:
    """Send the rows the after stage queued for this Desk and session, oldest first, before the call
    the caller makes next. Stops at the first the Desk does not answer, keeping it and the rest. A
    queue it cannot open is left as it is, for the next call, and the caller's own call goes on."""
    found = queue_path(os.environ if state is None else state)
    if not session or not found.exists():
        return
    try:
        descriptor = _locked(found)
    except OSError as error:
        _say(f"the queued pushes wait for the next call: {found} cannot be opened ({error})")
        return
    try:
        with os.fdopen(os.dup(descriptor), "r+") as handle:
            rows = _rows(handle.read())
            left = _send(desk, url, session, rows)
            handle.seek(0)
            handle.truncate()
            handle.writelines(json.dumps(row) + "\n" for row in left)
    finally:
        os.close(descriptor)


def _say(text: str) -> None:
    print(f"ashigaru: {text}", file=sys.stderr)


def _rows(text: str) -> list[dict[str, str]]:
    """The queue's rows; a line that is not one (a write cut short) is dropped with the rest's replay."""
    found: list[dict[str, str]] = []
    for each in text.splitlines():
        try:
            row = json.loads(each)
        except ValueError as error:
            _say(f"dropped an unreadable queued push ({error}): {each[:80]!r}")
            continue
        if isinstance(row, dict) and {"item", "sha"} <= row.keys():
            found.append(row)
    return found


def _send(desk: Desk, url: str, session: str, rows: list[dict[str, str]]) -> list[dict[str, str]]:
    """The rows still to send after sending `rows` for this Desk and session."""
    left: list[dict[str, str]] = []
    silent = False
    for row in rows:
        if row.get("url") != url or silent:
            left.append(row)
            continue
        item, sha = row["item"], row["sha"]
        if row.get("session") != session:
            _say(f"dropped the queued pass for {item} at {sha[:7]}: its session ended")
            continue
        try:
            desk.post(f"/v1/items/{item}/pushes", {"sha": sha, "result": "pass"})
            _say(f"recorded the queued pass for {item} at {sha[:7]}")
        except (DeskError, Unreachable) as error:
            if _silent(error):
                silent = True
                left.append(row)
            else:
                _say(f"the Desk refused the queued pass for {item} ({error}); dropped")
    return left


def _desk(stage: str, state: Mapping[str, str]) -> tuple[Desk, str, str] | None:
    """The Desk this seat's push is checked with, its URL and the session, or None: no ASHIGARU_URL,
    no key, or no session."""
    if not state.get("ASHIGARU_URL"):
        return None
    try:
        config = load(state)
    except ConfigError as error:
        _warn(stage, f"{error}; no Desk check")
        return None
    if not (session := state.get(SESSION_ENV)):
        _warn(stage, f"no {SESSION_ENV}: not inside the seat's session; no Desk check")
        return None
    return Desk(config, SECONDS, session=session), config.url, session


def run(stage: str, stdin: TextIO = sys.stdin, env: Mapping[str, str] | None = None) -> int:
    """0 to let the push go on, REFUSED when the Desk says this seat does not hold an item it names."""
    state = os.environ if env is None else env
    if stage not in STAGES:
        _warn(stage, f"the stage is one of {', '.join(STAGES)}")
        return REFUSED
    lines = [] if stdin.isatty() else stdin.read().splitlines()
    found = _desk(stage, state) if state.get("ASHIGARU_URL") and (items := pushed(lines)) else None
    if found is None:
        return 0
    desk, url, session = found
    try:
        replay(desk, url, session, state)
        asked = [
            _ask(desk, stage, item, sha, functools.partial(_keep, state, url, session)) for item, sha in items
        ]
        return 0 if all(asked) else REFUSED
    except Exception as error:  # a push is never blocked by the hook's own failure
        _warn(stage, f"{error}; pushing anyway")
        return 0
    finally:
        desk.close()
