"""Who acts on a board row (NEEDS YOU or PRIME IS HANDLING), the day before Prime's rows come back to
Scott, who a block waits on, and the Desk's one nudge to a stalled seat."""

import sqlite3
from datetime import UTC, datetime, timedelta
from http.client import CONFLICT, NO_CONTENT, OK
from pathlib import Path
from typing import Any

import pytest
from conftest import Keys, record, up_seat
from fastapi.testclient import TestClient

from ashigaru.desk import dispatch, store

JOSUI, MINE = "Josui Prime", "Exedore 1 - Max"


def ago(**span: float) -> str:
    return (datetime.now(UTC) - timedelta(**span)).strftime("%Y-%m-%dT%H:%M:%SZ")


def make(client: TestClient, **fields: Any) -> str:
    return str(record(client, {"task": "t", "lane": "exedore-max", **fields}).json()["id"])


def hold(client: TestClient, conn: sqlite3.Connection, **fields: Any) -> str:
    """MINE, up in its lane, holds an item Josui assigned it."""
    up_seat(conn, MINE, lane="exedore-max")
    work = make(client, assign={"seat": MINE}, **fields)
    conn.execute("UPDATE items SET assigned_at = '2000-01-01T00:00:00Z' WHERE id = ?", (work,))
    return work


def quiet(conn: sqlite3.Connection, item_id: str, **span: float) -> str:
    """The item was assigned, and its seat last heard from on it, `span` ago: returns that stamp."""
    at = ago(**span)
    conn.execute("UPDATE items SET assigned_at = ? WHERE id = ?", (at, item_id))
    conn.execute("UPDATE events SET at = ? WHERE item_id = ?", (at, item_id))
    return at


def block(conn: sqlite3.Connection, item_id: str, **fields: Any) -> None:
    with store.transaction(conn):
        store.update_item(
            conn, item_id, {"state": "blocked", "blocked_reason": "needs a key", **fields}, JOSUI
        )


def board(conn: sqlite3.Connection) -> tuple[list[tuple[str, Any]], list[tuple[str, Any]]]:
    found = dispatch.status(conn, settle=False)
    return (
        [(row["why"], row["work"]) for row in found["needs_you"]],
        [(row["why"], row["work"]) for row in found["prime"]],
    )


def need(why: str, **fields: Any) -> dict[str, Any]:
    return {"why": why, "work": "a1", "mode": "auto", "text": why, "since": ago(minutes=5), **fields}


# Who acts, one row class at a time

SCOTTS = [
    need("triage-approval", scotts=True),
    need("triage-held"),
    need("checkpoint"),
    need("held"),
    need("outsider"),
    need("waiting", mode="manual"),
    need("stale", mode="manual"),
    need("stuck"),
    need("blocked", blocked_on="scott"),
    need("blocked", mode="manual"),
    need("blocked", mode="manual", blocked_on="prime"),
]
PRIMES = [
    need("triage-approval"),
    need("unlinked", work=None),
    need("closed-upstream"),
    need("reopened-shipped"),
    need("over-envelope"),
    need("silent"),
    need("blocked", blocked_on="prime"),
    need("blocked", blocked_on="seat"),
    need("blocked", blocked_on=None),
    need("triage-approval", writers_pr=True),
]


@pytest.mark.parametrize("row", SCOTTS, ids=lambda row: f"{row['why']}-{row['mode']}-{row.get('blocked_on')}")
def test_scotts_rows_stay_under_needs_you(row: dict[str, Any]) -> None:
    assert dispatch.who_acts(row) == dispatch.SCOTT
    scott, prime = dispatch.route([row])
    assert (len(scott), prime, scott[0]["escalated"]) == (1, [], False)


@pytest.mark.parametrize(
    "row", PRIMES, ids=lambda row: f"{row['why']}-{row.get('blocked_on')}-{row.get('writers_pr')}"
)
def test_primes_rows_go_to_prime_is_handling(row: dict[str, Any]) -> None:
    assert dispatch.who_acts(row) == dispatch.PRIME
    scott, prime = dispatch.route([row])
    assert (scott, len(prime)) == ([], 1)
    assert "writers_pr" not in prime[0]


# The day Prime has


def test_a_prime_row_a_day_old_comes_back_to_needs_you_saying_prime_has_not_acted() -> None:
    old, fresh = need("closed-upstream", since=ago(hours=24, minutes=1)), need("silent", since=ago(hours=23))
    scott, prime = dispatch.route([old, fresh])
    assert [(row["why"], row["escalated"]) for row in scott] == [("closed-upstream", True)]
    assert scott[0]["text"] == f"Prime hasn't acted since {old['since']}: closed-upstream"
    assert [(row["why"], row["escalated"]) for row in prime] == [("silent", False)]


def test_a_scott_row_a_day_old_is_not_marked_escalated() -> None:
    scott, _ = dispatch.route([need("held", since=ago(days=3))])
    assert scott[0]["escalated"] is False and scott[0]["text"] == "held"


def test_a_prime_row_with_no_since_never_escalates() -> None:
    assert dispatch.route([need("unlinked", work=None, since=None)]) == (
        [],
        [{**need("unlinked", work=None, since=None), "escalated": False}],
    )


def test_a_blocked_auto_item_a_day_old_reaches_scott_through_the_board(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = make(client)
    block(conn, work)
    assert board(conn) == ([], [("blocked", work)])
    conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (ago(hours=25), work))
    found = dispatch.status(conn, settle=False)
    assert ([row["work"] for row in found["needs_you"]], found["prime"]) == ([work], [])
    assert found["needs_you"][0]["escalated"] is True


# Who a block waits on


def test_a_block_that_names_nobody_waits_on_prime(client: TestClient, conn: sqlite3.Connection) -> None:
    work = make(client)
    block(conn, work)
    assert (store.get_item(conn, work) or {})["blocked_on"] == "prime"
    assert board(conn) == ([], [("blocked", work)])


def test_a_block_on_scott_is_his_and_a_block_on_a_seat_is_primes(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    mine, theirs = make(client), make(client)
    block(conn, mine, blocked_on="scott")
    block(conn, theirs, blocked_on="seat")
    assert board(conn) == ([("blocked", mine)], [("blocked", theirs)])
    found = dispatch.status(conn, settle=False)
    assert (found["needs_you"][0]["blocked_on"], found["prime"][0]["blocked_on"]) == ("scott", "seat")


def test_scotts_own_manual_block_is_his_whoever_it_names(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = make(client, mode="manual")
    block(conn, work)
    assert board(conn) == ([("blocked", work)], [])


def test_a_manual_block_that_names_nobody_waits_on_scott(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    """The stored waiter agrees with who_acts, so burn and the page read his blocked work as his (a2194):
    blocked as manual, handed to him blocked, or filed blocked; named otherwise, it stays named."""
    blocked, handed, named = make(client, mode="manual"), make(client), make(client, mode="manual")
    block(conn, blocked)
    block(conn, handed)
    block(conn, named, blocked_on="prime")
    with store.transaction(conn):
        store.update_item(conn, handed, {"mode": "manual"}, JOSUI)
    filed = make(client, mode="manual", state="blocked", blocked_reason="needs a key")
    waits = {
        work: (store.get_item(conn, work) or {})["blocked_on"] for work in (blocked, handed, named, filed)
    }
    assert waits == {blocked: "scott", handed: "scott", named: "prime", filed: "scott"}


def test_a_block_named_again_without_a_waiter_goes_back_to_prime(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = make(client)
    block(conn, work, blocked_on="scott")
    block(conn, work, blocked_reason="still needs a key")
    assert (store.get_item(conn, work) or {})["blocked_on"] == "prime"


def test_leaving_blocked_waits_on_no_one(client: TestClient, conn: sqlite3.Connection) -> None:
    work = make(client)
    block(conn, work, blocked_on="scott")
    with store.transaction(conn):
        store.update_item(conn, work, {"state": "queued"}, JOSUI)
    assert (store.get_item(conn, work) or {})["blocked_on"] is None


def test_only_a_blocked_item_waits_on_someone(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work = make(client)
    refused = client.patch(f"/v1/items/{work}", headers=keys[JOSUI], json={"blocked_on": "scott"})
    assert (refused.status_code, refused.json().get("code")) == (CONFLICT, "not-blocked")
    moved = client.patch(
        f"/v1/items/{work}", headers=keys[JOSUI], json={"state": "blocked", "blocked_on": "scott"}
    )
    assert (moved.status_code, moved.json()["blocked_on"]) == (OK, "scott")


def test_a_seat_may_say_who_its_own_block_waits_on(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work = hold(client, conn)
    moved = client.patch(
        f"/v1/items/{work}",
        headers=keys[MINE],
        json={"state": "blocked", "blocked_reason": "needs Scott's call", "blocked_on": "scott"},
    )
    assert (moved.status_code, moved.json()["blocked_on"]) == (OK, "scott"), moved.text


# A writer's own PR


def test_the_approval_of_a_writers_own_pr_is_primes(client: TestClient, conn: sqlite3.Connection) -> None:
    writer = make(client, state="triage", subject_key="crunchtools/ashigaru#9")
    stranger = make(client, state="triage", subject_key="crunchtools/ashigaru#10")
    conn.execute(
        "UPDATE items SET extra = json(?) WHERE id = ?",
        ('{"author": "fatherlinux", "trusted": true, "approved_head": "' + "a" * 40 + '", '
         '"triage": {"awaiting": "approval", "size": 5}}', writer),
    )  # fmt: skip
    conn.execute(
        "UPDATE items SET extra = json(?) WHERE id = ?",
        ('{"author": "someone", "trusted": true, "approved_by": "fatherlinux", "approved_head": "'
         + "b" * 40 + '", "triage": {"awaiting": "approval", "size": 8}}', stranger),
    )  # fmt: skip
    assert dispatch.writers_pr(store.get_item(conn, writer) or {})
    assert board(conn) == ([("triage-approval", stranger)], [("triage-approval", writer)])


# The nudge


def test_a_stalled_seat_is_nudged_once_per_stall(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work = hold(client, conn)
    heard = quiet(conn, work, minutes=45)
    nudged = client.post(f"/v1/seats/{MINE}/next?wait=0", headers=keys[MINE])
    assert nudged.status_code == OK, nudged.text
    body = nudged.json()
    assert body["item"]["id"] == work and body["brief"].startswith(
        f"[{work}] stalled 45m: if you are waiting"
    )
    assert "report WORKING/DONE/BLOCKED" in body["brief"]
    assert client.post(f"/v1/seats/{MINE}/next?wait=0", headers=keys[MINE]).status_code == CONFLICT
    found = store.get_item(conn, work) or {}
    assert (found["seat"], found["state"], found["extra"][dispatch.NUDGE]) == (
        MINE,
        "assigned",
        heard,
    )
    assert store.latest_events(conn, work, 1)[0]["source"] == dispatch.NUDGE


def test_a_seat_heard_from_again_and_stalled_again_is_nudged_again(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = hold(client, conn)
    quiet(conn, work, minutes=90)
    assert (dispatch.nudge(conn, MINE) or {}).get("id") == work
    assert dispatch.nudge(conn, MINE) is None
    with store.transaction(conn):
        store.update_item(conn, work, {"state": "working", "note": "on it"}, MINE)
    again = ago(minutes=40)
    conn.execute(
        "UPDATE events SET at = ? WHERE seq = (SELECT max(seq) FROM events WHERE item_id = ?)",
        (again, work),
    )
    assert (dispatch.nudge(conn, MINE) or {}).get("nudge") == again


def test_a_seat_whose_pr_checks_are_running_is_not_nudged(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = hold(client, conn)
    quiet(conn, work, minutes=45)
    sha, pr = "ab" * 20, "crunchtools/ashigaru#7"
    conn.execute("UPDATE items SET pr = ? WHERE id = ?", (pr, work))
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, source, seen_at)"
        " VALUES (?, 'crunchtools/ashigaru', 'story', 'open', ?, 'test', 'x')",
        (pr, sha),
    )
    check = {"repo": "crunchtools/ashigaru", "sha": sha, "key": "ci", "name": "ci", "run": "1"}
    with store.transaction(conn):
        store.write_check(
            conn,
            {**check, "verdict": "pending", "url": None, "source": "github", "updated_at": ago(minutes=40)},
        )
    assert dispatch.nudge(conn, MINE) is None, "the wait is CI's"


def test_the_nudge_does_not_count_as_hearing_from_the_seat(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = hold(client, conn)
    heard = quiet(conn, work, minutes=45)
    assert dispatch.nudge(conn, MINE) is not None
    row = dispatch.status(conn, settle=False)["busy"][0]
    assert (row["health"], row["heard_at"]) == ("stalled", heard)


@pytest.mark.parametrize(
    ("what", "minutes", "seat"),
    [
        ("a seat heard from inside fifteen minutes", 10, "UPDATE seats SET turn = 'idle' WHERE name = ?"),
        ("a seat mid-turn", 45, "UPDATE seats SET turn = 'active' WHERE name = ?"),
        ("a seat Scott holds", 45, "UPDATE seats SET owner = 'Scott' WHERE name = ?"),
        ("a stuck seat", 200, "UPDATE seats SET turn = 'idle' WHERE name = ?"),
    ],
)
def test_no_nudge_for(
    what: str, minutes: int, seat: str, client: TestClient, conn: sqlite3.Connection
) -> None:
    work = hold(client, conn)
    quiet(conn, work, minutes=minutes)
    conn.execute(seat, (MINE,))
    assert dispatch.nudge(conn, MINE) is None, what


def test_manual_work_is_never_nudged(client: TestClient, conn: sqlite3.Connection) -> None:
    work = hold(client, conn, mode="manual")
    quiet(conn, work, minutes=45)
    assert dispatch.nudge(conn, MINE) is None


def test_a_free_seat_with_nothing_ready_still_waits(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    up_seat(conn, MINE, lane="exedore-max")
    assert client.post(f"/v1/seats/{MINE}/next?wait=0", headers=keys[MINE]).status_code == NO_CONTENT


def test_a_nudge_the_hook_left_before_is_undone_and_sent_again(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = hold(client, conn)
    heard = quiet(conn, work, minutes=45)
    assert (dispatch.nudge(conn, MINE) or {}).get("nudge") == heard
    dispatch.unnudge(conn, work, heard)
    assert dispatch.NUDGE not in (store.get_item(conn, work) or {})["extra"]
    assert (dispatch.nudge(conn, MINE) or {}).get("nudge") == heard


def test_two_polls_racing_on_one_stall_send_one_nudge(
    client: TestClient, conn: sqlite3.Connection, db: Path
) -> None:
    work = hold(client, conn)
    quiet(conn, work, minutes=45)
    other = store.connect(str(db))
    try:
        sent = [dispatch.nudge(conn, MINE), dispatch.nudge(other, MINE)]
    finally:
        other.close()
    assert [found is not None for found in sent] == [True, False]
    nudges = [event for event in store.events(conn, work) if event["source"] == dispatch.NUDGE]
    assert len(nudges) == 1


def test_prime_is_woken_once_by_scotts_note_or_a_seats_report_and_by_the_hour(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work = hold(client, conn)
    assert dispatch.prime_wake(conn) is None  # the first ask only sets the mark
    assert dispatch.prime_wake(conn) is None
    conn.execute("UPDATE marks SET updated_at = '2000-01-01T00:00:00Z' WHERE name = 'wake'")
    assert "no word in 1h" in (dispatch.prime_wake(conn) or "")
    assert dispatch.prime_wake(conn) is None
    store.update_item(conn, work, {"note": "Why is this stuck?"}, "Scott")
    woke = dispatch.prime_wake(conn) or ""
    assert f"- {work} by Scott: note" in woke and "Why is this stuck?" not in woke
    assert "ashigaru changes --ack" in woke and dispatch.prime_wake(conn) is None
    store.update_item(conn, work, {"note": "Prime's own"}, JOSUI)
    assert dispatch.prime_wake(conn) is None


def test_prime_next_hands_the_wake_as_the_brief_and_claims_nothing(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work = hold(client, conn)
    prime = keys[JOSUI]
    assert client.post("/v1/seats/Josui%20Prime/next?wait=0", headers=prime).status_code == NO_CONTENT
    store.update_item(conn, work, {"note": "Ask Prime"}, MINE)
    woke = client.post("/v1/seats/Josui%20Prime/next?wait=0", headers=prime)
    assert woke.status_code == OK and woke.json()["item"] is None and work in woke.json()["brief"]


def test_a_seat_ending_a_turn_on_josuis_work_wakes_prime_even_without_a_report(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = hold(client, conn)
    assert dispatch.prime_wake(conn) is None
    conn.execute(
        "UPDATE seats SET turn = 'idle', turn_ended_at = '2999-01-01T00:00:00Z' WHERE name = ?", (MINE,)
    )
    assert f"- {work} by {MINE}: turn ended" in (dispatch.prime_wake(conn) or "")
