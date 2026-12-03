"""The light and the Now line on a working card, from facts the Desk already holds.

A seat holding work is `moving` for STALLED_AFTER after its last sign
of life on the work (`heard`): its turn starting or ending, what its stop hook said, a report or push
of its own, or the assign that gave it the work. A PR whose checks are running is `ci`: the wait is
CI's, not the seat's, until STUCK_AFTER has gone by. Past STALLED_AFTER an auto item is `stalled`
(the Desk nudges the seat once, through its `hook next`: dispatch.nudge), and stalled for
STUCK_AFTER more it is `stuck`, which NEEDS YOU lists. Scott's own work is never chased: it is
`quiet`. Blocked work has no light; it is already on the board.

The Now line is the newest of the item's last WORKING or BLOCKED report text and what the seat's
stop hook last said on this work, its first sentence clipped to NOW_WIDTH. Who may read it is the
reader's business: the web UI hides it for Scott's private work, as it hides the task.
"""

import re
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from . import ci, subjects
from .model import CIResult, CIStatus, Health, Mode, State

STALLED_AFTER = timedelta(minutes=15)
"""How long a seat may go without a word on its work before the light goes amber: briefs ask for a
WORKING report every 10 minutes, so Scott reads progress on the item page."""
STUCK_AFTER = timedelta(hours=2)
"""How long work may stay stalled before the light goes red and NEEDS YOU lists it."""
NOW_WIDTH = 140
"""The longest Now line, in characters."""
LIT = frozenset({State.ASSIGNED, State.WORKING})
"""The states a light shows for: held work under way."""

HEARD = """
    SELECT max(at) FROM (
        SELECT at FROM events
        WHERE item_id = :item AND (actor = :seat OR json_extract(patch, '$.seat') = :seat)
        UNION ALL
        SELECT at FROM push_evidence WHERE item_id = :item AND seat = :seat
    )
"""
"""The seat's last word on the item: an event it wrote, the one that gave it the item, or a push."""
REPORTED = """
    SELECT at, json_extract(patch, '$.state') AS state, json_extract(patch, '$.note') AS note,
           json_extract(patch, '$.blocked_reason') AS reason
    FROM events
    WHERE item_id = :item AND (
        (json_extract(patch, '$.state') = 'working' AND json_extract(patch, '$.note') IS NOT NULL)
        OR (json_extract(patch, '$.state') = 'blocked'
            AND json_extract(patch, '$.blocked_reason') IS NOT NULL)
    )
    ORDER BY seq DESC LIMIT 1
"""
"""The item's newest WORKING or BLOCKED report: a move to working with a note, or to blocked with why."""
SENTENCE = re.compile(r"(?<=[.!?])\s")
STAMP = "%Y-%m-%dT%H:%M:%SZ"


def heard(conn: sqlite3.Connection, item: dict[str, Any], seat: dict[str, Any]) -> str | None:
    """The seat's last sign of life on the item: the latest of its turn starting or ending, what it
    last said, and its own events and pushes on the item, never before the item reached it."""
    found = conn.execute(HEARD, {"item": item["id"], "seat": seat["name"]}).fetchone()[0]
    since = item.get("assigned_at") or ""
    seen = [seat.get("turn_started_at"), seat.get("turn_ended_at"), seat.get("said_at"), found]
    return max((at for at in seen if at and at >= since), default=None) or item.get("assigned_at")


def light(
    conn: sqlite3.Connection, item: dict[str, Any], seat: dict[str, Any], now: datetime | None = None
) -> dict[str, Any] | None:
    """The item's light and the time it reads it from, or None when it shows none: the item is not
    under way on this seat."""
    if item.get("state") not in LIT or item.get("seat") != seat.get("name"):
        return None
    at = heard(conn, item, seat)
    stuck = STALLED_AFTER + STUCK_AFTER
    quiet = (now or datetime.now(UTC)) - datetime.strptime(at, STAMP).replace(tzinfo=UTC) if at else stuck
    chased = item.get("mode") == Mode.AUTO and not seat.get("owner")
    lights: tuple[tuple[Callable[[], bool], Health], ...] = (
        (lambda: quiet < stuck and checking(conn, item), Health.CI),
        (lambda: quiet < STALLED_AFTER, Health.MOVING),
        (lambda: not chased, Health.QUIET),
        (lambda: quiet < stuck, Health.STALLED),
    )
    return {"health": next((lit for applies, lit in lights if applies()), Health.STUCK), "heard_at": at}


def head_result(conn: sqlite3.Connection, item: dict[str, Any]) -> CIResult | None:
    """The checks the Desk holds on the item's PR head, or None without a PR or a head."""
    pr = item.get("pr") or ""
    head = (subjects.get(conn, pr) or {}).get("head_sha") if "#" in pr else None
    return ci.result(conn, pr.split("#", 1)[0], head) if head else None


def checking(conn: sqlite3.Connection, item: dict[str, Any]) -> bool:
    """The item's PR has checks running on the head the Desk last saw."""
    found = head_result(conn, item)
    return found is not None and bool(found.checks) and found.status == CIStatus.PENDING


def now_line(conn: sqlite3.Connection, item: dict[str, Any], seat: dict[str, Any] | None) -> dict[str, Any]:
    """What the seat is doing, and since when: the newest of the item's last WORKING or BLOCKED report
    and what the seat holding it last said on it. Both null when there is neither."""
    lines = []
    report = conn.execute(REPORTED, {"item": item["id"]}).fetchone()
    if report is not None:
        lines.append((report["at"], report["note"] if report["state"] == State.WORKING else report["reason"]))
    since = item.get("assigned_at") or ""
    if (
        seat
        and seat.get("said")
        and item.get("seat") == seat["name"]
        and (seat.get("said_at") or "") >= since
    ):
        lines.append((seat["said_at"], seat["said"]))
    if not lines:
        return {"now": None, "now_at": None}
    at, text = max(lines, key=lambda line: line[0] or "")
    return {"now": clip(text), "now_at": at}


def clip(text: str | None) -> str | None:
    """The first sentence of `text` on one line, at most NOW_WIDTH characters."""
    flat = " ".join((text or "").split())
    first = SENTENCE.split(flat, maxsplit=1)[0]
    return (first if len(first) <= NOW_WIDTH else first[: NOW_WIDTH - 1].rstrip() + "…") or None
