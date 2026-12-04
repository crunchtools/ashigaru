"""A seat's pane poll, POST /v1/seats/{name}/pane: the seat takes Scott's /cc or /clear once, says
how it went, and sends its pane only while his page for it is open, never from a Vertex seat."""

import sqlite3
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from pathlib import Path

import pytest
from conftest import Keys, up_seat
from fastapi.testclient import TestClient

from ashigaru.desk import auth, dispatch, panes, store

SEAT = "Exedore 1 - Max"
VERTEX = "Dolza 1 - Vertex"
PANE = "/v1/seats/Exedore%201%20-%20Max/pane"


def poll(client: TestClient, keys: Keys, body: dict | None = None, name: str = SEAT, who: str = SEAT):
    path = f"/v1/seats/{name.replace(' ', '%20')}/pane"
    return client.post(path, params={"wait": 0}, json=body or {}, headers=keys[who])


def test_the_seat_takes_an_action_once_and_reports_it(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    up_seat(conn, SEAT, lane="exedore-max")
    assert poll(client, keys).json() == {"action": None, "watch": False, "private": False}
    asked = panes.ask(conn, SEAT, "clear", "Scott")
    order = poll(client, keys).json()
    assert order["action"] == {"id": asked["id"], "line": "/clear"}
    assert poll(client, keys).json()["action"] is None  # taken once
    poll(client, keys, {"done": {"id": asked["id"], "error": None}})
    (found,) = panes.recent(conn, SEAT)
    assert found["done_at"] and found["error"] is None


def test_an_action_the_seat_did_not_take_in_time_expires(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """A /clear asked while the seat was down never lands later."""
    up_seat(conn, SEAT, lane="exedore-max")
    asked = panes.ask(conn, SEAT, "clear", "Scott")
    old = dispatch.stamp(datetime.now(UTC) - panes.FRESH - timedelta(seconds=1))
    conn.execute("UPDATE pane_actions SET asked_at = ? WHERE id = ?", (old, asked["id"]))
    assert poll(client, keys).json()["action"] is None
    assert panes.recent(conn, SEAT)[0]["error"] == "expired"


def test_the_pane_is_watched_only_while_the_page_is_open(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    up_seat(conn, SEAT, lane="exedore-max")
    poll(client, keys, {"screen": "sent unwatched"})
    assert panes.screen(conn, SEAT) is None, "nobody watches: nothing is held"
    panes.watch(conn, SEAT)
    assert poll(client, keys).json()["watch"] is True
    poll(client, keys, {"screen": "\x1b[32m❯\x1b[0m ready\r\n\n\n"})
    assert (panes.screen(conn, SEAT) or {}).get("text") == "❯ ready"
    gone = dispatch.stamp(datetime.now(UTC) - timedelta(seconds=1))
    conn.execute("UPDATE panes SET watched_until = ?", (gone,))
    assert poll(client, keys).json()["watch"] is False
    assert panes.screen(conn, SEAT) is None, "the page closed: its pane is forgotten"


def test_pane_text_is_never_written_to_the_database(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: Path
) -> None:
    up_seat(conn, SEAT, lane="exedore-max")
    panes.watch(conn, SEAT)
    poll(client, keys, {"screen": "SECRET-ON-SCREEN"})
    assert (panes.screen(conn, SEAT) or {}).get("text") == "SECRET-ON-SCREEN"
    conn.execute("PRAGMA wal_checkpoint(FULL)")
    assert b"SECRET-ON-SCREEN" not in b"".join(path.read_bytes() for path in db.parent.glob(db.name + "*"))


def test_a_vertex_seat_is_private_never_watched_and_its_text_is_dropped(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    store.create_identity(conn, VERTEX, "seat")
    _, token = auth.mint(conn, VERTEX)
    keys[VERTEX] = {"Authorization": f"Bearer {token}"}
    up_seat(conn, VERTEX, lane="vertex")
    panes.watch(conn, VERTEX)
    order = poll(client, keys, {"screen": "SECRET-PANE-RH"}, name=VERTEX, who=VERTEX).json()
    assert order == {"action": None, "watch": False, "private": True}
    assert conn.execute("SELECT count(*) FROM panes").fetchone()[0] == 0
    asked = panes.ask(conn, VERTEX, "clear", "Scott")
    assert poll(client, keys, name=VERTEX, who=VERTEX).json()["action"]["id"] == asked["id"]


def test_only_the_seat_itself_or_an_admin_polls_its_pane(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    up_seat(conn, SEAT, lane="exedore-max")
    panes.ask(conn, SEAT, "clear", "Scott")
    other = client.post(PANE, params={"wait": 0}, json={}, headers=keys["Exedore 2 - Max"])
    assert other.status_code == HTTPStatus.FORBIDDEN
    assert client.post(PANE, params={"wait": 0}, json={}).status_code == HTTPStatus.UNAUTHORIZED
    assert panes.recent(conn, SEAT)[0]["taken_at"] is None


def test_a_pane_poll_renews_no_lease(client: TestClient, keys: Keys, conn: sqlite3.Connection) -> None:
    """The poller runs beside Claude Code: its asks must not keep a dead session's seat on the board."""
    up_seat(conn, SEAT, lane="exedore-max")
    lapsed = dispatch.stamp(datetime.now(UTC) - timedelta(minutes=1))
    conn.execute("UPDATE seats SET lease_until = ? WHERE name = ?", (lapsed, SEAT))
    poll(client, keys)
    assert (store.get_seat(conn, SEAT) or {}).get("lease_until") == lapsed


@pytest.mark.parametrize("line", ["rm -rf /", "/compact", "/cc seat; ls"])
def test_a_line_outside_the_allowlist_is_never_handed_out(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, line: str
) -> None:
    up_seat(conn, SEAT, lane="exedore-max")
    conn.execute(
        "INSERT INTO pane_actions (seat, line, by, asked_at) VALUES (?, ?, 'Scott', ?)",
        (SEAT, line, store.now()),
    )
    assert poll(client, keys).json()["action"] is None
    assert panes.recent(conn, SEAT)[0]["error"] == "refused"
    asked = panes.ask(conn, SEAT, "clear", "Scott")
    assert poll(client, keys).json()["action"] == {"id": asked["id"], "line": "/clear"}


def test_the_lines_are_exactly_cc_cc_seat_and_clear() -> None:
    auto, manual = {"mode": "auto"}, {"mode": "manual"}
    assert panes.line("cc", auto) == "/cc seat"
    assert panes.line("cc", manual) == panes.line("cc", None) == "/cc"
    assert panes.line("clear", auto) == "/clear"
    assert {"/cc", "/cc seat", "/clear"} == panes.LINES
