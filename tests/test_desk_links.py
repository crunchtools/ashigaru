"""6.2.0's schema: the subject link table, size and cost, push evidence; and the 6.1 Desk still runs on it."""

import sqlite3
from http.client import CONFLICT, CREATED, FORBIDDEN, NOT_FOUND, OK, UNPROCESSABLE_ENTITY
from pathlib import Path
from typing import Any

import pytest
from conftest import Keys, up_seat
from fastapi.testclient import TestClient

from ashigaru.desk import dispatch, store, subjects

SIX_ONE = 14
"""Schema 14, the last a 6.1 Desk knows."""
POINTS = 3


def at_six_one(path: Path) -> sqlite3.Connection:
    """A database as a 6.1 Desk left it."""
    old = store.connect(path)
    for number, script in enumerate(store.MIGRATIONS[:SIX_ONE], start=1):
        for statement in filter(str.strip, script.split(";")):
            old.execute(statement)
        old.execute("INSERT INTO schema_version (version, applied_at) VALUES (?, 'x')", (number,))
    return old


def old_item(conn: sqlite3.Connection, item_id: str, created: str, **fields: str | None) -> None:
    row = {"subject_key": None, "pr": None, **fields}
    conn.execute(
        "INSERT INTO items (id, task, state, created_at, updated_at, subject_key, pr)"
        " VALUES (?, 't', 'queued', ?, ?, ?, ?)",
        (item_id, created, created, row["subject_key"], row["pr"]),
    )


def columns(conn: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    return {table: [tuple(row) for row in conn.execute(f"PRAGMA table_info({table})")] for table in tables}


def test_the_link_table_is_backfilled_from_pr_first_then_subject_key(tmp_path: Path) -> None:
    old = at_six_one(tmp_path / "old.db")
    old_item(old, "a1", "2026-01-01T00:00:00Z", subject_key="o/r#1")
    old_item(old, "a2", "2026-01-02T00:00:00Z", subject_key="o/r#2", pr="o/r#1")
    old_item(old, "a3", "2026-01-03T00:00:00Z", pr="o/r#2")
    old_item(old, "a4", "2026-01-04T00:00:00Z", pr="o/r#2")
    store.migrate(old)
    linked = dict(old.execute("SELECT subject_key, item_id FROM item_subjects").fetchall())
    assert linked == {"o/r#1": "a2", "o/r#2": "a3"}
    assert store.subjects_of(old, "a2") == ["o/r#1"]


def test_the_migration_is_additive_so_a_six_one_desk_still_runs(tmp_path: Path) -> None:
    old = at_six_one(tmp_path / "old.db")
    before = columns(old)
    store.migrate(old)
    after = columns(old)
    for table, cols in before.items():
        assert after[table][: len(cols)] == cols, table
    added = {col[1]: col for col in after["items"][len(before["items"]) :]}
    assert set(added) == {
        "size", "cost_usd", "source_closed_at", "fixes", "blocked_on", "summary", "question", "question_by",
        "question_at",
    }  # fmt: skip
    assert all(col[3] == 0 and col[4] is None for col in added.values())  # nullable, no default
    six_one = {col[1] for col in before["items"]}
    named = ("id", "task", "state", "created_at", "updated_at", "pr", "landed_at", "epoch")
    assert set(named) <= six_one
    old.execute(  # an INSERT naming only 6.1's columns, as its INSERT_ITEM does
        "INSERT INTO items (id, task, state, created_at, updated_at, pr, landed_at, epoch) "
        "VALUES ('a9', 't', 'queued', 'x', 'x', NULL, NULL, NULL)"
    )
    found = store.get_item(old, "a9") or {}
    assert (found["size"], found["cost_usd"]) == (None, None)


def test_a_write_keeps_the_link_table(conn: sqlite3.Connection) -> None:
    with store.transaction(conn):
        first = store.insert_item(conn, {"task": "t", "subject_key": "o/r#1"}, "test")
        second = store.insert_item(conn, {"task": "t", "pr": "o/r#1"}, "test")
        third = store.insert_item(conn, {"task": "t", "subject_key": "o/r#2"}, "test")
    assert store.linked_item(conn, "o/r#1") == second  # a pr moves the link; a subject_key never does
    with store.transaction(conn):
        store.update_item(conn, first, {"pr": "o/r#2"}, "test")
    assert (store.linked_item(conn, "o/r#2"), store.subjects_of(conn, third)) == (first, [])
    assert store.subjects_of(conn, first) == ["o/r#2"]


def test_size_and_cost_are_item_fields(conn: sqlite3.Connection) -> None:
    with store.transaction(conn):
        made = store.insert_item(conn, {"task": "t", "size": POINTS}, "test")
    assert (store.get_item(conn, made) or {})["size"] == POINTS


SEAT = "Exedore 1 - Max"
LANE = "exedore-max"


def in_triage(conn: sqlite3.Connection, **fields: object) -> str:
    with store.transaction(conn):
        return store.insert_item(
            conn, {"task": "t", "lane": LANE, "mode": "auto", "state": "triage", **fields}, "intake"
        )


def test_create_records_work_in_triage_with_no_subject_and_never_assigns(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    josui = keys["Josui Prime"]
    assigned = client.post("/v1/items", headers=josui, json={"task": "t", "assign": {"lane": LANE}})
    assert assigned.status_code == UNPROCESSABLE_ENTITY
    keyed = client.post("/v1/items", headers=josui, json={"task": "t", "subject_key": "crunchtools/x#1"})
    assert keyed.status_code == UNPROCESSABLE_ENTITY
    assert client.post("/v1/items", headers=keys[SEAT], json={"task": "t"}).status_code == FORBIDDEN
    assert store.list_items(conn) == []
    made = client.post(
        "/v1/items", headers=josui, json={"task": "a finding", "state": "queued", "lane": LANE}
    )
    assert made.status_code == CREATED, made.text
    assert (made.json()["state"], made.json()["seat"], made.json()["subject_key"]) == ("triage", None, None)


def test_assign_refuses_an_item_in_triage_until_it_is_queued(conn: sqlite3.Connection) -> None:
    up_seat(conn, SEAT, lane=LANE)
    work = in_triage(conn)
    with pytest.raises(store.Conflict) as refused:
        dispatch.assign(conn, work, {"seat": SEAT}, "Josui Prime")
    assert refused.value.code == "unready" and "triage" in str(refused.value)
    assert (store.get_item(conn, work) or {})["seat"] is None
    with store.transaction(conn):
        store.update_item(conn, work, {"state": "queued", "size": POINTS}, "Josui Prime")
    assert dispatch.assign(conn, work, {"seat": SEAT}, "Josui Prime") == SEAT


def test_claim_and_next_never_take_an_item_in_triage(conn: sqlite3.Connection) -> None:
    up_seat(conn, SEAT, lane=LANE)
    store.set_mark(conn, dispatch.AUTODISPATCH, "on", "test")
    work = in_triage(conn)
    with pytest.raises(store.Conflict) as refused:
        dispatch.claim(conn, work, SEAT)
    assert refused.value.code == "unready"
    assert dispatch.next_item(conn, SEAT) is None
    with store.transaction(conn):
        store.update_item(conn, work, {"state": "queued"}, "Josui Prime")
    assert (dispatch.next_item(conn, SEAT) or {})["id"] == work


def test_an_item_in_triage_holds_no_seat(conn: sqlite3.Connection) -> None:
    up_seat(conn, SEAT, lane=LANE)
    work = in_triage(conn, seat=SEAT)
    assert (store.get_item(conn, work) or {})["seat"] is None
    assert (store.get_seat(conn, SEAT) or {})["status"] == "free"


@pytest.mark.parametrize(("kind", "state"), [("outcome", "closed"), ("story", "merged")])
def test_an_item_in_triage_settles_when_its_subject_closes(
    conn: sqlite3.Connection, kind: str, state: str
) -> None:
    work = in_triage(conn, subject_key="o/r#5", kind=kind)
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, source, seen_at)"
        " VALUES ('o/r#5', 'o/r', ?, ?, 'x', 'x')",
        (kind, state),
    )
    with store.transaction(conn):
        assert subjects.settle(conn, "o/r#5") == [work]
    assert (store.get_item(conn, work) or {})["state"] == "done"


OTHER = "Exedore 2 - Max"
HEAD = "c" * 40


def session(client: TestClient, keys: Keys, name: str, session_id: str = "s1") -> dict[str, str]:
    """Start a session on the seat; the headers its later requests send."""
    body = {"session_id": session_id, "source": "startup"}
    epoch = client.post(f"/v1/seats/{name}/session", headers=keys[name], json=body).json()["epoch"]
    return {**keys[name], "X-Ashigaru-Epoch": str(epoch)}


def held(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, seat: str = SEAT
) -> tuple[str, dict[str, str]]:
    """A queued item assigned to a live seat in its session, working, with its PR seen at HEAD."""
    up_seat(conn, seat, lane=LANE)
    own = session(client, keys, seat)
    with store.transaction(conn):
        work = store.insert_item(conn, {"task": "t", "lane": LANE, "pr": "o/r#7"}, "test")
    dispatch.assign(conn, work, {"seat": seat}, "Josui Prime")
    with store.transaction(conn):
        store.update_item(conn, work, {"state": "working"}, seat)
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, source, seen_at)"
        " VALUES ('o/r#7', 'o/r', 'story', 'open', ?, 'webhook', 'x')",
        (HEAD,),
    )
    return work, own


def push(
    client: TestClient, work: str, headers: dict[str, str], sha: str = HEAD, result: str = "pass"
) -> Any:
    return client.post(f"/v1/items/{work}/pushes", headers=headers, json={"sha": sha, "result": result})


def done(client: TestClient, work: str, headers: dict[str, str]) -> Any:
    return client.post(f"/v1/items/{work}/report", headers=headers, json={"verb": "DONE", "text": "PR"})


def test_a_seat_records_a_push_only_for_the_item_it_holds(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work, own = held(client, keys, conn)
    recorded = push(client, work, own)
    assert recorded.status_code == CREATED
    assert {key: recorded.json()[key] for key in ("item_id", "seat", "epoch", "sha", "result")} == {
        "item_id": work, "seat": SEAT, "epoch": 1, "sha": HEAD, "result": "pass",
    }  # fmt: skip
    other = session(client, keys, OTHER)
    up_seat(conn, OTHER, lane=LANE)
    refused = push(client, work, other)
    assert (refused.status_code, refused.json()["code"]) == (CONFLICT, "not-holder")
    assert push(client, work, keys["Josui Prime"]).status_code == FORBIDDEN
    assert push(client, work, own, sha="not-a-sha").status_code == UNPROCESSABLE_ENTITY


def test_a_push_from_a_session_the_desk_ended_is_refused(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work, own = held(client, keys, conn)
    session(client, keys, SEAT, "s2")  # a new session: the item leaves the seat, the old one is fenced
    refused = push(client, work, own)
    assert (refused.status_code, refused.json()["code"]) == (CONFLICT, "stale-session")
    assert conn.execute("SELECT count(*) FROM push_evidence").fetchone()[0] == 0


def test_the_pre_push_check_answers_as_a_push_row_would_and_writes_nothing(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work, own = held(client, keys, conn)
    holds = client.get(f"/v1/items/{work}/holder", headers=own)
    assert (holds.status_code, holds.json()) == (OK, {"item_id": work, "seat": SEAT, "epoch": 1})
    up_seat(conn, OTHER, lane=LANE)
    other = client.get(f"/v1/items/{work}/holder", headers=session(client, keys, OTHER))
    assert (other.status_code, other.json()["code"]) == (CONFLICT, "not-holder")
    assert client.get(f"/v1/items/{work}/holder", headers=keys["Josui Prime"]).status_code == FORBIDDEN
    assert client.get("/v1/items/a999/holder", headers=own).status_code == NOT_FOUND
    session(client, keys, SEAT, "s2")  # a new session ends the one that took the item
    stale = client.get(f"/v1/items/{work}/holder", headers=own)
    assert (stale.status_code, stale.json()["code"]) == (CONFLICT, "stale-session")
    assert conn.execute("SELECT count(*) FROM push_evidence").fetchone()[0] == 0


def test_done_without_a_passing_push_at_the_head_stays_working_and_says_why(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work, own = held(client, keys, conn)
    nothing = done(client, work, own)
    assert (nothing.status_code, nothing.json()["code"]) == (CONFLICT, "unproven")
    assert "no passing push" in nothing.json()["detail"]
    push(client, work, own, sha="d" * 40)
    assert done(client, work, own).json()["code"] == "unproven", "a pass at another sha is not the head"
    push(client, work, own, result="fail")
    assert "failed" in done(client, work, own).json()["detail"]
    assert (store.get_item(conn, work) or {})["state"] == "working"
    push(client, work, own)
    proven = done(client, work, own)
    assert (proven.status_code, proven.json()["state"]) == (OK, "review")


def test_a_later_fail_at_the_head_undoes_a_pass(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work, own = held(client, keys, conn)
    push(client, work, own)
    push(client, work, own, result="fail")
    assert done(client, work, own).json()["code"] == "unproven"


def test_done_with_an_unseen_head_says_so_and_with_no_pr_goes_to_review(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work, own = held(client, keys, conn)
    conn.execute("UPDATE subjects SET head_sha = NULL")
    assert "has not seen" in done(client, work, own).json()["detail"]
    conn.execute("UPDATE items SET pr = NULL")
    assert done(client, work, own).json()["state"] == "review"


def test_a_seats_patch_to_review_needs_the_same_evidence_and_an_admins_does_not(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work, own = held(client, keys, conn)
    patched = client.patch(f"/v1/items/{work}", headers=own, json={"state": "review"})
    assert (patched.status_code, patched.json()["code"]) == (CONFLICT, "unproven")
    josui = client.patch(f"/v1/items/{work}", headers=keys["Josui Prime"], json={"state": "review"})
    assert josui.json()["state"] == "review"


def test_evidence_from_the_seat_that_lost_the_item_does_not_count(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work, own = held(client, keys, conn)
    push(client, work, own)
    up_seat(conn, OTHER, lane=LANE)
    theirs = session(client, keys, OTHER)
    version = (store.get_item(conn, work) or {})["version"]
    dispatch.assign(conn, work, {"seat": OTHER}, "Josui Prime", version)
    assert done(client, work, theirs).json()["code"] == "unproven"
    assert push(client, work, own).json()["code"] in {"not-holder", "stale-session"}


def test_a_seats_cost_delta_is_booked_to_the_item_it_holds(conn: sqlite3.Connection) -> None:
    up_seat(conn, SEAT, lane=LANE)
    with store.transaction(conn):
        first = store.insert_item(conn, {"task": "t", "lane": LANE}, "test")
        second = store.insert_item(conn, {"task": "t", "lane": LANE}, "test")
    dispatch.report_usage(conn, SEAT, {"session_id": "s1", "cost_usd": 0.5})  # holding nothing yet
    dispatch.assign(conn, first, {"seat": SEAT}, "Josui Prime")
    version = (store.get_item(conn, first) or {})["version"]
    for running in (1.5, 2.0, 2.0):
        dispatch.report_usage(conn, SEAT, {"session_id": "s1", "cost_usd": running})
    found = store.get_item(conn, first) or {}
    assert (found["cost_usd"], found["version"]) == (1.5, version), "booked without an item write"
    with store.transaction(conn):
        store.update_item(conn, first, {"state": "done"}, "Josui Prime")
    dispatch.assign(conn, second, {"seat": SEAT}, "Josui Prime")
    total = 3.0
    dispatch.report_usage(conn, SEAT, {"session_id": "s1", "cost_usd": total})
    assert (
        (store.get_item(conn, first) or {})["cost_usd"],
        (store.get_item(conn, second) or {})["cost_usd"],
    ) == (
        1.5,
        1.0,
    )
    spent = conn.execute("SELECT sum(cost_usd) FROM spend").fetchone()[0]
    assert spent == total, "the item's cost is the spend booked while it was held"


def test_an_item_leaves_triage_for_the_queue_only_with_a_size(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work = in_triage(conn)
    unsized = client.patch(f"/v1/items/{work}", headers=keys["Josui Prime"], json={"state": "queued"})
    assert (unsized.status_code, unsized.json()["code"]) == (CONFLICT, "unsized")
    sized = client.patch(
        f"/v1/items/{work}", headers=keys["Josui Prime"], json={"state": "queued", "size": POINTS}
    )
    assert (sized.json()["state"], sized.json()["size"]) == ("queued", POINTS)


def test_an_item_in_triage_never_goes_straight_to_a_seat(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work = in_triage(conn)
    for patch in ({"state": "working"}, {"state": "assigned"}, {"seat": SEAT}):
        refused = client.patch(f"/v1/items/{work}", headers=keys["Josui Prime"], json=patch)
        assert (refused.status_code, refused.json()["code"]) == (CONFLICT, "untriaged"), patch
    closed = client.patch(f"/v1/items/{work}", headers=keys["Josui Prime"], json={"state": "wontdo"})
    assert closed.json()["state"] == "wontdo"


def test_a_size_set_in_triage_counts_when_the_item_is_queued_later(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work = in_triage(conn)
    sized = client.patch(f"/v1/items/{work}", headers=keys["Josui Prime"], json={"size": POINTS})
    assert (sized.json()["state"], sized.json()["size"]) == ("triage", POINTS)
    queued = client.patch(f"/v1/items/{work}", headers=keys["Josui Prime"], json={"state": "queued"})
    assert queued.json()["state"] == "queued"
