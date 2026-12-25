"""Assign with seat-pick, desk_claim, usage and spend, and the outcomes rollup."""

import asyncio
import sqlite3
import time
from datetime import UTC, datetime, timedelta
from http.client import CONFLICT, CREATED, FORBIDDEN, NO_CONTENT, NOT_FOUND, OK, UNPROCESSABLE_ENTITY
from pathlib import Path
from typing import Any, cast

import pytest
from conftest import Keys, record, up_seat
from fastapi import Request
from fastapi.testclient import TestClient

from ashigaru.desk import api, auth, dispatch, store, subjects
from ashigaru.desk.forges import IntakeItem
from ashigaru.desk.model import Kind, NextItem, NextWait, Role

MONTHLY_LIMIT = 500
WAIT = 1
JOSUI, MINE, OTHER, CI = "Josui Prime", "Exedore 1 - Max", "Exedore 2 - Max", "ci"


def item(client: TestClient, keys: Keys, **fields: object) -> str:
    return str(record(client, {"task": "t", **fields}).json()["id"])


def seat(conn: sqlite3.Connection, name: str, **fields: object) -> None:
    """A free seat that is up, in the lane unless `fields` say otherwise."""
    up_seat(conn, name, **{"lane": "exedore-max", **fields})


def hold(client: TestClient, keys: Keys, name: str, **fields: object) -> str:
    """The seat takes an item of its own, which is what makes it busy (or held by Scott, if manual)."""
    work = item(client, keys, **fields)
    assert client.post(f"/v1/items/{work}/assign", headers=keys[JOSUI], json={"seat": name}).status_code == OK
    return work


def backdate(conn: sqlite3.Connection, name: str, since: str) -> None:
    conn.execute("UPDATE seats SET since = ? WHERE name = ?", (since, name))


def test_assign_picks_the_longest_free_unheld_seat_in_the_lane(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    seat(conn, OTHER)
    seat(conn, "Dolza 1 - Max", lane="dolza-max")
    seat(conn, "Exedore 3 - Max")
    hold(client, keys, "Exedore 3 - Max", mode="manual")
    backdate(conn, OTHER, "2000-01-01T00:00:00Z")
    backdate(conn, "Exedore 3 - Max", "1999-01-01T00:00:00Z")
    first = item(client, keys, lane="exedore-max")
    assigned = client.post(f"/v1/items/{first}/assign", headers=keys[JOSUI], json={}).json()
    assert (assigned["seat"], assigned["state"]) == (OTHER, "assigned") and assigned["assigned_at"]
    held = client.get(f"/v1/seats/{OTHER}", headers=keys[CI]).json()
    assert (held["status"], held["item"]) == ("busy", first)
    second = item(client, keys)
    response = client.post(f"/v1/items/{second}/assign", headers=keys[JOSUI], json={"lane": "exedore-max"})
    assert response.json()["seat"] == MINE and response.json()["lane"] == "exedore-max"
    third = item(client, keys, lane="exedore-max")
    assert client.post(f"/v1/items/{third}/assign", headers=keys[JOSUI], json={}).status_code == CONFLICT
    assert client.post(
        f"/v1/items/{item(client, keys)}/assign", headers=keys[JOSUI], json={}
    ).status_code == (CONFLICT)


def test_assign_refuses_busy_held_missing_unknown_seats_waiting_and_closed_items(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    seat(conn, OTHER)
    seat(conn, "Exedore 4 - Max")
    hold(client, keys, MINE)
    hold(client, keys, OTHER, mode="manual")
    conn.execute("UPDATE seats SET lease_until = '2000-01-01T00:00:00Z' WHERE name = 'Exedore 4 - Max'")
    for name, code in ((MINE, "busy"), (OTHER, "held"), ("nobody", "unseen"), ("Exedore 4 - Max", "missing")):
        response = client.post(
            f"/v1/items/{item(client, keys)}/assign", headers=keys[JOSUI], json={"seat": name}
        )
        assert response.status_code == CONFLICT and response.json()["code"] == code, name
    seat(conn, "Exedore 3 - Max")
    blocker = item(client, keys)
    waiting = item(client, keys, after=[blocker])
    named = {"seat": "Exedore 3 - Max"}
    assert client.post(f"/v1/items/{waiting}/assign", headers=keys[JOSUI], json=named).status_code == CONFLICT
    done = item(client, keys, state="done")
    assert client.post(f"/v1/items/{done}/assign", headers=keys[JOSUI], json=named).status_code == CONFLICT
    store.update_item(conn, blocker, {"state": "done"}, "test")
    assert client.post(f"/v1/items/{waiting}/assign", headers=keys[JOSUI], json=named).status_code == OK
    assert client.post("/v1/items/zzz/assign", headers=keys[JOSUI], json=named).status_code == NOT_FOUND
    assert client.post(f"/v1/items/{blocker}/assign", headers=keys[MINE], json=named).status_code == FORBIDDEN


def test_closing_an_item_frees_its_seat(client: TestClient, keys: Keys, conn: sqlite3.Connection) -> None:
    seat(conn, MINE)
    work = item(client, keys)
    client.post(f"/v1/items/{work}/assign", headers=keys[JOSUI], json={"seat": MINE})
    client.patch(f"/v1/items/{work}", headers=keys[JOSUI], json={"state": "review"})
    client.patch(f"/v1/items/{work}", headers=keys[JOSUI], json={"state": "done", "wrap": "cleared"})
    freed = client.get(f"/v1/seats/{MINE}", headers=keys[CI]).json()
    assert (freed["status"], freed["item"]) == ("free", None)


def test_claim_is_atomic_and_scoped_to_queued_auto_items_in_the_seats_lane(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: object
) -> None:
    seat(conn, MINE)
    seat(conn, OTHER)
    work = item(client, keys, lane="exedore-max")
    claimed = client.post(f"/v1/items/{work}/claim", headers=keys[MINE])
    assert claimed.status_code == OK and (claimed.json()["seat"], claimed.json()["state"]) == (
        MINE,
        "assigned",
    )
    assert client.post(f"/v1/items/{work}/claim", headers=keys[OTHER]).status_code == CONFLICT
    assert client.post(f"/v1/items/{item(client, keys)}/claim", headers=keys[MINE]).status_code == CONFLICT
    for refused in (
        item(client, keys, mode="manual"),
        item(client, keys, lane="dolza-max"),
        item(client, keys, state="proposed"),
        item(client, keys, after=[work]),
    ):
        assert client.post(f"/v1/items/{refused}/claim", headers=keys[OTHER]).status_code == CONFLICT, refused
    primes = client.post(f"/v1/items/{item(client, keys)}/claim", headers=keys[JOSUI])
    assert (primes.status_code, primes.json()["seat"], primes.json()["state"]) == (OK, None, "working")
    assert client.post(f"/v1/items/{item(client, keys)}/claim", headers=keys[CI]).status_code == FORBIDDEN


def test_a_second_claim_from_another_connection_loses(
    client: TestClient, keys: Keys, db: object, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    seat(conn, OTHER)
    work = item(client, keys, lane="exedore-max")
    other = store.connect(str(db))
    dispatch.claim(conn, work, MINE)
    with pytest.raises(store.Conflict):
        dispatch.claim(other, work, OTHER)
    other.close()


def next_item(client: TestClient, keys: Keys, name: str, who: str | None = None, wait: int = 0) -> Any:
    return client.post(f"/v1/seats/{name}/next?wait={wait}", headers=keys[who or name])


def switch(client: TestClient, keys: Keys, value: str) -> None:
    assert client.put("/v1/marks/autodispatch", headers=keys[JOSUI], json={"value": value}).status_code == OK


def test_next_hands_out_nothing_until_the_switch_is_on(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    work = item(client, keys, lane="exedore-max", task="the brief's task")
    assert next_item(client, keys, MINE).status_code == NO_CONTENT
    switch(client, keys, "off")
    assert next_item(client, keys, MINE).status_code == NO_CONTENT
    switch(client, keys, "on")
    handed = next_item(client, keys, MINE)
    assert handed.status_code == OK, handed.text
    body = handed.json()
    assert (body["item"]["id"], body["item"]["seat"], body["item"]["state"]) == (work, MINE, "assigned")
    assert "the brief's task" in body["brief"] and f"ashigaru report {work}" in body["brief"]
    taken = client.get(f"/v1/seats/{MINE}", headers=keys[MINE]).json()
    assert (taken["status"], taken["item"]) == ("busy", work)


def test_next_takes_the_oldest_ready_auto_item_in_the_seats_lane(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    switch(client, keys, "on")
    blocker = item(client, keys, lane="dolza-max")
    item(client, keys, lane="exedore-max", after=[blocker])
    item(client, keys, lane="exedore-max", mode="manual")
    item(client, keys, lane="dolza-max")
    item(client, keys, lane="exedore-max", state="proposed")
    ready = item(client, keys, lane="exedore-max")
    item(client, keys, lane="exedore-max")
    assert next_item(client, keys, MINE).json()["item"]["id"] == ready


def test_an_after_is_settled_once_its_predecessor_is_done_not_once_it_lands(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """a2574: a2572 was claimed while a2570, its after, had landed but was blocked."""
    seat(conn, MINE)
    switch(client, keys, "on")
    blocker = item(client, keys, lane="dolza-max")
    waiting = item(client, keys, lane="exedore-max", after=[blocker])
    for state in ("blocked", "review"):
        conn.execute("UPDATE items SET state = ?, landed_at = ? WHERE id = ?", (state, store.now(), blocker))
        assert client.post(f"/v1/items/{waiting}/claim", headers=keys[MINE]).status_code == CONFLICT, state
        assert next_item(client, keys, MINE).status_code == NO_CONTENT, state
    conn.execute("UPDATE items SET state = 'done' WHERE id = ?", (blocker,))
    assert next_item(client, keys, MINE).json()["item"]["id"] == waiting


def lent(conn: sqlite3.Connection, work: str, minutes: int) -> None:
    """The item has waited `minutes` in its queue."""
    queued = dispatch.stamp(datetime.now(UTC) - timedelta(minutes=minutes))
    conn.execute("UPDATE items SET queued_at = ? WHERE id = ?", (queued, work))


def test_an_exedore_max_item_queued_twenty_minutes_is_lent_to_a_dolza_max_seat(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE, lane="dolza-max")
    seat(conn, OTHER, lane="dolza-max")
    switch(client, keys, "on")
    theirs = item(client, keys, lane="exedore-max")
    vertex = item(client, keys, lane="vertex")
    lent(conn, vertex, 60)
    lent(conn, theirs, 19)
    assert client.post(f"/v1/items/{theirs}/claim", headers=keys[MINE]).status_code == CONFLICT
    assert next_item(client, keys, MINE).status_code == NO_CONTENT
    lent(conn, theirs, 21)
    mine = item(client, keys, lane="dolza-max")
    assert next_item(client, keys, MINE).json()["item"]["id"] == mine
    taken = next_item(client, keys, OTHER).json()["item"]
    assert (taken["id"], taken["seat"], taken["lane"]) == (theirs, OTHER, "exedore-max")
    assert client.post(f"/v1/items/{vertex}/claim", headers=keys[OTHER]).status_code == CONFLICT


def test_a_lent_item_can_be_claimed_by_id(client: TestClient, keys: Keys, conn: sqlite3.Connection) -> None:
    seat(conn, MINE, lane="dolza-max")
    theirs = item(client, keys, lane="exedore-max")
    lent(conn, theirs, 21)
    claimed = client.post(f"/v1/items/{theirs}/claim", headers=keys[MINE])
    assert claimed.status_code == OK and claimed.json()["seat"] == MINE


def test_a_dolza_max_item_is_never_offered_to_an_exedore_seat(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    switch(client, keys, "on")
    theirs = item(client, keys, lane="dolza-max")
    lent(conn, theirs, 60 * 24)
    assert next_item(client, keys, MINE).status_code == NO_CONTENT
    assert client.post(f"/v1/items/{theirs}/claim", headers=keys[MINE]).status_code == CONFLICT
    assert (store.get_item(conn, theirs) or {})["seat"] is None


def test_next_refuses_a_seat_that_cannot_take_work(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    seat(conn, OTHER, lane=None)
    switch(client, keys, "on")
    item(client, keys, lane="exedore-max")
    item(client, keys, lane="exedore-max")
    assert next_item(client, keys, MINE).status_code == OK
    assert next_item(client, keys, MINE).status_code == CONFLICT
    assert next_item(client, keys, OTHER).status_code == CONFLICT
    assert next_item(client, keys, MINE, who=OTHER).status_code == FORBIDDEN
    assert next_item(client, keys, OTHER, who=CI).status_code == FORBIDDEN


def test_next_waits_out_a_wrap_until_the_item_closes(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    switch(client, keys, "on")
    first = item(client, keys, lane="exedore-max")
    second = item(client, keys, lane="exedore-max")
    assert next_item(client, keys, MINE).json()["item"]["id"] == first
    assert next_item(client, keys, MINE).status_code == CONFLICT
    client.post(f"/v1/items/{first}/wrap", headers=keys[JOSUI], json={"stage": "wrapping"})
    assert next_item(client, keys, MINE).status_code == NO_CONTENT
    client.post(f"/v1/items/{first}/report", headers=keys[MINE], json={"verb": "CC-DONE"})
    assert client.post(f"/v1/items/{first}/wrap", headers=keys[JOSUI], json={}).status_code == CONFLICT
    body = {"session_id": "s1", "source": "clear"}
    epoch = client.post(f"/v1/seats/{MINE}/session", headers=keys[MINE], json=body).json()["epoch"]
    assert client.post(f"/v1/items/{first}/wrap", headers=keys[JOSUI], json={}).status_code == OK
    own = {**keys[MINE], "X-Ashigaru-Epoch": str(epoch)}
    assert client.post(f"/v1/seats/{MINE}/next?wait=0", headers=own).json()["item"]["id"] == second


def test_next_is_busy_while_a_wrapping_seat_is_mid_turn(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    switch(client, keys, "on")
    first = item(client, keys, lane="exedore-max")
    assert next_item(client, keys, MINE).json()["item"]["id"] == first
    client.post(f"/v1/items/{first}/wrap", headers=keys[JOSUI], json={"stage": "wrapping"})
    client.patch(f"/v1/seats/{MINE}", headers=keys[MINE], json={"turn": "active"})
    assert next_item(client, keys, MINE).status_code == CONFLICT
    client.patch(f"/v1/seats/{MINE}", headers=keys[MINE], json={"turn": "idle"})
    assert next_item(client, keys, MINE).status_code == NO_CONTENT


def test_next_never_hands_a_mid_turn_seat_a_second_brief(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    switch(client, keys, "on")
    work = item(client, keys, lane="exedore-max")
    client.patch(f"/v1/seats/{MINE}", headers=keys[MINE], json={"turn": "active"})
    assert next_item(client, keys, MINE).status_code == NO_CONTENT
    client.patch(f"/v1/seats/{MINE}", headers=keys[MINE], json={"turn": "idle"})
    assert next_item(client, keys, MINE).json()["item"]["id"] == work


def test_next_takes_no_write_lock_to_find_nothing(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: Path
) -> None:
    seat(conn, MINE)
    item(client, keys, lane="exedore-max")
    writer = store.connect(str(db))
    writer.execute("PRAGMA busy_timeout = 0")
    reader = store.connect(str(db))
    reader.execute("PRAGMA busy_timeout = 0")
    writer.execute("BEGIN IMMEDIATE")
    try:
        assert dispatch.next_item(reader, MINE) is None
    finally:
        writer.execute("ROLLBACK")
        writer.close()
        reader.close()


def test_next_claims_nothing_for_a_client_that_has_gone(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    class Gone:
        headers: dict[str, str] = {}

        async def is_disconnected(self) -> bool:
            return True

    seat(conn, MINE)
    switch(client, keys, "on")
    work = item(client, keys, lane="exedore-max")
    caller = auth.Caller(name=MINE, role=Role.SEAT, key_id="k")
    answer = asyncio.run(api.next_item(cast(Request, Gone()), conn, caller, MINE, NextWait(wait=0)))
    assert getattr(answer, "status_code", None) == NO_CONTENT
    left = store.get_item(conn, work)
    assert left is not None and left["seat"] is None


def test_a_claim_made_as_the_client_leaves_is_handed_back(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    class Leaving:
        """Listening at the first look, gone by the time the claim is made."""

        headers: dict[str, str] = {}
        looks = 0

        async def is_disconnected(self) -> bool:
            self.looks += 1
            return self.looks > 1

    seat(conn, MINE)
    switch(client, keys, "on")
    work = item(client, keys, lane="exedore-max")
    caller = auth.Caller(name=MINE, role=Role.SEAT, key_id="k")
    answer = asyncio.run(api.next_item(cast(Request, Leaving()), conn, caller, MINE, NextWait(wait=0)))
    assert getattr(answer, "status_code", None) == NO_CONTENT
    left, freed = store.get_item(conn, work), store.get_seat(conn, MINE)
    assert left is not None and (left["seat"], left["state"]) == (None, "queued")
    assert freed is not None and (freed["status"], freed["item"]) == ("free", None)


def test_one_long_poll_rides_out_a_wrap_and_claims_once_the_item_closes(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Wrapped:
        """Listening throughout; Prime closes the wrapping item between the first look and the second."""

        headers: dict[str, str] = {}
        looks = 0
        closed = False

        async def is_disconnected(self) -> bool:
            self.looks += 1
            if self.looks > 1 and not self.closed:
                self.closed = True
                dispatch.wrap(conn, first, {"stage": "cleared", "state": "done", "force": True}, JOSUI)
            return False

    monkeypatch.setattr(api, "NEXT_TICK", 0.05)
    seat(conn, MINE)
    switch(client, keys, "on")
    first = item(client, keys, lane="exedore-max")
    second = item(client, keys, lane="exedore-max")
    assert dispatch.next_item(conn, MINE) is not None
    client.post(f"/v1/items/{first}/wrap", headers=keys[JOSUI], json={"stage": "wrapping"})
    caller = auth.Caller(name=MINE, role=Role.SEAT, key_id="k")
    answer = asyncio.run(api.next_item(cast(Request, Wrapped()), conn, caller, MINE, NextWait(wait=WAIT)))
    assert isinstance(answer, NextItem) and answer.item is not None and answer.item.id == second


def test_unclaim_leaves_work_that_moved_on_alone(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    seat(conn, OTHER)
    switch(client, keys, "on")
    started = item(client, keys, lane="exedore-max")
    assert dispatch.next_item(conn, MINE) is not None
    client.patch(f"/v1/items/{started}", headers=keys[JOSUI], json={"state": "working"})
    dispatch.unclaim(conn, started, MINE)
    kept, held = store.get_item(conn, started), store.get_seat(conn, MINE)
    assert kept is not None and (kept["seat"], kept["state"]) == (MINE, "working")
    assert held is not None and (held["status"], held["item"]) == ("busy", started)

    elsewhere = item(client, keys, lane="exedore-max")
    assert dispatch.next_item(conn, OTHER) is not None
    dispatch.unclaim(conn, elsewhere, MINE)
    theirs, mine = store.get_item(conn, elsewhere), store.get_seat(conn, MINE)
    assert theirs is not None and (theirs["seat"], theirs["state"]) == (OTHER, "assigned")
    assert mine is not None and mine["item"] == started


def test_next_waits_out_its_window_when_nothing_comes(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "NEXT_TICK", 0.05)
    seat(conn, MINE)
    switch(client, keys, "on")
    started = time.monotonic()
    assert next_item(client, keys, MINE, wait=WAIT).status_code == NO_CONTENT
    assert WAIT - api.NEXT_TICK < time.monotonic() - started < WAIT + 1


def test_usage_books_session_cost_deltas_against_spend_and_limits(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    def report(**body: object) -> None:
        response = client.post(
            f"/v1/seats/{MINE}/usage", headers=keys[MINE], json={"session_id": "s1", **body}
        )
        assert response.status_code == OK, response.text

    report(model="claude-opus-5-5", billing="max", context_used=50_000, context_window=200_000, cost_usd=1.5)
    report(session_tokens=90_000, cost_usd=2.0)
    report(session_id="s2", cost_usd=0.25)
    client.patch(f"/v1/seats/{MINE}", headers=keys[MINE], json={"turn": "active"})
    limits = client.put(
        "/v1/billing/max", headers=keys[JOSUI], json={"daily_usd": 50, "monthly_usd": MONTHLY_LIMIT}
    )
    assert limits.status_code == OK
    assert client.put("/v1/billing/max", headers=keys[MINE], json={"daily_usd": 1}).status_code == FORBIDDEN
    assert client.post(
        f"/v1/seats/{OTHER}/usage", headers=keys[MINE], json={"session_id": "x"}
    ).status_code == (FORBIDDEN)
    view = client.get("/v1/usage", headers=keys[CI]).json()
    [row] = view["seats"]
    assert (row["model"], row["billing"], row["context_used"], row["session_tokens"]) == (
        "claude-opus-5-5", "max", 50_000, 90_000,
    )  # fmt: skip
    assert row["session_cost_usd"] == pytest.approx(0.25) and row["turn_seconds"] is not None
    [spend] = view["spend"]
    assert spend["billing"] == "max" and spend["today_usd"] == pytest.approx(2.25)
    assert spend["month_usd"] == pytest.approx(2.25) and spend["monthly_limit_usd"] == MONTHLY_LIMIT


def spent(conn: sqlite3.Connection) -> dict[str, float]:
    return {row["billing"]: row["cost_usd"] for row in conn.execute("SELECT * FROM spend")}


def test_usage_books_the_backlog_once_billing_is_known(conn: sqlite3.Connection) -> None:
    dispatch.report_usage(conn, MINE, {"session_id": "s1", "cost_usd": 1.0})
    dispatch.report_usage(conn, MINE, {"session_id": "s1", "cost_usd": 1.5})
    assert spent(conn) == {}
    dispatch.report_usage(conn, MINE, {"session_id": "s1", "billing": "max", "cost_usd": 1.75})
    dispatch.report_usage(conn, MINE, {"session_id": "s1", "cost_usd": 2.0})
    assert spent(conn) == {"max": pytest.approx(2.0)}


def test_usage_bills_by_the_seats_lane(client: TestClient, keys: Keys, conn: sqlite3.Connection) -> None:
    seat(conn, MINE, lane="vertex")
    row = dispatch.report_usage(conn, MINE, {"session_id": "s1", "cost_usd": 0.5})
    assert row["billing"] == "vertex" and spent(conn) == {"vertex": pytest.approx(0.5)}


def test_a_late_lower_report_does_not_rewind_what_is_booked(conn: sqlite3.Connection) -> None:
    for cost in (2.0, 1.5, 2.1):
        dispatch.report_usage(conn, MINE, {"session_id": "s1", "billing": "max", "cost_usd": cost})
    assert spent(conn) == {"max": pytest.approx(2.1)}


def test_a_seats_lane_outranks_the_billing_its_own_key_reports(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    seat(conn, OTHER)
    for name, key in ((MINE, MINE), (OTHER, JOSUI)):
        response = client.post(
            f"/v1/seats/{name}/usage",
            headers=keys[key],
            json={"session_id": "s1", "billing": "openrouter", "cost_usd": 1.0},
        )
        assert response.status_code == OK, response.text
    assert spent(conn) == {"max": pytest.approx(1.0), "openrouter": pytest.approx(1.0)}


def test_usage_on_a_lane_with_no_billing_waits_for_one(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE, lane="prime")
    dispatch.report_usage(conn, MINE, {"session_id": "s1", "cost_usd": 3.0})
    assert spent(conn) == {}
    dispatch.report_usage(conn, MINE, {"session_id": "s2", "cost_usd": 0.25})
    dispatch.report_usage(conn, MINE, {"session_id": "s2", "billing": "openrouter", "cost_usd": 0.5})
    assert spent(conn) == {"openrouter": pytest.approx(0.5)}


def test_the_migration_counts_billed_sessions_as_booked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = store.connect(tmp_path / "old.db")
    monkeypatch.setattr(store, "MIGRATIONS", store.MIGRATIONS[:5])
    store.migrate(old)
    for name, billing in ((MINE, "max"), (OTHER, None)):
        old.execute(
            "INSERT INTO seats (name, updated_at, billing, session_id, session_cost_usd)"
            " VALUES (?, 'then', ?, 's1', 2)",
            (name, billing),
        )
    monkeypatch.undo()
    store.migrate(old)
    assert [(store.get_seat(old, name) or {})["session_booked_usd"] for name in (MINE, OTHER)] == [2, 0]
    dispatch.report_usage(old, OTHER, {"session_id": "s1", "billing": "vertex", "cost_usd": 2.5})
    dispatch.report_usage(old, MINE, {"session_id": "s1", "cost_usd": 2.5})
    assert spent(old) == {"vertex": pytest.approx(2.5), "max": pytest.approx(0.5)}


def test_outcomes_roll_up_their_stories(client: TestClient, keys: Keys) -> None:
    outcome = item(client, keys, kind="outcome", ref="https://github.com/crunchtools/ashigaru/issues/178")
    for state in ("done", "done", "blocked", "working", "queued", "wontdo"):
        item(client, keys, parent=outcome, state=state)
    empty = item(client, keys, kind="outcome")
    rows = {row["id"]: row for row in client.get("/v1/outcomes", headers=keys[CI]).json()}
    counts = rows[outcome]
    assert (counts["total"], counts["done"], counts["blocked"], counts["open"]) == (6, 2, 1, 2)
    assert (rows[empty]["total"], rows[empty]["open"]) == (0, 0)


def test_a_seat_with_no_lane_claims_nothing(client: TestClient, keys: Keys) -> None:
    client.patch(f"/v1/seats/{MINE}", headers=keys[MINE], json={"turn": "idle"})
    assert client.get(f"/v1/seats/{MINE}", headers=keys[CI]).json()["lane"] is None
    for lane in ("prime", "exedore-max", None):
        target = item(client, keys, lane=lane)
        assert client.post(f"/v1/items/{target}/claim", headers=keys[MINE]).status_code == CONFLICT, lane
        assert client.get(f"/v1/items/{target}", headers=keys[CI]).json()["seat"] is None


def test_reassigning_frees_the_previous_holder(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    seat(conn, OTHER)
    seat(conn, "Exedore 3 - Max")
    work = item(client, keys)
    client.post(f"/v1/items/{work}/assign", headers=keys[JOSUI], json={"seat": MINE})
    taken = client.post(f"/v1/items/{work}/assign", headers=keys[JOSUI], json={"seat": OTHER})
    assert taken.status_code == CONFLICT and taken.json()["code"] == "taken"
    read = client.get(f"/v1/items/{work}", headers=keys[CI]).json()["version"]
    guard = {**keys[JOSUI], "If-Match": str(read)}
    moved = client.post(f"/v1/items/{work}/assign", headers=guard, json={"seat": OTHER})
    assert moved.status_code == OK and moved.json()["seat"] == OTHER
    seats = {row["name"]: row for row in client.get("/v1/seats", headers=keys[CI]).json()}
    assert (seats[MINE]["status"], seats[MINE]["item"]) == ("free", None)
    assert (seats[OTHER]["status"], seats[OTHER]["item"]) == ("busy", work)
    client.patch(f"/v1/items/{work}", headers=keys[JOSUI], json={"seat": "Exedore 3 - Max"})
    freed = client.get(f"/v1/seats/{OTHER}", headers=keys[CI]).json()
    assert (freed["status"], freed["item"]) == ("free", None)


def test_since_is_server_set_so_no_seat_jumps_the_pick_queue(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    seat(conn, OTHER)
    backdate(conn, OTHER, "2000-01-01T00:00:00Z")
    for who in (MINE, JOSUI):
        jump = client.patch(f"/v1/seats/{MINE}", headers=keys[who], json={"since": "1970-01-01T00:00:00Z"})
        assert jump.status_code == UNPROCESSABLE_ENTITY, who
    picked = client.post(
        f"/v1/items/{item(client, keys, lane='exedore-max')}/assign", headers=keys[JOSUI], json={}
    )
    assert picked.json()["seat"] == OTHER
    before = client.get(f"/v1/seats/{MINE}", headers=keys[CI]).json()["since"]
    client.patch(f"/v1/seats/{MINE}", headers=keys[MINE], json={"turn": "active"})
    assert client.get(f"/v1/seats/{MINE}", headers=keys[CI]).json()["since"] == before
    # A hold and its release are status changes: the seat goes to the back of the queue, never ahead.
    client.patch(f"/v1/seats/{MINE}", headers=keys[MINE], json={"turn": "active", "task": "x"})
    client.patch(f"/v1/seats/{MINE}", headers=keys[MINE], json={"turn": "idle", "task": None})
    assert client.get(f"/v1/seats/{MINE}", headers=keys[CI]).json()["since"] >= before


def test_an_item_with_no_lane_is_assigned_never_claimed(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    target = item(client, keys)
    assert client.get(f"/v1/items/{target}", headers=keys[CI]).json()["lane"] is None
    assert client.post(f"/v1/items/{target}/claim", headers=keys[MINE]).status_code == CONFLICT
    assert client.get(f"/v1/items/{target}", headers=keys[CI]).json()["seat"] is None
    given = client.post(f"/v1/items/{target}/assign", headers=keys[JOSUI], json={"seat": MINE})
    assert given.status_code == OK and given.json()["seat"] == MINE


def test_brief_carries_each_field_that_is_set_after_the_task() -> None:
    work = {"id": "7", "lane": "exedore-max", "task": "Do it"}
    limits = dispatch.BRIEF_LIMITS.format(id="7")
    plain = dispatch.brief(work)
    assert "Size" not in plain and "Done when" not in plain and "Ref:" not in plain
    assert "Repo:" not in plain and "Note:" not in plain
    assert plain.endswith(f"Do it\n\n{limits}")
    some = dispatch.brief({**work, "repo": "crunchtools/x", "ref": "", "note": None})
    assert some.endswith(f"Do it\n\nRepo: crunchtools/x\n\n{limits}")
    full = dispatch.brief({**work, "note": "n", "repo": "r", "ref": "f", "done_when": "d", "size": 3})
    said = "Size (points): 3\nDone when: d\nRef: f\nRepo: r\nNote: n\n"
    assert full.endswith(f"Do it\n\n{said}\n{limits}")


def test_brief_ends_with_the_limits_a_hand_brief_carries() -> None:
    text = dispatch.brief({"id": "a7", "lane": "exedore-max", "task": "Do it"})
    assert "Scope: only what this brief says." in text and '"BLOCKED a7: bigger than sized"' in text
    assert "Never file an issue or a ticket in any tracker" in text
    assert "Don't merge, tag, release or deploy; Josui Prime does that." in text
    assert "Don't message other seats." in text
    assert "Branch as `fix/a7-<short-slug>`" in text and "` (a7)`" in text and "`Ashigaru-Item: a7`" in text
    assert "never skip them" in text and "passed the push hook" in text
    assert "Sonnet subagents" in text
    assert "add a fragment `changelog.d/a7.md`" in text
    assert "Report with `ashigaru report a7 <verb>`" in text
    assert '"DONE a7: <result, PR link>"' in text and '"BLOCKED a7: <what you need>"' in text
    assert '"Findings: none"' in text and '"Learned: none"' in text and "Filed" not in text
    assert "If you stop partway" in text
    assert "run /cc seat and reply CC-DONE a7." in text
    assert '"Fixed in <sha>"' in text and '"Not a bug: <20+ chars>"' in text and "never a deferral" in text
    assert "Deferred" not in text
    assert "{id}" not in text


def typed(conn: sqlite3.Connection) -> dict[str, Any]:
    return dispatch.report_seat(conn, MINE, {"turn": "active", "task": "typed prompt"}, MINE)


def test_a_typed_prompt_leaves_a_seatless_open_manual_item_alone_and_opens_its_own(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    with store.transaction(conn):
        kept = store.insert_item(conn, {"task": "imported", "mode": "manual", "state": "blocked"}, JOSUI)
    before = store.count_open(conn)
    held = typed(conn)
    assert store.count_open(conn) == before + 1
    assert (held["status"], held["owner"]) == ("busy", "Scott") and held["item"] != kept
    untouched = store.get_item(conn, kept) or {}
    assert (untouched["state"], untouched["seat"], untouched["task"]) == ("blocked", None, "imported")


def test_a_typed_prompt_on_a_closed_manual_item_opens_a_new_one(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    with store.transaction(conn):
        old = store.insert_item(conn, {"task": "old", "mode": "manual", "state": "done", "seat": MINE}, JOSUI)
    held = typed(conn)
    assert held["item"] != old and (held["status"], held["owner"]) == ("busy", "Scott")
    fresh = store.get_item(conn, held["item"]) or {}
    assert (fresh["mode"], fresh["state"], fresh["task"]) == ("manual", "working", "typed prompt")


def test_a_typed_prompt_on_an_auto_item_under_way_leaves_it_on_the_seat(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    working = hold(client, keys, MINE)
    client.patch(f"/v1/items/{working}", headers=keys[JOSUI], json={"state": "working"})
    before = store.count_open(conn)
    held = typed(conn)
    assert (held["item"], held["owner"], held["status"]) == (working, None, "busy")
    assert store.count_open(conn) == before


def test_a_typed_prompt_on_an_assigned_auto_item_queues_it_and_opens_scotts(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    assigned = hold(client, keys, MINE)
    held = typed(conn)
    assert held["item"] != assigned and (held["status"], held["owner"]) == ("busy", "Scott")
    back = store.get_item(conn, assigned) or {}
    assert (back["state"], back["seat"]) == ("queued", None)


def test_a_typed_prompt_at_josui_prime_opens_no_item_but_on_any_other_seat_it_does(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, JOSUI)
    seat(conn, MINE)
    before = store.count_open(conn)
    prime = dispatch.report_seat(conn, JOSUI, {"turn": "active", "task": "what is on the Desk?"}, JOSUI)
    assert prime["item"] is None and prime["task"] == "what is on the Desk?"
    assert store.count_open(conn) == before
    held = typed(conn)
    assert held["item"] is not None and (held["status"], held["owner"]) == ("busy", "Scott")
    assert store.count_open(conn) == before + 1


# scott-rule
# Guards Scott's decision: no second seat on a PR, CI is the merge gate; these tests hold the Desk to it
PR = "crunchtools/x#1"
PR_URL = "https://github.com/crunchtools/x/pull/1"
SECOND_SEAT = "second-seat-prohibited"


def queued(conn: sqlite3.Connection, **fields: object) -> str:
    """A queued auto item in the lane, written as if it were there before any check could refuse it."""
    with store.transaction(conn):
        return store.insert_item(
            conn, {"task": "t", "lane": "exedore-max", "mode": "auto", "state": "queued", **fields}, JOSUI
        )


def owned(conn: sqlite3.Connection) -> str:
    """The item whose `pr` is PR: the one seat on it."""
    return queued(conn, task="the work", pr=PR)


def refused(response: Any) -> bool:
    return bool(response.status_code == UNPROCESSABLE_ENTITY and response.json()["code"] == SECOND_SEAT)


def test_create_refuses_an_item_that_works_on_another_items_pr(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    mine = owned(conn)
    for body in ({"ref": PR_URL}, {"ref": PR}, {"pr": PR}):
        response = client.post("/v1/items", headers=keys[JOSUI], json={"task": "review it", **body})
        assert refused(response) and mine in response.json()["detail"]
    assert conn.execute("SELECT count(*) FROM items").fetchone()[0] == 1
    other = client.post("/v1/items", headers=keys[JOSUI], json={"task": "t", "ref": "crunchtools/x#2"})
    assert other.status_code == CREATED


def test_assign_refuses_a_second_seat_named_or_picked_and_the_desk_never_gives_one(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    conn.execute("UPDATE items SET state = 'working' WHERE id = ?", (owned(conn),))
    second = queued(conn, ref=PR_URL)
    assert refused(client.post(f"/v1/items/{second}/assign", headers=keys[JOSUI], json={"seat": MINE}))
    assert refused(
        client.post(f"/v1/items/{second}/assign", headers=keys[JOSUI], json={"lane": "exedore-max"})
    )
    keyed = queued(conn, subject_key=PR)
    assert refused(client.post(f"/v1/items/{keyed}/assign", headers=keys[JOSUI], json={"seat": MINE}))
    old = "2020-01-01T00:00:00Z"
    conn.execute("UPDATE items SET queued_at = ?, created_at = ?", (old, old))
    backdate(conn, MINE, old)
    assert dispatch.auto_assign(conn) == []
    with pytest.raises(store.Conflict) as given:
        dispatch.assign_in(conn, second, {"seat": MINE}, JOSUI)
    assert given.value.code == SECOND_SEAT
    assert (store.get_item(conn, second) or {})["seat"] is None


def test_claim_refuses_a_second_seat_to_a_seat_and_to_prime(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    owned(conn)
    second = queued(conn, ref=PR)
    assert refused(client.post(f"/v1/items/{second}/claim", headers=keys[MINE]))
    assert refused(client.post(f"/v1/items/{second}/claim", headers=keys[JOSUI]))
    assert (store.get_item(conn, second) or {})["state"] == "queued"


def test_next_passes_over_a_second_seat_for_the_next_ready_item(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    switch(client, keys, "on")
    mine = owned(conn)
    conn.execute("UPDATE items SET state = 'working' WHERE id = ?", (mine,))
    second = queued(conn, ref=PR_URL)
    assert next_item(client, keys, MINE).status_code == NO_CONTENT
    later = queued(conn, task="other work")
    assert next_item(client, keys, MINE).json()["item"]["id"] == later
    assert (store.get_item(conn, second) or {})["state"] == "queued"


def test_of_two_items_with_the_same_pr_the_first_owns_it(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    first, second = owned(conn), owned(conn)
    same = "2020-01-01T00:00:00Z"
    conn.execute("UPDATE items SET created_at = ?", (same,))
    assert refused(client.post(f"/v1/items/{second}/assign", headers=keys[JOSUI], json={"seat": MINE}))
    assert (
        client.post(f"/v1/items/{first}/assign", headers=keys[JOSUI], json={"seat": MINE}).status_code == OK
    )


@pytest.mark.parametrize(
    ("arranged", "patch"),
    [
        ({"ref": PR_URL}, {"seat": MINE}),
        ({}, {"pr": PR}),
        ({}, {"ref": PR_URL}),
    ],
)
def test_a_patch_that_seats_an_item_or_names_a_pr_is_refused_a_second_seat(
    client: TestClient,
    keys: Keys,
    conn: sqlite3.Connection,
    arranged: dict[str, str],
    patch: dict[str, str],
) -> None:
    seat(conn, MINE)
    owned(conn)
    second = queued(conn, **arranged)
    before = store.get_item(conn, second) or {}
    assert refused(client.patch(f"/v1/items/{second}", headers=keys[JOSUI], json=patch))
    after = store.get_item(conn, second) or {}
    assert (after["seat"], after["pr"], after["ref"], after["version"]) == (
        before["seat"],
        before["pr"],
        before["ref"],
        before["version"],
    )


def test_a_patch_seating_the_owner_or_naming_another_pr_goes_through(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    mine = owned(conn)
    other = queued(conn)
    seated = client.patch(f"/v1/items/{mine}", headers=keys[JOSUI], json={"seat": MINE, "ref": PR_URL})
    assert seated.status_code == OK and seated.json()["seat"] == MINE
    named = client.patch(f"/v1/items/{other}", headers=keys[JOSUI], json={"pr": "crunchtools/x#2"})
    assert named.status_code == OK


def test_the_item_that_owns_the_pr_is_assigned_claimed_and_handed_out_again(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    switch(client, keys, "on")
    mine = queued(conn, task="the work", pr=PR, ref=PR_URL)
    assert client.post(f"/v1/items/{mine}/claim", headers=keys[MINE]).status_code == OK
    client.patch(f"/v1/items/{mine}", headers=keys[JOSUI], json={"state": "queued"})
    assert client.post(f"/v1/items/{mine}/assign", headers=keys[JOSUI], json={"seat": MINE}).status_code == OK
    client.patch(f"/v1/items/{mine}", headers=keys[JOSUI], json={"state": "queued"})
    assert next_item(client, keys, MINE).json()["item"]["id"] == mine


# /scott-rule


def landed(conn: sqlite3.Connection, work: str) -> None:
    """Its PR merged while the seat held it, as the subjects sweep marks it."""
    store.update_item(conn, work, {"landed_at": store.now()}, "desk", "landed")


def asked_clear(conn: sqlite3.Connection, work: str, ago: timedelta) -> None:
    found = store.get_item(conn, work)
    assert found is not None
    at = dispatch.stamp(datetime.now(UTC) - ago)
    store.update_item(conn, work, {"extra": {**found["extra"], dispatch.CLEAR_REQUESTED: at}}, "test")


def test_a_landed_item_wraps_itself_on_its_seat_without_prime(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """a2233 end to end: from the seat claiming its work to its next claim, no call is Prime's. The
    landed item's seat is sent /cc seat over `next`, its CC-DONE asks the /clear, `next` says to type
    it once CLEAR_GRACE has passed, and the new session the /clear starts closes the item."""
    seat(conn, MINE)
    switch(client, keys, "on")
    first = item(client, keys, lane="exedore-max")
    second = item(client, keys, lane="exedore-max")
    assert next_item(client, keys, MINE).json()["item"]["id"] == first
    claimed = conn.execute("SELECT max(seq) FROM events").fetchone()[0]
    assert next_item(client, keys, MINE).status_code == CONFLICT  # busy with its work
    landed(conn, first)
    sent = next_item(client, keys, MINE).json()
    assert sent["item"]["wrap"] == "wrapping" and not sent["clear"]
    assert sent["brief"].startswith(f"[{first}] landed") and "/cc seat" in sent["brief"]
    assert next_item(client, keys, MINE).status_code == NO_CONTENT  # sent once; it waits

    done = client.post(f"/v1/items/{first}/report", headers=keys[MINE], json={"verb": "CC-DONE"}).json()
    assert (done["wrap"], done["memorized"]) == ("clear-requested", True)
    assert done["extra"][dispatch.CLEAR_REQUESTED]
    assert next_item(client, keys, MINE).status_code == NO_CONTENT  # the grace
    asked_clear(conn, first, dispatch.CLEAR_GRACE)
    for _ in range(2):  # asked again until the /clear lands, so a refused one is tried again
        due = next_item(client, keys, MINE).json()
        assert (due["item"]["id"], due["brief"], due["clear"]) == (first, "", True)

    body = {"session_id": "s2", "source": "clear"}
    epoch = client.post(f"/v1/seats/{MINE}/session", headers=keys[MINE], json=body).json()["epoch"]
    closed = client.get(f"/v1/items/{first}", headers=keys[MINE]).json()
    assert (closed["state"], closed["wrap"], closed["closed_at"] is not None) == ("done", "cleared", True)
    own = {**keys[MINE], "X-Ashigaru-Epoch": str(epoch)}
    assert client.post(f"/v1/seats/{MINE}/next?wait=0", headers=own).json()["item"]["id"] == second
    sources = {row[0] for row in conn.execute("SELECT source FROM events WHERE item_id = ?", (first,))}
    assert dispatch.SELF_WRAP in sources
    actors = {row[0] for row in conn.execute("SELECT actor FROM events WHERE seq > ?", (claimed,))}
    assert JOSUI not in actors


def test_a_landed_item_waits_for_its_seat_to_be_idle(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    switch(client, keys, "on")
    work = item(client, keys, lane="exedore-max")
    assert next_item(client, keys, MINE).json()["item"]["id"] == work
    landed(conn, work)
    client.patch(f"/v1/seats/{MINE}", headers=keys[MINE], json={"turn": "active"})
    assert next_item(client, keys, MINE).status_code == CONFLICT
    found = store.get_item(conn, work)
    assert found is not None and found["wrap"] is None


def test_a_landed_item_sent_back_to_work_is_no_longer_landed(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """a2466: a requeue, block, assign or reopen drops a stale landed_at, so the seat now working it is
    never wrapped; a report that leaves the state where it was, or a patch that lands it, keeps it."""
    seat(conn, MINE)
    work = item(client, keys, lane="exedore-max")
    for state in ("blocked", "queued"):
        landed(conn, work)
        assert client.patch(f"/v1/items/{work}", headers=keys[JOSUI], json={"state": state}).status_code == OK
        assert (store.get_item(conn, work) or {})["landed_at"] is None, state
    landed(conn, work)
    assert client.post(f"/v1/items/{work}/assign", headers=keys[JOSUI], json={"seat": MINE}).status_code == OK
    assert (store.get_item(conn, work) or {})["landed_at"] is None, "assigned"
    client.post(f"/v1/items/{work}/report", headers=keys[MINE], json={"verb": "WORKING", "text": "on it"})
    landed(conn, work)
    client.post(f"/v1/items/{work}/report", headers=keys[MINE], json={"verb": "WORKING", "text": "still"})
    assert (store.get_item(conn, work) or {})["landed_at"], "working to working is no move"
    store.update_item(conn, work, {"state": "done", "seat": None}, "test")
    store.update_item(conn, work, {"state": "queued", "landed_at": store.now()}, "test")
    assert (store.get_item(conn, work) or {})["landed_at"], "a patch that lands it keeps it"


def test_blocking_a_landed_item_already_blocked_drops_its_landed_mark(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """a2577: an update to blocked on an item that is already blocked and landed is a block too, as
    a2466's is from any other state; a patch that leaves it blocked without blocking it keeps the mark."""
    seat(conn, MINE)
    work = item(client, keys, lane="exedore-max")
    assert client.post(f"/v1/items/{work}/assign", headers=keys[JOSUI], json={"seat": MINE}).status_code == OK
    block = {"state": "blocked", "blocked_reason": "waits on the release"}
    assert client.patch(f"/v1/items/{work}", headers=keys[JOSUI], json=block).status_code == OK
    landed(conn, work)
    assert client.patch(f"/v1/items/{work}", headers=keys[JOSUI], json={"note": "still"}).status_code == OK
    assert (store.get_item(conn, work) or {})["landed_at"], "a note is no block"
    assert client.patch(f"/v1/items/{work}", headers=keys[JOSUI], json=block).status_code == OK
    found = store.get_item(conn, work) or {}
    assert (found["state"], found["landed_at"]) == ("blocked", None)


def test_prime_clears_a_landed_mark_and_only_clears_it(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    work = hold(client, keys, MINE, lane="exedore-max")
    landed(conn, work)
    path = f"/v1/items/{work}"
    assert client.patch(path, headers=keys[MINE], json={"landed_at": None}).status_code == FORBIDDEN
    stamp = {"landed_at": store.now()}
    assert client.patch(path, headers=keys[JOSUI], json=stamp).status_code == UNPROCESSABLE_ENTITY
    assert client.patch(path, headers=keys[JOSUI], json={"landed_at": None}).status_code == OK
    found = store.get_item(conn, work)
    assert found is not None and (found["landed_at"], found["state"]) == (None, "assigned")


def test_scotts_item_never_wraps_itself(client: TestClient, keys: Keys, conn: sqlite3.Connection) -> None:
    seat(conn, MINE)
    work = hold(client, keys, MINE, mode="manual", lane="exedore-max")
    landed(conn, work)
    assert dispatch.self_wrap(conn, MINE) is None
    client.post(f"/v1/items/{work}/wrap", headers=keys[JOSUI], json={"stage": "wrapping"})
    reported = client.post(f"/v1/items/{work}/report", headers=keys[MINE], json={"verb": "CC-DONE"})
    assert reported.json()["wrap"] == "wrapping"


def test_the_clear_is_not_asked_again_once_it_has_landed(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """A /clear that landed is the new session's to close; until it does, another would clear it too."""
    seat(conn, MINE)
    switch(client, keys, "on")
    work = item(client, keys, lane="exedore-max")
    body = {"session_id": "s1", "source": "startup"}
    epoch = client.post(f"/v1/seats/{MINE}/session", headers=keys[MINE], json=body).json()["epoch"]
    own = {**keys[MINE], "X-Ashigaru-Epoch": str(epoch)}
    assert client.post(f"/v1/seats/{MINE}/next?wait=0", headers=own).json()["item"]["id"] == work
    client.post(f"/v1/items/{work}/wrap", headers=keys[JOSUI], json={"stage": "wrapping"})
    client.post(f"/v1/items/{work}/report", headers=own, json={"verb": "CC-DONE"})
    asked_clear(conn, work, dispatch.CLEAR_GRACE)
    assert dispatch.self_wrap(conn, MINE) is not None
    conn.execute("UPDATE seats SET epoch = epoch + 1, session_id = 's2' WHERE name = ?", (MINE,))
    assert dispatch.self_wrap(conn, MINE) is None


def test_a_wrap_brief_for_a_client_that_has_gone_is_handed_back(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    seat(conn, MINE)
    switch(client, keys, "on")
    work = item(client, keys, lane="exedore-max")
    assert next_item(client, keys, MINE).json()["item"]["id"] == work
    landed(conn, work)
    found = dispatch.self_wrap(conn, MINE)
    assert found is not None and found["wrap"] == "wrapping"
    dispatch.hand_back(conn, found, MINE)
    back = store.get_item(conn, work)
    assert back is not None and (back["wrap"], back["seat"]) == (None, MINE)
    assert next_item(client, keys, MINE).json()["brief"].startswith(f"[{work}] landed")


def test_prime_wrapping_a_landed_item_sends_no_second_cc_seat_to_be_woken_after_the_clear(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """a2519: Prime sent /cc seat and recorded the CC-DONE before the seat's `next` asked; the Desk only
    marks the wrap, so no /cc seat brief is left to wake the session Prime's /clear starts, which
    is handed nothing about the item, and Prime's wrap closes it."""
    seat(conn, MINE)
    switch(client, keys, "on")
    body = {"session_id": "s1", "source": "startup"}
    epoch = client.post(f"/v1/seats/{MINE}/session", headers=keys[MINE], json=body).json()["epoch"]
    own = {**keys[MINE], "X-Ashigaru-Epoch": str(epoch)}
    work = item(client, keys, lane="exedore-max")
    assert client.post(f"/v1/seats/{MINE}/next?wait=0", headers=own).json()["item"]["id"] == work
    second = item(client, keys, lane="exedore-max")
    landed(conn, work)
    done = client.post(f"/v1/items/{work}/report", headers=keys[JOSUI], json={"verb": "CC-DONE"}).json()
    assert (done["wrap"], done["memorized"]) == (None, True)
    assert client.post(f"/v1/seats/{MINE}/next?wait=0", headers=own).status_code == NO_CONTENT
    found = store.get_item(conn, work)
    assert found is not None and (found["wrap"], found["seat"]) == ("wrapping", MINE)

    body = {"session_id": "s2", "source": "clear"}
    epoch = client.post(f"/v1/seats/{MINE}/session", headers=keys[MINE], json=body).json()["epoch"]
    own = {**keys[MINE], "X-Ashigaru-Epoch": str(epoch)}
    assert client.post(f"/v1/seats/{MINE}/next?wait=0", headers=own).status_code == NO_CONTENT
    wrap = {"stage": "cleared", "state": "done"}
    assert client.post(f"/v1/items/{work}/wrap", headers=keys[JOSUI], json=wrap).status_code == OK
    assert client.post(f"/v1/seats/{MINE}/next?wait=0", headers=own).json()["item"]["id"] == second


def test_a_landed_item_a_previous_session_took_is_not_wrapped_by_this_one(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """a2519: /cc seat goes only to the session that took the item."""
    seat(conn, MINE)
    switch(client, keys, "on")
    work = item(client, keys, lane="exedore-max")
    assert next_item(client, keys, MINE).json()["item"]["id"] == work
    landed(conn, work)
    conn.execute("UPDATE items SET epoch = 1 WHERE id = ?", (work,))
    conn.execute("UPDATE seats SET epoch = 2, session_id = 's2' WHERE name = ?", (MINE,))
    assert dispatch.self_wrap(conn, MINE) is None
    found = store.get_item(conn, work)
    assert found is not None and found["wrap"] is None


def clear_due(client: TestClient, keys: Keys, conn: sqlite3.Connection) -> str:
    """A seat whose landed item's CC-DONE asked its /clear CLEAR_GRACE ago, and a second item queued."""
    seat(conn, MINE)
    switch(client, keys, "on")
    work = item(client, keys, lane="exedore-max")
    assert next_item(client, keys, MINE).json()["item"]["id"] == work
    client.post(f"/v1/items/{work}/report", headers=keys[MINE], json={"verb": "WORKING", "text": "on it"})
    landed(conn, work)
    assert next_item(client, keys, MINE).json()["brief"].startswith(f"[{work}] landed")
    client.post(f"/v1/items/{work}/report", headers=keys[MINE], json={"verb": "CC-DONE"})
    asked_clear(conn, work, dispatch.CLEAR_GRACE)
    item(client, keys, lane="exedore-max")
    return work


def test_a_person_typing_during_the_grace_calls_the_clear_off(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """CLEAR_GRACE is for a person watching to step in: a typed prompt takes the clear back to Prime."""
    work = clear_due(client, keys, conn)
    typed = {"turn": "active", "task": "hold on, one more thing"}
    assert client.patch(f"/v1/seats/{MINE}", headers=keys[MINE], json=typed).status_code == OK
    client.patch(f"/v1/seats/{MINE}", headers=keys[MINE], json={"turn": "idle"})
    found = store.get_item(conn, work)
    assert (
        found is not None and found["wrap"] == "wrapping" and dispatch.CLEAR_REQUESTED not in found["extra"]
    )
    assert "a person typed" in found["note"]
    assert dispatch.self_wrap(conn, MINE) is None


def test_a_turn_nobody_typed_leaves_the_clear_due(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    work = clear_due(client, keys, conn)
    client.patch(f"/v1/seats/{MINE}", headers=keys[MINE], json={"turn": "active"})
    client.patch(f"/v1/seats/{MINE}", headers=keys[MINE], json={"turn": "idle"})
    found = dispatch.self_wrap(conn, MINE)
    assert found is not None and (found["id"], found["clear"]) == (work, True)


def test_an_item_closed_during_the_grace_still_clears_its_seat_first(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """Closed done meanwhile, the item leaves `seats.item`, but the seat still remembers it: it takes no
    new work (claim, assign, the Desk's own assign) until its /clear, which closes the wrap."""
    work = clear_due(client, keys, conn)
    assert client.patch(f"/v1/items/{work}", headers=keys[JOSUI], json={"state": "review"}).status_code == OK
    assert client.patch(f"/v1/items/{work}", headers=keys[JOSUI], json={"state": "done"}).status_code == OK
    assert next_item(client, keys, MINE).json()["clear"] is True
    queued = item(client, keys, lane="exedore-max")
    assigned = client.post(f"/v1/items/{queued}/assign", headers=keys[JOSUI], json={"seat": MINE})
    assert assigned.status_code == CONFLICT and "clearing" in assigned.json()["detail"]
    picked = client.post(f"/v1/items/{queued}/assign", headers=keys[JOSUI], json={"lane": "exedore-max"})
    assert picked.status_code == CONFLICT
    body = {"session_id": "s2", "source": "clear"}
    epoch = client.post(f"/v1/seats/{MINE}/session", headers=keys[MINE], json=body).json()["epoch"]
    closed = store.get_item(conn, work)
    assert closed is not None and (closed["state"], closed["wrap"]) == ("done", "cleared")
    own = {**keys[MINE], "X-Ashigaru-Epoch": str(epoch)}
    assert client.post(f"/v1/seats/{MINE}/next?wait=0", headers=own).json()["item"]["id"] != work


def merged(conn: sqlite3.Connection, number: int, title: str = "fix") -> None:
    """The forge says crunchtools/trentina PR `number` merged, and the Desk settles it."""
    key = f"crunchtools/trentina#{number}"
    pr = IntakeItem(
        subject_key=key,
        title=title,
        ref=f"https://github.com/crunchtools/trentina/pull/{number}",
        source="github",
        repo="crunchtools/trentina",
        kind=Kind.STORY,
        closed=True,
        merged=True,
        updated_at="2099-01-01T00:00:00Z",
    )
    with store.transaction(conn):
        subjects.record(conn, pr, "webhook")
        subjects.settle(conn, key)


def test_a_clear_during_the_release_starts_the_new_session_and_the_release_lands_the_item(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """a2406: the /clear its CC-DONE asked lands while the item's release is in flight, which the item
    may not close before. The new session starts anyway, so Prime's next item is its to report and push
    on; the item leaves the seat open and is marked landed once its release merges, for Prime to close
    (a2451). The ended session stays
    fenced."""
    seat(conn, MINE)
    switch(client, keys, "on")
    body = {"session_id": "s1", "source": "startup"}
    old = client.post(f"/v1/seats/{MINE}/session", headers=keys[MINE], json=body).json()["epoch"]
    work = item(client, keys, lane="exedore-max", repo="crunchtools/trentina", pr="crunchtools/trentina#7")
    gone = {**keys[MINE], "X-Ashigaru-Epoch": str(old)}
    assert client.post(f"/v1/seats/{MINE}/next?wait=0", headers=gone).json()["item"]["id"] == work
    merged(conn, 7)
    assert (store.get_item(conn, work) or {})["landed_at"], "its seat holds it: marked landed"
    lease = {"repo": "crunchtools/trentina", "version": "1.2.3", "item": work}
    assert client.post("/v1/releases", headers=keys[JOSUI], json=lease).status_code == CREATED
    assert client.post(f"/v1/seats/{MINE}/next?wait=0", headers=gone).json()["brief"].startswith(f"[{work}]")
    done = client.post(f"/v1/items/{work}/report", headers=gone, json={"verb": "CC-DONE"}).json()
    assert done["wrap"] == "clear-requested"
    asked_clear(conn, work, dispatch.CLEAR_GRACE)

    body = {"session_id": "s2", "source": "clear"}
    started = client.post(f"/v1/seats/{MINE}/session", headers=keys[MINE], json=body)
    assert started.status_code == OK, started.text
    epoch = started.json()["epoch"]
    assert epoch == old + 1
    waiting = store.get_item(conn, work)
    assert waiting is not None and waiting["seat"] is None and store.is_open(waiting)
    assert "release in flight" in waiting["note"]

    other = item(client, keys, lane="exedore-max")
    assert (
        client.post(f"/v1/items/{other}/assign", headers=keys[JOSUI], json={"seat": MINE}).status_code == OK
    )
    own = {**keys[MINE], "X-Ashigaru-Epoch": str(epoch)}
    report = {"verb": "WORKING", "text": "on it"}
    assert client.post(f"/v1/items/{other}/report", headers=own, json=report).status_code == OK
    assert client.get(f"/v1/items/{other}/holder", headers=own).status_code == OK
    stale = client.post(f"/v1/items/{other}/report", headers=gone, json=report)
    assert stale.status_code == CONFLICT and stale.json()["code"] == "stale-session"
    assert client.get(f"/v1/items/{other}/holder", headers=gone).status_code == CONFLICT

    with store.transaction(conn):
        store.link_subject(conn, "crunchtools/trentina#8", work, "intake")
    merged(conn, 8, f"chore: release 1.2.3 ({work})")
    subjects.hygiene(conn)
    closed = store.get_item(conn, work)
    assert closed is not None and closed["landed_at"] and closed["verified_by"] is None
    assert store.is_open(closed), "its release merged: settling marks it landed, Prime closes it"


def test_a_restart_leaves_scotts_item_open_whatever_its_wrap(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """Scott took the item over during the grace; the seat restarting does not close it done."""
    work = clear_due(client, keys, conn)
    assert client.patch(f"/v1/items/{work}", headers=keys[JOSUI], json={"mode": "manual"}).status_code == OK
    body = {"session_id": "s2", "source": "startup"}
    client.post(f"/v1/seats/{MINE}/session", headers=keys[MINE], json=body)
    found = store.get_item(conn, work)
    assert found is not None and found["state"] != "done" and found["wrap"] != "cleared"
