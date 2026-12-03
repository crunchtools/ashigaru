"""Work waiting on a machine, not a seat: the flag an item's NEXT leads with and `work` lists on top.

Two waits whose end no seat sees:

- a release lease in flight LEASE_GRACE with no release PR claimed and none open that would end it
  (releases.LEASE_ENDS: its repo, `(aN)` and the version in the title, the item's own or a trusted
  author's), so a release PR a seat opened by hand answers it: its dispatch failed or nobody opened one;
- an item's open PR whose head has a required check pending CHECK_GRACE after the forge last changed
  it: a runner hung. The candidates come from the checks the webhooks stored (ci_checks); the forge
  then says which of them its default branch requires and whether each is still pending, so a long
  optional workflow, or a `completed` delivery the Desk lost, is not flagged. When the forge cannot
  say, a check pending past CEILING, longer than any Actions job runs, is a result the Desk missed.
  Only the round asks the forge (`required`); without it, a check is never flagged.

A flag reads `machine: ...`, so the item waits on a machine (WAITING_ON), not on its seat.
"""

import json
import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from typing import Any

from . import releases, store
from .ci import Required
from .model import SubjectState, Verdict

LEASE_GRACE = timedelta(minutes=30)
"""How long a lease may fly without its release PR: the dispatch opens one in minutes."""
CHECK_GRACE = timedelta(minutes=45)
"""How long a check may stay pending unchanged: past it the runner is taken as hung."""
CEILING = timedelta(hours=6)
"""The longest an Actions job runs: a check pending past it has finished, and its result was missed."""
LOOKUPS = 20
"""The most commits one round asks the forge about: hung runners are few, and a round stays quick."""
FETCHERS = 4
"""Commits the forge is asked about at once, so a round waits on the slowest read, not their sum."""
WAITING_ON = "machine"
"""What a flag says the item waits on, its first word."""
LOG = logging.getLogger(__name__)

LEASES = """
    SELECT r.id, r.item, r.repo, r.version, r.started_at, s.title FROM releases r
    LEFT JOIN subjects s ON lower(s.repo) = r.repo AND s.kind = 'story' AND s.state = 'open'
        AND s.title LIKE '%(' || r.item || ')%' AND (
            EXISTS (SELECT 1 FROM item_subjects l WHERE l.subject_key = s.subject_key AND l.item_id = r.item)
            OR EXISTS (
                SELECT 1 FROM items i
                WHERE i.subject_key = s.subject_key AND json_extract(i.extra, '$.trusted') = 1
            )
        )
    WHERE r.ended_at IS NULL AND r.pr IS NULL AND r.started_at < :cut
      AND r.item IN (SELECT value FROM json_each(:ids))
    ORDER BY r.started_at, r.id
"""
"""The leases past LEASE_GRACE with no release PR claimed, each with every open PR that could end it."""
PENDING = f"""
    SELECT i.id, i.pr, c.repo, c.sha, c.name, c.updated_at FROM items i
    JOIN subjects s ON s.subject_key = i.pr AND s.state = '{SubjectState.OPEN}'
    JOIN ci_checks c ON c.repo = lower(s.repo) AND c.sha = lower(s.head_sha)
    WHERE i.id IN (SELECT value FROM json_each(:ids))
      AND c.verdict = '{Verdict.PENDING}' AND c.updated_at < :cut AND c.received_at >= :since
    ORDER BY i.id, c.updated_at, c.name
"""
"""The checks on each item's open PR head stored pending past CHECK_GRACE, oldest first."""


def _stamp(at: datetime) -> str:
    return at.strftime("%Y-%m-%dT%H:%M:%SZ")


def _when(stamp: str, now: datetime) -> str:
    """HH:MM of a Desk time, with MM-DD before it when it is not today."""
    return stamp[11:16] if stamp[:10] == _stamp(now)[:10] else f"{stamp[5:10]} {stamp[11:16]}"


def _hung(checks: list[dict[str, Any]], verdicts: dict[str, Verdict] | None, now: datetime) -> str | None:
    """The flag for one PR's old pending checks, as the forge says them (`verdicts`, None when it could
    not say); None when none is a required check still pending."""
    first = checks[0]
    if verdicts is None:
        said = "result missed" if first["updated_at"] < _stamp(now - CEILING) else "pending"
        since = _when(first["updated_at"], now)
        return f"{WAITING_ON}: {first['pr']} check {first['name']} {said} since {since}"
    hung = next((check for check in checks if verdicts.get(check["name"]) == Verdict.PENDING), None)
    if hung is None:
        return None
    return f"{WAITING_ON}: {hung['pr']} check {hung['name']} pending since {_when(hung['updated_at'], now)}"


def _checks(conn: sqlite3.Connection, wanted: str, now: datetime, required: Required) -> dict[str, str]:
    """Per item, its hung required check: the forge read once per commit, FETCHERS at a time, for at
    most LOOKUPS commits, those whose oldest pending check is oldest; the rest wait for a later round."""
    pending: dict[str, list[dict[str, Any]]] = {}
    params = {"ids": wanted, "cut": _stamp(now - CHECK_GRACE), "since": _stamp(now - store.CI_TTL)}
    for row in conn.execute(PENDING, params):
        pending.setdefault(row["id"], []).append(dict(row))
    oldest = sorted(pending.items(), key=lambda entry: entry[1][0]["updated_at"])
    heads = {item: (checks[0]["repo"], checks[0]["sha"]) for item, checks in oldest}
    commits = list(dict.fromkeys(heads.values()))[:LOOKUPS]
    reads: dict[tuple[str, str], dict[str, Verdict] | None] = {}
    with ThreadPoolExecutor(FETCHERS) as pool:
        asked = {commit: pool.submit(required, *commit, None) for commit in commits}
        for commit, read in asked.items():
            try:
                reads[commit] = read.result()[1]
            except (OSError, ValueError) as failed:
                LOG.warning("machine watch could not read what %s requires of %s", *commit, exc_info=failed)
                reads[commit] = None
    flagged = {
        item: _hung(checks, reads[heads[item]], now) for item, checks in oldest if heads[item] in reads
    }
    return {item: flag for item, flag in flagged.items() if flag}


def flags(
    conn: sqlite3.Connection, ids: list[str], now: datetime | None = None, required: Required | None = None
) -> dict[str, str]:
    """The machine flag of each item among `ids` that waits on one: its oldest stuck lease no open PR
    answers, else a hung required check, which only `required` (the forge's lookup) can confirm. Two
    queries over only the ids given, and one forge read per commit with a check pending past
    CHECK_GRACE, FETCHERS at once and LOOKUPS at most."""
    now = now or datetime.now(UTC)
    wanted = json.dumps(sorted(set(ids)))
    found = {} if required is None else _checks(conn, wanted, now, required)
    answered: set[int] = set()
    stuck: dict[int, dict[str, Any]] = {}
    for row in conn.execute(LEASES, {"ids": wanted, "cut": _stamp(now - LEASE_GRACE)}):
        stuck[row["id"]] = dict(row)
        if row["title"] and releases.carries(row["title"], row["version"]):
            answered.add(row["id"])
    released: dict[str, str] = {}
    for lease_id, row in stuck.items():
        if lease_id not in answered and row["item"] not in released:
            since = _when(row["started_at"], now)
            released[row["item"]] = (
                f"{WAITING_ON}: release {row['repo']} {row['version']} has no PR since {since}"
            )
    return found | released


def mark(
    conn: sqlite3.Connection,
    rows: list[dict[str, Any]],
    now: datetime | None = None,
    required: Required | None = None,
) -> None:
    """Give each row its `machine` flag, or None."""
    found = flags(conn, [row["id"] for row in rows], now, required)
    for row in rows:
        row["machine"] = found.get(row["id"])
