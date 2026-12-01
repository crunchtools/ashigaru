"""Triage: the one door from intake to the queue, the catalogue it sizes against, and the stop rule.

Every new item is born in `triage` (intake, a split, a sweep's dependency PR). It leaves only through a
verdict (`ruling`), Prime's through `ashigaru triage`, or the Desk's own for the obvious case
(`auto_pass`):

1. A duplicate closes `wontdo`, naming the item it duplicates.
2. Its task is written in the Desk's words: intake's placeholder ("Triage <key> (from <forge>; read it
   at the ref)") never reaches a seat, since a source's own text is not a brief.
3. Its size is points on Cohn's scale (XS=1, S=2-3, M=5, L=8, XL=13+), with a floor of M under
   anything that touches releases, CI, seat images, the Desk or a production host: by what Prime says
   it touches, or by its repo (FLOOR_REPOS). XL is refused (409 `too-big`): split it.
4. A hold (the security verdict) keeps it in triage for Scott, manual; so does an M or an L until Scott
   approves it (his review is the second estimate). XS and S go straight to the queue.
5. Triage prescribes the review tier: Gatehouse below M, Gatehouse and sdlc's ai job from M, and for a
   dependency bot's PR, whatever its size.

What sizes mean is the catalogue (catalogue.py). The stop rule (`stop_rule`) reads its envelopes on
every reconcile:
an auto item a seat holds past 100% of its size's envelope is flagged for Scott (`over-envelope`); past
200% its seat's session ends and the item goes back to triage, held for Scott, so it cannot burn again.
"""

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from . import catalogue, dispatch, store
from .model import (
    BOTS,
    CLOSED,
    Envelope,
    Lane,
    Mode,
    ReviewTier,
    State,
    Touch,
    TriageRequest,
    size_label,
)

ACTOR = "desk"
SCALE = (1, 2, 3, 5, 8)
"""The points an item may be queued at: XS, S, S, M, L."""
FLOOR = 5
"""M: the least an item that touches releases, CI, seat images, the Desk or a host may be."""
APPROVAL = 5
"""From M, Scott approves the plan before the item is queued."""
TOO_BIG = 13
"""XL: never queued, only split."""
FLOOR_REPOS = {
    "crunchtools/ashigaru": Touch.DESK,
    "crunchtools/sdlc": Touch.CI,
    "crunchtools/gha-runner": Touch.CI,
    "crunchtools/claude": Touch.IMAGE,
    "crunchtools/claude-supervisor": Touch.IMAGE,
    "crunchtools/rhel10-bootc-server": Touch.HOST,
}
"""Repos whose every change touches the machinery itself, and what it touches."""
FLAGGED, STOPPED = 100, 200
"""The stop rule's two marks, in percent of the envelope: flag the item; take it back to triage."""
ENVELOPE_FLOOR = 0.5
"""Hours: no envelope is shorter, since a seat's start and one CI run take that much on their own."""
PLACEHOLDER = "read it at the ref)"
"""How intake's task ends (intake.task_for): a stand-in until triage writes the real one."""


class Unfit(ValueError):
    """A verdict the Desk cannot apply as asked (422): no task, a size off the scale, no lane."""


# The verdict


def _target(conn: sqlite3.Connection, item_id: str, other: str | None, what: str) -> dict[str, Any] | None:
    if other is None:
        return None
    if other == item_id:
        raise Unfit(f"{item_id} cannot be its own {what}")
    found = store.get_item(conn, other)
    if found is None:
        raise Unfit(f"no item {other} to be its {what}")
    return found


def floor_of(repo: str | None, touches: list[Touch]) -> Touch | None:
    """What floors the item at M, if anything: what Prime says it touches, else its repo."""
    return touches[0] if touches else FLOOR_REPOS.get(repo or "")


def _size(item: dict[str, Any], asked: TriageRequest) -> tuple[int, Touch | None]:
    """The points the item is queued at, and what floored them at M, if anything. store.Conflict for an
    XL (`too-big`); Unfit for no size, or one off the scale."""
    points = asked.size if asked.size is not None else item["size"]
    if points is None:
        raise Unfit(f"{item['id']} needs a size in points (XS=1, S=2-3, M=5, L=8, XL=13+)")
    if points >= TOO_BIG:
        raise store.Conflict(f"{item['id']} is XL ({points} points): split it", "too-big")
    if points not in SCALE:
        raise Unfit(f"{points} is not on the scale: 1, 2, 3, 5 or 8")
    floored = floor_of(item["repo"], list(asked.touches or ()))
    return (max(points, FLOOR) if floored else points), floored


def _routed(
    item: dict[str, Any], asked: TriageRequest, size: int, who: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Where the verdict sends the item: held for Scott, waiting for his approval, or queued; the
    fields that says and what the verdict record adds."""
    lane = asked.lane or item["lane"]
    if asked.hold:
        return {"mode": Mode.MANUAL}, {"awaiting": "held", "reason": asked.hold}
    if size >= APPROVAL and not asked.approve:
        return {}, {"awaiting": "approval"}
    if lane is None:
        raise Unfit(f"{item['id']} has no lane to be queued in: name one")
    approved = {"approved_by": who} if asked.approve else {}
    return {"state": State.QUEUED, "mode": Mode.AUTO}, approved


def _premises(conn: sqlite3.Connection, item: dict[str, Any], asked: TriageRequest) -> dict[str, Any]:
    """The task and the shipped item it fixes, checked: Unfit for intake's task left in place, or a
    fix of something not an item or not closed."""
    fixed = _target(conn, item["id"], asked.fixes, "fix")
    if fixed is not None and fixed["state"] not in CLOSED:
        raise Unfit(f"{fixed['id']} is {fixed['state']}: an item fixes only shipped, closed work")
    task = asked.task or item["task"]
    if task.endswith(PLACEHOLDER):
        raise Unfit(f"{item['id']} still has intake's task: write its own, in the Desk's words")
    return {"task": task, **({"fixes": fixed["id"]} if fixed is not None else {})}


def _review(item: dict[str, Any], asked: TriageRequest, size: int) -> ReviewTier:
    """The review tier: as asked, else Gatehouse and the ai job from M or for a dependency bot's PR."""
    if asked.review:
        return asked.review
    big = size >= APPROVAL or item["extra"].get("author") in BOTS
    return ReviewTier.GATEHOUSE_AI if big else ReviewTier.GATEHOUSE


def ruling(conn: sqlite3.Connection, item: dict[str, Any], asked: TriageRequest, who: str) -> dict[str, Any]:
    """The patch Prime's verdict makes to an item in triage; the caller holds the transaction and writes
    it. store.Conflict for an item not in triage (`not-triage`) or an XL (`too-big`); Unfit for what
    the request lacks."""
    if item["state"] != State.TRIAGE:
        raise store.Conflict(f"{item['id']} is {item['state']}, not in triage", "not-triage")
    duplicate = _target(conn, item["id"], asked.duplicate_of, "duplicate")
    if duplicate is not None:
        return {"state": State.WONTDO, "result": f"duplicate of {duplicate['id']}", "seat": None}
    premises = _premises(conn, item, asked)
    size, floored = _size(item, asked)
    routed, said = _routed(item, asked, size, who)
    record = {"asked": asked.size or item["size"], "size": size, "floor": floored}
    record |= {"review": _review(item, asked, size), "by": who, "at": store.now(), **said}
    done_when = {"done_when": asked.done_when} if asked.done_when else {}
    summary = {"summary": asked.summary} if asked.summary else {}
    lane = asked.lane or item["lane"]
    extra = {**item["extra"], "triage": record}
    return {**premises, "size": size, "lane": lane, **done_when, **summary, **routed, "extra": extra}


# The automatic pass

UNTRIAGED_BOTS = """
    SELECT * FROM items
    WHERE state = 'triage' AND kind = 'story' AND json_extract(extra, '$.triage') IS NULL
      AND json_extract(extra, '$.author') IN (SELECT value FROM json_each(:bots))
    ORDER BY created_at, id
"""
"""A dependency bot's PR the sweep queued to land or close, not yet triaged: the obvious case."""


def auto_pass(conn: sqlite3.Connection) -> list[str]:
    """Triage the obvious cases on the Desk's own: a dependency bot's PR is XS, reviewed by Gatehouse and
    the ai job, in the lane the sweep gave it; in a floor repo it is M and waits for Scott like any M.
    The caller holds the transaction. Returns the items it triaged."""
    done = []
    for row in conn.execute(UNTRIAGED_BOTS, {"bots": json.dumps(sorted(BOTS))}).fetchall():
        item = store.get_item(conn, row["id"])
        if item is None or item["lane"] is None:
            continue
        asked = TriageRequest.model_validate(
            {"size": 1, "lane": Lane(item["lane"]), "review": ReviewTier.GATEHOUSE_AI}
        )
        store.update_item(conn, item["id"], ruling(conn, item, asked, ACTOR), ACTOR, source="triage")
        done.append(item["id"])
    return done


# The stop rule

HELD = """
    SELECT i.*, (SELECT max(e.at) FROM events e
                 WHERE e.item_id = i.id AND json_extract(e.patch, '$.state') = 'assigned') AS started
    FROM items i
    WHERE i.state IN ('assigned', 'working') AND i.mode = 'auto' AND i.seat IS NOT NULL
      AND i.size IS NOT NULL AND i.kind = 'story'
"""
"""Josui's sized work a seat holds, and when its seat took it."""


def _burn(row: dict[str, Any], sizes: dict[str, Envelope], now: datetime) -> tuple[float, dict[str, Any]]:
    """How much of its envelope the item has burned, as a fraction, and what that is measured on."""
    bound = sizes.get(size_label(row["size"]))
    if bound is None or bound.hours is None or not row["started"]:
        return 0.0, {}
    limit = max(bound.hours, ENVELOPE_FLOOR)
    hours = (now - catalogue.parse(row["started"])).total_seconds() / 3600
    burned = hours / limit
    if bound.usd and row["cost_usd"]:
        burned = max(burned, row["cost_usd"] / bound.usd)
    return burned, {"hours": round(hours, 2), "envelope_hours": limit, "usd": row["cost_usd"]}


def stop_rule(conn: sqlite3.Connection, now: datetime | None = None) -> dict[str, list[str]]:
    """Flag each auto item a seat holds past its envelope (`over`), and send each past twice its envelope
    back to triage held for Scott, ending its seat's session (`stopped`). The caller holds the
    transaction."""
    now = now or datetime.now(UTC)
    sizes = catalogue.envelopes(conn)
    over, stopped = [], []
    for found in conn.execute(HELD).fetchall():
        row = dict(found)
        burned, measured = _burn(row, sizes, now)
        if burned * 100 < FLAGGED:
            continue
        extra = json.loads(row["extra"])
        halted = burned * 100 >= STOPPED
        mark = {"level": STOPPED if halted else FLAGGED, "since": row["started"], **measured}
        if halted:
            why = f"past 200% of its {size_label(row['size'])} envelope: back to triage, held for Scott"
            dispatch.end_session(conn, row["seat"], ACTOR, why)
            held = {"awaiting": "held", "reason": why}
            back = {**extra, "stop": mark, "triage": {**extra.get("triage", {}), **held}}
            patch = {"state": State.TRIAGE, "seat": None, "note": why, "extra": back}
            store.update_item(conn, row["id"], patch, ACTOR, source="stop")
            stopped.append(row["id"])
        elif extra.get("stop", {}).get("since") != row["started"]:
            note = "past its envelope: report BLOCKED, or return it to triage"
            store.update_item(
                conn, row["id"], {"extra": {**extra, "stop": mark}, "note": note}, ACTOR, "stop"
            )
            over.append(row["id"])
    return {"over": over, "stopped": stopped}
