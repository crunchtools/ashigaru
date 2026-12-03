"""RT as a forge: the scrip's signed delivery, the REST2 sweep, and the Desk's two writes back.

A fake RT (a REST2 server on a local port) stands in for RT 6, and the sweep's clock is its marks:
each test sets the mark it reads from.
"""

import asyncio
import contextlib
import dataclasses
import hashlib
import hmac
import inspect
import json
import sqlite3
import threading
import time
import urllib.parse
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from conftest import Keys
from fastapi.testclient import TestClient

from ashigaru.desk import __main__ as desk_main
from ashigaru.desk import dispatch, outcomes, store, sweep, writeback
from ashigaru.desk.api import create_app
from ashigaru.desk.forges import FORGES, Filing, Writer, bound, github, rt
from ashigaru.desk.model import Kind, Mode, State

SECRET = b"rt secret"
TOKEN = "rt-token"
QUEUE = "Professional"
SCOTT, JOSUI, STRANGER = "scott@example.com", "josui@example.com", "someone@example.net"
WRITERS = (SCOTT, JOSUI)
EARLY, LATE = "2026-11-29T01:00:00Z", "2026-11-29T03:00:00Z"
OK, CREATED, UNAUTHORIZED, NOT_FOUND = 200, 201, 401, 404
PAGES = 2


@dataclasses.dataclass
class FakeRT:
    """RT 6's REST2, as much of it as the adapter calls: search, read, and update a ticket."""

    tickets: dict[int, dict[str, Any]] = dataclasses.field(default_factory=dict)
    puts: list[tuple[int, dict[str, Any]]] = dataclasses.field(default_factory=list)
    posts: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    queries: list[dict[str, list[str]]] = dataclasses.field(default_factory=list)
    clock: str = LATE
    url: str = ""

    def add(self, number: int, *, creator: str = SCOTT, status: str = "new", **fields: Any) -> None:
        self.tickets[number] = {
            "id": str(number),
            "Subject": f"ticket {number}",
            "Status": status,
            "Queue": {"id": "3", "Name": QUEUE},
            "Creator": {"id": creator, "Name": creator, "EmailAddress": creator},
            "Created": EARLY,
            "LastUpdated": EARLY,
            **fields,
        }

    def search(self, query: str) -> dict[str, Any]:
        params = urllib.parse.parse_qs(query)
        self.queries.append(params)
        if " AND Subject = '" in params["query"][0]:
            wanted = params["query"][0].split(" AND Subject = '", 1)[1].removesuffix("'")
            hits = sorted(
                (t for t in self.tickets.values() if t["Subject"] == wanted),
                key=lambda t: int(t["id"]),
                reverse=True,
            )[: int(params["per_page"][0])]
            return {"items": [{"id": t["id"], "Subject": t["Subject"]} for t in hits], "page": 1}
        since = params["query"][0].rsplit("'", 2)[1]
        found = sorted(
            (ticket for ticket in self.tickets.values() if ticket["LastUpdated"] >= since),
            key=lambda ticket: ticket["LastUpdated"],
        )
        return {"items": found, "count": len(found), "page": 1}

    def put(self, number: int, body: dict[str, Any]) -> list[str]:
        self.puts.append((number, body))
        self.tickets[number].update(body, LastUpdated=self.clock)
        return [f"Ticket {number}: updated"]


class Handler(BaseHTTPRequestHandler):
    """REST2 over HTTP, answering from the server's FakeRT."""

    fake: FakeRT

    def log_message(self, *args: Any) -> None:
        pass

    def _answer(self, code: int, body: Any) -> None:
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _ticket(self) -> int | None:
        """The ticket the path names, once the token checks out and RT has it; else answered."""
        if self.headers.get("Authorization") != f"token {TOKEN}":
            self._answer(UNAUTHORIZED, {"message": "Unauthorized"})
            return None
        number = int(self.path.partition("?")[0].rsplit("/", 1)[1])
        if number not in self.fake.tickets:
            self._answer(NOT_FOUND, {"message": "Not Found"})
            return None
        return number

    def do_GET(self) -> None:
        path, _, query = self.path.partition("?")
        if path == "/REST/2.0/tickets" and self.headers.get("Authorization") == f"token {TOKEN}":
            self._answer(OK, self.fake.search(query))
        elif (number := self._ticket()) is not None:
            self._answer(OK, self.fake.tickets[number])

    def do_POST(self) -> None:
        if self.headers.get("Authorization") != f"token {TOKEN}":
            self._answer(UNAUTHORIZED, {"message": "Unauthorized"})
        elif self.path == "/REST/2.0/ticket":
            self.fake.posts.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self._answer(CREATED, {"id": 9001, "_url": f"{self.fake.url}/REST/2.0/ticket/9001"})
        else:
            self._answer(NOT_FOUND, {"message": "Not Found"})

    def do_PUT(self) -> None:
        if (number := self._ticket()) is not None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            self._answer(OK, self.fake.put(number, body))


@pytest.fixture
def fake_rt() -> Iterator[FakeRT]:
    fake = FakeRT()
    server = ThreadingHTTPServer(("127.0.0.1", 0), type("Bound", (Handler,), {"fake": fake}))
    fake.url = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield fake
    server.shutdown()
    server.server_close()


@pytest.fixture
def adapter(fake_rt: FakeRT) -> rt.RT:
    found = bound({"rt": fake_rt.url}, {"rt": QUEUE})["rt"]
    assert isinstance(found, rt.RT)
    return found


@pytest.fixture
def desk(db: Path, conn: sqlite3.Connection, adapter: rt.RT) -> Iterator[TestClient]:
    app = create_app(
        db,
        webhook_secrets={"rt": [SECRET]},
        forge_tokens={"rt": TOKEN},
        forge_authors={"rt": list(WRITERS)},
    )
    app.state.forges = {**FORGES, "rt": adapter}
    with TestClient(app) as client:
        yield client


def scrip(number: int, *, event: str = "create", creator: str = SCOTT, **fields: Any) -> dict[str, Any]:
    """What deploy/rt-scrip.pl sends for a ticket."""
    return {
        "event": event,
        "transaction": 100 + number,
        "id": number,
        "queue": QUEUE,
        "subject": f"ticket {number}",
        "status": "new",
        "creator": creator,
        "requestors": [creator],
        "created": EARLY,
        "last_updated": EARLY,
        **fields,
    }


def signed(raw: bytes, secret: bytes = SECRET) -> dict[str, str]:
    digest = hmac.new(secret, raw, hashlib.sha256).hexdigest()
    return {"X-RT-Signature-256": f"sha256={digest}", "Content-Type": "application/json"}


def post(client: TestClient, body: dict[str, Any], secret: bytes = SECRET) -> Any:
    raw = json.dumps(body).encode()
    response = client.post("/webhook/rt", content=raw, headers=signed(raw, secret))
    return response


def item_for(conn: sqlite3.Connection, key: str) -> dict[str, Any]:
    found = store.item_by_subject(conn, key)
    assert found, key
    return found


def story(conn: sqlite3.Connection, parent: str, state: State = State.QUEUED) -> str:
    return store.insert_item(
        conn,
        {"kind": Kind.STORY, "task": "a story", "parent": parent, "mode": Mode.AUTO, "state": state},
        "test",
    )


def sweeping(db: Path, adapter: rt.RT, mark: str = EARLY) -> dict[str, Any]:
    conn = store.connect(db)
    store.set_mark(conn, f"{sweep.MARK}:rt", mark, "test")
    conn.close()
    settings = sweep.Settings(adapter, TOKEN, QUEUE, frozenset(WRITERS))
    run = sweep.run(str(db), settings, "request")
    assert run["skipped"] is None
    return run


# The adapter


def test_rt_is_a_forge_the_desk_writes_back_to_and_github_is_not() -> None:
    assert set(FORGES) == {"github", "rt"}
    assert isinstance(rt.FORGE, Writer)
    assert not isinstance(github.FORGE, Writer)


def test_the_signature_is_an_hmac_of_the_body_as_githubs_is() -> None:
    raw = json.dumps(scrip(7)).encode()
    assert rt.FORGE.verify({"x-rt-signature-256": signed(raw)["X-RT-Signature-256"]}, raw, SECRET)
    assert not rt.FORGE.verify(
        {"x-rt-signature-256": signed(raw, b"other")["X-RT-Signature-256"]}, raw, SECRET
    )
    assert not rt.FORGE.verify({}, raw, SECRET)


def test_a_ticket_is_an_outcome_keyed_rt_n(adapter: rt.RT, fake_rt: FakeRT) -> None:
    (found,) = adapter.parse({}, json.dumps(scrip(7, creator="Scott@Example.com")).encode()).intake
    assert found.subject_key == "RT#7" and found.kind == Kind.OUTCOME and found.repo is None
    assert found.author == SCOTT and found.source == "rt" and not found.closed
    assert found.ref == f"{fake_rt.url}/Ticket/Display.html?id=7"
    assert found.updated_at == EARLY and found.body == ""


@pytest.mark.parametrize(
    ("status", "closed"),
    [("resolved", True), ("rejected", True), ("deleted", True), ("stalled", False), ("open", False)],
)
def test_resolved_rejected_and_deleted_are_closed(adapter: rt.RT, status: str, closed: bool) -> None:
    (found,) = adapter.parse({}, json.dumps(scrip(7, status=status)).encode()).intake
    assert found.closed is closed


def test_only_the_bound_queue_is_taken(adapter: rt.RT) -> None:
    other = json.dumps(scrip(7, queue="General")).encode()
    assert adapter.parse({}, other).intake == ()
    assert adapter.parse({}, json.dumps(scrip(7, queue="professional")).encode()).intake
    assert rt.FORGE.parse({}, json.dumps(scrip(7)).encode()).intake == (), "unbound takes nothing"


def test_a_ticket_rts_scheduler_opened_is_not_taken(adapter: rt.RT) -> None:
    for account in ("root@rt.example.com", "root", "RT_System"):
        assert adapter.parse({}, json.dumps(scrip(7, creator=account)).encode()).intake == ()


def test_an_unreadable_delivery_is_a_value_error(adapter: rt.RT) -> None:
    for body in (b"not json", b"[]", json.dumps({**scrip(7), "id": "x"}).encode()):
        with pytest.raises(ValueError):
            adapter.parse({}, body)


def test_every_write_goes_through_put() -> None:
    source = inspect.getsource(rt)
    assert source.count('method="PUT"') == 1
    assert "def _put" in source and inspect.getsource(rt.RT._put).count('method="PUT"') == 1


def test_a_ticket_is_filed_in_the_queue_it_names(adapter: rt.RT, fake_rt: FakeRT) -> None:
    assert isinstance(adapter, Filing)
    assert adapter.file_ticket("Deploy", "deploy mcp-pcloud", "service: mcp-pcloud", TOKEN) == "RT#9001"
    assert fake_rt.posts == [
        {
            "Queue": "Deploy",
            "Subject": "deploy mcp-pcloud",
            "Content": "service: mcp-pcloud",
            "ContentType": "text/plain",
        }
    ]
    assert adapter.queue == QUEUE  # intake is still bound to its own queue


def test_a_ticket_is_found_by_its_exact_subject(adapter: rt.RT, fake_rt: FakeRT) -> None:
    fake_rt.add(5, Subject="deploy mcp-pcloud")
    fake_rt.add(6, Subject="deploy mcp-pcloud again")
    fake_rt.add(4, Subject="deploy mcp-pcloud")
    assert adapter.find_ticket("Deploy", "deploy mcp-pcloud", TOKEN) == "RT#5"
    (params,) = fake_rt.queries
    assert params["query"] == ["Queue = 'Deploy' AND Subject = 'deploy mcp-pcloud'"]
    assert params["orderby"] == ["id"] and params["order"] == ["DESC"] and params["per_page"] == ["1"]


def test_no_ticket_with_that_subject_is_none(adapter: rt.RT, fake_rt: FakeRT) -> None:
    fake_rt.add(6, Subject="deploy mcp-pcloud again")
    assert adapter.find_ticket("Deploy", "deploy mcp-pcloud", TOKEN) is None
    assert adapter.find_ticket("Deploy", "deploy mcp-nagios", TOKEN) is None


@pytest.mark.parametrize(
    ("queue", "subject"),
    [("De'ploy", "s"), ("Deploy", "it's"), ("Deploy", 'a"b'), ("Deploy", "a\\b"), ("", "s"), ("Deploy", "")],
)
def test_a_search_with_a_quote_is_refused(adapter: rt.RT, fake_rt: FakeRT, queue: str, subject: str) -> None:
    with pytest.raises(ValueError):
        adapter.find_ticket(queue, subject, TOKEN)
    assert fake_rt.queries == []


def test_a_filing_rt_refuses_is_an_error(adapter: rt.RT) -> None:
    with pytest.raises(OSError):
        adapter.file_ticket("Deploy", "s", "c", "wrong-token")


# The webhook


def test_a_writers_ticket_is_queued_trusted_and_its_subject_gets_the_id(
    desk: TestClient, conn: sqlite3.Connection, fake_rt: FakeRT
) -> None:
    fake_rt.add(7)
    response = post(desk, scrip(7))
    assert response.status_code == OK and response.json() == {"duplicate": False, "handled": True}
    found = item_for(conn, "RT#7")
    assert found["state"] == State.TRIAGE and found["mode"] == Mode.AUTO and found["extra"]["trusted"]
    assert fake_rt.puts == [(7, {"Subject": f"ticket 7 ({found['id']})"})]
    # The next event finds the id there, in RT's copy, and writes nothing.
    assert post(desk, scrip(7, event="correspond", transaction=900)).status_code == OK
    assert len(fake_rt.puts) == 1


def test_a_strangers_ticket_is_held_for_scott_and_left_alone(
    desk: TestClient, conn: sqlite3.Connection, fake_rt: FakeRT
) -> None:
    fake_rt.add(8, creator=STRANGER)
    assert post(desk, scrip(8, creator=STRANGER)).status_code == OK
    found = item_for(conn, "RT#8")
    assert found["mode"] == Mode.MANUAL and found["extra"]["trusted"] is False and found["lane"] is None
    assert fake_rt.puts == []


def test_another_queues_ticket_is_answered_and_dropped(
    desk: TestClient, conn: sqlite3.Connection, fake_rt: FakeRT
) -> None:
    response = post(desk, scrip(9, queue="General"))
    assert response.status_code == OK and response.json()["handled"] is False
    assert store.item_by_subject(conn, "RT#9") is None and fake_rt.puts == []


def test_an_unsigned_delivery_is_refused(desk: TestClient, conn: sqlite3.Connection) -> None:
    assert post(desk, scrip(7), secret=b"wrong").status_code == UNAUTHORIZED
    assert store.item_by_subject(conn, "RT#7") is None


def test_rt_down_never_fails_the_delivery(
    desk: TestClient, conn: sqlite3.Connection, fake_rt: FakeRT
) -> None:
    # Ticket 7 is unknown to the fake, so reading it before the write is a 404.
    assert post(desk, scrip(7)).status_code == OK
    assert item_for(conn, "RT#7")["mode"] == Mode.AUTO and fake_rt.puts == []


def test_a_resolved_ticket_settles_its_item_like_a_closed_issue(
    desk: TestClient, conn: sqlite3.Connection, fake_rt: FakeRT
) -> None:
    fake_rt.add(7)
    post(desk, scrip(7))
    post(desk, scrip(7, event="status", status="resolved", transaction=901, last_updated=LATE))
    found = item_for(conn, "RT#7")
    assert found["state"] == State.DONE and found["result"] == "closed at the source"


def test_a_resolved_ticket_with_an_open_story_waits_for_it(
    desk: TestClient, conn: sqlite3.Connection, fake_rt: FakeRT
) -> None:
    fake_rt.add(7)
    post(desk, scrip(7))
    outcome = item_for(conn, "RT#7")["id"]
    child = story(conn, outcome)
    post(desk, scrip(7, event="status", status="resolved", transaction=901, last_updated=LATE))
    assert item_for(conn, "RT#7")["state"] == State.TRIAGE
    with store.transaction(conn):
        store.update_item(conn, child, {"state": State.DONE}, "test")
    assert outcomes.close_finished(conn) == [outcome]
    # RT has it resolved already: nothing to write back.
    assert writeback.finish(conn, FORGES["rt"], TOKEN) == ([], [])


# The sweep


def test_the_sweep_searches_the_queue_from_its_own_mark(
    db: Path, conn: sqlite3.Connection, adapter: rt.RT, fake_rt: FakeRT
) -> None:
    store.set_mark(conn, sweep.MARK, "2020-01-01T00:00:00Z", "test")
    fake_rt.add(7, LastUpdated=LATE)
    fake_rt.add(8, creator=STRANGER, LastUpdated=LATE)
    fake_rt.add(9, creator="root@rt.example.com", LastUpdated=LATE)
    run = sweeping(db, adapter, mark=EARLY)
    assert store.item_by_subject(conn, "RT#9") is None, "RT's scheduler opened it"
    (query,) = fake_rt.queries
    assert query["query"] == [f"Queue = '{QUEUE}' AND LastUpdated >= '2026-11-29T00:50:00Z'"]
    assert query["orderby"] == ["LastUpdated"] and query["fields[Creator]"] == ["Name,EmailAddress"]
    assert run["new"] == 1 and run["error"] is None
    assert [found["subject_key"] for found in run["outsiders"]] == ["RT#8"]
    mine = item_for(conn, "RT#7")
    assert mine["mode"] == Mode.AUTO and fake_rt.tickets[7]["Subject"] == f"ticket 7 ({mine['id']})"
    github_mark, rt_mark = store.get_mark(conn, sweep.MARK), store.get_mark(conn, f"{sweep.MARK}:rt")
    assert github_mark and github_mark["value"] == "2020-01-01T00:00:00Z", "GitHub's mark stays"
    assert rt_mark and rt_mark["value"] > EARLY


def test_the_sweep_reads_open_tickets_back_and_settles_them(
    db: Path, conn: sqlite3.Connection, desk: TestClient, adapter: rt.RT, fake_rt: FakeRT
) -> None:
    fake_rt.add(7)
    post(desk, scrip(7))
    # The resolve's delivery was lost; the sweep reads the ticket by id.
    fake_rt.tickets[7].update(Status="resolved", LastUpdated=LATE)
    sweeping(db, adapter, mark=LATE)
    assert item_for(conn, "RT#7")["state"] == State.DONE


def test_the_desk_resolves_a_ticket_once_its_stories_close_and_not_again_after_a_reopen(
    db: Path, conn: sqlite3.Connection, desk: TestClient, adapter: rt.RT, fake_rt: FakeRT
) -> None:
    fake_rt.add(7)
    post(desk, scrip(7))
    outcome = item_for(conn, "RT#7")["id"]
    child = story(conn, outcome)
    with store.transaction(conn):
        store.update_item(conn, child, {"state": State.DONE}, "test")
    fake_rt.puts.clear()
    run = sweeping(db, adapter, mark=LATE)
    assert item_for(conn, "RT#7")["state"] == State.DONE and run["error"] is None
    assert fake_rt.puts == [(7, {"Status": "resolved"})]
    # RTs scrip fires on the Desks own resolve too, so the Desk hears it closed, as from GitHub.
    resolved = (datetime.now(UTC) + timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    post(desk, scrip(7, event="status", status="resolved", transaction=901, last_updated=resolved))
    last = int(conn.execute("SELECT max(seq) FROM events").fetchone()[0])
    with store.transaction(conn):
        store.advance_mark(conn, dispatch.SWEEP, last, "test")
    # Scott reopens it in RT after the Desk closed it; the delivery records it, and the Desk leaves it.
    later = (datetime.now(UTC) + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    fake_rt.tickets[7].update(Status="open", LastUpdated=later)
    post(desk, scrip(7, event="status", status="open", transaction=902, last_updated=later))
    fake_rt.puts.clear()
    sweeping(db, adapter, mark=later)
    assert fake_rt.puts == []
    # As for a reopened GitHub issue: the round lists it under Reopened, for Prime to requeue.
    assert [row["id"] for row in dispatch.catch_up(conn)["reopened"]] == [outcome]


def test_a_failed_write_back_is_the_runs_error_and_is_tried_again(
    db: Path, conn: sqlite3.Connection, desk: TestClient, adapter: rt.RT, fake_rt: FakeRT
) -> None:
    fake_rt.add(7)
    post(desk, scrip(7))
    fake_rt.tickets[7]["Subject"] = "ticket 7"
    with store.transaction(conn):
        conn.execute("UPDATE subjects SET title = 'ticket 7' WHERE subject_key = 'RT#7'")
    gone = fake_rt.tickets.pop(7)
    run = sweeping(db, adapter, mark=LATE)
    assert "name RT#7: HTTP 404" in (run["error"] or "") or "RT#7: HTTP 404" in (run["error"] or "")
    fake_rt.tickets[7] = gone
    fake_rt.puts.clear()
    sweeping(db, adapter, mark=LATE)
    assert fake_rt.puts == [(7, {"Subject": f"ticket 7 ({item_for(conn, 'RT#7')['id']})"})]


def test_one_run_sweeps_every_forge_each_reading_its_own_subjects(
    db: Path, conn: sqlite3.Connection, desk: TestClient, adapter: rt.RT, fake_rt: FakeRT
) -> None:
    fake_rt.add(7)
    post(desk, scrip(7))
    store.insert_item(conn, {"task": "t", "subject_key": "crunchtools/x#1", "mode": Mode.AUTO}, "test")
    asked: list[str] = []

    @dataclasses.dataclass
    class Other:
        name: str = "github"

        def locate(self, key: str) -> tuple[str, int] | None:
            return github.FORGE.locate(key)

        def subject(self, repo: str, number: int, token: Any) -> Any:
            asked.append(f"{repo}#{number}")
            raise OSError("offline")

        def updated(self, org: str, since: str, token: Any) -> Any:
            return sweep.Search([], True)

        def may_write(self, repo: str, account: str, token: Any) -> bool:
            return False

    run = sweep.run(
        str(db),
        [
            sweep.Settings(Other(), "t", "crunchtools"),
            sweep.Settings(adapter, TOKEN, QUEUE, frozenset(WRITERS)),
        ],
        "request",
    )
    assert asked == ["crunchtools/x#1"]
    assert run["subjects"] >= 1 and fake_rt.queries


def test_a_search_cut_at_the_cap_is_not_complete(
    adapter: rt.RT, fake_rt: FakeRT, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(rt, "PAGE", 1)
    monkeypatch.setattr(rt, "SEARCH_PAGES", PAGES)
    calls: list[str] = []

    def listed(path: str, token: Any, method: str = "GET", body: Any = None) -> Any:
        calls.append(path)
        stamp = f"2026-11-30T0{len(calls)}:00:00Z"
        ticket = {"id": str(len(calls)), "Subject": "s", "Status": "new", "LastUpdated": stamp}
        return {"items": [ticket], "next_page": "more"}

    monkeypatch.setattr(adapter, "_request", listed)
    found = adapter.updated(QUEUE, EARLY, TOKEN)
    assert not found.complete and found.reached == "2026-11-30T02:00:00Z" and len(calls) == PAGES


def test_a_queue_name_that_would_break_the_query_is_refused(adapter: rt.RT) -> None:
    with pytest.raises(ValueError):
        adapter.updated("Pro' OR 1=1", EARLY, TOKEN)


# Settings


def test_rt_is_bound_and_swept_from_its_settings(
    db: Path, fake_rt: FakeRT, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in desk_main.SETTINGS:
        monkeypatch.delenv(name, raising=False)
    assert desk_main.sweeper(str(db)) is None
    monkeypatch.setenv("ASHIGARU_FORGE_URL_RT", fake_rt.url + "/")
    monkeypatch.setenv("ASHIGARU_FORGE_ORG_RT", QUEUE)
    monkeypatch.setenv("ASHIGARU_FORGE_TOKEN_RT", TOKEN)
    monkeypatch.setenv("ASHIGARU_FORGE_AUTHORS_RT", f"{SCOTT}, {JOSUI}")
    bound_rt = desk_main.forge_adapters()["rt"]
    assert isinstance(bound_rt, rt.RT) and bound_rt.url == fake_rt.url and bound_rt.queue == QUEUE
    made = desk_main.sweeper(str(db))
    assert made is not None and [s.forge.name for s in made.sources] == ["rt"]
    assert made.settings.authors == frozenset(WRITERS)
    monkeypatch.setenv("ASHIGARU_FORGE_URL_RT", "rt.example.com")
    with pytest.raises(ValueError, match="http"):
        desk_main.forge_adapters()
    monkeypatch.setenv("ASHIGARU_FORGE_URL_RT", fake_rt.url)
    monkeypatch.setenv("ASHIGARU_FORGE_TOKEN_GITHUB", "pat")
    monkeypatch.setenv("ASHIGARU_FORGE_ORG_GITHUB", "crunchtools")
    made = desk_main.sweeper(str(db))
    assert made is not None and [s.forge.name for s in made.sources] == ["github", "rt"]


def test_ticket_links_point_at_the_public_host_while_the_api_stays_on_the_url(
    db: Path, fake_rt: FakeRT, monkeypatch: pytest.MonkeyPatch
) -> None:
    public = "https://rt.example.com/"
    linked = bound({"rt": fake_rt.url}, {"rt": QUEUE}, {"rt": public})["rt"]
    assert isinstance(linked, rt.RT) and linked.url == fake_rt.url
    (found,) = linked.parse({}, json.dumps(scrip(7)).encode()).intake
    assert found.ref == "https://rt.example.com/Ticket/Display.html?id=7"
    fake_rt.add(7)
    assert linked.subject("", 7, TOKEN).ref == found.ref
    for name in desk_main.SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ASHIGARU_FORGE_URL_RT", fake_rt.url)
    monkeypatch.setenv("ASHIGARU_FORGE_ORG_RT", QUEUE)
    assert desk_main.forge_adapters()["rt"].parse({}, json.dumps(scrip(7)).encode()).intake[0].ref == (
        f"{fake_rt.url}/Ticket/Display.html?id=7"
    )
    monkeypatch.setenv("ASHIGARU_FORGE_LINK_URL_RT", public)
    assert desk_main.forge_adapters()["rt"].parse({}, json.dumps(scrip(7)).encode()).intake[0].ref == (
        found.ref
    )
    monkeypatch.setenv("ASHIGARU_FORGE_LINK_URL_RT", "rt.example.com")
    with pytest.raises(ValueError, match="http"):
        desk_main.forge_adapters()


def test_a_quoted_address_in_any_case_is_the_trusted_author_it_names(
    desk: TestClient, conn: sqlite3.Connection, fake_rt: FakeRT, monkeypatch: pytest.MonkeyPatch
) -> None:
    quoted = '"Scott@Example.com"'
    assert rt.FORGE.account(quoted) == SCOTT
    monkeypatch.setenv("ASHIGARU_FORGE_AUTHORS_RT", f"{quoted}, JOSUI@example.com")
    assert desk_main.forge_authors()["rt"] == [SCOTT, JOSUI]
    fake_rt.add(9, creator=quoted)
    assert post(desk, scrip(9, creator=quoted)).status_code == OK
    found = item_for(conn, "RT#9")
    assert found["mode"] == Mode.AUTO and found["extra"]["trusted"] and found["extra"]["author"] == SCOTT


SETTLE = 5.0
"""Seconds a test waits for the Finisher's pass, run off the event loop, to reach the fake RT."""


def resolved_puts(fake: FakeRT) -> list[tuple[int, dict[str, Any]]]:
    return [put for put in fake.puts if put[1].get("Status") == "resolved"]


def eventually(found: Any) -> Any:
    """`found()` once it is truthy, polling until SETTLE runs out; its last value otherwise."""
    deadline = time.monotonic() + SETTLE
    while not (value := found()) and time.monotonic() < deadline:
        time.sleep(0.05)
    return value


def test_an_item_closed_done_resolves_its_ticket_at_once_not_at_the_next_sweep(
    conn: sqlite3.Connection, desk: TestClient, keys: Keys, fake_rt: FakeRT
) -> None:
    fake_rt.add(7)
    post(desk, scrip(7))
    outcome = item_for(conn, "RT#7")["id"]
    fake_rt.puts.clear()
    closed = desk.patch(f"/v1/items/{outcome}", headers=keys["Josui Prime"], json={"state": "done"})
    assert closed.status_code == OK, closed.text
    assert eventually(lambda: resolved_puts(fake_rt)) == [(7, {"Status": "resolved"})]
    # The PUT lands before the close is recorded: wait for the record, not just the PUT.
    assert eventually(lambda: "finished_at_source" in item_for(conn, "RT#7")["extra"])


def test_every_new_delivery_wakes_the_write_back(
    desk: TestClient, fake_rt: FakeRT, monkeypatch: pytest.MonkeyPatch
) -> None:
    woken: list[str] = []
    monkeypatch.setattr(writeback, "KICKS", [lambda: woken.append("kick")])
    fake_rt.add(8)
    post(desk, scrip(8))
    assert woken == ["kick"]
    post(desk, scrip(8))  # the same delivery again changes nothing, so wakes nothing
    assert woken == ["kick"]


@pytest.mark.parametrize("settle", [dispatch.status, dispatch.work], ids=["status", "work"])
def test_the_settling_views_wake_the_write_back(
    conn: sqlite3.Connection, settle: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    woken: list[str] = []
    monkeypatch.setattr(writeback, "KICKS", [lambda: woken.append("kick")])
    settle(conn)
    assert woken == ["kick"]


def test_the_finisher_outlives_a_failed_pass_and_a_kick_after_it_stops_wakes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []

    def flaky(db_path: str, forges: Any, tokens: Any, step: Any) -> list[str]:
        calls.append(db_path)
        if len(calls) == 1:
            raise OSError("RT is down")
        return []

    monkeypatch.setattr(writeback, "each_forge", flaky)
    monkeypatch.setattr(writeback, "KICKS", [])

    async def until(count: int) -> None:
        for _ in range(int(SETTLE / 0.01)):
            if len(calls) >= count:
                return
            await asyncio.sleep(0.01)

    async def scenario() -> None:
        finisher = writeback.Finisher("desk.db", {}, {})
        running = asyncio.create_task(finisher.loop())
        await asyncio.sleep(0)
        writeback.kick()
        await until(1)
        writeback.kick()
        await until(2)
        running.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await running
        assert writeback.KICKS == []
        passes = len(calls)
        writeback.kick()  # with no Finisher running, a kick wakes nothing
        await asyncio.sleep(0.05)
        assert len(calls) == passes

    asyncio.run(scenario())
    assert calls == ["desk.db", "desk.db"]


def test_finishing_closes_only_through_the_forges_that_write_back(
    db: Path, conn: sqlite3.Connection, desk: TestClient, adapter: rt.RT, fake_rt: FakeRT
) -> None:
    fake_rt.add(9)
    post(desk, scrip(9))
    with store.transaction(conn):
        store.update_item(conn, item_for(conn, "RT#9")["id"], {"state": State.DONE}, "test")
    fake_rt.puts.clear()
    forges = {"github": FORGES["github"], "rt": adapter}
    finish = (str(db), forges, {"rt": TOKEN}, writeback.finish)
    assert writeback.each_forge(*finish) == [item_for(conn, "RT#9")["id"]]
    assert resolved_puts(fake_rt) == [(9, {"Status": "resolved"})]
    assert writeback.each_forge(str(db), forges, {"rt": TOKEN}, writeback.finish) == [], (
        "closed once, never again"
    )
