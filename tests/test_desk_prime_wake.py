"""What wakes Prime beyond a seat's or Scott's write: what the Desk itself did that Prime acts on. Each
event wakes Prime once, naming the item, and the next ask is quiet again."""

import sqlite3
from datetime import UTC, datetime, timedelta
from http.client import CREATED
from typing import Any

from conftest import Keys, record, up_seat
from fastapi.testclient import TestClient

from ashigaru.desk import dispatch, store

JOSUI, MINE = "Josui Prime", "Exedore 1 - Max"
SHA = "a" * 40
PR = "crunchtools/ashigaru#77"


def ago(**span: float) -> str:
    return (datetime.now(UTC) - timedelta(**span)).strftime("%Y-%m-%dT%H:%M:%SZ")


def make(client: TestClient, **fields: Any) -> str:
    return str(record(client, {"task": "t", "lane": "exedore-max", **fields}).json()["id"])


def armed(conn: sqlite3.Connection) -> None:
    """The wake mark is set, a minute ago: well inside a round, and before what the test does next."""
    assert dispatch.prime_wake(conn) is None
    conn.execute("UPDATE marks SET updated_at = ? WHERE name = ?", (ago(minutes=1), dispatch.WAKE))


def woke(conn: sqlite3.Connection) -> str:
    """The brief Prime is woken with, asserting it wakes Prime only once."""
    brief = dispatch.prime_wake(conn) or ""
    assert dispatch.prime_wake(conn) is None
    return brief


def test_an_item_intake_creates_in_triage_wakes_prime(conn: sqlite3.Connection) -> None:
    armed(conn)
    with store.transaction(conn):
        made = store.insert_item(conn, {"task": "t", "state": "triage"}, "intake", "webhook")
    assert f"- {made} by intake: {dispatch.CREATED}" in woke(conn)


def test_an_item_scott_creates_on_the_web_ui_wakes_prime(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    armed(conn)
    made = client.post("/v1/items", json={"task": "a finding"}, headers=keys[JOSUI])
    assert made.status_code == CREATED
    assert dispatch.prime_wake(conn) is None  # Prime's own create
    with store.transaction(conn):
        made_by_scott = store.insert_item(conn, {"task": "t", "state": "triage"}, "Scott", "create")
    assert f"- {made_by_scott} by Scott: {dispatch.CREATED}" in woke(conn)


def test_a_pr_landing_wakes_prime(client: TestClient, conn: sqlite3.Connection) -> None:
    up_seat(conn, MINE, lane="exedore-max")
    work = make(client, assign={"seat": MINE})
    armed(conn)
    with store.transaction(conn):
        store.update_item(conn, work, {"landed_at": store.now()}, "desk", "subject")
    assert f"- {work} by desk: {dispatch.LANDED}" in woke(conn)


def test_ci_going_green_on_an_items_pr_head_wakes_prime(client: TestClient, conn: sqlite3.Connection) -> None:
    work = make(client)
    conn.execute("UPDATE items SET pr = ? WHERE id = ?", (PR, work))
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, source, seen_at)"
        " VALUES (?, 'crunchtools/ashigaru', 'story', 'open', ?, 'test', 'x')",
        (PR, SHA),
    )
    armed(conn)

    def check(key: str, verdict: str) -> None:
        store.write_check(
            conn,
            {
                "repo": "crunchtools/ashigaru",
                "sha": SHA,
                "key": key,
                "name": key,
                "verdict": verdict,
                "run": "1",
                "url": None,
                "source": "github",
                "updated_at": ago(seconds=5),
            },
        )
        conn.execute("UPDATE ci_checks SET received_at = ? WHERE key = ?", (ago(seconds=5), key))

    check("lint", "success")
    check("test", "pending")
    assert dispatch.prime_wake(conn) is None  # still pending: not green
    check("test", "success")
    assert f"- {work}: CI green on {PR}" in woke(conn)


def test_the_stop_rule_halting_an_item_wakes_prime(client: TestClient, conn: sqlite3.Connection) -> None:
    up_seat(conn, MINE, lane="exedore-max")
    work = make(client, assign={"seat": MINE})
    item = store.get_item(conn, work) or {}
    with store.transaction(conn):
        stop = {"stop": {"reason": "past twice its envelope", "level": 200}}
        store.update_item(
            conn, work, {"state": "working", "extra": {**item["extra"], **stop}}, "desk", "stop"
        )
    armed(conn)
    with store.transaction(conn):
        assert dispatch.halt(conn, work, "desk")
    assert f"- {work} by desk: {dispatch.HALTED}" in woke(conn)


def test_an_item_past_twice_its_envelope_wakes_prime(client: TestClient, conn: sqlite3.Connection) -> None:
    up_seat(conn, MINE, lane="exedore-max")
    work = make(client, assign={"seat": MINE})
    item = store.get_item(conn, work) or {}
    armed(conn)
    with store.transaction(conn):
        stop = {"stop": {"level": 200, "woken": True}}
        store.update_item(conn, work, {"extra": {**item["extra"], **stop}}, "desk", "stop")
    assert f"- {work} by desk: {dispatch.TWICE}" in woke(conn)


def test_a_release_lease_ending_wakes_prime(client: TestClient, conn: sqlite3.Connection) -> None:
    work = make(client)
    armed(conn)
    conn.execute(
        "INSERT INTO releases (repo, version, item, started_at, started_by, ended_at, ended_by, ended_why)"
        " VALUES ('crunchtools/ashigaru', '1.2.3', ?, ?, ?, ?, 'desk', 'merged')",
        (work, ago(hours=1), JOSUI, ago(seconds=5)),
    )
    assert f"- {work}: release crunchtools/ashigaru 1.2.3 ended (merged)" in woke(conn)


def test_an_item_waiting_on_prime_past_a_round_wakes_prime_again(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = make(client, mode="manual")
    with store.transaction(conn):
        store.update_item(
            conn, work, {"state": "blocked", "blocked_reason": "needs a key", "blocked_on": "prime"}, JOSUI
        )
    assert dispatch.prime_wake(conn) is None
    conn.execute("UPDATE marks SET updated_at = ? WHERE name = ?", (ago(hours=2), dispatch.WAKE))
    assert dispatch.prime_wake(conn) is None  # waiting on Prime only seconds, and no auto work open
    conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (ago(hours=2), work))
    conn.execute("UPDATE events SET at = ? WHERE item_id = ?", (ago(hours=2), work))
    conn.execute("UPDATE marks SET updated_at = ? WHERE name = ?", (ago(hours=2), dispatch.WAKE))
    assert f"- {work}: waiting on Prime since" in woke(conn)
