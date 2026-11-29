"""6.2.0's schema: the subject link table, size and cost, push evidence; and the 6.1 Desk still runs on it."""

import sqlite3
from http.client import FORBIDDEN, GONE
from pathlib import Path

import pytest
from conftest import Keys, up_seat
from fastapi.testclient import TestClient

from ashigaru.desk import dispatch, store, subjects

SIX_ONE = len(store.MIGRATIONS) - 1
"""Schema 15, the last a 6.1 Desk knows."""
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
    assert set(added) == {"size", "cost_usd"}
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


def test_create_is_retired_and_records_nothing(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    refused = client.post(
        "/v1/items", headers=keys["Josui Prime"], json={"task": "t", "assign": {"lane": LANE}}
    )
    assert (refused.status_code, refused.json()["code"]) == (GONE, "retired")
    assert "intake" in refused.json()["detail"]
    assert client.post("/v1/items", headers=keys[SEAT], json={"task": "t"}).status_code == FORBIDDEN
    assert store.list_items(conn) == []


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
