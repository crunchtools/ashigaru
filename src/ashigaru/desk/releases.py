"""Releases: one in flight per repo (the lease), and the sweep's invariant that every version a repo's
CHANGELOG heads has a git tag.

The lease. A release is one triaged parent and all its children, and carries the parent's id. Taking the
lease (`take`) records the repo, the version and the item; a second lease on a repo in flight is refused
(store.Conflict `release-in-flight`, by the partial UNIQUE index releases_in_flight), as is a release of
an item with an open child (`children-open`). It records the children it ships, the done children in its
repo, shown as the plain text `Includes: aX, aY` (Release.includes); the dispatcher passes the bare
ids `aX, aY` (cuts.py), which sdlc writes into the release PR's body: sdlc takes them as an optional
input and never calls the Desk. A parent whose work spans repos takes one lease per repo, each carrying
its id, and closes done only once every one has merged (store.unshipped).
The release PR the bot opens, on `ashigaru/release-<version>`, may name the
lease's item (sdlc's title and trailer) and is the lease's still:
intake links the bot's own to the lease's item instead of queuing it, and records it as the lease's `pr`
(`claim`), never replacing one claimed already. The lease ends when the release PR merges or closes:
settling a subject (subjects.settle) ends each lease whose `pr` it is, or whose repo it is in, whose
title carries the version and `(aN)`, and which is the item's (linked to it) or a trusted author's,
changed at the source since the lease began (`settle`). An admin ends one by hand (`end`), as merged
when the release merged and the Desk missed it. `take` runs a `Dispatch` once the lease is held,
ending it when the dispatch fails: the Desk's own cut (cuts.py) dispatches through it; a lease taken
through the API dispatches nothing, and its release is run by hand.

The invariant. A release PR merges the CHANGELOG heading `## [1.2.3]`, and sdlc's `write` job tags
the merge `v1.2.3`. When the tag never comes (the job refused with an `::error::` nobody read), the
version is merged but not released. Once every CHECK_EVERY, a sweep run reads each repo the Desk saw
in the last ACTIVE (a subject, or an item's repo) back from the forge: its default branch CHANGELOG.md
and its tags. A version heading above the newest tagged one, with neither `v<version>` nor
`<version>` as a tag, is untagged; a gap below a tagged release is history. Once it has been untagged
for GRACE, so a tag the release job is about to push is not flagged, and no release of it is in flight
(`_held`: its lease is held, or merged less than LANDING ago, its landing run still building), the check
opens Prime's work item for it (`_strand`): auto, in the `prime` lane, size S, keyed
`owner/repo@version` so there is one per version. A later check that finds the tag closes it done
(`tagged`), and one that finds a newer version tagged instead closes it done too (`superseded`): there
is nothing left to finish.

What it found lives in the UNTAGGED mark, `{repo: {version: first seen}}`: a repo the forge could not
read keeps what it had, and a repo no longer active is dropped. The forge is only read, never
written: the fix (tag it, or cut the release again) is Prime's.
"""

import json
import re
import sqlite3
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

from . import store
from .forges import Releases
from .model import Kind, Lane, Mode, State

UNTAGGED = "changelog-untagged"
"""The mark holding the untagged versions, `{repo: {version: first seen}}`."""
CHECKED = "sweep-releases"
"""When a sweep run last checked the repos' releases."""
CHECK_EVERY = timedelta(hours=1)
"""How often a sweep run checks: each check reads every active repo's CHANGELOG and tags."""
GRACE = timedelta(hours=1)
"""How long a version may be untagged before Prime gets an item for it: the release job tags in minutes."""
LANDING = timedelta(hours=3)
"""How long after its lease ends merged a version may stay untagged: the landing run builds and tags it,
which has taken an hour and a half."""
HELD = """
    SELECT 1 FROM releases
    WHERE repo = :repo AND version IN (:version, 'v' || :version)
      AND (ended_at IS NULL OR ended_why = 'merged' AND ended_at > :since)
    LIMIT 1
"""
"""A release of the version in flight: its lease held, or ended merged since `:since`."""
SIZE = 3
"""A stranded version's item is an S: find why the job did not tag, then tag it or cut it again."""
SOURCE = "releases"
"""The events' source, and the item's `extra.source`: what `_settled` closes."""
STRANDED = f"""
    SELECT id, subject_key FROM items
    WHERE json_extract(extra, '$.source') = '{SOURCE}' AND state NOT IN ('done', 'wontdo', 'abandoned')
"""
"""Prime's open items for stranded versions."""
ACTIVE = timedelta(days=30)
"""A repo the Desk saw a subject or an item of in this long is checked."""
REPOS_CHECKED = 100
"""The most repos one check reads, the most recently active first."""
FETCHERS = 4
HEADING = re.compile(r"^## \[v?(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)\]", re.MULTILINE)
"""A released version's heading, as sdlc's release writes it; `[Unreleased]` is not one."""
REPOS = """
    SELECT repo FROM (
        SELECT lower(repo) AS repo, max(seen_at) AS seen FROM subjects
        WHERE repo IS NOT NULL AND seen_at >= :since GROUP BY lower(repo)
        UNION ALL
        SELECT lower(repo), max(updated_at) FROM items
        WHERE repo IS NOT NULL AND updated_at >= :since GROUP BY lower(repo)
    ) GROUP BY repo ORDER BY max(seen) DESC, repo LIMIT :limit
"""

Read = Callable[[str], Releases]
"""The forge's `releases` for one repo, the token bound."""

ACTOR = "desk"
HAS_CHILD = "SELECT 1 FROM items WHERE parent = ? LIMIT 1"
UNREADY = (State.TRIAGE, State.PROPOSED)
"""States a release refuses: nothing untriaged ships."""
IN_FLIGHT = "SELECT * FROM releases WHERE repo = ? AND ended_at IS NULL"
SHIPS = f"""
    SELECT id FROM items c
    WHERE c.parent = :item AND c.state = 'done' AND {store.shipped_in("c")} = :repo
    ORDER BY CAST(substr(id, 2) AS INTEGER), id
"""
"""The children a parent's release in a repo ships: those done whose work (their PR, else their repo)
is in it."""
LEASES = (
    "SELECT * FROM releases WHERE :all OR ended_at IS NULL ORDER BY started_at DESC, id DESC LIMIT :limit"
)
LEASES_LISTED = 200
START = """
    INSERT INTO releases (repo, version, item, started_at, started_by, children)
    VALUES (:repo, :version, :item, :at, :by, :children)
"""
END = """
    UPDATE releases SET ended_at = :at, ended_by = :by, ended_why = :why, pr = coalesce(:pr, pr)
    WHERE id = :id AND ended_at IS NULL
"""
LEASE_ENDS = """
    SELECT r.id, r.version, s.subject_key, s.state, s.title, s.subject_key IS r.pr AS claimed FROM releases r
    JOIN subjects s ON lower(s.repo) = r.repo AND s.kind = 'story' AND s.state IN ('merged', 'closed')
        AND coalesce(s.source_updated_at, s.seen_at) >= r.started_at
    WHERE r.ended_at IS NULL AND (:key IS NULL OR s.subject_key = :key)
      AND (
          s.subject_key IS r.pr
          OR s.title LIKE '%(' || r.item || ')%' AND (
              EXISTS (
                  SELECT 1 FROM item_subjects l WHERE l.subject_key = s.subject_key AND l.item_id = r.item
              )
              OR EXISTS (
                  SELECT 1 FROM items i
                  WHERE i.subject_key = s.subject_key AND json_extract(i.extra, '$.trusted') = 1
              )
          )
      )
    ORDER BY r.id, s.state = 'merged' DESC, s.subject_key
"""
"""The leases in flight a closed or merged PR may end, changed at the source since the lease began: the
lease's own release PR (`claim`), or a PR in its repo titled with `(aN)` for its item, the item's own
(linked to it) or a trusted author's, whose title carries the version too (`carries`)."""
CLAIM = "UPDATE releases SET pr = :pr WHERE id = :id AND ended_at IS NULL AND pr IS NULL"
CLAIMED = "SELECT 1 FROM releases WHERE pr = ? LIMIT 1"

Dispatch = Callable[[dict[str, Any]], None]
"""Runs the release's workflow_dispatch for a lease just taken, raising OSError or ValueError when the
forge refuses it: the Desk's own cut passes one (cuts.py); `ashigaru release` passes none."""


def carries(title: str | None, version: str) -> bool:
    """The title names the version, `1.2.3` or `v1.2.3`, as a word of its own: not 1.2.30 or 11.2.3."""
    return re.search(rf"(?<![\w.-])v?{re.escape(version)}(?![\w-]|\.\d)", title or "") is not None


def in_flight(conn: sqlite3.Connection, repo: str) -> dict[str, Any] | None:
    row = conn.execute(IN_FLIGHT, (repo.lower(),)).fetchone()
    return decode(row) if row else None


def releasing(conn: sqlite3.Connection, item_id: str) -> str | None:
    """`repo version` of a lease in flight that ships the item, or None."""
    rows = conn.execute(store.LATEST_RELEASES, (item_id,))
    return next((row["lease"] for row in rows if row["flying"]), None)


def leases(conn: sqlite3.Connection, include_ended: bool = False) -> list[dict[str, Any]]:
    """The leases in flight, newest first; with `include_ended`, the last LEASES_LISTED of every lease."""
    return [decode(row) for row in conn.execute(LEASES, {"all": include_ended, "limit": LEASES_LISTED})]


def decode(row: sqlite3.Row) -> dict[str, Any]:
    """A releases row as the API's Release: `children` parsed."""
    return {**dict(row), "children": json.loads(row["children"])}


def _releasable(conn: sqlite3.Connection, item_id: str) -> dict[str, Any]:
    """The item, if it may be released. KeyError for no such item; store.Conflict (unready) for one in
    triage or proposed, (closed) for a parent closed with its children, (children-open) for a parent
    with an open child."""
    item = store.get_item(conn, item_id)
    if item is None:
        raise KeyError(item_id)
    if item["state"] in UNREADY:
        raise store.Conflict(f"{item_id} is in {item['state']}: a release ships triaged work", "unready")
    if not store.is_open(item) and conn.execute(HAS_CHILD, (item_id,)).fetchone():
        raise store.Conflict(
            f"{item_id} closed with its children: there is nothing left to release", "closed"
        )
    if children := store.open_children(conn, item_id):
        why = f"{item_id} has open children ({', '.join(children)})"
        raise store.Conflict(f"{why}: a release ships the parent with all of them", "children-open")
    return item


def _insert(conn: sqlite3.Connection, lease: dict[str, Any]) -> int:
    """The new lease row's id; store.Conflict (release-in-flight) while its repo has one, named."""
    try:
        return int(conn.execute(START, lease).lastrowid or 0)
    except sqlite3.IntegrityError as error:
        held = in_flight(conn, lease["repo"]) or {}
        raise store.Conflict(
            f"{lease['repo']} has a release in flight: {held.get('version')} ({held.get('item')}) since "
            f"{held.get('started_at')}; it ends when its PR merges or closes, or with release --end",
            "release-in-flight",
        ) from error


def start(conn: sqlite3.Connection, repo: str, version: str, item_id: str, actor: str) -> dict[str, Any]:
    """Take the repo's lease for the version and the item, recording the children it ships (SHIPS); the
    caller holds the transaction. KeyError or store.Conflict as `_releasable` and `_insert` say. A
    parent whose work spans repos takes one lease per repo, each carrying its id."""
    _releasable(conn, item_id)
    ships = [row[0] for row in conn.execute(SHIPS, {"item": item_id, "repo": repo.lower()})]
    lease = {"repo": repo.lower(), "version": version, "item": item_id, "at": store.now(), "by": actor}
    lease_id = _insert(conn, {**lease, "children": json.dumps(ships)})
    store.record_event(conn, item_id, actor, "release", {"release": f"{lease['repo']} {version}"})
    return decode(conn.execute("SELECT * FROM releases WHERE id = ?", (lease_id,)).fetchone())


def end(
    conn: sqlite3.Connection, lease_id: int, actor: str, why: str, pr: str | None = None
) -> dict[str, Any] | None:
    """End the lease if it is still in flight, `pr` replacing the release PR it claimed when given; the
    caller holds the transaction. The lease as it ends, or None when it had ended already."""
    at = store.now()
    if not conn.execute(END, {"id": lease_id, "at": at, "by": actor, "why": why, "pr": pr}).rowcount:
        return None
    return decode(conn.execute("SELECT * FROM releases WHERE id = ?", (lease_id,)).fetchone())


def take(
    conn: sqlite3.Connection,
    lease: dict[str, str],
    actor: str,
    dispatch: Dispatch | None = None,
    ships: list[str] | None = None,
) -> dict[str, Any]:
    """Take the lease `{repo, version, item}` in its own transaction (`start`), recording `ships` as what
    it ships when given (a batch the Desk cuts), then, given a `dispatch`, run it outside the
    transaction: a dispatch that fails ends the lease (`dispatch-failed`) and raises. cuts.py
    dispatches through it."""
    with store.transaction(conn):
        taken = start(conn, lease["repo"], lease["version"], lease["item"], actor)
        if ships is not None:
            conn.execute("UPDATE releases SET children = ? WHERE id = ?", (json.dumps(ships), taken["id"]))
            taken = {**taken, "children": ships}
    if dispatch is None:
        return taken
    try:
        dispatch(taken)
    except (OSError, ValueError):
        with store.transaction(conn):
            end(conn, taken["id"], actor, "dispatch-failed")
        raise
    return taken


def settle(conn: sqlite3.Connection, key: str | None = None) -> list[int]:
    """End each lease a closed or merged release PR ends (LEASE_ENDS), for one subject or all; the caller
    holds the transaction. Returns the ids it ended."""
    ended: dict[int, None] = {}
    for row in conn.execute(LEASE_ENDS, {"key": key}).fetchall():
        if row["id"] not in ended and _ends(row):
            end(conn, row["id"], ACTOR, row["state"], row["subject_key"])
            ended[row["id"]] = None
    return list(ended)


def lease_due(conn: sqlite3.Connection) -> bool:
    """Whether a subject ends a lease (`settle`), read outside any transaction: one lookup."""
    return any(_ends(row) for row in conn.execute(LEASE_ENDS, {"key": None}))


def _ends(row: sqlite3.Row) -> bool:
    """The LEASE_ENDS row ends its lease: the lease's own release PR, or one whose title carries the
    version."""
    return bool(row["claimed"]) or carries(row["title"], row["version"])


def claim(conn: sqlite3.Connection, lease_id: int, pr: str) -> None:
    """Record the release PR as the lease's `pr`, while it is in flight and has none: its merge or close
    ends the lease (`settle`). A claimed PR is never replaced. The caller holds the transaction."""
    conn.execute(CLAIM, {"id": lease_id, "pr": pr})


def claimed(conn: sqlite3.Connection, pr: str) -> bool:
    """A lease, in flight or ended, claimed the PR as its release PR: intake leaves it as it is."""
    return conn.execute(CLAIMED, (pr,)).fetchone() is not None


def untagged(changelog: str | None, tags: Iterable[str]) -> list[str]:
    """The versions the CHANGELOG heads above its newest tagged one that no tag names, as `v<version>`
    or `<version>`, newest first. A gap below a tagged release is history, not a release to finish:
    a repo's hand-cut years left dozens, and they buried what NEEDS YOU is for."""
    have = frozenset(tags)
    found = []
    for version in dict.fromkeys(HEADING.findall(changelog or "")):
        if f"v{version}" in have or version in have:
            break
        found.append(version)
    return found


def _stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def due(conn: sqlite3.Connection, started: datetime, every: timedelta = CHECK_EVERY) -> bool:
    """True when no check ran in the last `every`."""
    mark = store.get_mark(conn, CHECKED)
    return mark is None or mark["value"] <= _stamp(started - every)


def check(conn: sqlite3.Connection, read: Read, started: datetime, errors: list[str]) -> None:
    """Read each active repo's releases, FETCHERS at a time, outside any transaction, then record the
    untagged versions and the time of the check. A repo the forge could not read is an error and
    keeps what it had."""
    repos = [
        row[0] for row in conn.execute(REPOS, {"since": _stamp(started - ACTIVE), "limit": REPOS_CHECKED})
    ]
    with ThreadPoolExecutor(FETCHERS) as pool:
        reads = {repo: pool.submit(read, repo) for repo in repos}
    kept, stamp = store.json_mark(conn, UNTAGGED), _stamp(started)
    found: dict[str, dict[str, str]] = {}
    tagged: dict[str, frozenset[str]] = {}
    for repo, answer in reads.items():
        try:
            releases = answer.result()
        except (OSError, ValueError) as failed:
            errors.append(f"releases of {repo}: {type(failed).__name__}")
            if repo in kept:
                found[repo] = kept[repo]
            continue
        tagged[repo] = frozenset(releases.tags)
        before = kept.get(repo) or {}
        if missing := untagged(releases.changelog, releases.tags):
            found[repo] = {version: before.get(version, stamp) for version in missing}
    with store.transaction(conn):
        store.set_mark(conn, UNTAGGED, json.dumps(found, sort_keys=True), "desk")
        store.set_mark(conn, CHECKED, stamp, "desk")
        _settled(conn, found, tagged, errors)
        for repo, version, _first in _past_grace(conn, found, started):
            _strand(conn, repo, version)


def key(repo: str, version: str) -> str:
    """A stranded version's subject_key, `owner/repo@version`."""
    return f"{repo.lower()}@{version}"


def _past_grace(
    conn: sqlite3.Connection, found: dict[str, dict[str, str]], now: datetime
) -> list[tuple[str, str, str]]:
    """`(repo, version, first seen)` of each version untagged for GRACE whose release is not in flight
    (`_held`), the oldest first."""
    since = _stamp(now - GRACE)
    rows = [
        (first, repo, version)
        for repo, versions in found.items()
        for version, first in versions.items()
        if first <= since and not _held(conn, repo, version, now)
    ]
    return [(repo, version, first) for first, repo, version in sorted(rows)]


def _held(conn: sqlite3.Connection, repo: str, version: str, now: datetime) -> bool:
    """A release of the version is in flight: its lease is held, or ended merged less than LANDING ago.
    A lease that ended any other way (closed, dispatch-failed) holds nothing: that release stalled."""
    params = {"repo": repo.lower(), "version": version, "since": _stamp(now - LANDING)}
    return conn.execute(HELD, params).fetchone() is not None


def _strand(conn: sqlite3.Connection, repo: str, version: str) -> None:
    """Open Prime's item for a version untagged past GRACE, unless one has its key already (open, or
    closed by hand); the caller holds the transaction."""
    subject = key(repo, version)
    if store.item_by_subject(conn, subject) is not None:
        return
    leased = leased_by(conn, repo, version)
    shipped = f", the release {leased} leased" if leased else ""
    fields = {
        "kind": Kind.STORY,
        "state": State.QUEUED,
        "subject_key": subject,
        "task": (
            f"Release {repo} {version}{shipped}: its CHANGELOG heads it but no tag v{version} exists. "
            "Find why the release job did not tag it, then tag it or cut it again."
        ),
        "done_when": f"{repo} has the tag v{version}",
        "repo": repo,
        "lane": Lane.PRIME,
        "mode": Mode.AUTO,
        "size": SIZE,
        "extra": {"source": SOURCE, "version": version, "leased_by": leased},
    }
    store.insert_item(conn, fields, ACTOR, SOURCE)


def _settled(
    conn: sqlite3.Connection,
    found: dict[str, dict[str, str]],
    tagged: dict[str, frozenset[str]],
    errors: list[str],
) -> None:
    """Close each open stranded-version item whose repo this check read and no longer finds the version
    untagged: done, `tagged` when the tag is there, else `superseded` (a newer one is tagged). The
    caller holds the transaction."""
    for row in conn.execute(STRANDED).fetchall():
        repo, _, version = (row["subject_key"] or "").rpartition("@")
        if repo not in tagged or version in found.get(repo, {}):
            continue
        tags = tagged[repo]
        why = "tagged" if f"v{version}" in tags or version in tags else "superseded by a tagged release"
        try:
            store.update_item(conn, row["id"], {"state": State.DONE, "result": why}, ACTOR, SOURCE)
        except store.Conflict as refused:
            errors.append(f"closing {row['id']}: {refused}")


def stranded(conn: sqlite3.Connection, now: datetime | None = None) -> list[dict[str, str]]:
    """Each version untagged for GRACE whose release is not in flight (`_held`), the oldest first, as
    `{repo, version, since}`."""
    return [
        {"repo": repo, "version": version, "since": first}
        for repo, version, first in _past_grace(
            conn, store.json_mark(conn, UNTAGGED), now or datetime.now(UTC)
        )
    ]


def stranded_by(conn: sqlite3.Connection, item_id: str) -> dict[str, str] | None:
    """The first stranded version whose release lease the item last held: what its Item page offers to
    ask Prime to release."""
    return next(
        (found for found in stranded(conn) if leased_by(conn, found["repo"], found["version"]) == item_id),
        None,
    )


LEASED = "SELECT item FROM releases WHERE repo = ? AND version = ? ORDER BY id DESC LIMIT 1"


def leased_by(conn: sqlite3.Connection, repo: str, version: str) -> str | None:
    """The item whose release lease last named this version, if any: where a note about it goes."""
    row = conn.execute(LEASED, (repo, version)).fetchone()
    return str(row[0]) if row else None
