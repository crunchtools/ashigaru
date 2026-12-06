"""Cuts: the Desk cuts each repo's release itself, one per batch, once that repo's queue has drained;
merges the bot's release PR once it is green; and hands the merged commit to the deploy robot.

Behind the `release-cuts` mark (`ashigaru mark release-cuts --set on`; any other value, or none, is
off). Each pass, for a forge that cuts (forges.Cutting):

1. Cut. A repo is due (`due`) when it holds done items whose PR merged there and that no merged release
   shipped (store.sealed), and none of its items is queued, in triage, assigned, working or in
   review: its queue has drained, so the batch goes out as one release. A repo named in the
   `release-now` mark (repos separated by spaces or commas, set by Scott or Prime) skips the wait. A
   repo with a release in flight waits for it. The batch is every such item whose PR merged (the
   forge's own merge time, forges.Cutting.merged_since) since the repo's latest release. The version
   is the next one the CHANGELOG's `[Unreleased]` entries and its changelog.d fragments call for, as
   scripts/release.py reads them (`next_version`), and the default branch is preflighted with the CLI's
   own rules (cli/preflight.py) before anything is taken. Then the lease is taken (releases.take),
   carrying the newest item of the batch and listing the batch as what it ships, and ci.yml is dispatched with
   `version`, `item` and `includes` (the batch's bare ids, `aX, aY`), with a token the App mints for
   that dispatch alone: the App needs Actions: write (the adapter's DISPATCH). A refused dispatch
   ends the lease (`dispatch-failed`); the next cut first asks the forge whether it went through
   after all (`_underway`): an open release PR is adopted, a workflow run since then is waited on,
   and only otherwise is it dispatched again. A repo that is not cut (nothing new since its release,
   a preflight refusal, no App) is held in the `release-held` mark, `{repo: {at, ships, why}}`, and
   not read again for HOLD unless its batch changes or `release-now` is set after it.
2. Stop. A repo's cuts stop (`_stopped`) once its latest Desk lease ended other than merged or
   dispatch-failed (its release PR closed unmerged, the lease `stalled`, or ended by hand) or its
   last DISPATCHES leases all failed to dispatch, so a version is never cut and dispatched over and
   over. Prime gets an auto item for it (`_escalate`), once per lease, and `release-now` naming the
   repo after that lets it cut again. A Desk lease in flight STALL with no release PR is ended
   `stalled` (`_stalls`), unless its PR is open at the forge, which is adopted instead.
3. Merge. A lease the Desk took whose claimed release PR (releases.claim) is open, out of draft and
   green on every check the Desk holds is read back and merged, pinned to its head, when it comes
   from `ashigaru/release-<version>` in the repo itself (never a fork's branch of that name), every
   check its base branch requires has passed, nobody flagged it (FLAGS), nobody's latest review
   requests changes, and its author is a trusted bot (ASHIGARU_FORGE_AUTHORS: the App's own). The line
   cap of automerge.py does not apply: the bot wrote it from the CHANGELOG. Each judgment is kept on
   the lease (`judged` {sha, at, why}); a head is judged again once another check lands on it. A
   merge ends the lease `merged` at once; sdlc's `write` job tags it.
4. Hand over. Once a lease the Desk took has ended merged, the commit its PR merged as is read
   (`merged_commit`). For each repo's newest merged lease, merged within HANDED, of a repo the
   `deploy-services` mark names (`{"owner/repo": "container"}`, the CONTAINER name, which is not
   always the unit's), a forge that files tickets (forges.Filing, RT) creates one in the DEPLOY queue,
   its body `service:`, `repo:` and `commit:` (40 characters), and nothing else; the lease keeps the
   key as `deploy`. The deploy robot deploys it. A ticket is claimed before it is filed (`deploy` =
   `filing:<when>`), so two passes never file two, and the queue is searched for its subject first,
   so a filing whose answer was lost is found, not filed again. A failed filing keeps its claim; one
   claimed past STALE is taken again.

Every forge call runs outside any transaction. A webhook delivery wakes the cutter (`kick`), a
writeback.Finisher over `run`; each sweep run is the retry.
"""

import json
import logging
import re
import sqlite3
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Any

from ..cli import preflight
from . import ci, releases, store, subjects, writeback
from .automerge import FLAGS, PASSED
from .forges import Cutting, Filing, Forge, Token
from .model import Kind, Lane, Mode, State

LOG = logging.getLogger(__name__)
MARK = "release-cuts"
"""The switch: `on` lets the Desk cut, merge and hand over releases; anything else leaves them to Prime."""
NOW = "release-now"
"""Repos Scott or Prime want released now, queue drained or not."""
HELD = "release-held"
"""Repos the Desk did not cut, and why: `{repo: {at, ships, why}}`."""
SERVICES = "deploy-services"
"""The deploy robot's registry as the Desk reads it: `{"owner/repo": "container"}`."""
DEPLOY_QUEUE = "Deploy"
FILING = "filing:"
"""A lease's `deploy` while its ticket is being filed, followed by when it was claimed."""
STALE = timedelta(minutes=30)
"""A filing claimed this long ago was cut short (the Desk stopped mid-filing): it is taken again."""
HOLD = timedelta(hours=1)
ACTOR = "desk"
SOURCE = "cuts"
"""The events' source, the subjects it records and its items' `extra.source`."""
DRAINING = (State.QUEUED, State.TRIAGE, State.ASSIGNED, State.WORKING, State.REVIEW)
"""An item of the repo in one of these holds its release: more work for the batch is coming."""
HANDED = timedelta(days=7)
"""How long after a lease merged the Desk still reads its commit and files its deploy ticket."""
STALL = timedelta(hours=2)
"""A lease in flight this long with no release PR has stalled: the Desk ends it and asks Prime."""
DISPATCHES = 3
"""Dispatches that fail in a row before the Desk stops cutting the repo and asks Prime."""
GOES_ON = ("merged", "dispatch-failed")
"""How a lease may end and the repo's next cut go on by itself; any other end (closed unmerged,
stalled, ended by hand) stops its cuts until `release-now` names it again."""
SIZE = 3
"""An escalated cut is Prime's S: read why it stopped, fix it, and set `release-now` or cut by hand."""
BRANCH = "ashigaru/release-{version}"
BOT = "[bot]"
"""A release PR's author is an App's bot the Desk trusts by name (ASHIGARU_FORGE_AUTHORS)."""
FEATURE = re.compile(r"^### (?:Added|Changed|Deprecated)\b", re.MULTILINE)
BREAKING = re.compile(r"\bBREAKING\b|^### Removed\b", re.MULTILINE)
NOT_GREEN = ", ".join(f"'{verdict}'" for verdict in sorted(ci.NOT_GREEN))
MERGED = f"""
    SELECT i.id, i.pr, {store.shipped_in("i")} AS repo,
           EXISTS (SELECT 1 FROM items c WHERE c.parent = i.id) AS parent
    FROM items i JOIN subjects s ON s.subject_key = i.pr AND s.state = 'merged'
    WHERE i.state = 'done' AND i.pr LIKE '%#%' AND NOT {store.sealed("i")}
    ORDER BY CAST(substr(i.id, 2) AS INTEGER), i.id
"""
"""Done items whose PR merged and that no merged release shipped, oldest id first."""
DRAINED = f"""
    SELECT {store.shipped_in("i")} FROM items i WHERE i.state IN ({", ".join(f"'{s}'" for s in DRAINING)})
    UNION SELECT lower(repo) FROM items WHERE repo IS NOT NULL
        AND state IN ({", ".join(f"'{s}'" for s in DRAINING)})
"""
"""The repos with work still coming: an item queued, in triage, assigned, working or in review."""
FLYING = "SELECT repo FROM releases WHERE ended_at IS NULL"
LAST = f"SELECT * FROM releases WHERE repo = ? AND started_by = '{ACTOR}' ORDER BY id DESC LIMIT {DISPATCHES}"
"""The repo's latest leases the Desk took, newest first: whether its cuts go on (`_stopped`)."""
STALLED = f"""
    SELECT * FROM releases
    WHERE ended_at IS NULL AND started_by = '{ACTOR}' AND pr IS NULL AND started_at < :before
    ORDER BY id
"""
MERGING = f"""
    SELECT r.id, r.repo, r.version, r.pr, lower(s.head_sha) AS sha FROM releases r
    JOIN subjects s ON s.subject_key = r.pr AND s.state = 'open' AND coalesce(s.draft, 0) = 0
    JOIN ci_checks c ON c.repo = r.repo AND c.sha = lower(s.head_sha)
    WHERE r.ended_at IS NULL AND r.started_by = '{ACTOR}'
    GROUP BY r.id
    HAVING sum(c.verdict IN ({NOT_GREEN})) = 0 AND (
        json_extract(r.judged, '$.sha') IS NOT lower(s.head_sha)
        OR json_extract(r.judged, '$.at') < max(c.received_at))
    ORDER BY r.id
"""
"""The Desk's leases whose open release PR is green on every check the Desk holds, not yet judged on
that head, or judged before its latest check landed."""
UNREAD = f"""
    SELECT id, repo, pr FROM releases
    WHERE started_by = '{ACTOR}' AND ended_why = 'merged' AND merged_commit IS NULL AND pr IS NOT NULL
      AND ended_at >= :since
    ORDER BY id
"""
UNFILED = f"""
    SELECT id, repo, version, merged_commit FROM releases r
    WHERE started_by = '{ACTOR}' AND ended_why = 'merged' AND merged_commit IS NOT NULL
      AND ended_at >= :since
      AND (deploy IS NULL OR deploy LIKE '{FILING}%' AND deploy < :stale)
      AND id = (
          SELECT max(q.id) FROM releases q
          WHERE q.repo = r.repo AND q.started_by = '{ACTOR}' AND q.ended_why = 'merged'
      )
    ORDER BY id
"""
"""Each repo's newest merged lease, merged within HANDED, with no deploy ticket or whose filing was
cut short (claimed before `stale`): a repo added to the registry late gets its newest release
deployed, never every older one."""
CLAIM_DEPLOY = f"""
    UPDATE releases SET deploy = :claim
    WHERE id = :id AND (deploy IS NULL OR deploy LIKE '{FILING}%' AND deploy < :stale)
"""
SET_DEPLOY = "UPDATE releases SET deploy = ? WHERE id = ?"
SET_COMMIT = "UPDATE releases SET merged_commit = ? WHERE id = ? AND merged_commit IS NULL"
SET_JUDGED = "UPDATE releases SET judged = ? WHERE id = ? AND ended_at IS NULL"


def enabled(conn: sqlite3.Connection) -> bool:
    """The switch: True only while the `release-cuts` mark's value is exactly `on`."""
    mark = store.get_mark(conn, MARK)
    return mark is not None and mark["value"] == "on"


def next_version(now: str, changelog: str | None, fragments: str = "") -> str:
    """The version after `now` that the CHANGELOG's `[Unreleased]` entries and the changelog.d
    `fragments` (preflight.sections) call for, as scripts/release.py bumps: BREAKING or `### Removed`
    is major (minor below 1.0.0); `### Added`, `### Changed` or `### Deprecated` is minor; anything
    else is patch."""
    found = preflight.UNRELEASED.search(changelog or "")
    body = (found["body"] if found else "") + "\n" + fragments
    major, minor, patch = (int(part) for part in now.split("."))
    if BREAKING.search(body) and major:
        return f"{major + 1}.0.0"
    if BREAKING.search(body) or FEATURE.search(body):
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def inits(paths: Iterable[str]) -> list[str]:
    """The paths preflight.PACKAGE_INITS globs match, each glob part matching one path part, as
    Path.glob does from the tree's root."""
    globs = [PurePosixPath(glob).parts for glob in preflight.PACKAGE_INITS]
    found = set()
    for path in paths:
        parts = PurePosixPath(path).parts
        if any(len(g) == len(parts) and all(map(fnmatchcase, parts, g)) for g in globs):
            found.add(path)
    return sorted(found)


def _now_repos(conn: sqlite3.Connection) -> tuple[frozenset[str], str]:
    """The repos `release-now` names, lower case, and when it was set."""
    mark = store.get_mark(conn, NOW)
    if mark is None:
        return frozenset(), ""
    return frozenset(re.split(r"[\s,]+", mark["value"].strip().lower())) - {""}, mark["updated_at"]


def _stopped(conn: sqlite3.Connection, repo: str, asked: str | None) -> dict[str, Any] | None:
    """The lease that stopped the repo's cuts, or None while they go on: its latest Desk lease ended
    other than GOES_ON, or its last DISPATCHES all failed to dispatch. `release-now` naming the repo
    since then (`asked`, when it was set) lets them go on."""
    last = [dict(row) for row in conn.execute(LAST, (repo,))]
    if not last or last[0]["ended_at"] is None or asked is not None and asked >= last[0]["ended_at"]:
        return None
    failed = len(last) == DISPATCHES and all(lease["ended_why"] == "dispatch-failed" for lease in last)
    return last[0] if last[0]["ended_why"] not in GOES_ON or failed else None


def due(conn: sqlite3.Connection, started: datetime) -> dict[str, list[dict[str, Any]]]:
    """Each repo due a cut, with its unshipped merged items (MERGED), oldest id first: drained (or named
    in `release-now`), no release in flight, its cuts not stopped (`_stopped`), and not held (HELD)
    with this batch since `started` less HOLD, unless `release-now` was set after the hold."""
    batches: dict[str, list[dict[str, Any]]] = {}
    for row in conn.execute(MERGED):
        batches.setdefault(row["repo"], []).append(dict(row))
    draining = {row[0] for row in conn.execute(DRAINED)}
    flying = {row[0] for row in conn.execute(FLYING)}
    now, asked_at = _now_repos(conn)
    held, since = store.json_mark(conn, HELD), (started - HOLD).strftime("%Y-%m-%dT%H:%M:%SZ")
    found = {}
    for repo, rows in batches.items():
        if repo in flying or repo in draining and repo not in now:
            continue
        if _stopped(conn, repo, asked_at if repo in now else None) is not None:
            continue
        hold = held.get(repo) or {}
        same = hold.get("ships") == [row["id"] for row in rows]
        if same and hold.get("at", "") >= since and not (repo in now and asked_at > hold["at"]):
            continue
        found[repo] = rows
    return found


def _hold(conn: sqlite3.Connection, repo: str, ships: list[str], why: str) -> None:
    """Keep why the repo was not cut, for HOLD or until its batch changes."""
    with store.transaction(conn):
        held = store.json_mark(conn, HELD)
        held[repo] = {"at": store.now(), "ships": ships, "why": why}
        store.set_mark(conn, HELD, json.dumps(held, sort_keys=True), ACTOR)


def _version(read: Callable[[str], str | None], paths: tuple[str, ...]) -> tuple[str, list[str]]:
    """(the version to cut from the default branch `read` reads, why it may not be: [] when it may)."""
    try:
        stated = preflight.stated(read)
    except preflight.Unparsable as error:
        return "", [str(error)]
    if stated is None:
        return "", ["the tree states no version"]
    now = stated[1]
    listed = [path for path in paths if path.startswith(f"{preflight.FRAGMENTS}/")]
    # The forge lists files, so a changelog.d it lists is one with a file in it; it cannot tell a symlink,
    # which sdlc's check refused on the pull request that would have brought one to the default branch.
    entries = listed or None
    fragments = preflight.sections(read, listed)
    version = (
        next_version(now, read(preflight.CHANGELOG), fragments) if preflight.SEMVER.fullmatch(now) else now
    )
    return version, preflight.refusals(read, version, inits(paths), held=(entries, []))


def _cut(
    conn: sqlite3.Connection, forge: Cutting, token: Token, repo: str, rows: list[dict[str, Any]]
) -> str | None:
    """Cut one repo's release: the version it took, or None when it held the repo instead (`_hold`)."""
    candidates = [row["id"] for row in rows]
    since = forge.released_at(repo, token)
    merged = None if since is None else forge.merged_since(repo, since, token)
    batch = [row for row in rows if merged is None or (forge.locate(row["pr"]) or ("", 0))[1] in merged]
    ships = [row["id"] for row in batch]
    carriers = [row["id"] for row in batch if not row["parent"]]
    version, why = "", [f"nothing merged since the release of {since}"] if not carriers else []
    if not why and not forge.can_dispatch(token):
        why = ["the Desk holds no App to dispatch the release with"]
    if not why:
        version, why = _version(*forge.tree(repo, token))
    if why:
        _hold(conn, repo, candidates, "; ".join(why))
        return None
    lease = {"repo": repo, "version": version, "item": carriers[-1]}
    includes = ", ".join(ships)  # bare ids: sdlc refuses anything but aN pieces
    underway = _underway(conn, forge, token, repo, version)

    def dispatch(taken: dict[str, Any]) -> None:
        if underway is None:
            forge.dispatch(repo, {"version": version, "item": taken["item"], "includes": includes}, token)

    try:
        taken = releases.take(conn, lease, ACTOR, dispatch, ships)
    except store.Conflict as refused:  # another pass took it first, or the carrier moved
        _hold(conn, repo, candidates, str(refused))
        return None
    except (OSError, ValueError) as error:
        _hold(conn, repo, candidates, f"the dispatch failed: {writeback.failed(error)}")
        raise
    if underway:
        _adopt(conn, forge, token, taken, underway)
    _cleared(conn, repo)
    return version


def _underway(conn: sqlite3.Connection, forge: Cutting, token: Token, repo: str, version: str) -> int | None:
    """Whether a release the Desk dispatched before, whose dispatch seemed to fail, went through: the
    open release PR's number, 0 for a workflow run since that lease began with no PR yet (the stall
    timeout watches it), or None to dispatch afresh."""
    last = next(iter(conn.execute(LAST, (repo,))), None)
    if last is None or last["ended_why"] != "dispatch-failed":
        return None
    if number := forge.release_pull(repo, version, token):
        return number
    return 0 if forge.dispatched_since(repo, last["started_at"], token) else None


def _adopt(
    conn: sqlite3.Connection, forge: Cutting, token: Token, lease: Mapping[str, Any], number: int
) -> None:
    """Record the lease's repo's open release PR #number as the lease's, as intake would have: its merge
    or close ends the lease."""
    pull = forge.subject(lease["repo"], number, token)
    with store.transaction(conn):
        subjects.record(conn, pull, SOURCE)
        releases.claim(conn, lease["id"], pull.subject_key)


def _escalate(conn: sqlite3.Connection, lease: dict[str, Any]) -> None:
    """Open Prime's item for the lease that stopped its repo's cuts, once per lease; the caller holds the
    transaction."""
    subject = f"{lease['repo']}@{lease['version']}/cut-{lease['id']}"
    if store.item_by_subject(conn, subject) is not None:
        return
    why = lease["ended_why"]
    if why == "dispatch-failed":
        why = f"its last {DISPATCHES} dispatches failed"
    fields = {
        "kind": Kind.STORY,
        "state": State.QUEUED,
        "subject_key": subject,
        "task": (
            f"The Desk stopped cutting {lease['repo']}: its release {lease['version']} ended {why}. Find "
            f"why, then `ashigaru mark release-now --set {lease['repo']}` to let it cut again, or cut it "
            "by hand."
        ),
        "done_when": f"{lease['repo']} releases again",
        "repo": lease["repo"],
        "lane": Lane.PRIME,
        "mode": Mode.AUTO,
        "size": SIZE,
        "extra": {"source": SOURCE, "lease": lease["id"]},
    }
    store.insert_item(conn, fields, ACTOR, SOURCE)


def _cleared(conn: sqlite3.Connection, repo: str) -> None:
    """Drop the repo from `release-now` and HELD once its release is cut."""
    with store.transaction(conn):
        now, _ = _now_repos(conn)
        if repo in now:
            store.set_mark(conn, NOW, " ".join(sorted(now - {repo})), ACTOR)
        held = store.json_mark(conn, HELD)
        if held.pop(repo, None) is not None:
            store.set_mark(conn, HELD, json.dumps(held, sort_keys=True), ACTOR)


def refusal(pull: Any, repo: str, sha: str, version: str, required: dict[str, Any] | None) -> str | None:
    """Why the release PR is left for Prime, or None when the Desk may merge it."""
    failing = sorted(name for name, verdict in (required or {}).items() if verdict not in PASSED)
    flagged = sorted(FLAGS & pull.labels)
    branch = BRANCH.format(version=version)
    reasons = (
        (not pull.open or pull.draft, "not open, or a draft"),
        (pull.head_sha != sha, "its head moved"),
        (pull.head_ref != branch, f"it is not from {branch}"),
        (pull.head_repo != repo.lower(), f"its branch is not in {repo.lower()}: a fork's"),
        (required is None, "the required checks could not be read"),
        (bool(failing), f"required checks not green: {', '.join(failing)}"),
        (bool(flagged), f"flagged {', '.join(flagged)}"),
        (bool(pull.changes_requested), f"changes requested by {', '.join(sorted(pull.changes_requested))}"),
    )
    return next((why for refused, why in reasons if refused), None)


def _merge(
    conn: sqlite3.Connection, forge: Cutting, token: Token, row: sqlite3.Row, authors: frozenset[str]
) -> bool:
    """Judge one lease's release PR and merge it when `refusal` passes and its author is a bot in
    `authors`; True when it merged."""
    where = forge.locate(row["pr"])
    if where is None:
        return False
    repo, number = where
    why = None if forge.can_merge(token) else "the Desk holds no App to mint a merge token with"
    if why is None:
        pull = forge.pull(repo, number, token)
        try:
            _, required = forge.required(repo, row["sha"], pull.base, token)
        except (OSError, ValueError) as error:
            LOG.warning("required checks of %s unread: %s", row["pr"], writeback.failed(error))
            required = None
        why = refusal(pull, repo, row["sha"], row["version"], required)
        if why is None and not (pull.author.endswith(BOT) and pull.author in authors):
            why = f"its author {pull.author} is not a trusted bot"
    if why is None and not forge.merge(repo, number, row["sha"], token):
        why = "the forge would not merge it"
    with store.transaction(conn):
        judged = {"sha": row["sha"], "at": store.now(), "merged": why is None, "why": why}
        conn.execute(SET_JUDGED, (json.dumps(judged), row["id"]))
        if why is None:
            releases.end(conn, row["id"], ACTOR, "merged", row["pr"])
    return why is None


def _commits(conn: sqlite3.Connection, forge: Cutting, token: Token, started: datetime) -> list[str]:
    """Read the commit each merged lease's PR merged as; returns what failed, by PR."""
    since = (started - HANDED).strftime("%Y-%m-%dT%H:%M:%SZ")
    errors = []
    for row in conn.execute(UNREAD, {"since": since}).fetchall():
        where = forge.locate(row["pr"])
        try:
            commit = forge.merged_commit(*where, token) if where else None
        except (OSError, ValueError) as error:
            errors.append(f"merged commit of {row['pr']}: {writeback.failed(error)}")
            continue
        if commit:
            with store.transaction(conn):
                conn.execute(SET_COMMIT, (commit, row["id"]))
    return errors


def services(conn: sqlite3.Connection) -> dict[str, str]:
    """The `deploy-services` mark: each repo, lower case, and its container."""
    found = store.json_mark(conn, SERVICES)
    return {str(repo).lower(): str(name) for repo, name in found.items() if isinstance(name, str) and name}


def ticket(service: str, repo: str, commit: str) -> str:
    """The deploy ticket's body, as the deploy robot reads it: those three fields and nothing else."""
    return f"service: {service}\nrepo: {repo}\ncommit: {commit}\n"


def hand_over(conn: sqlite3.Connection, forge: Filing, token: Token) -> tuple[list[str], list[str]]:
    """File a deploy ticket for each merged lease of a registered service. Returns (the tickets filed,
    what failed)."""
    registry, filed, errors = services(conn), [], []
    started = datetime.now(UTC)
    stale = FILING + (started - STALE).strftime("%Y-%m-%dT%H:%M:%SZ")
    since = (started - HANDED).strftime("%Y-%m-%dT%H:%M:%SZ")
    for row in conn.execute(UNFILED, {"stale": stale, "since": since}).fetchall():
        service = registry.get(row["repo"])
        if service is None:
            continue
        with store.transaction(conn):
            claim = {"id": row["id"], "claim": FILING + store.now(), "stale": stale}
            if not conn.execute(CLAIM_DEPLOY, claim).rowcount:
                continue
        subject = f"Deploy {service} {row['version']}"
        try:
            key = forge.find_ticket(DEPLOY_QUEUE, subject, token) or forge.file_ticket(
                DEPLOY_QUEUE, subject, ticket(service, row["repo"], row["merged_commit"]), token
            )
        except (OSError, ValueError) as error:  # it may have been filed: the claim stands until STALE
            errors.append(f"deploy ticket for {row['repo']} {row['version']}: {writeback.failed(error)}")
            continue
        with store.transaction(conn):
            conn.execute(SET_DEPLOY, (key, row["id"]))
        filed.append(key)
    return filed, errors


def release(
    conn: sqlite3.Connection, forge: Cutting, token: Token, authors: frozenset[str]
) -> tuple[list[str], list[str]]:
    """Cut each due repo, merge each green release PR a bot in `authors` opened, and read the commits
    merged leases merged as. Returns (the versions cut and PRs merged, what failed)."""
    done: list[str] = []
    errors: list[str] = []
    started = datetime.now(UTC)
    errors += _stalls(conn, forge, token, started)
    _escalations(conn)
    for repo, rows in due(conn, started).items():
        try:
            if version := _cut(conn, forge, token, repo, rows):
                done.append(f"{repo} {version}")
        except (OSError, ValueError) as error:
            errors.append(f"cut {repo}: {writeback.failed(error)}")
    for row in conn.execute(MERGING).fetchall():
        try:
            if _merge(conn, forge, token, row, authors):
                done.append(row["pr"])
        except (OSError, ValueError) as error:
            errors.append(f"merge {row['pr']}: {writeback.failed(error)}")
    errors += _commits(conn, forge, token, started)
    return done, errors


def _stalls(conn: sqlite3.Connection, forge: Cutting, token: Token, started: datetime) -> list[str]:
    """End each Desk lease in flight STALL with no release PR as `stalled`, unless the forge shows its
    PR open (then it is adopted); returns what failed, by lease."""
    errors = []
    before = (started - STALL).strftime("%Y-%m-%dT%H:%M:%SZ")
    for lease in conn.execute(STALLED, {"before": before}).fetchall():
        try:
            if number := forge.release_pull(lease["repo"], lease["version"], token):
                _adopt(conn, forge, token, lease, number)
                continue
        except (OSError, ValueError) as error:
            errors.append(f"stalled {lease['repo']} {lease['version']}: {writeback.failed(error)}")
            continue
        with store.transaction(conn):
            releases.end(conn, lease["id"], ACTOR, "stalled")
    return errors


def _escalations(conn: sqlite3.Connection) -> None:
    """Open Prime's item for each repo whose cuts stopped (`_stopped`), once per lease."""
    now, asked_at = _now_repos(conn)
    repos = [
        row[0] for row in conn.execute(f"SELECT DISTINCT repo FROM releases WHERE started_by = '{ACTOR}'")
    ]
    with store.transaction(conn):
        for repo in repos:
            if (lease := _stopped(conn, repo, asked_at if repo in now else None)) is not None:
                _escalate(conn, lease)


def run(
    conn: sqlite3.Connection, forge: Forge, token: Token, authors: frozenset[str] = frozenset()
) -> tuple[list[str], list[str]]:
    """One pass for this forge: `release` on a forge that cuts, merging only a release PR a bot in
    `authors` (the forge's trusted authors) opened; `hand_over` on one that files. Returns (what it
    did: versions cut, PRs merged, tickets filed; what failed). Nothing while the mark is off."""
    if not enabled(conn):
        return [], []
    passes = [release(conn, forge, token, authors)] if isinstance(forge, Cutting) else []
    if isinstance(forge, Filing):
        passes.append(hand_over(conn, forge, token))
    done = [each for did, _ in passes for each in did]
    errors = [each for _, failed in passes for each in failed]
    for error in errors:
        LOG.warning("release cuts: %s", error)
    return done, errors


def trusting(authors: Mapping[str, frozenset[str]]) -> writeback.Step:
    """`run` as the cutter's writeback.Step, each forge's pass given that forge's trusted authors."""

    def step(conn: sqlite3.Connection, forge: Forge, token: Token) -> tuple[list[str], list[str]]:
        return run(conn, forge, token, authors.get(forge.name, frozenset()))

    return step


KICKS: list[Callable[[], None]] = []
"""The running Desk's cutter, a writeback.Finisher over `run`, while it runs: what `kick` wakes."""


def kick() -> None:
    """Wake the cutter: a delivery may have drained a queue or turned a release PR green."""
    writeback.kick(KICKS)
