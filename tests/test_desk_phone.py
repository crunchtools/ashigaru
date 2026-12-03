"""The Desk asks Scott about an L on his phone itself and takes his one-word answer back, and the
catalogue counts only his own approvals as his review."""

import json
import sqlite3
import threading
from datetime import UTC, datetime, timedelta
from http.client import OK
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
from conftest import Keys, record
from fastapi.testclient import TestClient

from ashigaru.desk import __main__ as desk_main
from ashigaru.desk import catalogue, phone, store, triage

JOSUI = "Josui Prime"
REPO = "crunchtools/trentina"
TASK = "Retry PyPI timeouts in pip-audit"
ME, SCOTT, BRIDGE = (
    "@ashigaru:josui.local",
    "@rcs_tel15551234=3arcs.invalid:josui.local",
    "@josui:josui.local",
)


class FakeRoom:
    """The room as a pass sees it: what is said in it, in order, and a homeserver's transaction ids."""

    def __init__(self) -> None:
        self.timeline: list[dict[str, Any]] = [
            {"sender": BRIDGE, "content": {"msgtype": "m.text", "body": "hi"}}
        ]
        self.txns: dict[str, str] = {}

    def me(self) -> str:
        return ME

    def sync(self, since: str | None) -> tuple[list[dict[str, Any]], str]:
        start = int(since) if since else 0
        return self.timeline[start:], str(len(self.timeline))

    def send(self, text: str, txn: str) -> str:
        if txn not in self.txns:  # a homeserver drops a resent transaction
            self.txns[txn] = f"$e{len(self.timeline)}"
            self.say(ME, text)
        return self.txns[txn]

    def say(self, sender: str, body: str) -> None:
        said = {"sender": sender, "content": {"msgtype": "m.text", "body": body}}
        self.timeline.append(said | {"event_id": f"$e{len(self.timeline)}"})

    def said(self) -> list[str]:
        return [event["content"]["body"] for event in self.timeline if event["sender"] == ME]


@pytest.fixture
def room() -> FakeRoom:
    return FakeRoom()


def in_triage(client: TestClient) -> str:
    return str(
        record(client, {"task": TASK, "repo": REPO, "lane": "exedore-max", "state": "triage"}).json()["id"]
    )


def asked_l(client: TestClient, keys: Keys) -> str:
    item = in_triage(client)
    held = client.post(f"/v1/items/{item}/triage", headers=keys[JOSUI], json={"size": 8, "task": TASK})
    assert held.status_code == OK and held.json()["extra"]["triage"]["awaiting"] == "approval"
    return item


def item_of(conn: sqlite3.Connection, item: str) -> dict[str, Any]:
    found = store.get_item(conn, item)
    assert found is not None
    return found


def ran(db: Path, room: FakeRoom) -> dict[str, list[str]]:
    return phone.run(str(db), room, SCOTT)


# The send


def test_an_ls_ask_is_sent_once_and_recorded(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: Path, room: FakeRoom
) -> None:
    item = asked_l(client, keys)
    assert ran(db, room) == {"replied": [], "sent": [item], "reran": []}
    asked = item_of(conn, item)["extra"]["triage"]
    assert room.said() == [asked["phone"]] and asked["phone_sent"]["event"] == "$e1"
    assert ran(db, room) == {"replied": [], "sent": [], "reran": []} and len(room.said()) == 1


def test_a_resend_after_a_lost_record_is_the_same_message(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: Path, room: FakeRoom
) -> None:
    item = asked_l(client, keys)
    room.send(item_of(conn, item)["extra"]["triage"]["phone"], phone.txn(item_of(conn, item)))
    ran(db, room)
    assert len(room.said()) == 1 and "phone_sent" in item_of(conn, item)["extra"]["triage"]


def test_nothing_is_sent_for_an_m_or_a_hold(client: TestClient, keys: Keys, db: Path, room: FakeRoom) -> None:
    for body in ({"size": 5, "task": TASK}, {"size": 8, "task": TASK, "hold": "outsider"}):
        client.post(f"/v1/items/{in_triage(client)}/triage", headers=keys[JOSUI], json=body)
    assert ran(db, room)["sent"] == [] and room.said() == []


# The reply


def test_scotts_yes_queues_it_approved_by_him(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: Path, room: FakeRoom
) -> None:
    item = asked_l(client, keys)
    ran(db, room)
    room.say(SCOTT, "Yes!")
    assert ran(db, room)["replied"] == [f"Got it: {item} queued."]
    found = item_of(conn, item)
    assert (found["state"], found["extra"]["triage"]["approved_by"]) == ("queued", triage.SCOTT)
    assert (
        found["extra"]["triage"]["relayed_by"] == phone.ACTOR and room.said()[-1] == f"Got it: {item} queued."
    )


def test_scotts_no_closes_it(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: Path, room: FakeRoom
) -> None:
    item = asked_l(client, keys)
    ran(db, room)
    room.say(SCOTT, "no")
    ran(db, room)
    assert (item_of(conn, item)["state"], item_of(conn, item)["result"]) == ("wontdo", "Scott said no")


def test_a_bare_word_answers_only_when_the_desk_spoke_last(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: Path, room: FakeRoom
) -> None:
    item = asked_l(client, keys)
    ran(db, room)
    room.say(BRIDGE, "Shall I restart Nagios?")
    room.say(SCOTT, "yes")
    room.say(SCOTT, "sure, go ahead")
    assert ran(db, room)["replied"] == [] and item_of(conn, item)["state"] == "triage"
    room.say(SCOTT, f"yes {item}")
    ran(db, room)
    assert item_of(conn, item)["state"] == "queued"


def test_others_and_words_before_the_desk_watched_are_not_answers(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: Path, room: FakeRoom
) -> None:
    item = asked_l(client, keys)
    room.say(SCOTT, "yes")  # before the first pass: not an answer to an ask not yet sent
    ran(db, room)
    room.say(BRIDGE, "yes")  # only Scott's words count
    ran(db, room)
    assert item_of(conn, item)["state"] == "triage"


def test_after_the_desks_own_reply_a_bare_word_asks_which(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: Path, room: FakeRoom
) -> None:
    first, second = asked_l(client, keys), asked_l(client, keys)
    ran(db, room)
    room.say(SCOTT, f"yes {first}")
    ran(db, room)
    room.say(SCOTT, "yes")  # after "Got it", not after second's ask: it may be his first again
    assert ran(db, room)["replied"] == [f"Which one? Reply yes or no with its number: {second}."]
    assert (item_of(conn, first)["state"], item_of(conn, second)["state"]) == ("queued", "triage")


def test_a_bare_word_answers_the_ask_the_desk_sent_last(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: Path, room: FakeRoom
) -> None:
    first = asked_l(client, keys)
    ran(db, room)
    room.say(SCOTT, f"no {first}")
    ran(db, room)
    second = asked_l(client, keys)
    ran(db, room)
    room.say(SCOTT, "yes")
    ran(db, room)
    assert item_of(conn, second)["state"] == "queued"


def test_with_two_asks_a_bare_word_asks_which_and_a_named_one_answers(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: Path, room: FakeRoom
) -> None:
    first, second = asked_l(client, keys), asked_l(client, keys)
    ran(db, room)
    room.say(SCOTT, "y")
    assert ran(db, room)["replied"] == [f"Which one? Reply yes or no with its number: {first}, {second}."]
    room.say(SCOTT, f"No. {second}")
    ran(db, room)
    assert (item_of(conn, first)["state"], item_of(conn, second)["state"]) == ("triage", "wontdo")
    room.say(SCOTT, "yes a999999")
    assert ran(db, room)["replied"] == ["a999999 is not waiting on you: nothing changed."]


def test_the_phone_runs_only_with_every_setting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, db: Path
) -> None:
    assert desk_main.phoner(str(db)) is None
    token = tmp_path / "token"
    token.write_text("syt_secret\n")
    for name, value in (
        ("HOMESERVER", "http://127.0.0.1:6167"),
        ("ROOM", "!room:josui.local"),
        ("TOKEN_FILE", str(token)),
        ("SCOTT", SCOTT),
    ):
        monkeypatch.setenv(f"ASHIGARU_MATRIX_{name}", value)
    found = desk_main.phoner(str(db))
    assert found is not None and found.settings == phone.Settings(
        homeserver="http://127.0.0.1:6167", room="!room:josui.local", token="syt_secret", scott=SCOTT
    )


@pytest.mark.parametrize(
    ("homeserver", "safe"),
    [
        ("https://matrix.example.org", True),
        ("http://127.0.0.1:6167", True),
        ("http://10.89.20.7:6167", True),
        ("http://matrix.example.org", False),
        ("http://8.8.8.8", False),
        ("ftp://10.89.20.7", False),
    ],
)
def test_the_token_goes_only_over_tls_or_to_a_local_address(homeserver: str, safe: bool) -> None:
    settings = phone.Settings(homeserver=homeserver, room="!r:x", token="t", scott=SCOTT)
    if safe:
        assert phone.Matrix(settings).base == homeserver + "/_matrix/client/v3"
    else:
        with pytest.raises(phone.Unsafe):
            phone.Matrix(settings)


class Homeserver(BaseHTTPRequestHandler):
    """Takes a send and records it; answers anything else with a redirect elsewhere."""

    heard: list[tuple[str, str, str, dict[str, Any]]] = []

    def do_PUT(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.heard.append((self.command, self.path, self.headers["Authorization"], body))
        raw = json.dumps({"event_id": "$sent"}).encode()
        self.send_response(OK)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        self.send_response(302)
        self.send_header("Location", "http://8.8.8.8/steal")
        self.end_headers()

    def log_message(self, *_: Any) -> None:
        pass


def test_the_client_sends_with_its_token_and_follows_no_redirect() -> None:
    server = HTTPServer(("127.0.0.1", 0), Homeserver)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        homeserver = f"http://127.0.0.1:{server.server_port}"
        matrix = phone.Matrix(phone.Settings(homeserver=homeserver, room="!r:x", token="syt", scott=SCOTT))
        assert matrix.send("Approve?", "a7-2026") == "$sent"
        assert Homeserver.heard == [
            ("PUT", "/_matrix/client/v3/rooms/%21r%3Ax/send/m.room.message/a7-2026", "Bearer syt",
             {"msgtype": "m.text", "body": "Approve?"}),
        ]  # fmt: skip
        with pytest.raises(OSError, match="302"):
            matrix.me()
    finally:
        server.shutdown()


def test_the_mark_holds_where_the_room_was_read(conn: sqlite3.Connection, db: Path, room: FakeRoom) -> None:
    ran(db, room)
    mark = store.get_mark(conn, phone.MARK)
    assert mark is not None
    assert json.loads(mark["value"]) == {"since": "1", "last": {"desk": False, "ask": None}}


def test_the_token_never_prints() -> None:
    settings = phone.Settings(
        homeserver="https://m.example.org", room="!r:x", token="syt_secret", scott=SCOTT
    )
    assert "syt_secret" not in repr(settings) and "syt_secret" not in str(settings)


# The catalogue


def test_only_scotts_approval_counts_as_his_review(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    for approver in (triage.SCOTT, JOSUI):
        shipped, fix = in_triage(client), in_triage(client)
        start = datetime.now(UTC) - timedelta(hours=3)
        with store.transaction(conn):
            approved = {
                "state": "queued",
                "size": 5,
                "extra": {"triage": {"size": 5, "approved_by": approver}},
            }
            store.update_item(conn, shipped, approved, JOSUI)
            store.update_item(conn, shipped, {"state": "assigned", "at": stamp(start)}, JOSUI)
            store.update_item(
                conn, shipped, {"state": "review", "at": stamp(start + timedelta(hours=1))}, JOSUI
            )
            store.update_item(conn, shipped, {"state": "done"}, JOSUI)
            store.update_item(conn, fix, {"fixes": shipped, "state": "done"}, JOSUI)
    counted = {(e.by, e.key): e.count for e in catalogue.catalogue(conn).escaped}
    assert (counted[("reviewed", "scott")], counted[("reviewed", "triage")]) == (1, 1)


def stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")
