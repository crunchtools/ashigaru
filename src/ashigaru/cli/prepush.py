"""`ashigaru hook pre-push before|after`: Ashigaru's step around sdlc's in a seat's git pre-push chain.

The seat image's pre-push hook runs `before`, then the repo's own pre-push (sdlc), then `after`, and
stops at the first that fails. sdlc knows nothing of the Desk; this is the only place a push meets it.

  before   asks the Desk whether this seat holds each item the push names, open, in the session that
           took it (GET /v1/items/{id}/holder). A 409 (not-holder, stale-session) refuses the push:
           a seat the Desk took the item from must not push for it.
  after    reached only when sdlc's hook passed, so it records a pass: POST /v1/items/{id}/pushes
           {sha, result: pass} for each pushed ref's commit. A 409 there refuses the push too: the
           seat lost the item while sdlc ran.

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

import os
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from http import HTTPStatus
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


def _ask(desk: Desk, stage: str, item: str, sha: str) -> bool:
    """One item's check (before) or row (after); False only on a 409, said on stderr."""
    try:
        if stage == "before":
            desk.get(f"/v1/items/{item}/holder")
        else:
            desk.post(f"/v1/items/{item}/pushes", {"sha": sha, "result": "pass"})
            # A silent success could not be told from a step that never ran.
            print(f"ashigaru: recorded pass for {item} at {sha[:7]}", file=sys.stderr)
    except DeskError as error:
        if error.status == HTTPStatus.CONFLICT:
            _warn(stage, f"push refused: {error.detail}")
            _warn(stage, f"this seat no longer holds {item} ({error.code}): stop work on it; do not push")
            return False
        _warn(stage, f"the Desk did not answer for {item} ({error}); pushing anyway")
    except Unreachable as error:
        _warn(stage, f"the Desk is unreachable ({error}); pushing anyway")
    return True


def _desk(stage: str, state: Mapping[str, str]) -> Desk | None:
    """The Desk this seat's push is checked with, or None: no ASHIGARU_URL, no key, or no session."""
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
    return Desk(config, SECONDS, session=session)


def run(stage: str, stdin: TextIO = sys.stdin, env: Mapping[str, str] | None = None) -> int:
    """0 to let the push go on, REFUSED when the Desk says this seat does not hold an item it names."""
    state = os.environ if env is None else env
    if stage not in STAGES:
        _warn(stage, f"the stage is one of {', '.join(STAGES)}")
        return REFUSED
    lines = [] if stdin.isatty() else stdin.read().splitlines()
    desk = _desk(stage, state) if state.get("ASHIGARU_URL") and (items := pushed(lines)) else None
    if desk is None:
        return 0
    try:
        return 0 if all([_ask(desk, stage, item, sha) for item, sha in items]) else REFUSED
    except Exception as error:  # a push is never blocked by the hook's own failure
        _warn(stage, f"{error}; pushing anyway")
        return 0
    finally:
        desk.close()
