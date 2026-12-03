"""The nine duplicate items of 2026-11-29, replayed through the webhook: each now ends as one item.

Their four shapes: a seat's PR in another repo than its item's, the app's release PR opened without an
id and edited to add one, a release PR cut again after the first closed, and a second PR for an item
that already has one. Each scenario holds a seat's item, then delivers what GitHub sent, and asserts
that the item is the only open one and owns every subject.
"""

import sqlite3
from collections.abc import Iterator
from http.client import OK
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_desk_webhooks import BOT, FORK_HEAD, SECRET, Permissions, deliver, payload

from ashigaru.desk import intake, store
from ashigaru.desk.api import create_app
from ashigaru.desk.forges import github

SEAT = "Exedore 2 - Max"
HOME = "crunchtools/claude"
"""The repo the seat's item is in."""
ELSEWHERE = "crunchtools/sdlc"
WRITER = "fatherlinux"
SECOND = "2026-11-29T12:00:00Z"
"""A later forge time than the fixture's, for an edit."""


@pytest.fixture
def desk(db: Path, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """The Desk as it runs: GitHub says the writer writes, and the app's bot is a trusted author."""
    monkeypatch.setattr(github.urllib.request, "urlopen", Permissions(**{WRITER: "write"}))
    app = create_app(
        db,
        webhook_secrets={"github": [SECRET]},
        forge_tokens={"github": "token"},
        forge_authors={"github": [BOT]},
    )
    with TestClient(app) as client:
        yield client


def item(conn: sqlite3.Connection, **fields: Any) -> str:
    """The seat's open item in HOME, as the Desk held it when its PRs arrived."""
    row = {"task": "work", "repo": HOME, "seat": SEAT, "state": "working", "mode": "auto", **fields}
    with store.transaction(conn):
        return store.insert_item(conn, row, "Josui Prime")


class Deliveries:
    """Numbered deliveries, so each is a new one the receiver does not dedupe."""

    def __init__(self, client: TestClient) -> None:
        self.client = client
        self.sent = 0

    def pr(
        self,
        number: int,
        action: str = "opened",
        repo: str = HOME,
        by: str = WRITER,
        **fields: Any,
    ) -> None:
        pull = {
            "number": number,
            "html_url": f"https://github.com/{repo}/pull/{number}",
            "user": {"login": by},
            "head": {"sha": FORK_HEAD, "ref": fields.pop("ref", "main")},
            "body": fields.pop("body", ""),
            **fields,
        }
        body = {
            **payload("pull_request", **pull),
            "action": action,
            "number": number,
            "repository": {"full_name": repo},
            "sender": {"login": by},
        }
        self.sent += 1
        assert deliver(self.client, "pull_request", body, f"d-{self.sent}").status_code == OK


def owned(conn: sqlite3.Connection, *subjects: str) -> tuple[list[str], set[str | None]]:
    """The open items, and the items that own the subjects: one item is ([aN], {aN})."""
    open_items = [
        row["id"] for row in store.list_items(conn) if row["state"] not in {"done", "wontdo", "abandoned"}
    ]
    return open_items, {intake.by_pr(conn, key) for key in subjects}


def test_1_a_seats_pr_in_another_repo_by_trailer(desk: TestClient, conn: sqlite3.Connection) -> None:
    work = item(conn)
    Deliveries(desk).pr(40, repo=ELSEWHERE, body=f"Fixes it.\n\nAshigaru-Item: {work}")
    assert owned(conn, f"{ELSEWHERE}#40") == ([work], {work})
    assert (store.get_item(conn, work) or {})["pr"] == f"{ELSEWHERE}#40"


def test_2_a_seats_pr_in_another_repo_by_title_and_branch(desk: TestClient, conn: sqlite3.Connection) -> None:
    work = item(conn)
    Deliveries(desk).pr(41, repo=ELSEWHERE, title=f"fix: the gate ({work})", ref=f"fix/{work}-gate")
    assert owned(conn, f"{ELSEWHERE}#41") == ([work], {work})


def test_3_the_apps_release_pr_opened_without_an_id_then_titled(
    desk: TestClient, conn: sqlite3.Connection
) -> None:
    work = item(conn, seat=None, state="queued")
    send = Deliveries(desk)
    send.pr(50, by=BOT, title="chore: release 1.26.0", ref="ashigaru/release-1.26.0")
    assert store.item_by_subject(conn, f"{HOME}#50") is None, "the release PR is no item's review"
    assert [row["subject_key"] for row in intake.unlinked(conn)] == [f"{HOME}#50"]
    send.pr(
        50,
        "edited",
        by=BOT,
        title=f"chore: release 1.26.0 ({work})",
        ref="ashigaru/release-1.26.0",
        updated_at=SECOND,
    )
    assert owned(conn, f"{HOME}#50") == ([work], {work})


def test_4_the_apps_release_pr_given_a_trailer_while_a_seat_works_the_repo(
    desk: TestClient, conn: sqlite3.Connection
) -> None:
    work = item(conn, pr=f"{HOME}#49")
    send = Deliveries(desk)
    body = "Release 1.25.0, from chore/release-1.25.0 at 8d16b13. On merge."
    send.pr(51, by=BOT, title="chore: release 1.25.0", body=body, ref="ashigaru/release-1.25.0")
    send.pr(
        51,
        "edited",
        by=BOT,
        body=f"{body}\n\nAshigaru-Item: {work}",
        ref="ashigaru/release-1.25.0",
        updated_at=SECOND,
    )
    assert owned(conn, f"{HOME}#49", f"{HOME}#51") == ([work], {work})
    assert (store.get_item(conn, work) or {})["pr"] == f"{HOME}#49", "the code PR stays the item's pr"


def test_5_a_release_pr_naming_an_item_that_has_a_pr(desk: TestClient, conn: sqlite3.Connection) -> None:
    work = item(conn, pr=f"{HOME}#52")
    Deliveries(desk).pr(53, by=BOT, body=f"Release.\n\nAshigaru-Item: {work}", ref="ashigaru/release-2.0.0")
    assert owned(conn, f"{HOME}#52", f"{HOME}#53") == ([work], {work})


def test_6_a_release_pr_cut_again_after_the_first_closed(desk: TestClient, conn: sqlite3.Connection) -> None:
    work = item(conn, seat=None, state="queued")
    send = Deliveries(desk)
    send.pr(60, by=BOT, title=f"chore: release 1.27.0 ({work})", ref="ashigaru/release-1.27.0")
    send.pr(60, "closed", by=BOT, title=f"chore: release 1.27.0 ({work})", state="closed", updated_at=SECOND)
    send.pr(61, by=BOT, title=f"chore: release 1.27.0 ({work})", ref="ashigaru/release-1.27.0")
    assert owned(conn, f"{HOME}#60", f"{HOME}#61") == ([work], {work})
    assert (store.get_item(conn, work) or {})["pr"] == f"{HOME}#61", "the replacement is the pr"


def test_6_cut_again_before_the_first_closed_moves_the_pr_when_it_closes(
    desk: TestClient, conn: sqlite3.Connection
) -> None:
    work = item(conn)
    send = Deliveries(desk)
    title = f"chore: release 1.27.0 ({work})"
    send.pr(62, by=BOT, title=title, ref="ashigaru/release-1.27.0")
    send.pr(63, by=BOT, title=title, ref="ashigaru/release-1.27.0")
    assert (store.get_item(conn, work) or {})["pr"] == f"{HOME}#62", "both open: the first stays the pr"
    send.pr(62, "closed", by=BOT, title=title, state="closed", updated_at=SECOND)
    assert owned(conn, f"{HOME}#62", f"{HOME}#63") == ([work], {work})
    assert (store.get_item(conn, work) or {})["pr"] == f"{HOME}#63"
    moved = [event for event in store.events(conn, work) if event["patch"].get("pr") == f"{HOME}#63"]
    assert [(event["actor"], event["source"]) for event in moved] == [("desk", "subject")]


def test_6_a_pr_closed_unmerged_with_no_replacement_stays_the_pr(
    desk: TestClient, conn: sqlite3.Connection
) -> None:
    work = item(conn)
    send = Deliveries(desk)
    send.pr(64, title=f"fix: it ({work})")
    send.pr(64, "closed", title=f"fix: it ({work})", state="closed", updated_at=SECOND)
    assert (store.get_item(conn, work) or {})["pr"] == f"{HOME}#64"


def test_7_a_seats_second_pr_in_the_same_repo(desk: TestClient, conn: sqlite3.Connection) -> None:
    work = item(conn, pr=f"{HOME}#70")
    Deliveries(desk).pr(71, ref=f"fix/{work}-follow-up", title=f"fix: follow-up ({work})")
    assert owned(conn, f"{HOME}#70", f"{HOME}#71") == ([work], {work})


def test_8_a_seats_second_pr_in_another_repo(desk: TestClient, conn: sqlite3.Connection) -> None:
    work = item(conn, pr=f"{HOME}#80")
    Deliveries(desk).pr(81, repo=ELSEWHERE, body=f"Ashigaru-Item: {work}")
    assert owned(conn, f"{HOME}#80", f"{ELSEWHERE}#81") == ([work], {work})
    linked = [event["patch"] for event in store.events(conn, work)][-1]
    assert linked == {"linked": f"{ELSEWHERE}#81"}, "the cross-repo link is in the item's history"


def test_9_a_titled_release_pr_edited_pushed_and_merged_stays_one_item(
    desk: TestClient, conn: sqlite3.Connection
) -> None:
    work = item(conn, pr=f"{HOME}#90")
    send = Deliveries(desk)
    title = f"chore: release 1.28.0 ({work})"
    send.pr(91, by=BOT, title=title, ref="ashigaru/release-1.28.0")
    send.pr(91, "edited", by=BOT, title=title, body="notes", updated_at=SECOND)
    send.pr(91, "closed", by=BOT, title=title, state="closed", merged=True, updated_at="2026-11-29T13:00:00Z")
    assert owned(conn, f"{HOME}#90", f"{HOME}#91") == ([work], {work})
    assert (store.get_item(conn, work) or {})["landed_at"], "its release merging lands the seat's item"


def test_a_strangers_pr_naming_the_item_is_still_its_own(desk: TestClient, conn: sqlite3.Connection) -> None:
    work = item(conn)
    Deliveries(desk).pr(99, by="stranger", body=f"Ashigaru-Item: {work}")
    assert intake.by_pr(conn, f"{HOME}#99") != work
    assert (store.get_item(conn, work) or {})["pr"] is None
