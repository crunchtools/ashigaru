"""The Desk's rules that hold over every item, whatever its shape (.specify/specs/002-desk-invariants)."""

import sqlite3
from itertools import product
from typing import Any

import pytest
from conftest import up_seat

from ashigaru.desk import dispatch, store, ui
from ashigaru.desk.model import CLOSED, Kind, Lane, Mode, State

SEAT = "Exedore 1 - Max"
OPEN_STATES = [state for state in State if state not in CLOSED]
SHAPES = list(product(OPEN_STATES, Kind, Mode, Lane, (SEAT, None)))
CARD = {"id", "title", "href", "seat", "pill", "light", "now", "meter", "sealed"}
"""Every card's fields, whatever its item (rule 8; its one fixed size is a2718's)."""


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
