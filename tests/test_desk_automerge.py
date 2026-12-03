"""Auto-merge: the Desk merges a seat's small, clean, green PR itself behind the `automerge` mark, and
leaves the rest for Prime with the reason recorded on the item."""

import sqlite3
from typing import Any

import pytest
from conftest import record, up_seat
from fastapi.testclient import TestClient

from ashigaru.desk import automerge, store
from ashigaru.desk.forges import Pull
from ashigaru.desk.forges.github import GitHub
from ashigaru.desk.model import Verdict

SEAT = "Exedore 1 - Max"
REPO, SHA = "example-org/widgets", "a" * 40
PR = f"{REPO}#77"


class Forge(GitHub):
    """GitHub with the PR, its required checks, its author's permission and the merge in hand."""

    def __init__(self, **pull: Any) -> None:
        self.pr = Pull(**{"author": "a-writer", "head_sha": SHA, "base": "main", "changed": 40, "open": True,
                          "draft": False, "gatehouse": Verdict.SUCCESS, **pull})  # fmt: skip
        self.requires: dict[str, Verdict] = {"sdlc ci": Verdict.SUCCESS}
        self.writer = True
        self.minting = True
        self.merges = True
        self.branches: list[str | None] = []
        self.merged: list[tuple[str, int, str]] = []

    def can_merge(self, token: Any) -> bool:
        return self.minting

    def pull(self, repo: str, number: int, token: Any) -> Pull:
        return self.pr

    def required(self, repo: str, sha: str, branch: str | None, token: Any) -> tuple[str, dict[str, Verdict]]:
        self.branches.append(branch)
        return branch or "main", self.requires

    def may_write(self, repo: str, account: str, token: Any) -> bool:
        return self.writer

    def merge(self, repo: str, number: int, sha: str, token: Any) -> bool:
        self.merged.append((repo, number, sha))
        return self.merges


@pytest.fixture
def work(client: TestClient, conn: sqlite3.Connection) -> str:
    """An auto item a seat holds, whose open PR's head passes every check the Desk holds."""
    up_seat(conn, SEAT, lane="exedore-max")
    made = str(record(client, {"task": "t", "lane": "exedore-max", "assign": {"seat": SEAT}}).json()["id"])
    conn.execute("UPDATE items SET pr = ?, mode = 'auto' WHERE id = ?", (PR, made))
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, draft, source, seen_at)"
        " VALUES (?, ?, 'story', 'open', ?, 0, 'test', 'x')",
        (PR, REPO, SHA),
    )
    check(conn, "ci")
    return made


def check(conn: sqlite3.Connection, name: str, verdict: str = "success") -> None:
    store.write_check(
        conn,
        {"repo": REPO, "sha": SHA, "key": name, "name": name, "verdict": verdict, "run": "1",
         "url": None, "source": "github", "updated_at": store.now()},
    )  # fmt: skip


def switch(conn: sqlite3.Connection, value: str) -> None:
    store.set_mark(conn, automerge.MARK, value, "Josui Prime")


def outcome(conn: sqlite3.Connection, item: str) -> dict[str, Any] | None:
    found = store.get_item(conn, item)
    assert found is not None
    return found["extra"].get(automerge.MARK)


def test_a_small_clean_green_pr_by_a_seat_is_merged(conn: sqlite3.Connection, work: str) -> None:
    forge = Forge()
    switch(conn, "on")
    assert automerge.run(conn, forge, "token") == ([work], [])
    assert forge.merged == [(REPO, 77, SHA)]
    found = outcome(conn, work)
    assert found is not None and (found["sha"], found["merged"], found["why"]) == (SHA, True, None)
    assert automerge.run(conn, forge, "token") == ([], [])  # judged once per head


def test_a_pr_over_the_size_rule_is_left_for_prime(conn: sqlite3.Connection, work: str) -> None:
    forge = Forge(changed=automerge.MAX_LINES)
    switch(conn, "on")
    assert automerge.run(conn, forge, "token") == ([], [])
    assert forge.merged == []
    found = outcome(conn, work)
    assert found is not None and found["merged"] is False
    assert found["why"] == f"{automerge.MAX_LINES} changed lines, not under {automerge.MAX_LINES}"


@pytest.mark.parametrize("value", [None, "off", "yes"])
def test_the_mark_is_the_off_switch(conn: sqlite3.Connection, work: str, value: str | None) -> None:
    forge = Forge()
    if value is not None:
        switch(conn, value)
    assert automerge.run(conn, forge, "token") == ([], [])
    assert forge.merged == [] and outcome(conn, work) is None


def test_a_gatehouse_finding_answered_later_still_merges(conn: sqlite3.Connection, work: str) -> None:
    forge = Forge(gatehouse=Verdict.FAILURE)
    switch(conn, "on")
    assert automerge.run(conn, forge, "token") == ([], [])
    assert automerge.run(conn, forge, "token") == ([], [])  # nothing new landed: not asked again
    forge.pr = Forge().pr
    conn.execute("UPDATE ci_checks SET received_at = '9999-01-01T00:00:00Z'")  # the re-run landed
    assert automerge.run(conn, forge, "token") == ([work], [])


def test_a_pr_with_a_check_not_green_on_the_desk_is_not_due(conn: sqlite3.Connection, work: str) -> None:
    check(conn, "lint", "pending")
    switch(conn, "on")
    assert automerge.run(conn, Forge(), "token") == ([], [])
    assert outcome(conn, work) is None


@pytest.mark.parametrize(
    ("pull", "required", "writes", "why"),
    [
        ({}, {"sdlc ci": Verdict.FAILURE}, True, "required checks not green: sdlc ci"),
        ({}, None, True, "the required checks could not be read"),
        ({"gatehouse": None}, {}, True, "Gatehouse has open findings or has not reported"),
        ({"gatehouse": Verdict.SKIPPED}, {}, True, "Gatehouse has open findings or has not reported"),
        ({"gatehouse": Verdict.NEUTRAL}, {}, True, "Gatehouse has open findings or has not reported"),
        ({"unread": ("desk.db",)}, {}, True, "files with no diff to read (binary?): desk.db"),
        ({"changes_requested": frozenset({"b", "a"})}, {}, True, "changes requested by a, b"),
        ({"labels": frozenset({"needs-human"})}, {}, True, "flagged needs-human"),
        ({}, {}, False, "its author a-writer is not a trusted seat"),
        ({"head_sha": "b" * 40}, {}, True, "its head moved"),
        ({"draft": True}, {}, True, "not open, or a draft"),
        ({"changed": automerge.MAX_LINES - 1}, {}, True, None),
    ],
)
def test_refusal(
    pull: dict[str, Any], required: dict[str, Verdict] | None, writes: bool, why: str | None
) -> None:
    assert automerge.refusal(Forge(**pull).pr, SHA, required, writes) == why


def review(conn: sqlite3.Connection, of: str, state: str = "queued", linked: bool = True) -> str:
    """A second-seat review of the PR: filed under `of` by the Desk, or by hand with no link."""
    fields: dict[str, Any] = {"task": "review", "state": state, "ref": PR}
    if linked:
        fields |= {"filed_under": of, "extra": {"second_seat": {"of": of, "pr": PR}}}
    with store.transaction(conn):
        return str(store.insert_item(conn, fields, "desk"))


def tier(conn: sqlite3.Connection, item: str, value: str) -> None:
    conn.execute("UPDATE items SET extra = json_set(extra, '$.triage.review', ?) WHERE id = ?", (value, item))


def test_an_open_second_seat_review_holds_the_pr(conn: sqlite3.Connection, work: str) -> None:
    made = review(conn, work)
    switch(conn, "on")
    assert automerge.run(conn, Forge(), "token") == ([], [])
    conn.execute("UPDATE items SET state = 'done' WHERE id = ?", (made,))
    assert automerge.run(conn, Forge(), "token") == ([work], [])


@pytest.mark.parametrize(
    ("state", "linked", "merges"),
    [
        (None, True, False),  # never filed
        ("done", False, False),  # filed by hand, not linked to the item
        ("wontdo", True, False),
        ("abandoned", True, False),
        ("done", True, True),
    ],
)
def test_a_gatehouse_ai_item_needs_its_second_seat_review_done(
    conn: sqlite3.Connection, work: str, state: str | None, linked: bool, merges: bool
) -> None:
    tier(conn, work, "gatehouse+ai")
    if state is not None:
        review(conn, work, state, linked)
    switch(conn, "on")
    assert automerge.run(conn, Forge(), "token") == (([work] if merges else []), [])


def test_changes_requested_are_read_from_the_forge_at_merge_time(conn: sqlite3.Connection, work: str) -> None:
    conn.execute("UPDATE subjects SET review = 'approved'")  # the Desk's last-seen review is stale
    forge = Forge(changes_requested=frozenset({"a-reviewer"}))
    switch(conn, "on")
    assert automerge.run(conn, forge, "token") == ([], [])
    assert forge.merged == []
    found = outcome(conn, work)
    assert found is not None and found["why"] == "changes requested by a-reviewer"


def test_required_checks_are_read_for_the_prs_base_branch(conn: sqlite3.Connection, work: str) -> None:
    forge = Forge(base="release-2")
    switch(conn, "on")
    assert automerge.run(conn, forge, "token") == ([work], [])
    assert forge.branches == ["release-2"]


def test_a_desk_on_a_plain_token_never_merges(conn: sqlite3.Connection, work: str) -> None:
    forge = Forge()
    forge.minting = False
    switch(conn, "on")
    assert automerge.run(conn, forge, "token") == ([], [])
    assert forge.merged == []
    found = outcome(conn, work)
    assert found is not None and found["why"] == automerge.PLAIN


def test_a_blocked_item_is_never_merged(
    conn: sqlite3.Connection, work: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn.execute("UPDATE items SET state = 'blocked' WHERE id = ?", (work,))
    switch(conn, "on")
    forge = Forge()
    assert automerge.run(conn, forge, "token") == ([], [])
    assert outcome(conn, work) is None
    conn.execute("UPDATE items SET state = 'working' WHERE id = ?", (work,))
    judge = automerge._judge

    def blocked_meanwhile(*args: Any) -> str | None:
        conn.execute("UPDATE items SET state = 'blocked' WHERE id = ?", (work,))
        return judge(*args)

    monkeypatch.setattr(automerge, "_judge", blocked_meanwhile)
    assert automerge.run(conn, forge, "token") == ([], [])
    assert forge.merged == []
    found = outcome(conn, work)
    assert found is not None and found["why"] == "its item was blocked or let go meanwhile"


def test_a_merge_once_recorded_is_never_written_over(conn: sqlite3.Connection, work: str) -> None:
    switch(conn, "on")
    assert automerge.run(conn, Forge(), "token") == ([work], [])
    loser = Forge()
    loser.merges = False  # the other pass judged it too, and the forge 405s its merge
    conn.execute("UPDATE ci_checks SET received_at = '9999-01-01T00:00:00Z'")
    assert automerge.run(conn, loser, "token") == ([], [])
    found = outcome(conn, work)
    assert found is not None and (found["merged"], found["why"]) == (True, None)
