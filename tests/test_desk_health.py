"""The light and the Now line on a working card, the Desk's own assign, and the stamps they read."""

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from conftest import record, up_seat
from fastapi.testclient import TestClient

from ashigaru.desk import dispatch, health, reconcile, store
from ashigaru.desk.model import ACK_AFTER

JOSUI, MINE, OTHER = "Josui Prime", "Exedore 1 - Max", "Exedore 2 - Max"
PR, HEAD = "crunchtools/ashigaru#7", "a" * 40


STAMP = "%Y-%m-%dT%H:%M:%SZ"


@pytest.fixture(autouse=True)
def one_second(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Desk's stamps all read one clock reading, so no test can straddle a second boundary."""
    stamp = store.now()
    monkeypatch.setattr(store, "now", lambda: stamp)


def ago(**span: float) -> str:
    return (datetime.strptime(store.now(), STAMP).replace(tzinfo=UTC) - timedelta(**span)).strftime(STAMP)


def seat(conn: sqlite3.Connection, name: str = MINE, **fields: Any) -> None:
    """A free seat that is up, in the lane unless `fields` say otherwise."""
    up_seat(conn, name, **{"lane": "exedore-max", **fields})


def make(client: TestClient, **fields: Any) -> str:
    return str(record(client, {"task": "t", "lane": "exedore-max", **fields}).json()["id"])


def hold(client: TestClient, name: str = MINE, **fields: Any) -> str:
    """The seat takes an item of its own, assigned by Josui."""
    return make(client, assign={"seat": name}, **fields)


def age(conn: sqlite3.Connection, item_id: str, **span: float) -> None:
    """The item was assigned, and the seat last heard from on it, `span` ago."""
    at = ago(**span)
    conn.execute("UPDATE items SET assigned_at = ? WHERE id = ?", (at, item_id))
    conn.execute("UPDATE events SET at = ? WHERE item_id = ?", (at, item_id))


def view(conn: sqlite3.Connection, item_id: str, name: str = MINE) -> dict[str, Any] | None:
    found, held = store.get_item(conn, item_id), store.get_seat(conn, name)
    assert found and held
    return health.light(conn, found, held)


def report(conn: sqlite3.Connection, item_id: str, patch: dict[str, Any], **span: float) -> None:
    store.update_item(conn, item_id, patch, MINE)
    conn.execute(
        "UPDATE events SET at = ? WHERE seq = (SELECT max(seq) FROM events WHERE item_id = ?)",
        (ago(**span), item_id),
    )


def line(conn: sqlite3.Connection, item_id: str, name: str = MINE) -> dict[str, Any]:
    found = store.get_item(conn, item_id)
    assert found
    return health.now_line(conn, found, store.get_seat(conn, name))


def pending_checks(conn: sqlite3.Connection, item_id: str) -> None:
    """The item's PR, seen at HEAD, with one check still running."""
    conn.execute("UPDATE items SET pr = ? WHERE id = ?", (PR, item_id))
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, source, seen_at)"
        " VALUES (?, 'crunchtools/ashigaru', 'story', 'open', ?, 'test', 'x')",
        (PR, HEAD),
    )
    with store.transaction(conn):
        store.write_check(
            conn,
            {
                "repo": "crunchtools/ashigaru",
                "sha": HEAD,
                "key": "workflow:1:push",
                "name": "CI (push)",
                "verdict": "pending",
                "run": "1",
                "url": None,
                "source": "github",
                "updated_at": ago(minutes=1),
            },
        )


# The light


def test_a_seat_mid_turn_without_a_word_in_fifteen_minutes_is_stalled(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    seat(conn)
    work = hold(client)
    age(conn, work, minutes=20)
    conn.execute("UPDATE seats SET turn = 'active' WHERE name = ?", (MINE,))
    assert (view(conn, work) or {})["health"] == "stalled"


def test_a_recent_report_keeps_the_light_moving(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    work = hold(client)
    age(conn, work, hours=3)
    assert (view(conn, work) or {})["health"] == "stuck"
    report(conn, work, {"state": "working", "note": "reading the code"}, minutes=5)
    shown = view(conn, work) or {}
    assert shown["health"] == "moving" and shown["heard_at"] == ago(minutes=5)


def test_a_seat_heard_from_inside_fifteen_minutes_is_moving(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    seat(conn)
    work = hold(client)
    age(conn, work, minutes=14)
    assert (view(conn, work) or {})["health"] == "moving"


def test_pending_checks_on_the_pr_make_the_light_ci(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    work = hold(client)
    age(conn, work, minutes=45)
    assert (view(conn, work) or {})["health"] == "stalled"
    pending_checks(conn, work)
    assert (view(conn, work) or {})["health"] == "ci"


def test_checks_pending_past_stalled_and_stuck_are_stuck_not_ci(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    seat(conn)
    work = hold(client)
    pending_checks(conn, work)
    age(conn, work, hours=2, minutes=31)
    assert (view(conn, work) or {})["health"] == "stuck"


def test_an_idle_auto_seat_quiet_past_half_an_hour_is_stalled(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    seat(conn)
    work = hold(client)
    age(conn, work, minutes=31)
    assert (view(conn, work) or {})["health"] == "stalled"


def test_stalled_for_two_more_hours_is_stuck(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    work = hold(client)
    age(conn, work, hours=2, minutes=31)
    assert (view(conn, work) or {})["health"] == "stuck"


def test_manual_work_is_quiet_and_never_chased(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    work = hold(client, mode="manual")
    age(conn, work, hours=5)
    assert (view(conn, work) or {})["health"] == "quiet"


def test_blocked_work_shows_no_light(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    work = hold(client)
    report(conn, work, {"state": "blocked", "blocked_reason": "needs a key"}, minutes=1)
    assert view(conn, work) is None


def test_an_item_the_seat_does_not_hold_shows_no_light(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    seat(conn, OTHER)
    work = hold(client)
    assert view(conn, work, OTHER) is None


# The Now line


def test_now_is_empty_with_nothing_reported(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    assert line(conn, hold(client)) == {"now": None, "now_at": None}


def test_now_reads_the_last_working_report(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    work = hold(client)
    report(conn, work, {"state": "working", "note": "first pass. more later"}, minutes=20)
    report(conn, work, {"state": "working", "note": "writing the tests. Then the docs."}, minutes=10)
    assert line(conn, work) == {"now": "writing the tests.", "now_at": ago(minutes=10)}


def test_now_reads_a_blocked_reason(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    work = hold(client)
    report(conn, work, {"state": "blocked", "blocked_reason": "waiting on a key"}, minutes=3)
    assert line(conn, work)["now"] == "waiting on a key"


def test_what_the_seat_said_after_the_report_wins(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    work = hold(client)
    age(conn, work, hours=1)
    report(conn, work, {"state": "working", "note": "old news"}, minutes=30)
    conn.execute("UPDATE seats SET said = 'fixing the parser. Done soon.', said_at = ?", (ago(minutes=2),))
    assert line(conn, work) == {"now": "fixing the parser.", "now_at": ago(minutes=2)}


def test_a_report_newer_than_what_the_seat_said_wins(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    work = hold(client)
    age(conn, work, hours=1)
    conn.execute("UPDATE seats SET said = 'older words', said_at = ?", (ago(minutes=30),))
    report(conn, work, {"state": "working", "note": "newer report"}, minutes=2)
    assert line(conn, work)["now"] == "newer report"


def test_what_the_seat_said_before_the_item_was_assigned_is_ignored(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    seat(conn)
    work = hold(client)
    age(conn, work, minutes=10)
    conn.execute("UPDATE seats SET said = 'about other work', said_at = ?", (ago(minutes=20),))
    assert line(conn, work) == {"now": None, "now_at": None}


def test_what_another_seat_said_is_not_the_items_now(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    seat(conn, OTHER)
    work = hold(client)
    conn.execute("UPDATE seats SET said = 'elsewhere', said_at = ? WHERE name = ?", (ago(minutes=1), OTHER))
    assert line(conn, work, OTHER)["now"] is None


def test_a_long_first_sentence_is_clipped_with_an_ellipsis() -> None:
    long = "word " * 60
    clipped = health.clip(long) or ""
    assert len(clipped) == health.NOW_WIDTH and clipped.endswith("…")
    exact = "x" * health.NOW_WIDTH
    assert health.clip(exact) == exact


def test_the_first_sentence_is_one_line() -> None:
    assert health.clip("Fixing the\nparser.  Then more!") == "Fixing the parser."
    assert health.clip("   ") is None and health.clip(None) is None


# The board


def stuck_board(client: TestClient, conn: sqlite3.Connection, **fields: Any) -> dict[str, Any]:
    seat(conn)
    work = hold(client, **fields)
    age(conn, work, hours=3)
    board = dispatch.status(conn, settle=False)
    assert [row["work"] for row in board["busy"]] == [work]
    return board


def test_a_busy_row_carries_its_light_and_now_line(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    work = hold(client)
    age(conn, work, hours=1)
    report(conn, work, {"state": "working", "note": "on it"}, minutes=4)
    row = dispatch.status(conn, settle=False)["busy"][0]
    assert (row["health"], row["heard_at"], row["now"], row["now_at"]) == (
        "moving", ago(minutes=4), "on it", ago(minutes=4),
    )  # fmt: skip


def test_stuck_auto_work_is_listed_under_needs_you(client: TestClient, conn: sqlite3.Connection) -> None:
    board = stuck_board(client, conn)
    assert board["busy"][0]["health"] == "stuck"
    assert [(row["why"], row["seat"]) for row in board["needs_you"]] == [("stuck", MINE)]


def test_stuck_manual_work_is_not_listed(client: TestClient, conn: sqlite3.Connection) -> None:
    board = stuck_board(client, conn, mode="manual")
    assert board["busy"][0]["health"] == "quiet"
    assert [row["why"] for row in board["needs_you"] if row["why"] in ("stuck", "silent")] == []


def test_a_stuck_seat_that_is_also_silent_is_listed_once_as_stuck_and_the_other_silent_is_primes(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    seat(conn)
    seat(conn, OTHER)
    work = hold(client)
    age(conn, work, hours=3)
    quiet = hold(client, OTHER)
    conn.execute("UPDATE seats SET silent_since = ?", (ago(hours=1),))
    board = dispatch.status(conn, settle=False)
    assert [(row["why"], row["seat"]) for row in board["needs_you"]] == [("stuck", MINE)]
    assert [(row["why"], row["seat"]) for row in board["prime"]] == [("silent", OTHER)]
    assert {row["work"] for row in board["needs_you"] + board["prime"]} == {work, quiet}


# The stamps on a seat


def test_said_stamps_said_at(conn: sqlite3.Connection) -> None:
    with store.transaction(conn):
        written = store.write_seat(conn, MINE, {"said": "starting on it"})
    assert written["said"] == "starting on it" and written["said_at"] == store.now()
    with store.transaction(conn):
        store.write_seat(conn, MINE, {"turn": "idle"})
    assert (store.get_seat(conn, MINE) or {})["said"] == "starting on it"


def test_a_turn_going_idle_stamps_when_it_ended(conn: sqlite3.Connection) -> None:
    with store.transaction(conn):
        store.write_seat(conn, MINE, {"turn": "active"})
    assert (store.get_seat(conn, MINE) or {})["turn_ended_at"] is None
    with store.transaction(conn):
        store.write_seat(conn, MINE, {"turn": "idle"})
    found = store.get_seat(conn, MINE) or {}
    assert found["turn_ended_at"] == store.now() and found["turn_started_at"]


def test_a_new_active_turn_keeps_what_the_seat_said(conn: sqlite3.Connection) -> None:
    with store.transaction(conn):
        store.write_seat(conn, MINE, {"task": "work", "said": "halfway"})
        store.write_seat(conn, MINE, {"turn": "active"})
    found = store.get_seat(conn, MINE) or {}
    assert found["said"] == "halfway" and found["said_at"]


def test_clearing_the_task_drops_what_the_seat_said(conn: sqlite3.Connection) -> None:
    with store.transaction(conn):
        store.write_seat(conn, MINE, {"task": "work", "said": "halfway"})
        store.write_seat(conn, MINE, {"task": None})
    found = store.get_seat(conn, MINE) or {}
    assert found["said"] is None and found["said_at"] is None


# The Desk's own assign


def ready(conn: sqlite3.Connection, work: str, **span: float) -> None:
    """The item has waited in the queue `span` (by queued_at and created_at)."""
    conn.execute("UPDATE items SET queued_at = ?, created_at = ? WHERE id = ?", (ago(**span),) * 2 + (work,))


def free_for(conn: sqlite3.Connection, name: str, **span: float) -> None:
    conn.execute("UPDATE seats SET since = ? WHERE name = ?", (ago(**span), name))


def test_the_oldest_ready_item_goes_to_the_free_seat_first(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    seat(conn)
    free_for(conn, MINE, minutes=20)
    newer, older = make(client), make(client)
    ready(conn, newer, minutes=15)
    ready(conn, older, minutes=30)
    assert dispatch.auto_assign(conn) == [(older, MINE)]
    assert (store.get_item(conn, older) or {})["seat"] == MINE
    assert (store.get_item(conn, newer) or {})["state"] == "queued"


def test_the_events_it_writes_are_the_desks_own(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    free_for(conn, MINE, minutes=20)
    work = make(client)
    ready(conn, work, minutes=20)
    dispatch.auto_assign(conn)
    last = conn.execute(
        "SELECT source, actor FROM events WHERE item_id = ? ORDER BY seq DESC", (work,)
    ).fetchone()
    assert (last["source"], last["actor"]) == ("autoassign", "desk")


def test_a_seat_in_another_lane_gets_nothing(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn, lane="dolza-max")
    free_for(conn, MINE, minutes=20)
    work = make(client)
    ready(conn, work, minutes=19)
    assert dispatch.auto_assign(conn) == []
    assert (store.get_item(conn, work) or {})["state"] == "queued"


def test_a_dolza_max_seat_is_lent_an_exedore_max_item_queued_twenty_minutes(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    seat(conn, lane="dolza-max")
    free_for(conn, MINE, minutes=30)
    vertex, work = make(client, lane="vertex"), make(client)
    ready(conn, vertex, minutes=60)
    ready(conn, work, minutes=21)
    assert dispatch.auto_assign(conn) == [(work, MINE)]
    assert (store.get_item(conn, vertex) or {})["state"] == "queued"


def test_auto_assign_never_hands_a_dolza_max_item_to_an_exedore_seat(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    seat(conn)
    free_for(conn, MINE, minutes=60 * 24)
    work = make(client, lane="dolza-max")
    ready(conn, work, minutes=60 * 24)
    assert dispatch.auto_assign(conn) == []
    assert (store.get_item(conn, work) or {})["state"] == "queued"


def test_a_landed_predecessor_holds_its_follower_until_done(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    seat(conn)
    free_for(conn, MINE, minutes=20)
    blocker = make(client, lane="dolza-max")
    waiting = make(client, after=[blocker])
    ready(conn, waiting, minutes=15)
    assert dispatch.auto_assign(conn) == []
    conn.execute("UPDATE items SET state = 'blocked', landed_at = ? WHERE id = ?", (store.now(), blocker))
    assert dispatch.auto_assign(conn) == []
    conn.execute("UPDATE items SET state = 'done' WHERE id = ?", (blocker,))
    assert dispatch.auto_assign(conn) == [(waiting, MINE)]


def test_each_lane_assigns_its_own_oldest_item(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    seat(conn, OTHER, lane="dolza-max")
    free_for(conn, MINE, minutes=20)
    free_for(conn, OTHER, minutes=20)
    mine, theirs = make(client), make(client, lane="dolza-max")
    ready(conn, mine, minutes=20)
    ready(conn, theirs, minutes=20)
    assert sorted(dispatch.auto_assign(conn)) == sorted([(mine, MINE), (theirs, OTHER)])


def test_an_item_waiting_on_unfinished_work_is_skipped(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    free_for(conn, MINE, minutes=20)
    blocker = make(client)
    waiting = make(client, after=[blocker])
    ready(conn, blocker, minutes=1)
    ready(conn, waiting, minutes=40)
    assert dispatch.auto_assign(conn) == []
    conn.execute("UPDATE items SET state = 'done' WHERE id = ?", (blocker,))
    assert dispatch.auto_assign(conn) == [(waiting, MINE)]


def test_a_seat_scott_holds_is_never_picked(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    free_for(conn, MINE, minutes=20)
    conn.execute("UPDATE seats SET owner = 'Scott' WHERE name = ?", (MINE,))
    work = make(client)
    ready(conn, work, minutes=20)
    assert dispatch.auto_assign(conn) == []


def test_work_queued_under_ten_minutes_waits(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    free_for(conn, MINE, minutes=20)
    work = make(client)
    ready(conn, work, minutes=9)
    assert dispatch.auto_assign(conn) == []
    ready(conn, work, minutes=11)
    assert dispatch.auto_assign(conn) == [(work, MINE)]


def test_a_seat_free_under_ten_minutes_is_not_picked(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    free_for(conn, MINE, minutes=9)
    work = make(client)
    ready(conn, work, minutes=30)
    assert dispatch.auto_assign(conn) == []
    free_for(conn, MINE, minutes=11)
    assert dispatch.auto_assign(conn) == [(work, MINE)]


def test_a_mid_turn_seat_is_not_picked(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn, turn="active")
    free_for(conn, MINE, minutes=20)
    work = make(client)
    ready(conn, work, minutes=20)
    assert dispatch.auto_assign(conn) == []


def test_manual_work_is_never_assigned_by_the_desk(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    free_for(conn, MINE, minutes=20)
    work = make(client, mode="manual")
    ready(conn, work, minutes=20)
    assert dispatch.auto_assign(conn) == []


def test_the_autoassign_mark_off_turns_it_off(client: TestClient, conn: sqlite3.Connection) -> None:
    seat(conn)
    free_for(conn, MINE, minutes=20)
    work = make(client)
    ready(conn, work, minutes=20)
    with store.transaction(conn):
        store.set_mark(conn, dispatch.AUTOASSIGN, "off", JOSUI)
    assert dispatch.auto_assign(conn) == []
    with store.transaction(conn):
        store.set_mark(conn, dispatch.AUTOASSIGN, "on", JOSUI)
    assert dispatch.auto_assign(conn) == [(work, MINE)]


def assigned_by_the_desk(client: TestClient, conn: sqlite3.Connection) -> str:
    seat(conn)
    free_for(conn, MINE, minutes=20)
    work = make(client)
    ready(conn, work, minutes=20)
    with store.transaction(conn):
        assert dispatch.auto_assign(conn) == [(work, MINE)]
    return work


def test_next_delivers_the_desks_assign_with_the_switch_off(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = assigned_by_the_desk(client, conn)
    assert store.get_mark(conn, dispatch.AUTODISPATCH) is None
    events = conn.execute("SELECT count(*) FROM events WHERE item_id = ?", (work,)).fetchone()[0]
    handed = dispatch.next_item(conn, MINE)
    assert handed is not None and handed["id"] == work and handed["seat"] == MINE
    assert conn.execute("SELECT count(*) FROM events WHERE item_id = ?", (work,)).fetchone()[0] == events


def test_next_will_not_redeliver_once_the_seat_started_a_turn(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    assigned_by_the_desk(client, conn)
    conn.execute("UPDATE seats SET turn = 'active' WHERE name = ?", (MINE,))
    with pytest.raises(store.Conflict, match="busy"):
        dispatch.next_item(conn, MINE)


def test_next_delivers_josuis_assign_as_the_desks_brief_until_it_is_acknowledged_or_old(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    seat(conn)
    work = hold(client)
    assert (dispatch.next_item(conn, MINE) or {}).get("id") == work
    age(conn, work, minutes=11)
    with pytest.raises(store.Conflict, match="busy"):
        dispatch.next_item(conn, MINE)


# Reconcile


def test_reconcile_assigns_and_counts_it(client: TestClient, conn: sqlite3.Connection, db: Path) -> None:
    seat(conn)
    free_for(conn, MINE, minutes=20)
    work = make(client)
    ready(conn, work, minutes=20)
    assert reconcile.run(str(db), reconcile.Settings())["assigned"] == 1
    assert (store.get_item(conn, work) or {})["seat"] == MINE


def test_reconcile_queues_an_unacknowledged_assign_again(
    client: TestClient, conn: sqlite3.Connection, db: Path
) -> None:
    work = assigned_by_the_desk(client, conn)
    conn.execute(
        "UPDATE items SET assigned_at = ? WHERE id = ?",
        (ago(seconds=ACK_AFTER.total_seconds() + 60),) + (work,),
    )
    free_for(conn, MINE, hours=1)
    ran = reconcile.run(str(db), reconcile.Settings())
    found = store.get_item(conn, work) or {}
    assert ran["unacked"] == 1 and (found["state"], found["seat"]) == ("queued", None)


def test_reconcile_leaves_a_recent_assign_alone(
    client: TestClient, conn: sqlite3.Connection, db: Path
) -> None:
    work = assigned_by_the_desk(client, conn)
    assert reconcile.run(str(db), reconcile.Settings())["unacked"] == 0
    assert (store.get_item(conn, work) or {})["state"] == "assigned"


@pytest.mark.parametrize("started_ago", [timedelta(minutes=2)])
def test_reconcile_waits_for_the_desk_to_be_up_before_assigning(
    client: TestClient, conn: sqlite3.Connection, db: Path, started_ago: timedelta
) -> None:
    seat(conn)
    free_for(conn, MINE, minutes=20)
    work = make(client)
    ready(conn, work, minutes=20)
    ran = reconcile.run(str(db), reconcile.Settings(), datetime.now(UTC) - started_ago)
    assert ran["assigned"] == 0 and (store.get_item(conn, work) or {})["state"] == "queued"
