"""Scott's hand on a seat's pane: /cc and /clear sent from the seat's Desk page, and the pane shown there.

The Desk reaches no seat: no ssh, no tmux. So the seat reaches it. Each seat container runs
`ashigaru pane` (cli/pane.py), which long-polls POST /v1/seats/{name}/pane: the Desk answers the oldest
action Scott asked for, which the seat types into its own pane, and says whether his page for the seat
is open, while which the seat sends a snapshot of the pane every few seconds, held in memory only.

What can be typed is LINES and nothing else: no free text, which would be a remote shell. /cc on a seat
holding an auto item is `/cc seat`, the wrap Prime asks for; on Scott's own session, `/cc`. An action
not taken within FRESH expires, so a /clear asked while a seat was down never lands hours later. Every
action is kept on the seat (`pane_actions`) and, when the seat holds an item, is an event on the item.

A Vertex seat's work is Red Hat work, which never leaves the enclave: the Desk never asks it to watch
and drops any snapshot it sends. Its page shows its status and the buttons only.
"""

import json
import re
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

from . import dispatch, store
from .model import Mode, State, Wrap

LINES = frozenset({"/cc", "/cc seat", "/clear"})
"""Everything a seat's pane is ever sent."""
VERBS = ("cc", "clear")
FRESH = timedelta(minutes=2)
"""How long an action waits for its seat to take it before it expires."""
WATCH = timedelta(seconds=45)
"""How long one read of a seat's page keeps its pane watched: past the page's own poll."""
SCREEN_LINES = 200
SCREEN_CHARS = 20000
"""How much of a snapshot the Desk keeps: its last lines, then its last characters."""
RECENT = 10
"""How many of a seat's latest actions its page lists."""
VERTEX_SEAT = " - Vertex"
MID_FLIGHT = frozenset({State.ASSIGNED, State.WORKING, State.BLOCKED, State.REVIEW})
"""An auto item in one of these is under way: a /clear on its seat asks Scott to confirm."""
SCREENS: dict[str, tuple[str, str]] = {}
"""Each watched seat's last snapshot and when, in the Desk's memory only: a terminal can hold
anything, so pane text is never written to disk, and a restart forgets it. The Desk is one process."""
LOCK = threading.Lock()
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][0-9A-Za-z]|\x1b[=>]")
CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def private(seat: str) -> bool:
    """A Vertex seat: its pane never reaches the Desk."""
    return seat.endswith(VERTEX_SEAT)


def held(conn: sqlite3.Connection, seat: str) -> dict[str, Any] | None:
    """The open item the seat holds."""
    found = store.seat_holder(conn, seat)
    return store.get_item(conn, found) if found else None


def line(verb: str, item: dict[str, Any] | None) -> str:
    """What `verb` types: /clear, or /cc seat on a seat holding an auto item and /cc on any other."""
    if verb == "clear":
        return "/clear"
    return "/cc seat" if item is not None and item["mode"] == Mode.AUTO else "/cc"


def confirm(verb: str, item: dict[str, Any] | None) -> bool:
    """A /clear that would end an auto item mid-flight: Scott confirms it, naming the item. Not one its
    wrap asked for, which is the /clear that closes it."""
    return (
        verb == "clear"
        and item is not None
        and item["mode"] == Mode.AUTO
        and item["state"] in MID_FLIGHT
        and item["wrap"] != Wrap.CLEAR_REQUESTED
    )


def ask(conn: sqlite3.Connection, seat: str, verb: str, by: str) -> dict[str, Any]:
    """Queue `verb` for the seat's pane, as `by`; an event on the item it holds, if any."""
    at = store.now()
    with store.transaction(conn):
        item = held(conn, seat)
        typed = line(verb, item)
        cursor = conn.execute(
            "INSERT INTO pane_actions (seat, line, item, by, asked_at) VALUES (?, ?, ?, ?, ?)",
            (seat, typed, item["id"] if item else None, by, at),
        )
        if item is not None:
            store.record_event(conn, item["id"], by, "pane", {"pane": f"{typed} on {seat}", "updated_at": at})
    return {"id": cursor.lastrowid, "line": typed, "item": item["id"] if item else None}


def take(conn: sqlite3.Connection, seat: str) -> dict[str, Any] | None:
    """The oldest action waiting for the seat, now taken; those past FRESH expire first, and any line
    outside LINES is refused, never handed out."""
    at = datetime.now(UTC)
    with store.transaction(conn):
        conn.execute(
            "UPDATE pane_actions SET done_at = ?, error = 'expired' "
            "WHERE seat = ? AND taken_at IS NULL AND done_at IS NULL AND asked_at < ?",
            (store.now(), seat, dispatch.stamp(at - FRESH)),
        )
        conn.execute(
            "UPDATE pane_actions SET done_at = ?, error = 'refused' WHERE seat = ? AND done_at IS NULL "
            "AND line NOT IN (SELECT value FROM json_each(?))",
            (store.now(), seat, json.dumps(sorted(LINES))),
        )
        row = conn.execute(
            "SELECT id, line FROM pane_actions WHERE seat = ? AND taken_at IS NULL AND done_at IS NULL "
            "ORDER BY id LIMIT 1",
            (seat,),
        ).fetchone()
        if row is None:
            return None
        conn.execute("UPDATE pane_actions SET taken_at = ? WHERE id = ?", (store.now(), row["id"]))
    return {"id": row["id"], "line": row["line"]}


def done(conn: sqlite3.Connection, seat: str, action: int, error: str | None) -> None:
    """The seat typed the action, or says why not."""
    conn.execute(
        "UPDATE pane_actions SET done_at = ?, error = ? WHERE id = ? AND seat = ? AND done_at IS NULL",
        (store.now(), error, action, seat),
    )


def watch(conn: sqlite3.Connection, seat: str) -> None:
    """Scott's page for the seat is open: keep its pane watched for WATCH. Never a Vertex seat's."""
    if private(seat):
        return
    until = dispatch.stamp(datetime.now(UTC) + WATCH)
    conn.execute(
        "INSERT INTO panes (seat, watched_until) VALUES (?, ?) "
        "ON CONFLICT (seat) DO UPDATE SET watched_until = excluded.watched_until",
        (seat, until),
    )


def watched(conn: sqlite3.Connection, seat: str) -> bool:
    """Scott's page for the seat was read within WATCH; never for a Vertex seat."""
    if private(seat):
        return False
    row = conn.execute("SELECT watched_until FROM panes WHERE seat = ?", (seat,)).fetchone()
    return bool(row and row["watched_until"] and row["watched_until"] >= store.now())


def shot(conn: sqlite3.Connection, seat: str, screen: str) -> bool:
    """Hold the seat's snapshot in SCREENS, its escapes stripped and clipped, while its page is
    watched; False, and nothing held, for a seat nobody watches or a Vertex seat."""
    if not watched(conn, seat):
        return False
    with LOCK:
        SCREENS[seat] = (clean(screen), store.now())
    return True


def clean(screen: str) -> str:
    """The text of a pane: no escapes or control characters, no trailing blank lines, its tail."""
    text = CONTROL.sub("", ANSI.sub("", screen.replace("\r\n", "\n")))
    lines = [part.rstrip() for part in text.split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines[-SCREEN_LINES:])[-SCREEN_CHARS:]


def screen(conn: sqlite3.Connection, seat: str) -> dict[str, Any] | None:
    """The seat's last snapshot and when, while its page is watched; one whose watch ran out is
    forgotten. None for a Vertex seat, or one that sent none."""
    with LOCK:
        if not watched(conn, seat):
            SCREENS.pop(seat, None)
        found = SCREENS.get(seat)
    return None if found is None else {"text": found[0], "at": found[1]}


def recent(conn: sqlite3.Connection, seat: str, limit: int = RECENT) -> list[dict[str, Any]]:
    """The seat's latest actions, newest first."""
    rows = conn.execute("SELECT * FROM pane_actions WHERE seat = ? ORDER BY id DESC LIMIT ?", (seat, limit))
    return [dict(row) for row in rows]
