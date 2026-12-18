"""The forge's own state of each subject, and what the Desk does with it on its own.

A webhook delivery records its subject here (open, closed or merged; head,
draft, review, title, labels) in the same transaction as intake, then settles
every item whose subject_key or pr names it, or that owns it by the link table (`item_subjects`), where
a linked subject counts as a `pr` does. A merged change never goes back to
open or closed, and an older delivery (by the forge's `updated_at`) never
overwrites a newer one.
A subject intake did not queue because a seat may have opened it carries `unlinked_at`
(intake.unlinked lists those no item names); recording never touches it.

Settling never touches what a person holds. A seat's item whose subject or PR merged is marked
`landed_at` and waits for its wrap, unless its own `pr` is still open (a2468) or it is blocked: a move
to blocked clears the mark (store._unlanded), and settling never puts it back (a2580). A blocked item
nobody holds is not settled either: settling never closes a blocked item (a2581). So does one triage
holds for Scott, by its verdict or because the stop rule took it back: the hold is his, merged or not.
Nor does it close Prime's (LANDS, a2451): a seatless item whose `pr` or linked PR (a release PR among
them) merged, or a lane-prime item whose subject merged, is only marked landed, for Prime to close once
its done_when is met. A seatless item nobody has started (auto, or manual still queued or proposed) is
otherwise closed: done when its own subject merged (or, for an issue, closed), wontdo when its PR closed
unmerged.
One settling closed (by the event history, not by `verified_by`, which others
may write) is queued again when its own subject reopens and nothing else it
names is closed or merged. A manual item Scott has started is his and is only
ever marked landed. A PR named in `pr` only lands or closes an item on merge; a
PR closed unmerged says nothing about the story it carried, except that it is re-cut: while another
PR the open item owns is open, the newest of them becomes its `pr`, whichever of the closing and the
replacement arrives first.

An item closes only once its children and its releases have (store.unshipped). Settling that would
close one too early marks it `source_closed_at` instead: it stays open, under NEEDS YOU, and settles
once the last child closes and every release it opened has merged (or `outcomes.close_finished`
closes it first); its own subject opening again, with nothing else it names closed or merged, clears
the mark. An item shipped in a merged release is sealed (store.sealed): its subject reopening never
queues it again, and marks it `reopened_shipped` for NEEDS YOU instead. Settling a subject first
ends the release lease its PR carries (releases.settle), so the release PR that ships an item
closes it in the same pass.
"""

import json
import sqlite3
from typing import Any

from . import releases, store, waits
from .forges import IntakeItem
from .model import Kind, Lane, Mode, State, SubjectState

ACTOR = "desk"
SOURCE = "subject"

UPSERT = """
    INSERT INTO subjects (
        subject_key, repo, kind, state, head_sha, draft, review, title, author, labels, source,
        source_updated_at, seen_at
    ) VALUES (
        :subject_key, :repo, :kind, :state, :head_sha, :draft, :review, :title, :author, :labels, :source,
        :source_updated_at, :seen_at
    )
    ON CONFLICT (subject_key) DO UPDATE SET
        repo = excluded.repo, kind = excluded.kind, state = excluded.state, head_sha = excluded.head_sha,
        draft = excluded.draft, review = excluded.review, title = excluded.title, author = excluded.author,
        labels = excluded.labels, source = excluded.source, source_updated_at = excluded.source_updated_at,
        seen_at = excluded.seen_at
"""

OPEN = "coalesce(i.wrap, '') != 'cleared' AND i.state NOT IN ('done', 'wontdo', 'abandoned')"
HOLD = "i.state = 'triage' AND json_extract(i.extra, '$.triage.awaiting') IS 'held'"
"""Triage holds the item for Scott: its verdict held it (triage._routed), or the stop rule took it
back from its seat (dispatch.halt)."""
PARKED = (
    "i.seat IS NULL AND (i.mode = 'auto' OR i.state IN ('proposed', 'triage', 'queued'))"
    f" AND i.state != 'blocked' AND NOT ({HOLD})"
)
"""Nobody holds the item: settling closes it, as nobody would. A manual one waiting for Scott counts;
one he has started (assigned, working, blocked, review) is his, and is only marked landed. One in
triage is nobody's yet, so it settles too, unless triage holds it for Scott (HOLD): that one is his
call too, its merge or not, and is only marked landed. A blocked one, auto or not, waits on someone
and is never PARKED, so settling neither closes nor lands it (a2581)."""
LANDS = "s.state = 'merged' AND (i.lane IS 'prime' OR s.subject_key IS NOT i.subject_key)"
"""Prime's to close, never settling's (a2451): a merged PR the item names (its `pr`, or a linked one: a
release PR too) rather than is, or any merge of a lane-prime item's. A done_when may have steps left
after a merge, so the item is only marked landed, as a seat's is."""
IN_FLIGHT = "EXISTS (SELECT 1 FROM subjects p WHERE p.subject_key = i.pr AND p.state = 'open')"
"""The item's own `pr` is open: its work is still under way, so no other merged subject it names (an
earlier PR it re-cut, a release PR) lands it (a2468)."""
UNHELD = (State.PROPOSED, State.TRIAGE, State.QUEUED)
CLOSED_HERE = """(
    SELECT e.actor || ' ' || e.source FROM events e
    WHERE e.item_id = i.id AND json_type(e.patch, '$.state') IS NOT NULL
    ORDER BY e.seq DESC LIMIT 1
) = :actor || ' ' || :source"""
"""The item's state was last set by settling, not by anyone who can also write `verified_by`."""
NOTHING_ELSE = """NOT EXISTS (
    SELECT 1 FROM subjects o WHERE o.state != 'open' AND (
        o.subject_key IN (i.subject_key, i.pr)
        OR o.subject_key IN (SELECT l.subject_key FROM item_subjects l WHERE l.item_id = i.id)
    )
)"""
"""Nothing the item names (its subject, its `pr`, a linked subject) is closed or merged."""
HELD = f"""(EXISTS (
    SELECT 1 FROM items c
    WHERE c.parent = i.id AND coalesce(c.wrap, '') != 'cleared'
      AND c.state NOT IN ('done', 'wontdo', 'abandoned')
) OR {store.release_pending("i")})"""
"""Nobody closes the item yet: a child is open, or a release it opened has not merged (store.unshipped)."""
DUE = f"""
    SELECT i.*, s.subject_key AS due_subject, s.kind AS due_kind, s.state AS due_state,
           s.head_sha AS due_head, {HELD} AS due_held
    FROM subjects s JOIN items i ON s.subject_key IN (i.subject_key, i.pr)
        OR i.id = (SELECT l.item_id FROM item_subjects l WHERE l.subject_key = s.subject_key)
    WHERE (:key IS NULL OR s.subject_key = :key)
      AND (
          {OPEN} AND s.state = 'merged' AND (NOT ({PARKED}) OR {LANDS}) AND i.landed_at IS NULL
              AND i.state != 'blocked' AND NOT {IN_FLIGHT}
          OR {OPEN} AND {PARKED} AND NOT ({LANDS})
              AND (s.state = 'merged' OR s.state = 'closed' AND s.subject_key = i.subject_key)
              AND NOT (i.source_closed_at IS NOT NULL AND {HELD})
          OR {OPEN} AND i.source_closed_at IS NOT NULL
              AND s.state = 'open' AND s.subject_key = i.subject_key AND {NOTHING_ELSE}
          OR i.state IN ('done', 'wontdo') AND coalesce(i.wrap, '') != 'cleared'
              AND s.state = 'open' AND s.subject_key = i.subject_key AND {CLOSED_HERE} AND {NOTHING_ELSE}
              AND NOT {store.sealed("i")}
      )
    ORDER BY i.id, s.state = 'merged' DESC, s.subject_key
"""
"""Exactly the items a subject's state moves, so a read that finds none writes nothing: a seat's,
Scott's or Prime's (LANDS) open item whose subject or PR merged and is not yet marked landed, while its
own `pr` is not open (IN_FLIGHT) and it is not blocked (a2580); any
other PARKED item whose subject or PR merged, or whose own subject closed, unless it is already marked
closed at the source and still HELD; a parent so marked whose own subject is open again; and one settling
closed whose own subject is open again; the last two while nothing else it names is closed or
merged. An item with two subjects due comes once per subject, its merged one first, and settles by
that one."""
REOPENED_SHIPPED = f"""
    SELECT i.id, i.extra FROM items i
    WHERE i.subject_key = :key AND i.state IN ('done', 'wontdo', 'abandoned') AND {store.sealed("i")}
"""
"""Closed items, shipped in a merged release, whose own subject this is: a reopen leaves them sealed."""
RECUT = f"""
    SELECT id, replacement FROM (
        SELECT i.id, (
            SELECT l.subject_key FROM item_subjects l JOIN subjects o ON o.subject_key = l.subject_key
            WHERE l.item_id = i.id AND l.subject_key != i.pr AND o.kind = 'story' AND o.state = 'open'
            ORDER BY l.linked_at DESC, l.rowid DESC LIMIT 1
        ) AS replacement
        FROM items i JOIN subjects p ON p.subject_key = i.pr
        WHERE {OPEN} AND p.state = 'closed' AND (
            :key IS NULL OR i.pr = :key
            OR i.id = (SELECT l.item_id FROM item_subjects l WHERE l.subject_key = :key)
        )
    )
    WHERE replacement IS NOT NULL
    ORDER BY id
"""
"""The open items whose `pr` closed unmerged while another PR they own is open, with the newest such PR
linked: a re-cut, whose replacement becomes the `pr`. For one subject, the items whose `pr` it is or
that own it: its closing, or the replacement's arrival, in either order."""


def get(conn: sqlite3.Connection, key: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM subjects WHERE subject_key = ?", (key,)).fetchone()
    if row is None:
        return None
    found = dict(row)
    found["labels"] = json.loads(found["labels"])
    found["draft"] = None if found["draft"] is None else bool(found["draft"])
    return found


def dismiss(conn: sqlite3.Connection, key: str, reason: str, by: str) -> dict[str, Any]:
    """Drop a stray open PR from the stranded list for good (waits.STRANDED_PRS). KeyError when the Desk
    has no such subject; Conflict (`held`) while an open item holds it, since that item shows it."""
    with store.transaction(conn):
        if get(conn, key) is None:
            raise KeyError(key)
        if (held := conn.execute(waits.HELD, {"key": key}).fetchone()[0]) is not None:
            raise store.Conflict(f"{key} is held by {held}: close or move that item instead", "held")
        at = store.now()
        conn.execute(
            "INSERT OR REPLACE INTO dismissed (subject_key, reason, by, at) VALUES (?, ?, ?, ?)",
            (key, reason, by, at),
        )
    return {"subject_key": key, "reason": reason, "by": by, "at": at}


def forget(conn: sqlite3.Connection, key: str) -> None:
    """The forge no longer has the subject (a 404): drop its row, and a dismissal of it, so the board
    and the stranded list stop showing it."""
    conn.execute("DELETE FROM subjects WHERE subject_key = ?", (key,))
    conn.execute("DELETE FROM dismissed WHERE subject_key = ?", (key,))


def record(conn: sqlite3.Connection, item: IntakeItem, source: str) -> bool:
    """Store what a delivery says of its subject; the caller holds the transaction. False when the
    stored row is newer by the forge's clock, so nothing changed."""
    known = get(conn, item.subject_key) or {}
    stored_at = known.get("source_updated_at")
    if item.updated_at and stored_at and item.updated_at < stored_at:
        return False
    if item.merged or known.get("state") == SubjectState.MERGED:
        state = SubjectState.MERGED
    else:
        state = SubjectState.CLOSED if item.closed else SubjectState.OPEN
    draft = item.draft if item.draft is not None else known.get("draft")
    reopened = known.get("state") == SubjectState.CLOSED and state == SubjectState.OPEN
    conn.execute(
        UPSERT,
        {
            "subject_key": item.subject_key,
            "repo": item.repo,
            "kind": item.kind,
            "state": state,
            "head_sha": item.head or known.get("head_sha"),
            "draft": None if draft is None else int(draft),
            "review": item.review or known.get("review"),
            "title": item.title,
            "author": item.author,
            "labels": json.dumps(list(item.labels)),
            "source": source,
            "source_updated_at": item.updated_at or stored_at,
            "seen_at": store.now(),
        },
    )
    if reopened:
        _reopened_shipped(conn, item.subject_key)
    return True


def _reopened_shipped(conn: sqlite3.Connection, key: str) -> None:
    """Mark each sealed item whose own subject reopened at the source, with the release it shipped in,
    for NEEDS YOU (`reopened-shipped`) while the subject stays open; it is never queued again."""
    for row in conn.execute(REOPENED_SHIPPED, {"key": key}).fetchall():
        mark = {"at": store.now(), "release": store.release_of(conn, row["id"])}
        extra = {**json.loads(row["extra"]), "reopened_shipped": mark}
        store.update_item(conn, row["id"], {"extra": extra}, ACTOR, SOURCE)


def transition(due: dict[str, Any]) -> dict[str, Any]:
    """The patch a DUE row makes to its item: see the module's rules."""
    if due["state"] in (State.DONE, State.WONTDO):
        return {"state": State.QUEUED, "result": None, "verified_by": None, "closed_at": None}
    if due["due_state"] == SubjectState.OPEN:
        return {"source_closed_at": None}
    started = due["mode"] != Mode.AUTO and due["state"] not in UNHELD  # Scott's, under way
    if due["seat"] is not None or started or _held(due) or _lands(due):
        return {"landed_at": store.now()}
    if due["due_state"] == SubjectState.MERGED:
        state, why = State.DONE, f"merged at {(due['due_head'] or '')[:12]}".strip()
    elif due["due_kind"] == Kind.OUTCOME:
        state, why = State.DONE, "closed at the source"
    else:
        state, why = State.WONTDO, "closed unmerged at the source"
    if due["due_held"]:
        return {"source_closed_at": store.now()}
    return {"state": state, "result": due["result"] or why, "verified_by": ACTOR}


def _lands(due: dict[str, Any]) -> bool:
    """LANDS, of a decoded DUE row."""
    merged = due["due_state"] == SubjectState.MERGED
    return merged and (due["lane"] == Lane.PRIME or due["due_subject"] != due["subject_key"])


def _held(item: dict[str, Any]) -> bool:
    """HOLD, of a decoded item."""
    return item["state"] == State.TRIAGE and (item["extra"].get("triage") or {}).get("awaiting") == "held"


def recut(conn: sqlite3.Connection, key: str | None = None) -> list[str]:
    """Move each re-cut item's `pr` to its replacement (RECUT), for one subject or all; the caller holds
    the transaction. Returns the ids that moved."""
    rows = conn.execute(RECUT, {"key": key}).fetchall()
    for row in rows:
        store.update_item(conn, row["id"], {"pr": row["replacement"]}, ACTOR, SOURCE)
    return [row["id"] for row in rows]


def settle(conn: sqlite3.Connection, key: str | None = None) -> list[str]:
    """End the release leases the subjects end (releases.settle), move each re-cut item's `pr`
    (`recut`), then apply each due transition, for one subject or all, once per item; the caller holds
    the transaction. Returns the ids the transitions changed."""
    releases.settle(conn, key)
    recut(conn, key)
    moved: dict[str, None] = {}
    for row in conn.execute(DUE, {"key": key, "actor": ACTOR, "source": SOURCE}).fetchall():
        if row["id"] not in moved:
            store.update_item(conn, row["id"], transition(store.decode(row)), ACTOR, SOURCE)
            moved[row["id"]] = None
    return list(moved)


def hygiene(conn: sqlite3.Connection) -> list[str]:
    """Settle every subject, from a read, as `expire_proposed` does: one lookup, then a transaction
    only when something is due. It catches a transition a webhook could not make (a rule added later,
    or an item linked to its PR after the merge), and moves a re-cut item's `pr` the same way."""
    due = conn.execute(DUE, {"key": None, "actor": ACTOR, "source": SOURCE}).fetchone()
    if due is None and conn.execute(RECUT, {"key": None}).fetchone() is None and not releases.lease_due(conn):
        return []
    with store.transaction(conn):
        return settle(conn)
