"""Auto-merge: the Desk merges a seat's small, clean PR itself, so only the rest wake Prime.

Behind the `automerge` mark (`ashigaru mark automerge --set on`; any other value, or none, is off). A PR is
due once it is the `pr` of an open auto item a seat holds, not blocked, open and out of draft, with no
second-seat review still open and, for an item triaged `gatehouse+ai`, its own second-seat review
(reviews.py) done, and every check the Desk holds on its head has passed (dispatch.GREENED). It is
then read back from the forge, and merged, squashed and pinned to that head, only when all of these
hold (`refusal`):

- the Desk merges as an App, with a merge token minted for that merge alone: never on a plain token;
- every check the PR's base branch requires has passed (ci.gate's rule, read from the forge);
- Gatehouse has no open findings: its own triage check succeeded on the head;
- nobody flagged it: no FLAGS label, and no reviewer's latest review requests changes;
- the author is trusted: the forge says the PR's author may write to the repo;
- it is under MAX_LINES changed lines (added plus removed, a file with no lines counting one) and
  carries no file the forge shows no diff for, a binary one.

The item is read again just before the merge, so one blocked meanwhile is left too. Otherwise it is
left for Prime, whom a green PR already wakes (dispatch.GREENED). Each outcome is recorded on the
item as `extra.automerge` {sha, at, merged, why}, so Prime reads why one was left, and a merge once
recorded is never written over; a head is judged again only once another check lands on it, so a
Gatehouse finding answered later still merges. The merge itself is the forge adapter's
(forges.Merging), with the permission its adapter names. A webhook delivery wakes the merger (`kick`),
a writeback.Finisher over `run`, once it has committed; each sweep run is the retry.
"""

import logging
import sqlite3
from collections.abc import Callable, Mapping
from typing import Any

from . import ci, store, writeback
from .forges import Forge, Merging, Pull, Token
from .model import ReviewTier, Verdict

LOG = logging.getLogger(__name__)
MARK = "automerge"
"""The switch: `on` lets the Desk merge; anything else, or no mark, leaves every PR to Prime."""
MAX_LINES = 150
FLAGS = frozenset({"needs-human"})
PASSED = frozenset({Verdict.SUCCESS, Verdict.SKIPPED, Verdict.NEUTRAL})
ACTOR = "desk"
SOURCE = "automerge"
NOT_GREEN = ", ".join(f"'{verdict}'" for verdict in sorted(ci.NOT_GREEN))
LINKED = "r.filed_under = i.id AND json_extract(r.extra, '$.second_seat.pr') = i.pr"
"""A review item the Desk filed as this item's second seat on this PR (reviews.py)."""
DUE = f"""
    SELECT i.id, i.pr, lower(s.head_sha) AS sha FROM (SELECT * FROM items WHERE {store.OPEN}) i
    JOIN subjects s ON s.subject_key = i.pr
    JOIN ci_checks c ON c.repo = lower(substr(i.pr, 1, instr(i.pr, '#') - 1)) AND c.sha = lower(s.head_sha)
    WHERE i.mode = 'auto' AND i.seat IS NOT NULL AND i.state != 'blocked' AND i.pr LIKE '%#%'
      AND s.state = 'open' AND coalesce(s.draft, 0) = 0
      AND NOT EXISTS (SELECT 1 FROM items r WHERE {LINKED} AND r.state NOT IN ('done', 'wontdo', 'abandoned'))
      AND (json_extract(i.extra, '$.triage.review') IS NOT '{ReviewTier.GATEHOUSE_AI.value}'
           OR EXISTS (SELECT 1 FROM items r WHERE {LINKED} AND r.state = 'done'))
    GROUP BY i.id
    HAVING sum(c.verdict IN ({NOT_GREEN})) = 0 AND (
        json_extract(i.extra, '$.automerge.sha') IS NOT lower(s.head_sha)
        OR json_extract(i.extra, '$.automerge.at') < max(c.received_at))
    ORDER BY i.id
"""
"""Open auto items a seat holds, not blocked, whose open PR has no second-seat review still open and,
when triaged gatehouse+ai, one done (wontdo or abandoned is not done), and whose head passes every
check the Desk holds, not yet judged on that head, or judged before its latest check landed."""


def enabled(conn: sqlite3.Connection) -> bool:
    """The switch: True only while the `automerge` mark's value is exactly `on`."""
    mark = store.get_mark(conn, MARK)
    return mark is not None and mark["value"] == "on"


def refusal(pull: Pull, sha: str, required: Mapping[str, Verdict] | None, writes: bool) -> str | None:
    """Why the PR is left for Prime, or None when the Desk may merge it. `required` is each check the
    base branch requires and its verdict, None when the forge could not say."""
    failing = sorted(name for name, verdict in (required or {}).items() if verdict not in PASSED)
    flagged = sorted(FLAGS & pull.labels)
    reasons = (
        (not pull.open or pull.draft, "not open, or a draft"),
        (pull.head_sha != sha, "its head moved"),
        (pull.changed >= MAX_LINES, f"{pull.changed} changed lines, not under {MAX_LINES}"),
        (bool(pull.unread), f"files with no diff to read (binary?): {', '.join(pull.unread)}"),
        (required is None, "the required checks could not be read"),
        (bool(failing), f"required checks not green: {', '.join(failing)}"),
        (pull.gatehouse != Verdict.SUCCESS, "Gatehouse has open findings or has not reported"),
        (bool(flagged), f"flagged {', '.join(flagged)}"),
        (bool(pull.changes_requested), f"changes requested by {', '.join(sorted(pull.changes_requested))}"),
        (not writes, f"its author {pull.author} is not a trusted seat"),
    )
    return next((why for refused, why in reasons if refused), None)


PLAIN = "the Desk holds no App to mint a merge token with"


def _judge(forge: Merging, token: Token, repo: str, number: int, sha: str) -> str | None:
    """Why the due PR is left for Prime, or None to merge it. OSError and ValueError from reading it
    propagate."""
    if not forge.can_merge(token):
        return PLAIN
    pull = forge.pull(repo, number, token)
    try:
        _, required = forge.required(repo, sha, pull.base, token)
    except (OSError, ValueError) as error:
        LOG.warning("required checks of %s#%s unread: %s", repo, number, writeback.failed(error))
        required = None
    writes = pull.open and forge.may_write(repo, pull.author, token)
    return refusal(pull, sha, required, writes)


def _held(conn: sqlite3.Connection, item_id: str, pr: str) -> bool:
    """The item still holds the PR as DUE wants it: open, auto, a seat's, not blocked."""
    found = store.get_item(conn, item_id)
    return (
        found is not None
        and store.is_open(found)
        and (found["mode"], found["pr"]) == ("auto", pr)
        and found["seat"] is not None
        and found["state"] != "blocked"
    )


def run(conn: sqlite3.Connection, forge: Forge, token: Token) -> tuple[list[str], list[str]]:
    """Judge each due PR of this forge, merging those `refusal` passes. Returns (the ids whose PR it
    merged, what failed). Nothing while the mark is off, or for a forge that cannot merge."""
    if not isinstance(forge, Merging) or not enabled(conn):
        return [], []
    merged, errors = [], []
    for row in conn.execute(DUE).fetchall():
        where = forge.locate(row["pr"])
        if where is None:
            continue
        repo, number = where
        try:
            why = _judge(forge, token, repo, number, row["sha"])
            if why is None and not _held(conn, row["id"], row["pr"]):
                why = "its item was blocked or let go meanwhile"
            if why is None and not forge.merge(repo, number, row["sha"], token):
                why = "the forge would not merge it"
        except (OSError, ValueError) as error:
            errors.append(f"automerge {row['pr']}: {writeback.failed(error)}")
            LOG.warning("could not auto-merge %s %s: %s", row["pr"], row["id"], errors[-1])
            continue
        _record(conn, row["id"], {"sha": row["sha"], "at": store.now(), "merged": why is None, "why": why})
        if why is None:
            merged.append(row["id"])
    return merged, errors


def _record(conn: sqlite3.Connection, item_id: str, outcome: dict[str, Any]) -> None:
    """Keep the outcome on the item, unless a merge is recorded there: the sweep and the merger may
    both judge one PR, and the one the forge refused after the other merged must not undo it."""
    with store.transaction(conn):
        found = store.get_item(conn, item_id)
        if found is not None and (found["extra"].get(MARK) or {}).get("merged") is not True:
            store.update_item(conn, item_id, {"extra": {**found["extra"], MARK: outcome}}, ACTOR, SOURCE)


KICKS: list[Callable[[], None]] = []
"""The running Desk's merger, a writeback.Finisher over `run`, while it runs: what `kick` wakes."""


def kick() -> None:
    """Wake the merger: a delivery may have turned a PR's head green."""
    writeback.kick(KICKS)
