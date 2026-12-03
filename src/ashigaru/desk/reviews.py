"""The second-seat review the Desk files itself when a story triaged `gatehouse+ai` opens its PR.

Intake links a seat's PR to the item it names (intake._attach); once that PR is the open item's
`pr`, open and out of draft, the Desk files one review story under the item (`filed_under`): size 1,
queued, auto, in a Max lane, whose task points at the PR and whose ref is it. It is recorded under
`extra.second_seat` (`of`, the item; `pr`, its subject; `author`, the seat that held the item), which
is what keeps it to one per PR, however many deliveries the PR brings, and what keeps it off the
author's seat: no claim, `next`, assign or the Desk's own assign gives it to the seat it reviews
(dispatch). Either Max lane takes it at once, rather than after LEND_AFTER, so any free Max seat
that is not the author may.
"""

import sqlite3
from typing import Any

from . import store
from .forges import IntakeItem
from .model import CLOSED, Kind, Lane, Mode, ReviewTier, State

ACTOR = "desk"
SOURCE = "webhook"
SIZE = 1
MAX_LANES = (Lane.EXEDORE_MAX, Lane.DOLZA_MAX)
BRIEF = 200
"""How much of the reviewed item's task the review's task quotes."""
FILED = """
    SELECT id FROM items WHERE filed_under = :of AND json_extract(extra, '$.second_seat.pr') = :pr LIMIT 1
"""
DONE_WHEN = "Report DONE with findings (or none) and the PR's CI state"


def due(found: dict[str, Any], item: IntakeItem) -> bool:
    """The delivery's PR is the open item's `pr`, open and out of draft, and the item is gatehouse+ai."""
    tier = (found.get("extra") or {}).get("triage", {}).get("review")
    ready = not (item.closed or item.draft) and found.get("pr") == item.subject_key
    return ready and tier == ReviewTier.GATEHOUSE_AI and found.get("state") not in CLOSED


def lane_for(found: dict[str, Any]) -> Lane:
    """The item's own lane when it is a Max lane, else the first Max lane: either lends it at once."""
    return Lane(found["lane"]) if found.get("lane") in MAX_LANES else MAX_LANES[0]


def task_for(found: dict[str, Any], item: IntakeItem) -> str:
    """The review's task: which PR, for which item, and what a second seat does with it."""
    quoted = " ".join(found["task"].split())
    quoted = quoted if len(quoted) <= BRIEF else quoted[: BRIEF - 1].rstrip() + "…"
    return (
        f"Second-seat check of {item.subject_key} ({found['id']}: {quoted}). Read the diff against "
        f"{found['id']}'s task and done-when; leave findings as PR review comments; fix nothing yourself."
    )


def spawn(conn: sqlite3.Connection, found: dict[str, Any], item: IntakeItem) -> str | None:
    """File the item's second-seat review for the delivery's PR when one is `due` and none was filed
    for that PR yet; its id, else None. The caller holds the transaction."""
    if not due(found, item):
        return None
    if conn.execute(FILED, {"of": found["id"], "pr": item.subject_key}).fetchone():
        return None
    return store.insert_item(
        conn,
        {
            "kind": Kind.STORY,
            "state": State.QUEUED,
            "task": task_for(found, item),
            "done_when": DONE_WHEN,
            "ref": item.ref,
            "repo": item.repo or found.get("repo"),
            "lane": lane_for(found),
            "mode": Mode.AUTO,
            "size": SIZE,
            "filed_by": ACTOR,
            "filed_under": found["id"],
            "extra": {
                "second_seat": {"of": found["id"], "pr": item.subject_key, "author": found.get("seat")}
            },
        },
        ACTOR,
        SOURCE,
    )


def author(item: dict[str, Any]) -> str | None:
    """The seat a second-seat review may not go to: the one that held the item it reviews."""
    second = (item.get("extra") or {}).get("second_seat") or {}
    return second.get("author") if isinstance(second, dict) else None
