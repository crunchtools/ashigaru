"""Cuts: the Desk cuts a repo's release once its queue drains, merges the bot's green release PR, and files
the deploy ticket for the commit it merged as, behind the `release-cuts` mark."""

import dataclasses
import json
import sqlite3
from collections.abc import Mapping
from typing import Any

import pytest
from conftest import record
from fastapi.testclient import TestClient

from ashigaru.desk import cuts, intake, releases, store, subjects, sweep
from ashigaru.desk.forges import IntakeItem, Pull, Tree
from ashigaru.desk.forges.github import GitHub
from ashigaru.desk.forges.rt import RT
from ashigaru.desk.model import Kind, Verdict

REPO = "example-org/widgets"
BOT = "ashigaru-example[bot]"
AUTHORS = frozenset({BOT})
HEAD, MERGED = "b" * 40, "c" * 40
RELEASED_AT, MERGED_AT = "2026-11-01T00:00:00Z", "2026-11-20T00:00:00Z"
CHANGELOG = """# Changelog

## [Unreleased]

### Added

- A widget.

## [1.2.0] - 2026-11-01

- First.
"""
FILES = {"pyproject.toml": '[project]\nname = "widgets"\nversion = "1.2.0"\n', "CHANGELOG.md": CHANGELOG}


class Forge(GitHub):
    """GitHub with the repo's tree, its latest release, the dispatch, the release PR and the merge in hand."""

    def __init__(self, files: Mapping[str, str] = FILES) -> None:
        self.files = dict(files)
        self.since: str | None = RELEASED_AT
        self.dispatching = True
        self.refuse = False
        self.dispatched: list[tuple[str, dict[str, str]]] = []
        self.pr = Pull(author=BOT, head_sha=HEAD, base="main", changed=4, open=True, draft=False,
                       head_ref="ashigaru/release-1.3.0", head_repo=REPO)  # fmt: skip
        self.requires: dict[str, Verdict] = {"sdlc ci": Verdict.SUCCESS}
        self.merged: list[tuple[str, int, str]] = []
        self.trees = 0

    def released_at(self, repo: str, token: Any) -> str | None:
        return self.since

    def tree(self, repo: str, token: Any) -> Tree:
        self.trees += 1
        return self.files.get, tuple(self.files)

    def can_dispatch(self, token: Any) -> bool:
        return self.dispatching

    def dispatch(self, repo: str, inputs: Mapping[str, str], token: Any) -> None:
        if self.refuse:
            raise OSError("422 workflow does not have workflow_dispatch")
        self.dispatched.append((repo, dict(inputs)))

    def can_merge(self, token: Any) -> bool:
        return True

    def pull(self, repo: str, number: int, token: Any) -> Pull:
        return self.pr

    def required(self, repo: str, sha: str, branch: str | None, token: Any) -> tuple[str, dict[str, Verdict]]:
        return branch or "main", self.requires

    def merge(self, repo: str, number: int, sha: str, token: Any) -> bool:
        self.merged.append((repo, number, sha))
        return True

    def merged_commit(self, repo: str, number: int, token: Any) -> str | None:
        return MERGED if self.merged else None


class Tracker(RT):
    """RT taking tickets."""

    def __init__(self) -> None:
        super().__init__()
        self.filed: list[tuple[str, str, str]] = []
        self.down = 0

    def file_ticket(self, queue: str, subject: str, content: str, token: Any) -> str:
        if self.down:
            self.down -= 1
            raise OSError("503 RT is down")
        self.filed.append((queue, subject, content))
        return f"RT#{900 + len(self.filed)}"


def work(client: TestClient, conn: sqlite3.Connection, number: int, state: str = "done") -> str:
    """An item of REPO whose PR #number merged at MERGED_AT, in `state`."""
    made = str(record(client, {"task": f"t{number}", "repo": REPO, "lane": "exedore-max"}).json()["id"])
    pr = f"{REPO}#{number}"
    conn.execute("UPDATE items SET pr = ?, state = ? WHERE id = ?", (pr, state, made))
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, source, source_updated_at, seen_at)"
        " VALUES (?, ?, 'story', 'merged', ?, 'test', ?, ?)",
        (pr, REPO, "d" * 40, MERGED_AT, MERGED_AT),
    )
    return made


def switch(conn: sqlite3.Connection, value: str = "on") -> None:
    store.set_mark(conn, cuts.MARK, value, "Josui Prime")


def release_pr(state: str = "open") -> IntakeItem:
    """The bot's release PR for 1.3.0, as its delivery maps."""
    return IntakeItem(
        subject_key=f"{REPO}#90", title="chore: release 1.3.0", ref=f"https://github.com/{REPO}/pull/90",
        source="github", repo=REPO, kind=Kind.STORY, closed=state != "open", merged=state == "merged",
        author=BOT, author_writes=True, head=HEAD, head_ref="ashigaru/release-1.3.0", updated_at=store.now(),
    )  # fmt: skip


def deliver(conn: sqlite3.Connection, item: IntakeItem) -> str | None:
    """One webhook delivery, as webhooks.apply runs it: intake, then the subject recorded and settled."""
    with store.transaction(conn):
        placed = intake.upsert(conn, item)
        if subjects.record(conn, item, "webhook"):
            subjects.settle(conn, item.subject_key)
    return placed


def green(conn: sqlite3.Connection, verdict: str = "success") -> None:
    store.write_check(
        conn,
        {"repo": REPO, "sha": HEAD, "key": "ci", "name": "ci", "verdict": verdict, "run": "1",
         "url": None, "source": "github", "updated_at": store.now()},
    )  # fmt: skip


def lease(conn: sqlite3.Connection) -> dict[str, Any]:
    (found,) = releases.leases(conn, include_ended=True)
    return found


def test_from_the_last_merge_to_a_filed_deploy_ticket(client: TestClient, conn: sqlite3.Connection) -> None:
    first, last = work(client, conn, 11), work(client, conn, 12, state="working")
    store.set_mark(conn, cuts.SERVICES, json.dumps({REPO: "widgets-web"}), "Josui Prime")
    switch(conn)
    forge, tracker = Forge(), Tracker()

    assert cuts.run(conn, forge, "token", AUTHORS) == ([], []), "the repo's queue has not drained"
    assert forge.dispatched == [] and forge.trees == 0

    conn.execute("UPDATE items SET state = 'done' WHERE id = ?", (last,))  # the last merge lands, wrapped
    assert cuts.run(conn, forge, "token", AUTHORS) == ([f"{REPO} 1.3.0"], [])
    includes = f"Includes: {first}, {last}"
    assert forge.dispatched == [(REPO, {"version": "1.3.0", "item": last, "includes": includes})]
    taken = lease(conn)
    assert (taken["version"], taken["item"], taken["children"], taken["ended_at"]) == (
        "1.3.0",
        last,
        [first, last],
        None,
    )
    assert cuts.run(conn, forge, "token", AUTHORS) == ([], []), "one release in flight"

    assert deliver(conn, release_pr()) == last, "the bot's PR is the lease's"
    assert lease(conn)["pr"] == f"{REPO}#90"
    green(conn, "pending")
    assert cuts.run(conn, forge, "token", AUTHORS) == ([], []) and forge.merged == [], "not green yet"
    green(conn)
    assert cuts.run(conn, forge, "token", AUTHORS) == ([f"{REPO}#90"], [])
    assert forge.merged == [(REPO, 90, HEAD)]
    ended = lease(conn)
    assert (ended["ended_why"], ended["merged_commit"], ended["deploy"]) == ("merged", MERGED, None)

    assert cuts.run(conn, tracker, "token") == (["RT#901"], [])
    body = f"service: widgets-web\nrepo: {REPO}\ncommit: {MERGED}\n"
    assert tracker.filed == [("Deploy", "Deploy widgets-web 1.3.0", body)]
    assert lease(conn)["deploy"] == "RT#901"
    assert cuts.run(conn, tracker, "token") == ([], []), "one ticket per release"
    assert store.release_of(conn, first) == f"{REPO} 1.3.0", "the batch shipped: sealed"
    assert cuts.run(conn, forge, "token", AUTHORS) == ([], []), "nothing left to cut"


@pytest.mark.parametrize("value", [None, "off", "yes"])
def test_the_mark_is_the_off_switch(client: TestClient, conn: sqlite3.Connection, value: str | None) -> None:
    work(client, conn, 11)
    if value is not None:
        switch(conn, value)
    forge = Forge()
    assert cuts.run(conn, forge, "token", AUTHORS) == ([], []) and forge.trees == 0


def test_release_now_skips_the_wait(client: TestClient, conn: sqlite3.Connection) -> None:
    work(client, conn, 11)
    work(client, conn, 12, state="queued")
    switch(conn)
    store.set_mark(conn, cuts.NOW, f"other/repo, {REPO.upper()}", "Scott")
    forge = Forge()
    assert cuts.run(conn, forge, "token", AUTHORS) == ([f"{REPO} 1.3.0"], [])
    assert (store.get_mark(conn, cuts.NOW) or {})["value"] == "other/repo", "asked once, done once"


def test_a_refused_preflight_holds_the_repo_until_its_batch_changes(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work(client, conn, 11)
    switch(conn)
    forge = Forge({**FILES, "CHANGELOG.md": "## [Unreleased]\n\n## [1.2.0]\n"})
    assert cuts.run(conn, forge, "token", AUTHORS) == ([], [])
    held = json.loads((store.get_mark(conn, cuts.HELD) or {})["value"])[REPO]
    assert "nothing under `## [Unreleased]`" in held["why"] and forge.dispatched == []
    assert cuts.run(conn, forge, "token", AUTHORS) == ([], []) and forge.trees == 1, "held: not read again"
    forge.files["CHANGELOG.md"] = CHANGELOG
    work(client, conn, 12)
    assert cuts.run(conn, forge, "token", AUTHORS) == ([f"{REPO} 1.3.0"], []), "a new merge reads it again"
    assert REPO not in json.loads((store.get_mark(conn, cuts.HELD) or {})["value"])


def test_release_now_set_after_a_hold_reads_it_again(client: TestClient, conn: sqlite3.Connection) -> None:
    work(client, conn, 11)
    switch(conn)
    forge = Forge()
    forge.dispatching = False
    assert cuts.run(conn, forge, "token", AUTHORS) == ([], [])
    forge.dispatching = True
    assert cuts.run(conn, forge, "token", AUTHORS) == ([], []), "held"
    conn.execute("UPDATE marks SET value = json_set(value, '$.\"' || ? || '\".at', '2000-01-01T00:00:00Z')"
                 " WHERE name = ?", (REPO, cuts.HELD))  # fmt: skip
    store.set_mark(conn, cuts.NOW, REPO, "Scott")
    assert cuts.run(conn, forge, "token", AUTHORS) == ([f"{REPO} 1.3.0"], [])


def test_nothing_merged_since_the_last_release_is_not_cut(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work(client, conn, 11)
    switch(conn)
    forge = Forge()
    forge.since = "2026-11-30T00:00:00Z"
    assert cuts.run(conn, forge, "token", AUTHORS) == ([], []) and forge.dispatched == []


def test_a_refused_dispatch_ends_the_lease(client: TestClient, conn: sqlite3.Connection) -> None:
    work(client, conn, 11)
    switch(conn)
    forge = Forge()
    forge.refuse = True
    done, errors = cuts.run(conn, forge, "token", AUTHORS)
    assert done == [] and len(errors) == 1 and errors[0].startswith(f"cut {REPO}: ")
    assert lease(conn)["ended_why"] == "dispatch-failed"


@pytest.mark.parametrize(
    ("pull", "required", "why"),
    [
        ({"head_ref": "ashigaru/release-1.3.1"}, {}, "it is not from ashigaru/release-1.3.0"),
        ({"head_repo": "someone/widgets"}, {}, f"its branch is not in {REPO}: a fork's"),
        ({"head_repo": None}, {}, f"its branch is not in {REPO}: a fork's"),
        ({"author": "a-writer"}, {}, "its author a-writer is not a trusted bot"),
        ({"author": "another-app[bot]"}, {}, "its author another-app[bot] is not a trusted bot"),
        ({"labels": frozenset({"needs-human"})}, {}, "flagged needs-human"),
        ({}, {"sdlc ci": Verdict.FAILURE}, "required checks not green: sdlc ci"),
        ({"changes_requested": frozenset({"a"})}, {}, "changes requested by a"),
    ],
)
def test_a_release_pr_that_fails_a_rule_is_left_for_prime(
    client: TestClient, conn: sqlite3.Connection, pull: dict[str, Any], required: dict[str, Verdict], why: str
) -> None:
    work(client, conn, 11)
    switch(conn)
    forge = Forge()
    cuts.run(conn, forge, "token", AUTHORS)
    deliver(conn, release_pr())
    green(conn)
    forge.pr, forge.requires = dataclasses.replace(forge.pr, **pull), required
    assert cuts.run(conn, forge, "token", AUTHORS) == ([], []) and forge.merged == []
    judged = json.loads(lease(conn)["judged"])
    assert (judged["sha"], judged["merged"], judged["why"]) == (HEAD, False, why)
    assert lease(conn)["ended_at"] is None


def test_a_repo_not_in_the_registry_gets_no_ticket(client: TestClient, conn: sqlite3.Connection) -> None:
    work(client, conn, 11)
    switch(conn)
    forge, tracker = Forge(), Tracker()
    cuts.run(conn, forge, "token", AUTHORS)
    deliver(conn, release_pr())
    green(conn)
    cuts.run(conn, forge, "token", AUTHORS)
    assert cuts.run(conn, tracker, "token") == ([], []) and tracker.filed == []


@pytest.mark.parametrize(
    ("now", "body", "version"),
    [
        ("1.2.0", "### Fixed\n- x", "1.2.1"),
        ("1.2.0", "### Added\n- x", "1.3.0"),
        ("1.2.0", "### Removed\n- x", "2.0.0"),
        ("0.4.2", "- BREAKING: x", "0.5.0"),
    ],
)
def test_the_version_is_the_one_the_changelog_calls_for(now: str, body: str, version: str) -> None:
    assert cuts.next_version(now, f"## [Unreleased]\n\n{body}\n\n## [{now}]\n") == version


def test_package_inits_match_from_the_root() -> None:
    paths = ["src/pkg/__init__.py", "pkg/__init__.py", "src/pkg/sub/__init__.py", "tests/x.py"]
    assert cuts.inits(paths) == ["pkg/__init__.py", "src/pkg/__init__.py"]


def test_a_failed_filing_is_filed_again_once(client: TestClient, conn: sqlite3.Connection) -> None:
    work(client, conn, 11)
    store.set_mark(conn, cuts.SERVICES, json.dumps({REPO: "widgets-web"}), "Josui Prime")
    switch(conn)
    forge, tracker = Forge(), Tracker()
    cuts.run(conn, forge, "token", AUTHORS)
    deliver(conn, release_pr())
    green(conn)
    cuts.run(conn, forge, "token", AUTHORS)
    tracker.down = 1
    done, errors = cuts.run(conn, tracker, "token")
    assert (done, errors) == ([], [f"deploy ticket for {REPO} 1.3.0: OSError"])
    assert lease(conn)["deploy"] is None, "the claim is let go"
    assert cuts.run(conn, tracker, "token") == (["RT#901"], [])
    assert cuts.run(conn, tracker, "token") == ([], []) and len(tracker.filed) == 1


def test_a_filing_cut_short_is_taken_again(client: TestClient, conn: sqlite3.Connection) -> None:
    work(client, conn, 11)
    store.set_mark(conn, cuts.SERVICES, json.dumps({REPO: "widgets-web"}), "Josui Prime")
    switch(conn)
    forge, tracker = Forge(), Tracker()
    cuts.run(conn, forge, "token", AUTHORS)
    deliver(conn, release_pr())
    green(conn)
    cuts.run(conn, forge, "token", AUTHORS)
    conn.execute("UPDATE releases SET deploy = ?", (cuts.FILING + store.now(),))
    assert cuts.run(conn, tracker, "token") == ([], []), "another pass is filing it"
    conn.execute("UPDATE releases SET deploy = ?", (cuts.FILING + "2000-01-01T00:00:00Z",))
    assert cuts.run(conn, tracker, "token") == (["RT#901"], []), "the Desk stopped mid-filing"


def test_one_unreadable_commit_leaves_the_others_read(conn: sqlite3.Connection) -> None:
    for number in (1, 2):
        conn.execute(
            "INSERT INTO releases (repo, version, item, started_at, started_by, ended_at, ended_by,"
            " ended_why, pr) VALUES (?, ?, 'a1', ?, 'desk', ?, 'desk', 'merged', ?)",
            (REPO, f"1.{number}.0", store.now(), store.now(), f"{REPO}#{number}"),
        )
    switch(conn)

    class Flaky(Forge):
        def merged_commit(self, repo: str, number: int, token: Any) -> str | None:
            if number == 1:
                raise OSError("502")
            return MERGED

    done, errors = cuts.run(conn, Flaky(), "token", AUTHORS)
    assert errors == [f"merged commit of {REPO}#1: OSError"]
    commits = dict(conn.execute("SELECT pr, merged_commit FROM releases").fetchall())
    assert commits == {f"{REPO}#1": None, f"{REPO}#2": MERGED}


def test_the_cutter_and_the_sweep_pass_each_forges_trusted_authors(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, frozenset[str]]] = []

    def run(conn: sqlite3.Connection, forge: Any, token: Any, authors: frozenset[str] = frozenset()) -> Any:
        seen.append((forge.name, authors))
        return [], []

    monkeypatch.setattr(cuts, "run", run)
    cuts.trusting({"github": AUTHORS})(conn, Forge(), "token")
    cuts.trusting({})(conn, Tracker(), "token")
    sweep._write_back(conn, sweep.Settings(Forge(), "token", "example-org", authors=AUTHORS), sweep.Counts())
    assert seen == [("github", AUTHORS), ("rt", frozenset()), ("github", AUTHORS)]
