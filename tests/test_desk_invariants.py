"""The Desk's rules that hold over every item, whatever its shape (.specify/specs/002-desk-invariants)."""

import sqlite3
from http.client import CONFLICT, OK
from itertools import product
from typing import Any

import pytest
from conftest import Keys, up_seat
from fastapi.testclient import TestClient

from ashigaru.desk import dispatch, store, ui
from ashigaru.desk.model import CLOSED, SEAT_STATES, Kind, Lane, Mode, State

SEAT = "Exedore 1 - Max"
OPEN_STATES = [state for state in State if state not in CLOSED]
SHAPES = list(product(OPEN_STATES, Kind, Mode, Lane, (SEAT, None)))
SEATED = {State.ASSIGNED, *SEAT_STATES}
"""The states an item holds a seat in, for the transition matrix."""
RULE_5 = {
    "proposed": "triage queued wontdo abandoned",
    "triage": "queued done wontdo abandoned",
    "queued": "proposed triage assigned blocked wontdo abandoned",
    "assigned": "queued triage working review blocked wontdo abandoned",
    "working": "queued triage review blocked wontdo abandoned",
    "review": "queued working done blocked wontdo abandoned",
    "blocked": "queued triage assigned working review wontdo abandoned",
    "done": "triage queued",
    "wontdo": "triage queued",
    "abandoned": "triage queued",
}
"""Rule 5's moves, spelled out here rather than read from model.TRANSITIONS, so a stray edge there fails."""
CARD = set(ui.CARD)
"""Every card's fields, whatever its item (rule 8), at one fixed size (a2718)."""


def put(conn: sqlite3.Connection, **fields: Any) -> str:
    with store.transaction(conn):
        return store.insert_item(conn, fields, "Josui Prime")


def stations(conn: sqlite3.Connection) -> dict[str, list[str]]:
    """Each board station's card ids, by label; every card carries the same fields."""
    found = ui.board(conn)["stations"]
    assert all(set(card) == CARD for station in found for card in station["cards"])
    return {station["label"]: [card["id"] for card in station["cards"]] for station in found}


def where(found: dict[str, list[str]], item: str) -> list[str]:
    """Every station that carries `item`, once per card."""
    return [label for label, ids in found.items() for card in ids if card == item]


@pytest.mark.parametrize(
    "shape", SHAPES, ids=lambda shape: "-".join(str(part or "no-seat") for part in shape)
)
def test_every_open_item_is_in_exactly_one_station_and_the_check_round(
    conn: sqlite3.Connection, shape: tuple[State, Kind, Mode, Lane, str | None]
) -> None:
    """Rules 2, 4 and 8: an open item sits in exactly one station, the one its state names, whatever its
    kind, mode, lane or seat, and `work` lists the same set the stations do; NEEDS rows never stand in."""
    state, kind, mode, lane, seat = shape
    up_seat(conn, SEAT, lane=lane)
    fields = {"task": "Hold the line", "state": state, "kind": kind, "mode": mode, "lane": lane}
    blocked = {"blocked_reason": "Waits on the vault"} if state == State.BLOCKED else {}
    item = put(conn, **fields, **blocked, **({"seat": seat} if seat else {}))
    found = stations(conn)
    assert where(found, item) == [ui.STAGES[ui.STEP_OF[state]][0]]
    carded = {card for label, ids in found.items() if label != ui.SHIPPED for card in ids}
    assert {row["id"] for row in dispatch.work(conn)["items"]} == carded == {item}


@pytest.mark.parametrize("kind", Kind)
def test_a_split_parent_shows_through_its_children_and_an_unsplit_one_itself(
    conn: sqlite3.Connection, kind: Kind
) -> None:
    """Rule 3: a parent a split made shows only through its children, in their stations; an item
    nobody split, outcome or story, shows itself."""
    parent = put(conn, task="Serve the fleet", kind=kind, state="working", mode="auto")
    alone = put(conn, task="Rotate the RT key", kind=kind, state="queued", mode="auto")
    child = put(conn, task="Serve one seat", state="queued", mode="auto", parent=parent)
    found = stations(conn)
    shown = where(found, parent)
    assert shown == ([] if kind == Kind.OUTCOME else ["Working"])
    assert where(found, child) == where(found, alone) == ["Waiting for a free seat"]
    listed = {row["id"] for row in dispatch.work(conn)["items"]}
    assert listed == {card for label, ids in found.items() if label != ui.SHIPPED for card in ids}


def test_a_story_done_in_the_last_day_is_only_in_shipped(conn: sqlite3.Connection) -> None:
    """Rule 2: done work leaves the open stations and the check round, and shows, sealed, in Shipped."""
    item = put(conn, task="Ship the fix", state="done", mode="auto", closed_at=store.now())
    assert where(stations(conn), item) == [ui.SHIPPED]
    assert item not in {row["id"] for row in dispatch.work(conn)["items"]}


def test_a_done_outcome_nobody_split_is_in_shipped(conn: sqlite3.Connection) -> None:
    """Rule 3: an outcome nobody split is work like a story, so done, it shows in Shipped; a split one
    ships through its children."""
    alone = put(conn, task="Rotate the RT key", kind=Kind.OUTCOME, state="done", closed_at=store.now())
    split = put(conn, task="Serve the fleet", kind=Kind.OUTCOME, state="done", closed_at=store.now())
    child = put(conn, task="Serve one seat", state="done", parent=split, closed_at=store.now())
    found = stations(conn)
    assert where(found, alone) == where(found, child) == [ui.SHIPPED]
    assert where(found, split) == []


@pytest.mark.parametrize(("leaving", "entering"), list(product(State, State)), ids=lambda state: str(state))
def test_every_state_move_off_the_table_is_refused_unless_forced(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, leaving: State, entering: State
) -> None:
    """Rule 5: an admin's patch makes only the moves model.TRANSITIONS lists; any other is 409
    illegal-move (untriaged out of triage) unless forced with a reason, which lands in the note."""
    up_seat(conn, SEAT, lane=Lane.EXEDORE_MAX)
    seated = {"seat": SEAT} if leaving in SEATED else {}
    item = put(conn, task="Hold the line", state=leaving, size=3, lane=Lane.EXEDORE_MAX, **seated)
    moved = client.patch(f"/v1/items/{item}", headers=keys["Josui Prime"], json={"state": entering})
    if leaving == entering or entering in RULE_5[leaving].split():
        assert moved.status_code == OK, moved.json()
        return
    refused = "untriaged" if leaving == State.TRIAGE else "illegal-move"
    assert (moved.status_code, moved.json()["code"]) == (CONFLICT, refused)
    if leaving == State.TRIAGE:
        return
    forced = {"state": entering, "force": True, "reason": "done at the source"}
    by_seat = client.patch(f"/v1/items/{item}", headers=keys[SEAT], json=forced)
    assert by_seat.status_code != OK
    for blank in ({"force": True}, {"force": True, "reason": "  "}):
        unsaid = client.patch(
            f"/v1/items/{item}", headers=keys["Josui Prime"], json={"state": entering, **blank}
        )
        assert (unsaid.status_code, unsaid.json()["code"]) == (CONFLICT, "illegal-move"), blank
    assert (store.get_item(conn, item) or {})["state"] == leaving
    done = client.patch(f"/v1/items/{item}", headers=keys["Josui Prime"], json=forced)
    assert done.status_code == OK, done.json()
    assert done.json()["state"] == entering and "done at the source" in done.json()["note"]
