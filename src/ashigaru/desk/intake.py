"""Intake: a normalized IntakeItem from any adapter, upserted into the queue on its subject_key.

A new subject becomes an item in triage, which nothing assigns or claims until triage moves it to
queued (ready), whose task names the subject and never
quotes it: the source's title is data under `extra`, not a brief a seat is told
to follow. An item is claimable (mode auto) only when its author may write to
the repo, with the lane hint as its lane, or once a maintainer approves it: an
event that adds a lane (the adapter says which) from a sender who may write.
Anything else, including an edit, reopen or comment by a writer, leaves it
held, no lane and mode manual, for Josui to assign; who approved, when, and the
head it was approved at are recorded under `extra`. While held, the author is
asked about again, so a check that failed is retried. An approval is withdrawn
(held again) when a writer removes the approved lane, or when anyone who may not
write moves the head it was approved at; a writer moving it moves the approval.
Approval, retry and withdrawal change lane and mode only while the item is
queued and seatless and nobody but intake has set them: a hold Josui chose
wins. Otherwise later deliveries never touch what Josui owns (task, lane, mode,
state, seat): they refresh the ref, and the source's title, labels and open or
closed state under `extra`. A subject first seen closed is not queued, nor is a bot's that is not one of
the trusted authors (Dependabot's and Renovate's PRs are their own to land), nor is one of the record issues
the sweep keeps (RECORDS): the inbox and the red issue carry strangers' text, and their author, the
app's bot, would make them trusted and claimable. One queued before that is held on its next delivery,
for good: nothing it carries can trust it again. Nor is a subject the forge says nobody invited (an
issue without the `desk` label), whoever opened or touched it: issues reach the Desk only when Scott,
or Josui on his word, labels them, or when Josui creates the item for one a seat filed. Adding the
label later queues it on that delivery; removing it changes nothing about an item that exists. A
stranger's PR is queued as before, label or not.

A release PR (a trusted bot's, the app's own, on the head branch `ashigaru/release-<version>`, which may
name the lease's item as sdlc's title and trailer do) for the version of its repo's lease in flight, which
has claimed no PR yet, is not queued either:
it is linked to the lease's item, never as its `pr`, and recorded as the lease's PR (releases.claim), so
its merge ends the lease as released and the item closes. A later delivery of it changes nothing.

A subject an item already owns (the link table, `item_subjects`, else a `pr` a 6.1 Desk wrote) is never
queued again. A subject whose author the Desk trusts (a writer, or a trusted author such as the app's
bot) belongs to the first open item it names (`link`), in any repo, whether or not that item has a PR
already, else to the first closed one it names (a follow-up to finished work): by a body line
`Ashigaru-Item: aN`, else its head branch `fix/aN-...` (any one type prefix, or none, and `/` or `-`),
else `(aN)` in its title or body. The link is written, and a PR becomes an open item's `pr` when it has
none (a closed item's never: it is linked, not reopened); either way the item's history gains an event
naming the subject (`pr`, else `linked`). A stranger's subject links nothing, nor does an id no item
has. Linking runs on every delivery, not just the
first: a subject with an item of its own that a later edit makes name another (`relink`) is linked
there, and its own item, if intake made it and nobody has touched it since, is folded in: closed
abandoned, its note naming the item, in one event with what the delivery refreshed. A subject already
linked elsewhere stays where it is. A writer's PR that names nothing is not queued
either: the session that wrote it owns it, and an item to review it would be a second seat on
it (Scott's rule: CI is the merge gate). It is recorded unlinked, and Josui links it (`unlinked`
lists them, until an item names one). An issue still queues, and so does a trusted bot's PR (the
app's own fixes and releases), which is work for a seat to land. The same rules serve a webhook and
the sweep's search. A delivery older than the last one seen by the forge's `updated_at` leaves the
source's title, labels, state and ref as they were.
"""

import dataclasses
import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from . import releases, store, subjects
from .forges import IntakeItem
from .model import BOTS, CLOSED, Kind, Lane, Mode, State, Wrap

ACTOR = "intake"
SOURCE = "webhook"
RECORDS = frozenset({"ashigaru-inbox", "ashigaru-releases", "ashigaru-red", "ashigaru-observe"})
"""The labels of the issues the sweep keeps as records (scripts/common.py), which are never work."""
TRAILER = re.compile(r"^Ashigaru-Item:[ \t]*(a\d+)[ \t]*$", re.IGNORECASE | re.MULTILINE)
BRANCH = re.compile(r"^(?:[a-z]+/)?(a\d+)[/-]", re.IGNORECASE)
"""A head branch naming an item: `aN-...` or `aN/...`, after one type prefix (`fix/aN-...`) or none."""
RELEASE_BRANCH = re.compile(r"^ashigaru/release-v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)$")
"""The head branch of the release PR the app's bot opens: `ashigaru/release-1.2.3`."""
PARENTHESIZED = re.compile(r"\((a\d+)\)", re.IGNORECASE)
MARK_UNLINKED = "UPDATE subjects SET unlinked_at = coalesce(unlinked_at, :at) WHERE subject_key = :key"
UNLINKED = """
    SELECT s.subject_key, s.repo, s.title, s.author, s.unlinked_at AS since FROM subjects s
    WHERE s.state = 'open' AND s.unlinked_at IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM items i WHERE s.subject_key IN (i.subject_key, i.pr)
    ) AND NOT EXISTS (SELECT 1 FROM item_subjects l WHERE l.subject_key = s.subject_key)
    ORDER BY s.unlinked_at, s.subject_key
    LIMIT :limit
"""
"""Open PRs a writer opened that no item names: NEEDS YOU's to link."""
MERGED_AT = "coalesce(s.source_updated_at, s.seen_at)"
UNLINKED_WORK = f"""
    SELECT s.subject_key, s.repo, s.title, s.author, {MERGED_AT} AS since FROM subjects s
    WHERE s.kind = 'story' AND s.state = 'merged' AND {MERGED_AT} >= :since
      AND s.subject_key NOT IN (SELECT subject_key FROM dismissed)
      AND coalesce(s.author, '') NOT IN (SELECT value FROM json_each(:bots))
      AND (
          s.unlinked_at IS NOT NULL
          OR EXISTS (SELECT 1 FROM item_subjects l WHERE l.subject_key = s.subject_key)
          OR EXISTS (SELECT 1 FROM items i WHERE i.pr = s.subject_key)
          OR s.author LIKE '%[bot]' AND EXISTS (
              SELECT 1 FROM items i
              WHERE i.subject_key = s.subject_key AND json_extract(i.extra, '$.trusted') = 1
          )
      )
      AND NOT EXISTS (
          SELECT 1 FROM items i
          WHERE (i.pr = s.subject_key OR i.id IN (
              SELECT l.item_id FROM item_subjects l WHERE l.subject_key = s.subject_key
          )) AND (
              i.closed_at IS NULL OR i.closed_at >= {MERGED_AT}
              OR coalesce(i.subject_key, '') != s.subject_key
          )
      )
    ORDER BY since, s.subject_key
    LIMIT :limit
"""
"""Work Prime shipped with no open item on the board (a2451): a PR merged in the last UNLINKED_WORK_FOR
that a writer opened naming no item, or whose own item (a stranger's, a bot's) closed before it
merged, or the app's own (a release, a fix) that named none, less those dropped by hand (`dismissed`).
A PR linked to an item it named is that item's work, open or closed (a2515): sdlc's release PR names
an item the Desk closed when the item's own PR landed. A dependency bot's is nobody's (BOTS). The
forge's last change to a merged PR stands for its merge."""
STAMP = "%Y-%m-%dT%H:%M:%SZ"
UNLINKED_WORK_FOR = timedelta(days=2)
"""How long a merged PR that named no open item stays under NEEDS PRIME: a day there, then a day under
NEEDS YOU once it escalates (dispatch.ESCALATE_AFTER)."""
TOUCHED = """
    SELECT 1 FROM events WHERE item_id = :id AND actor NOT IN (:intake, 'desk') LIMIT 1
"""
"""Anyone but intake, or the Desk settling it, has written the item."""
FOLDABLE = frozenset({State.TRIAGE, State.QUEUED})
"""The states an untouched intake item waits in, which a fold may close."""


def held(existing: dict[str, Any]) -> bool:
    """An intake item still waiting for a maintainer's approval."""
    return existing["extra"].get("trusted") is False


def trusted(existing: dict[str, Any]) -> bool:
    """An intake item that is claimable on its own merits: its author writes, or an approval stands."""
    return existing["extra"].get("trusted") is True


def withdrawn(existing: dict[str, Any]) -> bool:
    """An intake item whose trust was withdrawn: only a maintainer's approval restores it."""
    return "held_for" in existing["extra"]


def was_approved(existing: dict[str, Any]) -> bool:
    """An intake item a maintainer has approved, whether or not the approval still stands."""
    return "approved_by" in existing["extra"]


def lane(hint: str | None) -> str | None:
    """The hint when it names one of the Desk's lanes, else None: a source cannot invent a lane."""
    return hint if hint in {known.value for known in Lane} else None


def task_for(item: IntakeItem) -> str:
    """The item's task: what to do with the subject, in the Desk's words, never the source's."""
    verb = "Triage" if item.kind == Kind.OUTCOME else "Review"
    return f"{verb} {item.subject_key} (from {item.source}; read it at the ref)"


def _seen(item: IntakeItem) -> dict[str, Any]:
    return {
        "source": item.source,
        "title": item.title,
        "labels": list(item.labels),
        "source_state": "closed" if item.closed else "open",
        **({"source_updated_at": item.updated_at} if item.updated_at else {}),
    }


def _older(existing: dict[str, Any], item: IntakeItem) -> bool:
    """The delivery is older, by the forge's clock, than the last one the item took."""
    stored = existing["extra"].get("source_updated_at")
    return bool(item.updated_at and stored and item.updated_at < stored)


def by_pr(conn: sqlite3.Connection, key: str) -> str | None:
    """The id of the item, open or closed, that owns the subject: by the link table, else by a `pr`
    a 6.1 Desk wrote without one."""
    if (linked := store.linked_item(conn, key)) is not None:
        return linked
    row = conn.execute("SELECT id FROM items WHERE pr = ? ORDER BY created_at, id LIMIT 1", (key,)).fetchone()
    return str(row[0]) if row else None


def names_in(item: IntakeItem) -> list[str]:
    """The item ids a subject names, in the order they count: trailer lines, head branch, then `(aN)`."""
    branch = BRANCH.match(item.head_ref or "")
    found = [
        *TRAILER.findall(item.body),
        *([branch[1]] if branch else []),
        *PARENTHESIZED.findall(f"{item.title}\n{item.body}"),
    ]
    return [name.lower() for name in found]


def repo_of(found: dict[str, Any]) -> str:
    """The item's repo: its column, else the repo part of its subject_key; empty for neither."""
    owner_repo = (found["subject_key"] or "").partition("#")[0]
    return (found["repo"] or (owner_repo if "/" in owner_repo else "")).lower()


def elsewhere(conn: sqlite3.Connection, item: IntakeItem) -> set[str]:
    """The repos, other than the subject's, of the items it names, open or closed: whose write access
    the author needs before a link there counts (`crosses`)."""
    found = (store.get_item(conn, name) for name in names_in(item))
    repos = {repo_of(row) for row in found if row}
    return repos - {"", (item.repo or "").lower()}


def named(conn: sqlite3.Connection, item: IntakeItem) -> str | None:
    """The first item `names_in` that is open, else the first that is closed, when the Desk trusts the
    subject's author (a writer, or a trusted author: `author_writes`, else `links`), and in the
    subject's repo or one the author may write to as well (`crosses`); with a PR or without. A
    stranger's subject names nothing."""
    if not (item.author_writes or item.links):
        return None
    mine = {"", (item.repo or "").lower(), *item.crosses}
    closed = None
    for name in names_in(item):
        found = store.get_item(conn, name)
        if not found or repo_of(found) not in mine:
            continue
        if found["state"] not in CLOSED and found["wrap"] != Wrap.CLEARED:
            return name
        if found["state"] in CLOSED and closed is None:
            closed = name
    return closed


def link(conn: sqlite3.Connection, item: IntakeItem) -> str | None:
    """The id of the item the subject belongs to: the one that owns it already (`by_pr`), else the
    item a trusted author's subject names (`named`)."""
    return by_pr(conn, item.subject_key) or named(conn, item)


def lease_of(conn: sqlite3.Connection, item: IntakeItem) -> dict[str, Any] | None:
    """The lease in flight the subject is the release PR of: a trusted bot's PR (the app's own: a bot
    that is not trusted never gets this far, `_untrusted_bot`) in the lease's repo, on its release
    branch exactly, while the lease has claimed no PR. A person's PR, whatever its title, is not."""
    bot = (item.author or "").endswith("[bot]") and (item.author_writes or item.links)
    if item.kind != Kind.STORY or not item.repo or not bot:
        return None
    lease = releases.in_flight(conn, item.repo)
    found = RELEASE_BRANCH.match(item.head_ref or "")
    return lease if lease and found and found[1] == lease["version"] and lease["pr"] is None else None


def _ship(conn: sqlite3.Connection, lease: dict[str, Any], item: IntakeItem) -> str:
    """Link the release PR to the lease's item, never as its `pr` (the item's own work), and record it as
    the lease's; the item's id."""
    if store.link_subject(conn, item.subject_key, lease["item"], ACTOR):
        store.record_link(conn, lease["item"], item.subject_key, ACTOR, SOURCE)
    releases.claim(conn, lease["id"], item.subject_key)
    return str(lease["item"])


def _attach(conn: sqlite3.Connection, item_id: str, item: IntakeItem) -> None:
    """Link the subject to the item, a new link in the item's history; a PR becomes an open item's `pr`
    when it has none, whose event names it (a closed item is linked, never reopened). A lease's release
    PR (releases.claimed) is linked already and is never an item's `pr`: its later deliveries change
    nothing."""
    if releases.claimed(conn, item.subject_key):
        return
    found = store.get_item(conn, item_id) or {}
    if item.kind == Kind.STORY and not found.get("pr") and found.get("state") not in CLOSED:
        store.update_item(conn, item_id, {"pr": item.subject_key}, ACTOR, SOURCE)
    elif store.link_subject(conn, item.subject_key, item_id, ACTOR):
        store.record_link(conn, item_id, item.subject_key, ACTOR, SOURCE)


def untouched(conn: sqlite3.Connection, existing: dict[str, Any]) -> bool:
    """Intake made the item and nobody else has written it: it waits, seatless, in FOLDABLE."""
    if existing["state"] not in FOLDABLE or existing["seat"] is not None:
        return False
    return conn.execute(TOUCHED, {"id": existing["id"], "intake": ACTOR}).fetchone() is None


def may_fold(conn: sqlite3.Connection, existing: dict[str, Any] | None, item: IntakeItem) -> bool:
    """A delivery for a subject with an untouched item of its own that names an item: whether its
    author is trusted decides a fold, so it is worth asking (`links`)."""
    if existing is None or not names_in(item) or not untouched(conn, existing):
        return False
    return by_pr(conn, item.subject_key) in (None, existing["id"])


def relink(
    conn: sqlite3.Connection, existing: dict[str, Any], item: IntakeItem, patch: dict[str, Any] | None = None
) -> str:
    """The id the subject belongs to after a delivery for a subject with an item of its own: the item a
    trusted author's subject now names (`named`), when its own item is `untouched`, which is
    folded into it (closed abandoned); else its own. A subject another item owns already stays there,
    and a touched item is Josui's to fold. The delivery's `patch` to its own item is written with the
    fold, one event, else alone when it changes something."""
    owner = by_pr(conn, item.subject_key)
    target = named(conn, item) if owner in (None, existing["id"]) else None
    if target is None or target == existing["id"] or not untouched(conn, existing):
        if patch:
            store.update_item(conn, existing["id"], patch, ACTOR, SOURCE)
        return str(existing["id"] if owner in (None, existing["id"]) else owner)
    _attach(conn, target, item)
    folded = {"state": State.ABANDONED, "note": f"folded into {target}: {item.subject_key} names it"}
    store.update_item(conn, existing["id"], {**(patch or {}), **folded}, ACTOR, SOURCE)
    return target


def unlinked(conn: sqlite3.Connection, limit: int = -1) -> list[dict[str, Any]]:
    """The open PRs a writer opened that no item names, oldest first, at most `limit`
    (-1: all)."""
    return [dict(row) for row in conn.execute(UNLINKED, {"limit": limit})]


def unlinked_work(conn: sqlite3.Connection, limit: int = -1) -> list[dict[str, Any]]:
    """The PRs merged in the last UNLINKED_WORK_FOR, by the Desk's clock, that named no open item
    (UNLINKED_WORK), oldest first, at most `limit` (-1: all)."""
    now = datetime.strptime(store.now(), STAMP).replace(tzinfo=UTC)
    since = (now - UNLINKED_WORK_FOR).strftime(STAMP)
    found = conn.execute(UNLINKED_WORK, {"since": since, "bots": json.dumps(list(BOTS)), "limit": limit})
    return [dict(row) for row in found]


def _unlinked(item: IntakeItem) -> bool:
    """An open PR by a person who writes that names no item: its writer owns it, so no item reviews
    it. A trusted bot's (the app's own fixes and releases) is work for a seat to land, and queues."""
    person = not (item.author or "").endswith("[bot]")
    return item.kind == Kind.STORY and item.author_writes and person and not item.closed


def _mark_unlinked(conn: sqlite3.Connection, item: IntakeItem) -> None:
    """Record the subject, which the delivery's own record may refuse as older, and flag it."""
    subjects.record(conn, item, SOURCE)
    conn.execute(MARK_UNLINKED, {"at": store.now(), "key": item.subject_key})


def _approval(item: IntakeItem) -> dict[str, Any]:
    return {
        "approved_by": item.sender,
        "approved_at": store.now(),
        "approved_lane": lane(item.approves_lane),
        "approved_head": item.head,
    }


def approve(existing: dict[str, Any], lane: Lane, who: str) -> dict[str, Any]:
    """The patch a maintainer's approval on the Desk makes to a held item, as a lane label at the source
    would (`_trust`): trusted, tied to the head it was held at, in that lane, auto."""
    extra = existing["extra"]
    approval = {"approved_by": who, "approved_at": store.now(), "approved_lane": lane}
    head = {"approved_head": extra["held_head"]} if extra.get("held_head") else {}
    return {"extra": {**extra, "trusted": True, **approval, **head}, "lane": lane, "mode": Mode.AUTO}


def _authored(item: IntakeItem) -> dict[str, Any]:
    """A writer's own subject is tied to its head like an approval, so a push by anyone else holds it."""
    return {"approved_head": item.head} if item.head is not None else {}


def _held(item: IntakeItem) -> dict[str, Any]:
    """A held subject is tied to its head too: the author check is retried only at that head."""
    return {"held_head": item.head} if item.head is not None else {}


def _withdrawal(item: IntakeItem, why: str) -> dict[str, Any]:
    return {"trusted": False, "held_by": item.sender, "held_at": store.now(), "held_for": why}


def _ours(conn: sqlite3.Connection, existing: dict[str, Any]) -> bool:
    """Lane and mode are intake's to set: the item is in triage or queued and seatless, and nobody else
    has set either (Josui's hold, or Josui's lane, wins over a label)."""
    if existing["state"] not in FOLDABLE or existing["seat"] is not None:
        return False
    return not store.steered_by_other(conn, existing["id"], ACTOR)


def _trust(
    conn: sqlite3.Connection, existing: dict[str, Any], item: IntakeItem, extra: dict[str, Any]
) -> dict[str, Any]:
    """Approve, retry or withdraw the existing item's trust in `extra`; the lane and mode that follow."""
    if held(existing) and (item.author_writes or item.approved):
        extra.update(trusted=True, **(_authored(item) if item.author_writes else _approval(item)))
        hint = item.lane_hint if item.author_writes else item.approves_lane
        return {"lane": lane(hint), "mode": Mode.AUTO} if _ours(conn, existing) else {}
    if not trusted(existing):
        if item.pushed_by_writer:
            extra.update(_held(item))
        return {}
    if item.revoked:
        why = "lane removed"
    elif item.head is not None and item.head != extra.get("approved_head") and not item.pushed_by_writer:
        why = "head moved"
    else:
        if item.head is not None:
            extra["approved_head"] = item.head
        return {}
    extra.update(_withdrawal(item, why))
    return {"lane": None, "mode": Mode.MANUAL} if _ours(conn, existing) else {}


def _unrecord(
    conn: sqlite3.Connection, existing: dict[str, Any], item: IntakeItem, extra: dict[str, Any]
) -> dict[str, Any]:
    """A record issue queued before RECORDS: held as withdrawn, so no author check or label trusts it."""
    if withdrawn(existing) and not trusted(existing):
        return {}
    extra.update(_withdrawal(item, "record issue"))
    return {"lane": None, "mode": Mode.MANUAL} if _ours(conn, existing) else {}


def _unless_moved(conn: sqlite3.Connection, existing: dict[str, Any], item: IntakeItem) -> IntakeItem:
    """The item, stripped of what its judging granted when the row has changed since it was judged."""
    if item.judged_at == store.last_event(conn, existing["id"]):
        return item
    return dataclasses.replace(item, author_writes=False, approved=False, pushed_by_writer=False)


def _untrusted_bot(item: IntakeItem) -> bool:
    """A bot's subject whose author is not trusted: the app's own bot is, by ASHIGARU_FORGE_AUTHORS."""
    return bool(item.author and item.author.endswith("[bot]")) and not item.author_writes


def upsert(conn: sqlite3.Connection, item: IntakeItem) -> str | None:
    """The id of the item the subject maps to, or None when it was closed, a record or not invited on
    first sight.
    The caller holds the transaction; an item is written only when something changed."""
    existing = store.item_by_subject(conn, item.subject_key)
    if existing is None:
        if (lease := lease_of(conn, item)) is not None:
            return _ship(conn, lease, item)
        if (linked := link(conn, item)) is not None:
            _attach(conn, linked, item)
            return linked
        if item.closed or RECORDS & set(item.labels) or not item.invited or _untrusted_bot(item):
            return None
        if _unlinked(item):
            _mark_unlinked(conn, item)
            return None
        return store.insert_item(
            conn,
            {
                "kind": item.kind,
                "state": State.TRIAGE,
                "subject_key": item.subject_key,
                "task": task_for(item),
                "ref": item.ref,
                "repo": item.repo,
                "lane": lane(item.lane_hint)
                if item.author_writes
                else lane(item.approves_lane)
                if item.approved
                else None,
                "mode": Mode.AUTO if item.author_writes or item.approved else Mode.MANUAL,
                "extra": {
                    **_seen(item),
                    "author": item.author,
                    "trusted": item.author_writes or item.approved,
                    **(
                        _authored(item)
                        if item.author_writes
                        else _approval(item)
                        if item.approved
                        else _held(item)
                    ),
                },
            },
            ACTOR,
            SOURCE,
        )
    item = _unless_moved(conn, existing, item)
    patch: dict[str, Any] = {}
    older = _older(existing, item)
    extra = {**existing["extra"], **({} if older else _seen(item))}
    if RECORDS & set(item.labels):
        patch.update(_unrecord(conn, existing, item, extra))
    else:
        patch.update(_trust(conn, existing, item, extra))
    if extra != existing["extra"]:
        patch["extra"] = extra
    if item.ref != existing["ref"] and not older:
        patch["ref"] = item.ref
    return relink(conn, existing, item, patch)
