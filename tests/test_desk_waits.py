"""Who every open item waits on, and since when (waits.py), one owner rule at a time; the board's
WAITING, longest first by owner; and Prime's claim, which holds an item without its seat."""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from http.client import CONFLICT, FORBIDDEN, NOT_FOUND, OK, UNPROCESSABLE_ENTITY
from pathlib import Path
from typing import Any

import pytest
from conftest import Keys, record, up_seat
from fastapi.testclient import TestClient

from ashigaru.desk import dispatch, store, waits

JOSUI, MINE = "Josui Prime", "Exedore 1 - Max"
SINCE, LATER = "2026-12-01T00:00:00Z", "2026-12-02T00:00:00Z"


def ago(**span: float) -> str:
    return (datetime.now(UTC) - timedelta(**span)).strftime("%Y-%m-%dT%H:%M:%SZ")


def row(**fields: Any) -> dict[str, Any]:
    """An open auto item as store.check reads it, queued in a lane, `fields` over it."""
    return {
        "id": "a1",
        "state": "queued",
        "mode": "auto",
        "lane": "exedore-max",
        "seat": None,
        "pr": None,
        "after": [],
        "extra": {},
        "wrap": None,
        "question": None,
        "question_at": None,
        "blocked_on": None,
        "blocked_reason": None,
        "assigned_at": None,
        "queued_at": None,
        "updated_at": SINCE,
        **fields,
    }


def seat_row(**fields: Any) -> dict[str, Any]:
    return {"name": MINE, "turn": "active", "owner": None, "waiting_on": None, "updated_at": LATER, **fields}


# One rule at a time: (item, facts) -> owner

RULES = [
    ("question", row(question="which?", question_at=LATER), {}, "scott", LATER),
    ("blocked-on-scott", row(state="blocked", blocked_on="scott"), {}, "scott", SINCE),
    ("blocked-on-seat", row(state="blocked", blocked_on="seat"), {}, "seat", SINCE),
    ("blocked-auto-unnamed", row(state="blocked"), {}, "prime", SINCE),
    ("blocked-manual-unnamed", row(state="blocked", mode="manual"), {}, "scott", SINCE),
    ("release-in-flight", row(state="review"), {"flying": ("o/r 1.2.0", LATER)}, "machine", LATER),
    ("machine-watch", row(state="review", machine="machine: deploy running"), {}, "machine", SINCE),
    ("machine-watch-none", row(state="review", machine=None), {}, "prime", SINCE),
    ("triage", row(state="triage"), {}, "prime", SINCE),
    ("triage-held", row(state="triage", extra={"triage": {"awaiting": "held"}}), {}, "scott", SINCE),
    (
        "triage-approval-m",
        row(state="triage", extra={"triage": {"awaiting": "approval"}}),
        {},
        "prime",
        SINCE,
    ),
    (
        "triage-approval-l",
        row(state="triage", extra={"triage": {"awaiting": "approval", "size": 8}}),
        {},
        "scott",
        SINCE,
    ),
    (
        "triage-writers-pr",
        row(state="triage", extra={"trusted": True, "triage": {"awaiting": "approval"}}),
        {},
        "prime",
        SINCE,
    ),
    ("proposed", row(state="proposed"), {}, "scott", SINCE),
    ("held-for-maintainer", row(extra={"trusted": False}), {}, "scott", SINCE),
    ("held-for-maintainer-in-triage", row(state="triage", extra={"trusted": False}), {}, "scott", SINCE),
    ("over-envelope", row(state="working", seat=MINE, extra={"stop": {"level": 1}}), {}, "prime", SINCE),
    (
        "xl-checkpoint",
        row(state="working", seat=MINE, extra={"stop": {"level": 2, "checkpoint": True}}),
        {},
        "scott",
        SINCE,
    ),
    (
        "prime-claimed",
        row(state="working", extra={"claimed": {"by": JOSUI, "at": LATER}}),
        {},
        "prime",
        LATER,
    ),
    ("seat-holds", row(state="working", seat=MINE, assigned_at=LATER), {"seat": seat_row()}, "seat", LATER),
    (
        "manual-question-on-an-idle-session",
        row(state="working", seat=MINE, mode="manual", question="which repo?", question_at=LATER),
        {"seat": seat_row(turn="idle", waiting_on="Done: PR is green.")},
        "scott",
        LATER,
    ),
    (
        "manual-seat-working",
        row(state="working", seat=MINE, mode="manual", assigned_at=LATER),
        {"seat": seat_row()},
        "seat",
        LATER,
    ),
    ("review-checks-running", row(state="review", pr="o/r#1"), {"pending": LATER}, "machine", LATER),
    ("review", row(state="review", pr="o/r#1"), {}, "prime", SINCE),
    ("queued-after", row(after=["a0"]), {"undone": ["a0"]}, "seat", SINCE),
    ("queued-no-lane", row(lane=None), {}, "prime", SINCE),
    ("queued-primes-lane", row(lane="prime"), {}, "prime", SINCE),
    ("queued-manual", row(mode="manual"), {}, "scott", SINCE),
    ("queued-in-lane", row(queued_at=LATER), {}, "seat", LATER),
]


@pytest.mark.parametrize(
    ("item", "facts", "owner", "since"), [rule[1:] for rule in RULES], ids=[r[0] for r in RULES]
)
def test_each_open_item_names_who_it_waits_on_and_since_when(
    item: dict[str, Any], facts: dict[str, Any], owner: str, since: str
) -> None:
    found = waits.derive(item, {"since": SINCE, **facts})
    assert found is not None
    assert (found["waiting_on"], found["waiting_since"]) == (owner, since)
    assert found["waiting_why"]


@pytest.mark.parametrize(
    "item", [row(state="done"), row(state="wontdo"), row(state="working", wrap="cleared")]
)
def test_a_closed_or_cleared_item_waits_on_nobody(item: dict[str, Any]) -> None:
    assert waits.derive(item, {}) is None


@pytest.mark.parametrize("said", ["Done: PR #12 is green.", None, "ok to merge?", "Ship it as **1.2.0?**"])
def test_scotts_own_idle_session_waits_on_nobody(said: str | None) -> None:
    """a2299, a2382: a manual session idle on its seat is Scott's own, not a wait, even when its last
    words ask him something."""
    item = row(state="working", seat=MINE, mode="manual")
    found = waits.derive(item, {"since": SINCE, "seat": seat_row(turn="idle", waiting_on=said)})
    assert found == {"waiting_on": None, "waiting_since": None, "waiting_why": None}


def test_primes_own_seat_session_waits_on_nobody() -> None:
    """a2309: an item on Prime's own seat is Prime at work, not a wait on Prime."""
    item = row(state="working", seat=JOSUI, assigned_at=LATER)
    found = waits.derive(item, {"since": SINCE, "seat": None})
    assert found == {"waiting_on": None, "waiting_since": None, "waiting_why": None}


def test_the_board_leads_with_the_owner_whose_wait_is_longest() -> None:
    rows: list[dict[str, Any]] = [
        {"id": "a1", "waiting_on": "seat", "waiting_since": "2026-12-01T05:00:00Z"},
        {"id": "a2", "waiting_on": "scott", "waiting_since": "2026-12-01T03:00:00Z"},
        {"id": "a3", "waiting_on": "seat", "waiting_since": "2026-12-01T01:00:00Z"},
        {"id": "a4", "waiting_on": None, "waiting_since": None},
    ]
    found = waits.longest(rows)
    assert [(group["owner"], [item["id"] for item in group["items"]]) for group in found] == [
        ("seat", ["a3", "a1"]),
        ("scott", ["a2"]),
    ]


# From the store: the facts annotate reads


def make(client: TestClient, **fields: Any) -> str:
    return str(record(client, {"task": "t", "lane": "exedore-max", **fields}).json()["id"])


def annotated(conn: sqlite3.Connection, item_id: str) -> dict[str, Any]:
    found = store.get_item(conn, item_id)
    assert found is not None
    return waits.annotate(conn, [found])[0]


def waiting(conn: sqlite3.Connection, item_id: str) -> tuple[str | None, str | None]:
    found = annotated(conn, item_id)
    return found["waiting_on"], found["waiting_why"]


def test_an_item_after_an_undone_one_waits_on_its_seat_and_after_a_done_one_on_the_lane(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    first = make(client)
    then = make(client, after=[first])
    assert waiting(conn, then) == ("seat", f"after {first}")
    with store.transaction(conn):
        store.update_item(conn, first, {"state": "done"}, JOSUI)
    assert waiting(conn, then) == ("seat", "next free seat in exedore-max")


def test_an_item_after_a_landed_open_one_still_waits_on_it(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    first = make(client)
    then = make(client, after=[first])
    conn.execute("UPDATE items SET state = 'blocked', landed_at = ? WHERE id = ?", (store.now(), first))
    assert waiting(conn, then) == ("seat", f"after {first}")


def test_a_review_whose_pr_checks_run_waits_on_the_machine_then_on_prime(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = make(client, state="review", pr="o/r#7")
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, source, seen_at)"
        " VALUES ('o/r#7', 'o/r', 'pr', 'open', 'abc', 'test', ?)",
        (store.now(),),
    )
    check = "INSERT INTO ci_checks VALUES ('o/r', 'abc', 'k', 'ci', ?, 'r', NULL, 'test', ?, ?)"
    conn.execute(check, ("pending", SINCE, SINCE))
    later = "INSERT INTO ci_checks VALUES ('o/r', 'abc', 'k2', 'lint', 'success', 'r', NULL, 'test', ?, ?)"
    conn.execute(later, (LATER, LATER))
    assert waiting(conn, work) == ("machine", "checks running on o/r#7")
    assert annotated(conn, work)["waiting_since"] == SINCE
    conn.execute("UPDATE ci_checks SET verdict = 'success'")
    assert waiting(conn, work) == ("prime", "in review, Prime lands it")


def test_an_item_whose_release_is_in_flight_waits_on_the_machine(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    work = make(client, state="review")
    conn.execute(
        "INSERT INTO releases (repo, version, item, started_at, started_by) VALUES ('o/r', '1.2.0', ?, ?, ?)",
        (work, LATER, JOSUI),
    )
    found = annotated(conn, work)
    assert (found["waiting_on"], found["waiting_since"]) == ("machine", LATER)


def test_status_and_work_carry_the_wait_for_every_open_item(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    blocked, queued = make(client), make(client, lane=None)
    with store.transaction(conn):
        store.update_item(
            conn, blocked, {"state": "blocked", "blocked_reason": "a key", "blocked_on": "scott"}, JOSUI
        )
    work = {row["id"]: row["waiting_on"] for row in dispatch.work(conn)["items"]}
    assert work == {blocked: "scott", queued: "prime"}
    board = dispatch.status(conn, settle=False)["waiting"]
    assert {group["owner"]: [item["id"] for item in group["items"]] for group in board} == {
        "scott": [blocked],
        "prime": [queued],
    }


def test_waiting_on_scott_drops_his_idle_sessions_even_when_they_ask(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    """a2299, a2382: an idle manual session is not under Waiting on Scott, even when its last words ask
    him something; a manual item with an open question and a manual item blocked are."""
    other, third = "Exedore 2 - Max", "Exedore 4 - Max"
    for name in (MINE, other, third):
        up_seat(conn, name, lane="exedore-max")
    resting = make(client, mode="manual", assign={"seat": MINE})
    asking = make(client, mode="manual", assign={"seat": other})
    questioned = make(client, mode="manual", assign={"seat": third})
    blocked = make(client, mode="manual")
    with store.transaction(conn):
        store.write_seat(conn, MINE, {"turn": "idle", "waiting_on": "Done: the PR is green and merged."})
        store.write_seat(conn, other, {"turn": "idle", "waiting_on": "Want me to cut 1.2.0?"})
        store.write_seat(conn, third, {"turn": "idle", "waiting_on": "Done."})
        store.update_item(conn, questioned, {"question": "which repo?", "question_at": LATER}, JOSUI)
        store.update_item(conn, blocked, {"state": "blocked", "blocked_reason": "a key"}, JOSUI)
    board = dispatch.status(conn, settle=False)["waiting"]
    found = {group["owner"]: {item["id"] for item in group["items"]} for group in board}
    assert found.get("scott") == {questioned, blocked}
    assert all(resting not in members and asking not in members for members in found.values())
    assert waiting(conn, resting) == (None, None)


# Prime's claim


def test_prime_claims_a_queued_item_working_on_no_seat_beside_scotts_hold(
    client: TestClient, conn: sqlite3.Connection, keys: Keys
) -> None:
    up_seat(conn, JOSUI, lane="prime")
    held = make(client, mode="manual", lane="prime", assign={"seat": JOSUI})
    work = make(client, lane=None)
    found = client.post(f"/v1/items/{work}/claim", headers=keys[JOSUI])
    assert found.status_code == OK
    item = found.json()
    assert (item["state"], item["seat"], item["lane"], item["extra"]["claimed"]["by"]) == (
        "working",
        None,
        "prime",
        JOSUI,
    )
    assert (store.get_seat(conn, JOSUI) or {}).get("item") == held
    assert waiting(conn, work) == ("prime", "Prime is working it")
    assert client.get("/v1/status", headers=keys[JOSUI]).json()["waiting"]


def test_prime_claims_an_item_in_triage_unless_triage_holds_it_for_scott(
    client: TestClient, conn: sqlite3.Connection, keys: Keys
) -> None:
    open_triage = make(client, state="triage")
    assert client.post(f"/v1/items/{open_triage}/claim", headers=keys[JOSUI]).json()["state"] == "working"
    for awaiting in ("held", "approval"):
        held = make(client, state="triage")
        extra = f'{{"triage": {{"awaiting": "{awaiting}", "size": 8}}}}'
        conn.execute("UPDATE items SET extra = ? WHERE id = ?", (extra, held))
        assert client.post(f"/v1/items/{held}/claim", headers=keys[JOSUI]).status_code == CONFLICT, awaiting


def test_prime_claims_an_item_only_once_what_it_is_after_is_done(
    client: TestClient, conn: sqlite3.Connection, keys: Keys
) -> None:
    first = make(client)
    then = make(client, after=[first])
    assert client.post(f"/v1/items/{then}/claim", headers=keys[JOSUI]).status_code == CONFLICT
    with store.transaction(conn):
        store.update_item(conn, first, {"state": "done"}, JOSUI)
    assert client.post(f"/v1/items/{then}/claim", headers=keys[JOSUI]).json()["state"] == "working"


def test_check_carries_the_wait_and_a_closed_item_none(
    client: TestClient, conn: sqlite3.Connection, keys: Keys
) -> None:
    live, done = make(client, lane=None), make(client)
    with store.transaction(conn):
        store.update_item(conn, done, {"state": "done"}, JOSUI)
    rows = {row["id"]: row for row in client.get("/v1/check?all=true", headers=keys[JOSUI]).json()}
    assert (rows[live]["waiting_on"], rows[live]["waiting_why"]) == ("prime", "queued with no lane")
    assert rows[live]["waiting_since"]
    assert (rows[done]["waiting_on"], rows[done]["waiting_since"], rows[done]["waiting_why"]) == (
        None,
        None,
        None,
    )


SCOTTS = [
    {"state": "triage", "extra": '{"trusted": false}', "question": None},
    {"state": "queued", "extra": '{"trusted": false}', "question": None},
    {"state": "triage", "extra": "{}", "question": "which?"},
]


@pytest.mark.parametrize("held", SCOTTS)
def test_prime_does_not_claim_what_waits_on_scott(
    client: TestClient, conn: sqlite3.Connection, keys: Keys, held: dict[str, Any]
) -> None:
    work = make(client, state=held["state"])
    conn.execute(
        "UPDATE items SET extra = ?, question = ? WHERE id = ?", (held["extra"], held["question"], work)
    )
    found = client.post(f"/v1/items/{work}/claim", headers=keys[JOSUI])
    assert found.status_code == CONFLICT and "waits on Scott" in found.json()["detail"]
    assert (store.get_item(conn, work) or {}).get("state") == held["state"]


@pytest.mark.parametrize("fields", [{"mode": "manual"}, {"state": "blocked"}, {"state": "done"}])
def test_prime_does_not_claim_scotts_work_or_an_item_not_waiting_in_the_queue(
    client: TestClient, keys: Keys, fields: dict[str, Any]
) -> None:
    work = make(client, **fields)
    assert client.post(f"/v1/items/{work}/claim", headers=keys[JOSUI]).status_code == CONFLICT


def test_prime_does_not_claim_an_item_a_seat_holds(
    client: TestClient, conn: sqlite3.Connection, keys: Keys
) -> None:
    up_seat(conn, MINE, lane="exedore-max")
    work = make(client, assign={"seat": MINE})
    assert client.post(f"/v1/items/{work}/claim", headers=keys[JOSUI]).status_code == CONFLICT


def test_an_open_pr_whose_items_are_all_closed_waits_on_prime(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    done, live = make(client), make(client)
    with store.transaction(conn):
        store.update_item(conn, done, {"state": "done"}, JOSUI)
    for key in ("o/r#8", "o/r#9"):
        conn.execute(
            "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, title, source, seen_at)"
            " VALUES (?, 'o/r', 'story', 'open', 'abc', 'a follow-up', 'test', ?)",
            (key, store.now()),
        )
    with store.transaction(conn):
        store.link_subject(conn, "o/r#8", done, JOSUI)
        store.link_subject(conn, "o/r#9", live, JOSUI)
    found = waits.stranded_prs(conn)
    assert [(row["id"], row["waiting_on"]) for row in found] == [("o/r#8", "prime")]
    assert done in found[0]["waiting_why"]
    assert [row["id"] for row in dispatch.work(conn)["stranded_prs"]] == ["o/r#8"]
    prime = next(
        group for group in dispatch.status(conn, settle=False)["waiting"] if group["owner"] == "prime"
    )
    assert "o/r#8" in [row["id"] for row in prime["items"]]


def test_the_release_pr_of_a_lease_in_flight_is_not_stranded(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    """a2425: the Desk's own release PR, its items closed, waits on its lease's pipeline, not on Prime:
    the one the lease claimed (o/r), or one linked to its item titled with its version (o/s). Once the
    lease ends, a PR still open is stranded again."""
    claimed, named, other = make(client), make(client), make(client)
    with store.transaction(conn):
        for done in (claimed, named, other):
            store.update_item(conn, done, {"state": "done"}, JOSUI)
    for key, repo, title in (("o/r#8", "O/r", "chore(release): 6.41.1"),
                             ("o/s#9", "O/s", "chore(release): 6.41.1 (a1)"),
                             ("o/r#10", "O/r", "a follow-up")):  # fmt: skip
        conn.execute(
            "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, title, source, seen_at)"
            " VALUES (?, ?, 'story', 'open', 'abc', ?, 'test', ?)",
            (key, repo, title, store.now()),
        )
    with store.transaction(conn):
        for key, done in (("o/r#8", claimed), ("o/s#9", named), ("o/r#10", other)):
            store.link_subject(conn, key, done, JOSUI)
    for repo, done, pr in (("o/r", claimed, "o/r#8"), ("o/s", named, None)):
        conn.execute(
            "INSERT INTO releases (repo, version, item, started_at, started_by, pr)"
            " VALUES (?, '6.41.1', ?, ?, 'test', ?)",
            (repo, done, store.now(), pr),
        )
    assert [row["id"] for row in waits.stranded_prs(conn)] == ["o/r#10"]
    prime = next(
        group for group in dispatch.status(conn, settle=False)["waiting"] if group["owner"] == "prime"
    )
    assert [row["id"] for row in prime["items"]] == ["o/r#10"]
    conn.execute("UPDATE releases SET ended_at = ?", (store.now(),))
    assert {row["id"] for row in waits.stranded_prs(conn)} == {"o/r#10", "o/r#8", "o/s#9"}


def stray(conn: sqlite3.Connection, key: str) -> None:
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, title, source, seen_at)"
        " VALUES (?, 'o/r', 'story', 'open', 'abc', 'a stray', 'test', ?)",
        (key, store.now()),
    )


def test_a_dismissed_stray_pr_leaves_the_stranded_list_and_stays_off_it(
    client: TestClient, conn: sqlite3.Connection, keys: Keys
) -> None:
    done = make(client)
    with store.transaction(conn):
        store.update_item(conn, done, {"state": "done"}, JOSUI)
    stray(conn, "o/r#8")
    with store.transaction(conn):
        store.link_subject(conn, "o/r#8", done, JOSUI)
    assert [row["id"] for row in waits.stranded_prs(conn)] == ["o/r#8"]
    sent = client.post("/v1/subjects/o/r%238/dismiss", json={"reason": "a bot's"}, headers=keys[JOSUI])
    assert sent.status_code == OK and sent.json()["reason"] == "a bot's" and sent.json()["by"] == JOSUI
    assert waits.stranded_prs(conn) == []
    assert dispatch.work(conn)["stranded_prs"] == []
    conn.execute("UPDATE subjects SET head_sha = 'def', title = 'again' WHERE subject_key = 'o/r#8'")
    assert waits.stranded_prs(conn) == [], "a re-read of the subject leaves the dismissal"


def test_a_pr_an_open_item_holds_is_not_dismissed(
    client: TestClient, conn: sqlite3.Connection, keys: Keys
) -> None:
    live = make(client)
    stray(conn, "o/r#9")
    with store.transaction(conn):
        store.link_subject(conn, "o/r#9", live, JOSUI)
    held = client.post("/v1/subjects/o/r%239/dismiss", json={"reason": "x"}, headers=keys[JOSUI])
    assert held.status_code == CONFLICT and held.json()["code"] == "held" and live in held.json()["detail"]
    assert conn.execute("SELECT count(*) FROM dismissed").fetchone()[0] == 0


def test_dismissing_needs_a_known_subject_an_admin_and_a_reason(
    client: TestClient, conn: sqlite3.Connection, keys: Keys
) -> None:
    stray(conn, "o/r#7")
    body = {"reason": "x"}
    unseen = client.post("/v1/subjects/o/r%2399/dismiss", json=body, headers=keys[JOSUI])
    assert unseen.status_code == NOT_FOUND
    assert client.post("/v1/subjects/o/r%237/dismiss", json=body, headers=keys[MINE]).status_code == FORBIDDEN
    for empty in ({"reason": ""}, {"reason": "  "}, {}):
        asked = client.post("/v1/subjects/o/r%237/dismiss", json=empty, headers=keys[JOSUI])
        assert asked.status_code == UNPROCESSABLE_ENTITY


def test_an_idle_manual_seat_that_asked_is_not_in_needs_you(conn: sqlite3.Connection) -> None:
    """a2382: Scott's own session idle on a question is his, not a NEEDS YOU row or a wait on him."""
    up_seat(conn, MINE, lane="exedore-max")
    held = dispatch.report_seat(conn, MINE, {"turn": "active", "task": "typed prompt"}, MINE)
    dispatch.report_seat(conn, MINE, {"turn": "idle", "waiting_on": "ok to merge?"}, MINE)
    board = dispatch.status(conn, settle=False)
    assert [need for need in board["needs_you"] + board["prime"] if need.get("seat") == MINE] == []
    item = store.get_item(conn, held["item"])
    assert item is not None
    [found] = waits.annotate(conn, [item])
    assert found["waiting_on"] is None


# A cleared item reopened (a2405): the wrap goes with the close, or every open query reads it closed


def cleared(client: TestClient, conn: sqlite3.Connection, pr: str | None = None) -> str:
    """An item on a seat that finished and was /cleared (done, wrap cleared), with `pr` linked."""
    item = make(client, seat=MINE)
    with store.transaction(conn):
        store.update_item(conn, item, {"state": "done", "wrap": "cleared"}, JOSUI)
        if pr:
            conn.execute(
                "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, title, source, seen_at)"
                " VALUES (?, 'o/r', 'story', 'open', 'abc', 'an open PR', 'test', ?)",
                (pr, store.now()),
            )
            store.link_subject(conn, pr, item, JOSUI)
    return item


def scotts(conn: sqlite3.Connection) -> list[str]:
    groups = dispatch.status(conn, settle=False)["waiting"]
    return [row["id"] for group in groups if group["owner"] == "scott" for row in group["items"]]


def test_a_cleared_item_reopened_as_blocked_on_scott_waits_on_him_and_frees_its_pr(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    item = cleared(client, conn, "o/r#8")
    assert [row["id"] for row in waits.stranded_prs(conn)] == ["o/r#8"], "closed with its PR: stranded"
    assert item not in scotts(conn)
    with store.transaction(conn):
        store.update_item(conn, item, {"state": "blocked", "blocked_on": "scott"}, JOSUI)
    found = store.get_item(conn, item)
    assert found is not None
    assert (found["state"], found["wrap"], found["seat"]) == ("blocked", None, None)
    assert waiting(conn, item)[0] == "scott"
    assert item in scotts(conn)
    assert waits.stranded_prs(conn) == []
    assert dispatch.work(conn)["stranded_prs"] == []


def test_a_patch_that_names_a_seat_keeps_it_and_one_that_leaves_the_item_closed_keeps_the_wrap(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    named, closed = cleared(client, conn), cleared(client, conn)
    with store.transaction(conn):
        store.update_item(conn, named, {"state": "working", "seat": MINE}, JOSUI)
        store.update_item(conn, closed, {"state": "wontdo"}, JOSUI)
        store.update_item(conn, closed, {"note": "still closed"}, JOSUI)
    reopened, kept = store.get_item(conn, named), store.get_item(conn, closed)
    assert reopened is not None and kept is not None
    assert (reopened["state"], reopened["wrap"], reopened["seat"]) == ("working", None, MINE)
    assert (kept["state"], kept["wrap"]) == ("wontdo", "cleared")


def test_the_migration_reopens_an_item_a_state_move_left_under_its_cleared_wrap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = store.connect(tmp_path / "old.db")
    repair = next(n for n, script in enumerate(store.MIGRATIONS) if "TABLE reopened" in script)
    monkeypatch.setattr(store, "MIGRATIONS", store.MIGRATIONS[:repair])
    store.migrate(old)
    monkeypatch.undo()
    for item_id, state, moved in (("a2380", "blocked", True), ("a2381", "done", False)):
        old.execute(
            "INSERT INTO items (id, seat, state, mode, wrap, blocked_on, closed_at, cleared_at,"
            " created_at, updated_at) VALUES (?, ?, ?, 'auto', 'cleared', ?, ?, ?, ?, ?)",
            (item_id, MINE, state, "scott" if moved else None, SINCE, LATER, SINCE, LATER),
        )
        events = [(SINCE, {"state": "done"}), (LATER, {"wrap": "cleared"})]
        if moved:
            events.append(("2026-12-03T00:00:00Z", {"state": "blocked", "blocked_on": "scott"}))
        for at, patch in events:
            old.execute(
                "INSERT INTO events (item_id, at, actor, source, patch) VALUES (?, ?, 'test', 'test', ?)",
                (item_id, at, json.dumps(patch)),
            )
    store.migrate(old)
    rows = {r["id"]: (r["state"], r["wrap"], r["seat"]) for r in old.execute("SELECT * FROM items")}
    assert rows["a2380"] == ("blocked", None, None)
    assert rows["a2381"] == ("done", "cleared", MINE), "an untouched cleared item stays cleared"
    assert old.execute("SELECT count(*) FROM events WHERE source = 'migration'").fetchone()[0] == 1
