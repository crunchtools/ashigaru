"""The sweep's release invariant: every version a repo's CHANGELOG heads has a git tag.

A release PR merges the CHANGELOG heading `## [1.2.3]`, and sdlc's `write` job tags the merge `v1.2.3`.
When the tag never comes (the job refused with an `::error::` nobody read), the version is merged
but not released. Once every CHECK_EVERY, a sweep run reads each repo the Desk saw in the last
ACTIVE (a subject, or an item's repo) back from the forge: its default branch CHANGELOG.md and its
tags. A version heading with neither `v<version>` nor `<version>` as a tag is untagged. It shows
under NEEDS YOU (`untagged`) once it has been untagged for GRACE, so a tag the release job is about
to push is not flagged; it leaves as soon as a check finds the tag.

What it found lives in the UNTAGGED mark, `{repo: {version: first seen}}`: a repo the forge could not
read keeps what it had, and a repo no longer active is dropped. The forge is only read, never
written: the fix (tag it, or cut the release again) is Scott's or Prime's.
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

UNTAGGED = "changelog-untagged"
"""The mark holding the untagged versions, `{repo: {version: first seen}}`."""
CHECKED = "sweep-releases"
"""When a sweep run last checked the repos' releases."""
CHECK_EVERY = timedelta(hours=1)
"""How often a sweep run checks: each check reads every active repo's CHANGELOG and tags."""
GRACE = timedelta(hours=1)
"""How long a version may be untagged before NEEDS YOU shows it: the release job tags in minutes."""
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


def untagged(changelog: str | None, tags: Iterable[str]) -> list[str]:
    """The versions the CHANGELOG heads that no tag names, as `v<version>` or `<version>`, in order."""
    have = frozenset(tags)
    found = dict.fromkeys(HEADING.findall(changelog or ""))
    return [version for version in found if f"v{version}" not in have and version not in have]


def _stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def _kept(conn: sqlite3.Connection) -> dict[str, dict[str, str]]:
    mark = store.get_mark(conn, UNTAGGED)
    try:
        found = json.loads(mark["value"]) if mark else {}
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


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
    kept, stamp = _kept(conn), _stamp(started)
    found: dict[str, dict[str, str]] = {}
    for repo, answer in reads.items():
        try:
            releases = answer.result()
        except (OSError, ValueError) as failed:
            errors.append(f"releases of {repo}: {type(failed).__name__}")
            if repo in kept:
                found[repo] = kept[repo]
            continue
        before = kept.get(repo) or {}
        if missing := untagged(releases.changelog, releases.tags):
            found[repo] = {version: before.get(version, stamp) for version in missing}
    with store.transaction(conn):
        store.set_mark(conn, UNTAGGED, json.dumps(found, sort_keys=True), "desk")
        store.set_mark(conn, CHECKED, stamp, "desk")


def needs(conn: sqlite3.Connection, now: datetime | None = None) -> list[dict[str, Any]]:
    """NEEDS YOU's rows: each version untagged for GRACE, the oldest first."""
    since = _stamp((now or datetime.now(UTC)) - GRACE)
    rows = [
        (first, repo, version)
        for repo, versions in _kept(conn).items()
        for version, first in versions.items()
        if first <= since
    ]
    return [
        {
            "why": "untagged",
            "work": None,
            "mode": None,
            "state": None,
            "text": f"{repo}: CHANGELOG heads {version} but no tag v{version}: tag it or cut it again",
            "since": first,
        }
        for first, repo, version in sorted(rows)
    ]
