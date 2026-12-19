"""What wakes Prime beyond a seat's or Scott's write: what the Desk itself did that Prime acts on. Each
event wakes Prime once, naming the item, and the next ask is quiet again."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from http.client import CREATED
from typing import Any

from conftest import Keys, record, up_seat
from fastapi.testclient import TestClient

from ashigaru.desk import dispatch, store
from ashigaru.desk.model import Verdict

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


def test_ci_green_waits_for_a_required_check_that_has_not_reported(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = make(client)
    conn.execute("UPDATE items SET pr = ? WHERE id = ?", (PR, work))
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, source, seen_at)"
        " VALUES (?, 'crunchtools/ashigaru', 'story', 'open', ?, 'test', 'x')",
        (PR, SHA),
    )
    armed(conn)
    store.write_check(
        conn,
        {
            "repo": "crunchtools/ashigaru",
            "sha": SHA,
            "key": "lint",
            "name": "lint",
            "verdict": "success",
            "run": "1",
            "url": None,
            "source": "github",
            "updated_at": ago(seconds=5),
        },
    )
    verdicts = {"lint": Verdict.SUCCESS, "sdlc ci": Verdict.PENDING}  # never reported: pending
    asked: list[tuple[str, str, str | None]] = []

    def required(repo: str, sha: str, branch: str | None) -> tuple[str, dict[str, Verdict]]:
        asked.append((repo, sha, branch))
        return "main", dict(verdicts)

    dispatch._short.clear()
    assert dispatch.prime_wake(conn, required=required) is None  # every reported check passed
    assert dispatch.prime_wake(conn, required=required) is None
    assert asked == [("crunchtools/ashigaru", SHA, None)]  # held: not asked again every tick
    verdicts["sdlc ci"] = Verdict.SUCCESS
    dispatch._short.clear()  # as HOLD_FOR passing does, or a new check landing on the head
    brief = dispatch.prime_wake(conn, required=required) or ""
    assert f"- {work}: CI green on {PR}" in brief
    assert dispatch.prime_wake(conn, required=required) is None


def test_a_head_held_short_still_wakes_prime_once_after_another_wake_moves_the_mark(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = make(client)
    conn.execute("UPDATE items SET pr = ? WHERE id = ?", (PR, work))
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, source, seen_at)"
        " VALUES (?, 'crunchtools/ashigaru', 'story', 'open', ?, 'test', 'x')",
        (PR, SHA),
    )
    armed(conn)
    store.write_check(
        conn,
        {
            "repo": "crunchtools/ashigaru",
            "sha": SHA,
            "key": "sdlc ci",
            "name": "sdlc ci",
            "verdict": "success",
            "run": "1",
            "url": None,
            "source": "github",
            "updated_at": ago(seconds=5),
        },
    )
    conn.execute("UPDATE ci_checks SET received_at = ?", (ago(seconds=5),))
    verdicts = {"sdlc ci": Verdict.PENDING}  # the forge read just as the last check landed

    def required(repo: str, sha: str, branch: str | None) -> tuple[str, dict[str, Verdict]]:
        return "main", dict(verdicts)

    dispatch._short.clear()
    assert dispatch.prime_wake(conn, required=required) is None
    with store.transaction(conn):
        made = store.insert_item(conn, {"task": "t", "state": "triage"}, "intake", "webhook")
    dispatch._short.clear()
    brief = dispatch.prime_wake(conn, required=required) or ""
    assert f"- {made} by intake: {dispatch.CREATED}" in brief
    assert "CI green" not in brief  # still short: the mark moves past its check
    verdicts["sdlc ci"] = Verdict.SUCCESS
    dispatch._short.clear()  # as HOLD_FOR passing does; no new check lands
    brief = dispatch.prime_wake(conn, required=required) or ""
    assert brief.count("CI green") == 1
    assert f"- {work}: CI green on {PR}" in brief
    dispatch._short.clear()
    assert dispatch.prime_wake(conn, required=required) is None
    assert store.json_mark(conn, dispatch.HELD) == {}


def test_ci_green_is_held_when_the_required_checks_cannot_be_read(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = make(client)
    conn.execute("UPDATE items SET pr = ? WHERE id = ?", (PR, work))
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, source, seen_at)"
        " VALUES (?, 'crunchtools/ashigaru', 'story', 'open', ?, 'test', 'x')",
        (PR, SHA),
    )
    armed(conn)
    store.write_check(
        conn,
        {
            "repo": "crunchtools/ashigaru",
            "sha": SHA,
            "key": "lint",
            "name": "lint",
            "verdict": "success",
            "run": "1",
            "url": None,
            "source": "github",
            "updated_at": ago(seconds=5),
        },
    )

    def unreadable(repo: str, sha: str, branch: str | None) -> tuple[str, dict[str, Verdict]]:
        raise OSError("forge down")

    dispatch._short.clear()
    assert dispatch.prime_wake(conn, required=unreadable) is None


def test_ci_going_green_on_a_release_leases_pr_wakes_prime(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work, release = make(client), "crunchtools/ashigaru#78"
    conn.execute(
        "INSERT INTO releases (repo, version, item, started_at, started_by, pr)"
        " VALUES ('crunchtools/ashigaru', '1.2.3', ?, ?, ?, ?)",
        (work, ago(hours=1), JOSUI, release),
    )
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, source, seen_at)"
        " VALUES (?, 'crunchtools/ashigaru', 'story', 'open', ?, 'test', 'x')",
        (release, SHA),
    )
    armed(conn)
    store.write_check(
        conn,
        {
            "repo": "crunchtools/ashigaru",
            "sha": SHA,
            "key": "sdlc ci",
            "name": "sdlc ci",
            "verdict": "success",
            "run": "1",
            "url": None,
            "source": "github",
            "updated_at": ago(seconds=5),
        },
    )
    verdicts = {"sdlc ci": Verdict.SUCCESS}
    dispatch._short.clear()
    brief = dispatch.prime_wake(conn, required=lambda repo, sha, branch: ("main", dict(verdicts))) or ""
    assert brief.count("CI green") == 1
    assert f"- {work}: CI green on {release}" in brief
    assert dispatch.prime_wake(conn) is None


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


SUBJECT = """
    INSERT INTO subjects (subject_key, repo, kind, state, title, author, source, source_updated_at, seen_at,
        unlinked_at)
    VALUES (?, 'crunchtools/ashigaru', 'story', ?, 't', 'fatherlinux', 'webhook', ?, ?, ?)
"""


def blocked(client: TestClient, conn: sqlite3.Connection, on: str, **fields: Any) -> str:
    """An item blocked on `on` that has sat unchanged for half an hour."""
    work = make(client, **fields)
    with store.transaction(conn):
        store.update_item(conn, work, {"state": "blocked", "blocked_reason": "r", "blocked_on": on}, JOSUI)
    conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (ago(minutes=30), work))
    return work


def test_every_board_row_prime_acts_on_wakes_prime_once_per_remind_period(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    """The invariant (a2563): every row the board routes to Prime, unchanged for REMIND_EVERY, is in the
    wake, and nothing the board leaves for Scott is. A row reminds Prime at most once per REMIND_EVERY."""
    item = blocked(client, conn, "prime")
    escalated = blocked(client, conn, "prime")
    conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (ago(hours=30), escalated))
    scotts = blocked(client, conn, "scott")
    manual = blocked(client, conn, "prime", mode="manual")
    half_hour = ago(minutes=30)
    unlinked, work, outsider = "crunchtools/ashigaru#901", "crunchtools/nagios-agent#233", "crunchtools/x#5"
    conn.execute(SUBJECT, (unlinked, "open", half_hour, half_hour, half_hour))
    conn.execute(SUBJECT, (work, "merged", half_hour, half_hour, half_hour))
    conn.execute(
        "INSERT INTO sweeps (trigger, started_at, finished_at, outsiders) VALUES ('timer', ?, ?, ?)",
        (half_hour, half_hour, json.dumps([{"subject_key": outsider, "ref": None, "author": "o"}])),
    )
    board = dispatch.status(conn, settle=False)
    for_prime = {dispatch.row_key(row) for row in board["prime"]}
    for_prime |= {dispatch.row_key(row) for row in board["needs_you"] if row["escalated"]}
    for_scott = {dispatch.row_key(row) for row in board["needs_you"] if not row["escalated"]}
    assert {item, escalated, unlinked, work} <= for_prime
    assert {scotts, manual, outsider} <= for_scott  # outsiders are Scott's to queue or close
    armed(conn)
    brief = woke(conn)
    for key in for_prime:
        assert f"- {key}: " in brief
    for key in for_scott:
        assert key not in brief
    reminded = store.json_mark(conn, dispatch.REMINDED)
    conn.execute(
        "UPDATE marks SET value = ? WHERE name = ?",
        (json.dumps(dict.fromkeys(reminded, ago(minutes=21))), dispatch.REMINDED),
    )
    again = woke(conn)
    assert all(f"- {key}: " in again for key in for_prime)


def test_a_board_row_younger_than_the_remind_period_does_not_wake_prime(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = blocked(client, conn, "prime")
    conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (ago(minutes=5), work))
    armed(conn)
    assert dispatch.prime_wake(conn) is None


def ahead(**span: float) -> str:
    return (datetime.now(UTC) + timedelta(**span)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_a_row_parked_by_check_after_reminds_prime_only_once_it_passes(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    """`_due` (a2590): a row blocked on Prime parked by check_after wakes nobody; once it passes, one wake."""
    work = blocked(client, conn, "prime")
    conn.execute("UPDATE items SET check_after = ? WHERE id = ?", (ahead(hours=1), work))
    armed(conn)
    assert dispatch.prime_wake(conn) is None
    conn.execute("UPDATE items SET check_after = ? WHERE id = ?", (ago(minutes=1), work))
    assert woke(conn).count(f"- {work}: ") == 1


def test_an_item_parked_by_check_after_skips_the_round_until_it_passes(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    """`_stale` (a2590): an item queued in Prime's lane, parked, is no round's; once it passes, one line."""
    work = make(client, lane="prime", mode="manual", check_after=ahead(days=1))
    with store.transaction(conn):
        store.update_item(conn, work, {"state": "queued"}, JOSUI)
    conn.execute(
        "UPDATE items SET updated_at = ?, queued_at = ? WHERE id = ?", (ago(hours=2), ago(hours=2), work)
    )
    conn.execute("UPDATE events SET at = ? WHERE item_id = ?", (ago(hours=2), work))
    assert dispatch.prime_wake(conn) is None
    conn.execute("UPDATE marks SET updated_at = ? WHERE name = ?", (ago(hours=2), dispatch.WAKE))
    assert dispatch.prime_wake(conn) is None  # parked, and no auto work open
    conn.execute("UPDATE items SET check_after = ? WHERE id = ?", (ago(minutes=1), work))
    brief = woke(conn)
    assert brief.count(f"- {work}: ") == 1
    assert f"- {work}: waiting on Prime since" in brief


def test_auto_work_only_scott_or_the_clock_can_move_skips_the_round_until_a_check_after_passes(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    """OPEN_AUTO (a2597): auto work blocked on Scott, or parked by a check_after still ahead, opens no
    round; once the check_after passes, the round fires again."""
    blocked(client, conn, "scott")
    parked = make(client, check_after=ahead(days=1))
    with store.transaction(conn):
        store.update_item(conn, parked, {"state": "queued"}, JOSUI)
    armed(conn)
    conn.execute("UPDATE marks SET updated_at = ? WHERE name = ?", (ago(hours=2), dispatch.WAKE))
    assert dispatch.prime_wake(conn) is None
    conn.execute("UPDATE items SET check_after = ? WHERE id = ?", (ago(minutes=1), parked))
    assert "no word in 1h and auto work is open" in woke(conn)


def test_auto_work_blocked_on_prime_still_opens_the_round(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    """OPEN_AUTO (a2597) narrows only Scott's blocks: a block on Prime is still work a round is for."""
    blocked(client, conn, "prime")
    armed(conn)
    conn.execute("UPDATE marks SET updated_at = ? WHERE name = ?", (ago(hours=2), dispatch.WAKE))
    assert dispatch.prime_wake(conn)
