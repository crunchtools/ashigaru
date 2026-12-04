"""Fixtures for the Desk: a fresh database, a client, and one key per role."""

import json
import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from ashigaru.desk import auth, store
from ashigaru.desk.api import create_app
from ashigaru.desk.forges import github
from ashigaru.desk.model import Verdict

LEDGER = Path(__file__).parent / "fixtures" / "agents-ledger.jsonl"
"""Every line of a real ledger with its keys, ids, states and times; the free text is placeholder."""


class RequiredChecks:
    """The forge's required-check lookup in GitHub's place: what each branch requires, and what each
    check has reported; a check with no report is pending. `None` for a branch makes it unreadable."""

    def __init__(self) -> None:
        self.rules: dict[str, tuple[str, ...] | None] = {}
        self.reported: dict[str, Verdict] = {}
        self.asked: list[tuple[str, str, str | None]] = []
        self.refusal: OSError = OSError("unreadable")

    def __call__(self, repo: str, sha: str, branch: str | None, token: str) -> tuple[str, dict[str, Verdict]]:
        self.asked.append((repo, sha, branch))
        branch = branch or "main"
        names = self.rules.get(branch, ())
        if names is None:
            raise self.refusal
        return branch, {name: self.reported.get(name, Verdict.PENDING) for name in names}


@pytest.fixture(autouse=True)
def no_seat_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claude Code puts CLAUDE_CODE_SESSION_ID in a seat's shell, and the CLI sends it. A test that
    wants one sets it; no test inherits the developer's."""
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)


@pytest.fixture(autouse=True)
def no_pane_screens() -> Iterator[None]:
    """Pane snapshots live in the Desk's memory: no test sees another's."""
    from ashigaru.desk import panes

    yield
    panes.SCREENS.clear()


@pytest.fixture(autouse=True)
def no_terminal_width(monkeypatch: pytest.MonkeyPatch) -> None:
    """pytest-xdist's workers inherit COLUMNS=80, which would clip every table the CLI renders. A
    test that wants a width sets it; no test inherits one."""
    monkeypatch.delenv("COLUMNS", raising=False)


@pytest.fixture(autouse=True)
def required_checks(monkeypatch: pytest.MonkeyPatch) -> RequiredChecks:
    """No test reaches GitHub for required checks; by default a branch requires none."""
    fake = RequiredChecks()
    monkeypatch.setattr(github.FORGE, "required", fake)
    return fake


@pytest.fixture
def db(tmp_path: Path) -> Path:
    return tmp_path / "desk.db"


@pytest.fixture
def conn(db: Path) -> Iterator[sqlite3.Connection]:
    connection = store.connect(db)
    store.migrate(connection)
    yield connection
    connection.close()


@pytest.fixture
def client(db: Path, conn: sqlite3.Connection) -> Iterator[TestClient]:
    """The app over the same file `conn` writes, so a test can arrange rows directly."""
    with TestClient(create_app(db)) as test_client:
        yield test_client


class Keys(dict[str, dict[str, str]]):
    """Authorization headers by identity name."""


@pytest.fixture
def keys(conn: sqlite3.Connection) -> Keys:
    out = Keys()
    for name, role in (
        ("Josui Prime", "admin"),
        ("Exedore 1 - Max", "seat"),
        ("Exedore 2 - Max", "seat"),
        ("ci", "ci"),
    ):
        store.create_identity(conn, name, role)
        _, token = auth.mint(conn, name)
        out[name] = {"Authorization": f"Bearer {token}"}
    return out


def up_seat(conn: sqlite3.Connection, name: str, **fields: object) -> None:
    """A seat row that is up, as if a request of its own had just renewed its lease; `fields` as the
    seat or Josui would write them (lane, turn, task), never its occupancy, which its items decide."""
    from ashigaru.desk import dispatch

    with store.transaction(conn):
        store.write_seat(conn, name, {**fields, **dispatch.lease(str(fields.get("turn") or "idle"))})


class Made:
    """What the retired POST /v1/items answered: a status and a body, for a test that arranges items."""

    def __init__(self, status_code: int, body: dict[str, Any]) -> None:
        self.status_code = status_code
        self.body = body
        self.text = json.dumps(body)

    def json(self) -> dict[str, Any]:
        return self.body


def record(client: TestClient, body: dict[str, Any], actor: str = "Josui Prime") -> Made:
    """Record an item as the retired POST /v1/items did, now that only intake mints ids: the body read
    as ItemCreate, its outcome resolved, a seat's session taken, and with `assign`, assigned in the
    same transaction. 201 with the item, or the 409 or 422 the route answered."""
    from fastapi import HTTPException
    from pydantic import ValidationError

    from ashigaru.desk import api, dispatch
    from ashigaru.desk.model import Item, ItemCreate

    try:
        fields = ItemCreate.model_validate(body).model_dump(exclude_unset=True)
    except ValidationError as error:
        return Made(422, {"detail": str(error)})
    conn = store.connect(cast(FastAPI, client.app).state.db_path)
    try:
        with store.transaction(conn):
            fields = api.with_outcome(conn, fields, actor)
            target = fields.pop("assign", None)
            if fields.get("seat") and (taker := store.get_seat(conn, fields["seat"])):
                fields["epoch"] = taker["epoch"]
            item_id = store.insert_item(conn, fields, actor)
            if target is not None:
                dispatch.assign_in(conn, item_id, target, actor)
        return Made(201, Item.model_validate(store.get_item(conn, item_id)).model_dump(mode="json"))
    except store.Conflict as error:
        return Made(409, {"detail": str(error), "code": error.code})
    except HTTPException as error:
        return Made(error.status_code, {"detail": error.detail})
    finally:
        conn.close()


PROVEN_PR_BASE = 9000
"""Where `prove` numbers the PRs it makes, clear of every PR a test names."""


def prove(conn: sqlite3.Connection, item_id: str, sha: str = "f" * 40, result: str = "pass") -> str:
    """The evidence a seat's DONE needs: the item's PR (its own, else a new one) seen by the Desk at
    `sha`, and a push of `sha` with `result` from the seat holding the item, in the session that took
    it. Written as rows, so the item's version does not move. Returns the PR."""
    from ashigaru.desk import dispatch

    item = store.get_item(conn, item_id) or {}
    number = PROVEN_PR_BASE + conn.execute("SELECT count(*) FROM subjects").fetchone()[0]
    pr = item["pr"] or f"crunchtools/ashigaru#{number}"
    conn.execute("UPDATE items SET pr = ? WHERE id = ?", (pr, item_id))
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, source, seen_at)"
        " VALUES (?, 'crunchtools/ashigaru', 'story', 'open', ?, 'test', 'x')"
        " ON CONFLICT (subject_key) DO UPDATE SET head_sha = excluded.head_sha",
        (pr, sha),
    )
    push = {"seat": item["seat"], "epoch": item["epoch"] or 0, "sha": sha, "result": result, "at": "x"}
    conn.execute(dispatch.RECORD_PUSH, {"item_id": item_id, **push})
    return str(pr)
