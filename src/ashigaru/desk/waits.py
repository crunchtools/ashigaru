"""Who every open item waits on, and since when: Scott, Prime, a seat, or a machine.

Only seat-held work had a clock (health.py's light, the envelope and the stop rule), so an item
blocked on Scott, sitting in triage, queued with no lane, or waiting on a release or CI showed
nothing. `derive` names the owner for any open item from facts the Desk already holds, first rule
that fits:

1. an open question: Scott's, since it was asked;
2. blocked: its `blocked_on`, else Scott's for manual work and Prime's for auto;
3. a release it leased in flight: the machine's, since the lease started; else a machine the
   machine watch (a2210's `machines.mark`) put on the row as `machine`, its text the why;
4. a subject held for a maintainer (`trusted` false, no seat) or proposed: Scott's, in triage too;
5. triage: Scott's when triage holds it for him or waits on his approval of an L (Prime's for an M,
   or a writer's own PR, `dispatch.writers_pr`), else Prime's, who triages;
6. past its envelope: Scott's at the XL checkpoint, else Prime's;
7. claimed by Prime (`claim`): Prime's, since the claim;
8. held by a seat: for his manual work idle on its seat, Scott's when what it said last asks him
   something (ends in a question mark), else nobody's: his own session at rest is his, not a wait
   (a2299); else the seat's, since it took it;
9. review: the machine's while its PR's checks run, else Prime's, who lands it;
10. queued: the seat's that finishes what it is `after`; Prime's with no lane or in Prime's lane;
    Scott's when manual (he hands it out); else the next free seat's in its lane.

A rule that fits with no owner (`NOBODY`) leaves the item off the board's WAITING.

`waiting_since` is when the item entered that wait: the event that last set its state, unless the
rule names a later stamp (the question, the lease, the claim, the seat's last word). `annotate` adds
`waiting_on`, `waiting_since` and `waiting_why` to rows from a handful of queries over only the rows
given; `longest` groups rows by owner, the longest wait first, for the board.
"""

import json
import sqlite3
from collections.abc import Iterable
from enum import StrEnum
from typing import Any

from . import store
from .model import CLOSED, BlockedOn, Lane, Mode, State, Turn, Verdict, Wrap

PRIME_SEAT = "Josui Prime"
PHONE = 8
"""L: the least size whose approval is Scott's, asked on his phone; below it an approval is Prime's."""
CLAIM = "claimed"
"""`extra.claimed`: `{by, at}`, an item Prime holds itself, working on no seat (dispatch.prime_claim)."""


class Owner(StrEnum):
    SCOTT = "scott"
    PRIME = "prime"
    SEAT = "seat"
    MACHINE = "machine"


ORDER = (Owner.SCOTT, Owner.PRIME, Owner.MACHINE, Owner.SEAT)
"""The board's tie-break between owners whose longest waits are equally old."""

STATE_SINCE = """
    SELECT e.item_id, max(e.at) FROM events e
    WHERE e.item_id IN (SELECT value FROM json_each(:ids)) AND json_type(e.patch, '$.state') IS NOT NULL
    GROUP BY e.item_id
"""
FLYING = """
    SELECT item, repo || ' ' || version, started_at FROM releases
    WHERE ended_at IS NULL AND item IN (SELECT value FROM json_each(:ids))
"""
PENDING = f"""
    SELECT s.subject_key, min(CASE WHEN c.verdict = '{Verdict.PENDING}' THEN c.received_at END)
    FROM subjects s
    JOIN ci_checks c ON c.repo = lower(s.repo) AND c.sha = lower(s.head_sha)
    WHERE s.subject_key IN (SELECT value FROM json_each(:prs)) AND s.state = 'open'
    GROUP BY s.subject_key
    HAVING sum(c.verdict = '{Verdict.PENDING}') > 0
"""
"""The open PRs among :prs whose head has a check still running, as ci.status_of says pending, and
since when: the oldest pending check's arrival, since a finished one's upsert moves its own."""
UNDONE = f"""
    SELECT id, state FROM items
    WHERE id IN (SELECT value FROM json_each(:ids)) AND id NOT IN ({store.SETTLED})
"""
LINKS = """
    WITH links (subject_key, item_id, at) AS (
        SELECT subject_key, item_id, linked_at FROM item_subjects
        UNION SELECT pr, id, updated_at FROM items WHERE pr IS NOT NULL
        UNION SELECT subject_key, id, created_at FROM items WHERE subject_key IS NOT NULL
    )
"""
"""Every way an item names a subject, and since when: the link table, its `pr`, its own subject."""
HELD = f"""
    {LINKS}
    SELECT group_concat(DISTINCT i.id) FROM links k JOIN items i ON i.id = k.item_id
    WHERE k.subject_key = :key AND i.state NOT IN ('done', 'wontdo', 'abandoned')
      AND coalesce(i.wrap, '') != 'cleared'
"""
"""The open items that hold :key, comma-joined; NULL when none does (the same test STRANDED_PRS applies)."""
STRANDED_PRS = f"""
    {LINKS}
    SELECT s.subject_key, s.title, group_concat(DISTINCT i.id) AS items,
           max(max(k.at), max(coalesce(i.closed_at, i.cleared_at, i.updated_at))) AS since
    FROM subjects s JOIN links k ON k.subject_key = s.subject_key JOIN items i ON i.id = k.item_id
    WHERE s.state = 'open' AND s.head_sha IS NOT NULL
      AND s.subject_key NOT IN (SELECT subject_key FROM dismissed)
    GROUP BY s.subject_key
    HAVING sum(i.state NOT IN ('done', 'wontdo', 'abandoned') AND coalesce(i.wrap, '') != 'cleared') = 0
    ORDER BY since, s.subject_key
    LIMIT :limit
"""
"""Open PRs every item they link to is closed: a follow-up to finished work (intake links a trusted
author's PR that names a closed item to it, and leaves it closed), or a PR whose own item was closed
under it. No open item shows them, so they wait on Prime to merge or close, since the later of the
link and the last close, less those dropped by hand (`dismissed`)."""
SEATS = """
    SELECT name, turn, owner, waiting_on, updated_at FROM seats
    WHERE name IN (SELECT value FROM json_each(:names))
"""


def _ids(values: Iterable[Any]) -> str:
    return json.dumps(sorted({value for value in values if value}))


Wait = tuple[Owner | None, str, str | None]
"""An owner, the wait in a few words, and the stamp it began at when the rule names one."""
NOBODY: Wait = (None, "", None)
"""A rule's answer for an open item nobody waits on: Scott's own idle session."""
UNDER_WAY = frozenset({State.ASSIGNED, State.WORKING})


def _asked(item: dict[str, Any], facts: dict[str, Any]) -> Wait | None:
    return (Owner.SCOTT, "a question for Scott", item.get("question_at")) if item.get("question") else None


def _blocked(item: dict[str, Any], facts: dict[str, Any]) -> Wait | None:
    if item["state"] != State.BLOCKED:
        return None
    named = item.get("blocked_on") or (BlockedOn.SCOTT if item["mode"] == Mode.MANUAL else BlockedOn.PRIME)
    return Owner(named), f"blocked: {item.get('blocked_reason') or 'no reason given'}", None


def _releasing(item: dict[str, Any], facts: dict[str, Any]) -> Wait | None:
    flying = facts.get("flying")
    return (Owner.MACHINE, f"release {flying[0]} in flight", flying[1]) if flying else None


def _watched(item: dict[str, Any], facts: dict[str, Any]) -> Wait | None:
    """a2210's machine watch: a row it marks carries `machine`, the text of what it waits on."""
    machine = item.get("machine")
    return (Owner.MACHINE, str(machine), None) if machine else None


def _triage(item: dict[str, Any], facts: dict[str, Any]) -> Wait | None:
    if item["state"] != State.TRIAGE:
        return None
    asked = item["extra"].get("triage", {})
    if asked.get("awaiting") == "held":
        return Owner.SCOTT, "held at triage for Scott", None
    if not asked.get("awaiting"):
        return Owner.PRIME, "in triage", None
    if item["extra"].get("trusted") is True and "approved_by" not in item["extra"]:
        return Owner.PRIME, "triage sized a writer's PR", None
    if not scotts_approval(asked):
        return Owner.PRIME, "approve triage's size", None
    return Owner.SCOTT, "approve triage's size", None


def scotts_approval(asked: dict[str, Any]) -> bool:
    """A triage record waiting on an approval that is Scott's: an L or larger. An M is Prime's."""
    return (asked.get("size") or 0) >= PHONE


def _unapproved(item: dict[str, Any], facts: dict[str, Any]) -> Wait | None:
    held = item["state"] == State.PROPOSED or (not item["seat"] and item["extra"].get("trusted") is False)
    return (Owner.SCOTT, "held for a maintainer's approval", None) if held else None


def _envelope(item: dict[str, Any], facts: dict[str, Any]) -> Wait | None:
    stop = item["extra"].get("stop") or {}
    if item["state"] not in UNDER_WAY or not stop.get("level"):
        return None
    if stop.get("checkpoint"):
        return Owner.SCOTT, "XL past twice its envelope", None
    return Owner.PRIME, "past its envelope", None


def _claimed(item: dict[str, Any], facts: dict[str, Any]) -> Wait | None:
    claimed = item["extra"].get(CLAIM)
    if not claimed or item["state"] not in UNDER_WAY or item["seat"]:
        return None
    return Owner.PRIME, "Prime is working it", claimed.get("at")


def _held(item: dict[str, Any], facts: dict[str, Any]) -> Wait | None:
    name, seat = item["seat"], facts.get("seat")
    if item["state"] not in UNDER_WAY or not name:
        return None
    if name == PRIME_SEAT:
        return NOBODY
    if item["mode"] == Mode.MANUAL and seat and seat["turn"] == Turn.IDLE:
        if asked(item, seat["waiting_on"]):
            return Owner.SCOTT, f"{name} asked Scott", seat["updated_at"]
        return NOBODY
    return Owner.SEAT, f"{name} holds it", item.get("assigned_at")


def asks(said: str | None) -> bool:
    """True when a seat's last words (its `waiting_on`) end on a question: every idle seat reports
    them, so only a question mark tells an ask from a session at rest."""
    return (said or "").rstrip().rstrip("*_`)\"'").endswith("?")


def asked(item: dict[str, Any], said: str | None) -> bool:
    """An idle seat waits on Scott's answer: its item carries a question, or its last words ask one.
    The one predicate for WAITING and NEEDS YOU (dispatch.status)."""
    return bool(item.get("question")) or asks(said)


def _review(item: dict[str, Any], facts: dict[str, Any]) -> Wait | None:
    if item["state"] != State.REVIEW:
        return None
    if pending := facts.get("pending"):
        return Owner.MACHINE, f"checks running on {item['pr']}", pending
    return Owner.PRIME, "in review, Prime lands it", None


def _queued(item: dict[str, Any], facts: dict[str, Any]) -> Wait | None:
    if item["state"] != State.QUEUED:
        return None
    at, undone = item.get("queued_at"), facts.get("undone")
    if undone:
        return Owner.SEAT, f"after {', '.join(undone)}", at
    if item["lane"] is None:
        return Owner.PRIME, "queued with no lane", at
    if item["lane"] == Lane.PRIME:
        return Owner.PRIME, "queued in Prime's lane", at
    if item["mode"] == Mode.MANUAL:
        return Owner.SCOTT, "queued, Scott's to hand out", at
    return Owner.SEAT, f"next free seat in {item['lane']}", at


RULES = (
    _asked,
    _blocked,
    _releasing,
    _watched,
    _unapproved,
    _triage,
    _envelope,
    _claimed,
    _held,
    _review,
    _queued,
)
"""The module's rules 1 to 10 in order, the machine watch with 3: the first that fits names the wait."""


def derive(item: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any] | None:
    """`{waiting_on, waiting_since, waiting_why}` for an open item, None for a closed or cleared one.
    `facts` holds what `annotate` read: `since` (the event that last set its state), `flying` (its
    release lease in flight, `(lease, started_at)`), `pending` (its PR's checks running, since when),
    `undone` (its `after` items not done) and `seat` (its seat's row). An item no rule fits (working on
    no seat, unclaimed) is Prime's to sort out; one a rule gives NOBODY waits on no one (all three None)."""
    if item["state"] in CLOSED or item.get("wrap") == Wrap.CLEARED:
        return None
    found = next((wait for rule in RULES if (wait := rule(item, facts))), None)
    owner, why, at = found or (Owner.PRIME, f"{item['state']} with no seat", None)
    if owner is None:
        return {"waiting_on": None, "waiting_since": None, "waiting_why": None}
    return {
        "waiting_on": owner,
        "waiting_since": at or facts.get("since") or item.get("updated_at"),
        "waiting_why": why,
    }


def annotate(conn: sqlite3.Connection, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give each row `waiting_on`, `waiting_since` and `waiting_why` (all None for a closed one), in
    place, and return the rows. Five queries, each over only what the rows name. A row that already
    carries `since` (store.check's) keeps it."""
    ids = _ids(row["id"] for row in rows)
    since = dict(conn.execute(STATE_SINCE, {"ids": ids}).fetchall())
    flying = {row[0]: (row[1], row[2]) for row in conn.execute(FLYING, {"ids": ids})}
    reviewing = (row.get("pr") for row in rows if row["state"] == State.REVIEW)
    pending = dict(conn.execute(PENDING, {"prs": _ids(reviewing)}).fetchall())
    after = _ids(value for row in rows for value in row.get("after") or [])
    undone = {row[0] for row in conn.execute(UNDONE, {"ids": after})}
    seats = {
        row["name"]: dict(row)
        for row in conn.execute(SEATS, {"names": _ids(row.get("seat") for row in rows)})
    }
    for row in rows:
        facts = {
            "since": row.get("since") or since.get(row["id"]),
            "flying": flying.get(row["id"]),
            "pending": pending.get(row.get("pr")),
            "undone": [value for value in row.get("after") or [] if value in undone],
            "seat": seats.get(row.get("seat")),
        }
        row.update(derive(row, facts) or {"waiting_on": None, "waiting_since": None, "waiting_why": None})
    return rows


def stranded_prs(conn: sqlite3.Connection, limit: int = -1) -> list[dict[str, Any]]:
    """STRANDED_PRS as wait rows, Prime's, keyed by the PR: the oldest first, at most `limit` (-1: all)."""
    return [
        {
            "id": found["subject_key"],
            "task": found["title"],
            "state": None,
            "seat": None,
            "mode": None,
            "pr": found["subject_key"],
            "waiting_on": Owner.PRIME,
            "waiting_since": found["since"],
            "waiting_why": f"open PR, its items closed ({found['items']}): merge or close it",
        }
        for found in conn.execute(STRANDED_PRS, {"limit": limit})
    ]


def longest(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """The board's WAITING: one group per owner with any waits, `{owner, items}`, each group's items
    the longest wait first, and the groups ordered by their longest wait (ties by ORDER)."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if row.get("waiting_on"):
            groups.setdefault(row["waiting_on"], []).append(row)
    for members in groups.values():
        members.sort(key=lambda row: (row["waiting_since"] or "", row["id"]))
    order = sorted(
        groups, key=lambda owner: (groups[owner][0]["waiting_since"] or "", ORDER.index(Owner(owner)))
    )
    return [{"owner": owner, "items": groups[owner]} for owner in order]
