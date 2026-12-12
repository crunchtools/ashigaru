"""Board honesty (a2451): the Desk keeps the board in step with the work by rule."""

import sqlite3
from datetime import UTC, datetime, timedelta
from http.client import CONFLICT, OK
from typing import Any

import pytest
from conftest import Keys, up_seat
from fastapi.testclient import TestClient
from test_desk_subjects import JOSUI, PR, SEAT, create, get, merge, pull
from test_desk_webhooks import deliver, hooked, payload

from ashigaru.desk import dispatch, intake, outcomes, store, subjects
from ashigaru.desk.forges import IntakeItem
from ashigaru.desk.model import Kind

__all__ = ["hooked"]

STAMP = "%Y-%m-%dT%H:%M:%SZ"
OTHER = "crunchtools/ashigaru#192"
MERGED_AT = "2026-11-19T10:00:00Z"


def events(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT count(*) FROM events").fetchone()[0])


def at(days: float) -> str:
    return (datetime.strptime(MERGED_AT, STAMP).replace(tzinfo=UTC) + timedelta(days=days)).strftime(STAMP)


def clock(monkeypatch: pytest.MonkeyPatch, stamp: str) -> None:
    monkeypatch.setattr(store, "now", lambda: stamp)


def close(client: TestClient, keys: Keys, item: str, **body: Any) -> Any:
    return client.patch(f"/v1/items/{item}", headers=keys[JOSUI], json=body)


def status(client: TestClient, keys: Keys) -> dict[str, Any]:
    found: dict[str, Any] = client.get("/v1/status", headers=keys[JOSUI]).json()
    return found


def open_issue(client: TestClient, conn: sqlite3.Connection) -> str:
    body = payload("issues", state="open", updated_at=MERGED_AT)
    deliver(client, "issues", {**body, "action": "opened"}, "d-issue")
    return str((store.item_by_subject(conn, f"crunchtools/ashigaru#{body['issue']['number']}") or {})["id"])


# Rule 1: Prime's work is landed, never closed by settling


def test_a_merged_linked_pr_lands_a_seatless_item_and_a_second_read_writes_nothing(
    hooked: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = create(hooked, keys, pr=PR)
    merge(hooked)
    found = get(hooked, keys, item)
    assert (found["state"], found["verified_by"]) == ("queued", None) and found["landed_at"]
    settled = events(conn)
    for _ in range(2):
        status(hooked, keys)
    assert events(conn) == settled


def test_a_prime_lane_items_own_merged_subject_lands_it(hooked: TestClient, keys: Keys) -> None:
    item = create(hooked, keys, subject_key=PR, lane="prime")
    merge(hooked)
    found = get(hooked, keys, item)
    assert (found["state"], found["verified_by"]) == ("queued", None) and found["landed_at"]


def test_a_non_prime_seatless_items_own_merged_subject_still_closes_done(
    hooked: TestClient, keys: Keys
) -> None:
    item = create(hooked, keys, subject_key=PR)
    merge(hooked)
    found = get(hooked, keys, item)
    assert (found["state"], found["verified_by"], found["landed_at"]) == ("done", "desk", None)


def test_a_seats_item_is_still_only_landed(hooked: TestClient, keys: Keys, conn: sqlite3.Connection) -> None:
    up_seat(conn, SEAT, lane="exedore-max")
    item = create(hooked, keys, subject_key=PR)
    assert hooked.post(f"/v1/items/{item}/assign", headers=keys[JOSUI], json={"seat": SEAT}).status_code == OK
    merge(hooked)
    found = get(hooked, keys, item)
    assert (found["state"], found["verified_by"]) == ("assigned", None) and found["landed_at"]


def test_a_seats_item_whose_own_pr_is_open_is_not_landed_by_an_earlier_merged_pr(
    conn: sqlite3.Connection,
) -> None:
    """a2468, a2448's shape: a seat holds the item, its `pr` is open, and the PR it carried before (re-cut
    since) and a release PR naming it have merged. Neither lands it; its own PR merging does."""
    up_seat(conn, SEAT, lane="exedore-max")
    earlier, release, own = (
        "crunchtools/trentina#1039",
        "crunchtools/trentina#1040",
        "crunchtools/trentina#1042",
    )
    put(conn, earlier)
    put(conn, release)
    put(conn, own, state="open")
    item = named(conn, earlier, seat=SEAT, lane="exedore-max", state="working", pr=own)
    with store.transaction(conn):
        store.link_subject(conn, release, item, "test")
        store.link_subject(conn, own, item, "test")
    assert subjects.hygiene(conn) == []
    assert (store.get_item(conn, item) or {})["landed_at"] is None
    conn.execute("UPDATE subjects SET state = 'merged' WHERE subject_key = ?", (own,))
    assert subjects.hygiene(conn) == [item]
    found = store.get_item(conn, item) or {}
    assert (found["state"], found["seat"]) == ("working", SEAT) and found["landed_at"]


def test_a_landed_seatless_item_is_primes_to_close() -> None:
    landed = {"state": "queued", "landed_at": "x", "seat": None, "pr": None, "machine": None}
    assert outcomes.step(landed, "2026-11-19T10:00:00Z") == "landed: Prime to close"


# Rule 2: no close while the PR or the subject is open


def test_closing_an_item_with_an_open_pr_is_refused_unless_forced_with_a_reason(
    hooked: TestClient, keys: Keys
) -> None:
    item = create(hooked, keys, pr=PR)
    pull(hooked, "opened", "d-open")
    refused = close(hooked, keys, item, state="done")
    assert refused.status_code == CONFLICT and refused.json()["code"] == "pr-open"
    assert close(hooked, keys, item, state="done", force=True).status_code == CONFLICT
    forced = close(hooked, keys, item, state="done", force=True, reason="x")
    assert forced.status_code == OK and f"closed with {PR} open: x" in forced.json()["note"]
    assert get(hooked, keys, item)["state"] == "done"


@pytest.mark.parametrize("state", ["wontdo", "done"])
def test_an_item_whose_own_issue_is_open_cannot_close_until_the_issue_does(
    hooked: TestClient, keys: Keys, conn: sqlite3.Connection, state: str
) -> None:
    item = open_issue(hooked, conn)
    key = (store.get_item(conn, item) or {})["subject_key"]
    refused = close(hooked, keys, item, state=state)
    assert refused.status_code == CONFLICT and refused.json()["code"] == "pr-open"
    assert key in refused.json()["detail"]
    closed = payload("issues", state="closed", updated_at=at(1))
    deliver(hooked, "issues", {**closed, "action": "closed"}, "d-close")
    found = get(hooked, keys, item)
    if found["state"] not in ("done", "wontdo"):
        assert close(hooked, keys, item, state=state).status_code == OK
    assert get(hooked, keys, item)["state"] in ("done", "wontdo")


def test_a_cleared_wrap_of_an_item_with_an_open_pr_is_refused(
    hooked: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    up_seat(conn, SEAT, lane="exedore-max")
    item = create(hooked, keys, pr=PR)
    assert hooked.post(f"/v1/items/{item}/assign", headers=keys[JOSUI], json={"seat": SEAT}).status_code == OK
    pull(hooked, "opened", "d-open")
    wrapped = hooked.post(
        f"/v1/items/{item}/wrap",
        headers=keys[JOSUI],
        json={"stage": "cleared", "state": "done", "force": True},
    )
    assert wrapped.status_code == CONFLICT and wrapped.json()["code"] == "pr-open"


def test_an_item_whose_own_pr_is_open_cannot_close_unless_forced(hooked: TestClient, keys: Keys) -> None:
    item = create(hooked, keys, subject_key=PR)
    pull(hooked, "opened", "d-open")
    refused = close(hooked, keys, item, state="done")
    assert refused.status_code == CONFLICT and refused.json()["code"] == "pr-open"
    assert PR in refused.json()["detail"]
    forced = close(hooked, keys, item, state="wontdo", force=True, reason="superseded")
    assert forced.status_code == OK and "superseded" in get(hooked, keys, item)["note"]


def subject(conn: sqlite3.Connection, key: str, state: str) -> None:
    with store.transaction(conn):
        subjects.record(
            conn,
            IntakeItem(
                subject_key=key,
                title="t",
                ref=f"https://example.invalid/{key}",
                source="rt",
                repo="rt",
                kind=Kind.OUTCOME,
                closed=state == "closed",
            ),
            "test",
        )


def test_a_writeback_forge_subject_may_close_done_but_not_wontdo_while_open(conn: sqlite3.Connection) -> None:
    subject(conn, "RT#7", "open")
    assert (subjects.get(conn, "RT#7") or {})["state"] == "open"
    item = {"id": "a1", "subject_key": "RT#7", "pr": None, "note": None, "state": "queued", "wrap": None}
    assert dispatch.pr_open(conn, item, "done", {}) == {}
    with pytest.raises(store.Conflict) as refused:
        dispatch.pr_open(conn, item, "wontdo", {})
    assert refused.value.code == "pr-open"


# Rule 3: Prime's merged work with no open item


PUT = """
    INSERT INTO subjects (subject_key, repo, kind, state, title, author, source, source_updated_at, seen_at,
        unlinked_at)
    VALUES (:subject_key, :repo, :kind, :state, :title, :author, :source, :source_updated_at, :seen_at,
        :unlinked_at)
"""


def put(conn: sqlite3.Connection, key: str, **fields: Any) -> None:
    row = {
        "repo": "crunchtools/ashigaru",
        "kind": "story",
        "state": "merged",
        "title": "t",
        "author": "fatherlinux",
        "source": "webhook",
        "source_updated_at": MERGED_AT,
        "seen_at": MERGED_AT,
        "unlinked_at": None,
        **fields,
    }
    conn.execute(PUT, {"subject_key": key, **row})


def named(conn: sqlite3.Connection, key: str, **fields: Any) -> str:
    """An item that links the PR `key`, with `fields`."""
    with store.transaction(conn):
        item = store.insert_item(conn, {"task": "t", "state": "queued", **fields}, "test")
        store.link_subject(conn, key, item, "test")
    return item


def shown(conn: sqlite3.Connection) -> list[str]:
    return [row["subject_key"] for row in intake.unlinked_work(conn)]


def test_a_merged_pr_that_named_no_item_is_unlinked_work(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, at(0.5))
    put(conn, PR, unlinked_at=MERGED_AT)
    assert shown(conn) == [PR]
    assert intake.unlinked_work(conn)[0]["since"] == MERGED_AT
    assert intake.unlinked_work(conn, 0) == []


def test_an_open_unlinked_pr_is_not_work_yet(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, at(0.5))
    put(conn, PR, state="open", unlinked_at=MERGED_AT)
    assert shown(conn) == [] and [row["subject_key"] for row in intake.unlinked(conn)] == [PR]


def test_a_pr_that_named_an_item_closed_before_the_merge_is_its_work_not_unlinked(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """sdlc's release PR names an item the Desk closed when the item's own PR landed (a2515)."""
    clock(monkeypatch, at(0.5))
    put(conn, PR, title="chore: release 0.33.6 (a1)")
    put(conn, OTHER, author="ashigaru-crunchtools-com[bot]")
    named(conn, PR, state="done", closed_at=at(-1))
    named(conn, OTHER, state="done", closed_at=at(-1))
    assert shown(conn) == []


def test_a_pr_whose_own_item_closed_before_the_merge_shows(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, at(0.5))
    put(conn, PR)
    with store.transaction(conn):
        store.insert_item(
            conn, {"task": "t", "state": "wontdo", "closed_at": at(-1), "subject_key": PR}, "test"
        )
    assert intake.by_pr(conn, PR) is not None
    assert shown(conn) == [PR]


def test_a_pr_whose_item_was_open_at_the_merge_does_not_show(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, at(0.5))
    put(conn, PR)
    put(conn, OTHER)
    named(conn, PR)
    named(conn, OTHER, state="done", closed_at=at(0.1))
    assert shown(conn) == []


def test_unlinked_work_ages_out_and_a_dismissed_one_goes(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(conn, PR, unlinked_at=MERGED_AT)
    put(conn, OTHER, unlinked_at=MERGED_AT)
    clock(monkeypatch, at(1))
    assert shown(conn) == [PR, OTHER]
    conn.execute(
        "INSERT INTO dismissed (subject_key, reason, by, at) VALUES (?, 'r', 'test', ?)", (OTHER, at(1))
    )
    assert shown(conn) == [PR]
    clock(monkeypatch, at(intake.UNLINKED_WORK_FOR.days + 0.5))
    assert shown(conn) == []


def test_a_dependency_bots_merged_pr_never_shows_though_the_apps_own_does(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock(monkeypatch, at(0.5))
    for number, author in ((1, "dependabot[bot]"), (2, "renovate[bot]"), (3, "ashigaru[bot]")):
        key = f"crunchtools/ashigaru#{number}"
        put(conn, key, author=author)
        with store.transaction(conn):
            store.insert_item(
                conn,
                {
                    "task": "t",
                    "state": "done",
                    "closed_at": at(-1),
                    "subject_key": key,
                    "extra": {"trusted": True},
                },
                "test",
            )
    conn.execute("DELETE FROM item_subjects")
    assert shown(conn) == ["crunchtools/ashigaru#3"]


def test_a_merged_unlinked_pr_reaches_primes_list_on_the_board(
    hooked: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """On the real clock: ESCALATE_AFTER reads it."""
    now = datetime.now(UTC)
    merged = (now - timedelta(hours=1)).strftime(STAMP)
    put(conn, PR, unlinked_at=merged, source_updated_at=merged, seen_at=merged, title="fix: the thing")
    put(conn, OTHER, state="open", unlinked_at=merged, source_updated_at=merged, seen_at=merged)
    prime = status(hooked, keys)["prime"]
    work = [row for row in prime if row["text"].startswith("unlinked Prime work:")]
    assert len(work) == 1 and PR in work[0]["text"] and work[0]["task"] == "fix: the thing"
    assert work[0]["why"] == "unlinked" and work[0]["work"] is None
    assert [row["text"] for row in prime if OTHER in row["text"]] and not any(
        "unlinked Prime work" in row["text"] for row in prime if OTHER in row["text"]
    )
