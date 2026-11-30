"""The web UI at /ui: each page renders from a seeded Desk, Scott's own sessions never show their
text, and nothing is served without the front secret the WireGuard vhost sets."""

import sqlite3
from collections.abc import Iterator
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest
from conftest import up_seat
from fastapi.testclient import TestClient

from ashigaru.desk import store
from ashigaru.desk.api import create_app

FRONT = "front-secret-for-the-wg-vhost"
SECRETS = ("SECRET-TASK-RH", "SECRET-PROMPT-RH", "SECRET-QUESTION-RH", "SECRET-DONE-RH", "SECRET-REASON-RH")
"""Text only Scott's own session carries: none of it may reach any page."""


@pytest.fixture
def ui(db: Path, conn: sqlite3.Connection) -> Iterator[TestClient]:
    app = create_app(db)
    app.state.ui_front = FRONT
    with TestClient(app) as client:
        client.headers["X-Ashigaru-Front"] = FRONT
        yield client


def put(conn: sqlite3.Connection, **fields: Any) -> str:
    with store.transaction(conn):
        return store.insert_item(conn, fields, "Josui Prime")


@pytest.fixture
def seeded(conn: sqlite3.Connection) -> dict[str, str]:
    """An auto seat at work, Scott's own seat holding Red Hat work and asking him something, a free
    seat, a seat that never checked in, and items at every station."""
    up_seat(
        conn,
        "Exedore 1 - Max",
        lane="exedore-max",
        turn="active",
        context_used=31_000,
        context_window=100_000,
    )
    up_seat(conn, "Exedore 2 - Max", lane="exedore-max")
    up_seat(conn, "Dolza 1 - Vertex", lane="vertex", task=SECRETS[1])
    store.create_identity(conn, "Breetai 1 - Max", "seat")
    ids = {
        "working": put(
            conn,
            task="Retry PyPI timeouts in the audit step",
            seat="Exedore 1 - Max",
            state="working",
            mode="auto",
            repo="crunchtools/python-sdlc",
            size=3,
            done_when="the PR is green",
        ),
        "mine": put(
            conn,
            task=SECRETS[0],
            seat="Dolza 1 - Vertex",
            state="working",
            mode="manual",
            lane="vertex",
            done_when=SECRETS[3],
            next=SECRETS[4],
            repo="redhat/secret-repo",
        ),
        "queued": put(conn, task="Fix the agent's version number", mode="auto"),
        "triage": put(conn, task="Look at a new issue", state="triage", mode="auto"),
        "review": put(conn, task="Stop misreading text as Morse", state="review", mode="auto"),
        "shipped": put(conn, task="Board readable on Android", state="done", mode="auto"),
        "blocked": put(conn, task="File the Jira", state="blocked", mode="manual", blocked_reason=SECRETS[4]),
    }
    with store.transaction(conn):
        store.write_seat(conn, "Dolza 1 - Vertex", {"waiting_on": SECRETS[2], "turn": "idle"})
    return ids


def body(ui: TestClient, path: str) -> str:
    response = ui.get(path)
    assert response.status_code == HTTPStatus.OK, response.text
    assert response.headers["content-type"].startswith("text/html")
    assert response.headers["X-Desk-Updated"]
    return response.text


def test_the_board_shows_needs_you_and_every_station(ui: TestClient, seeded: dict[str, str]) -> None:
    page = body(ui, "/ui")
    for label in ("Needs you", "Intake", "Triage", "Queued", "Working", "Finished", "Shipped today"):
        assert label in page
    shown = (
        "Retry PyPI timeouts in the audit step",
        "Fix the agent&#39;s version number",
        "Stop misreading text as Morse",
        "Board readable on Android",
        "Look at a new issue",
    )
    for found in shown:
        assert found in page
    assert "封" in page, "shipped work carries the seal"
    assert f'href="/ui/items/{seeded["working"]}"' in page
    assert "Exedore 1 · Max" in page
    assert "<button" not in page and "<form" not in page, "phase 1 is read-only"


def test_the_item_page_shows_phase_facts_and_history(ui: TestClient, seeded: dict[str, str]) -> None:
    page = body(ui, f"/ui/items/{seeded['working']}")
    assert "Retry PyPI timeouts in the audit step" in page
    assert "crunchtools/python-sdlc" in page
    assert 'class="step now"' in page and "Working" in page
    assert "the PR is green" in page
    assert "S · 3 points" in page
    assert "History" in page and "Josui Prime: created" in page


def test_an_unknown_item_is_404(ui: TestClient, seeded: dict[str, str]) -> None:
    assert ui.get("/ui/items/a999").status_code == HTTPStatus.NOT_FOUND


def test_the_seats_page_groups_by_host(ui: TestClient, seeded: dict[str, str]) -> None:
    page = body(ui, "/ui/seats")
    for host in ("Exedore", "Dolza", "Breetai"):
        assert f"<h3>{host}" in page
    assert "31%" in page, "context use"
    assert "Waiting for work" in page and "Never checked in" in page
    assert "manual" in page and "Manual session" in page


@pytest.mark.parametrize("page", ["board", "seats", "item"])
def test_a_fragment_is_the_live_part_alone(ui: TestClient, seeded: dict[str, str], page: str) -> None:
    found = body(ui, f"/ui/fragment/{page}" + (f"?id={seeded['working']}" if page == "item" else ""))
    assert "<html" not in found and "<header" not in found
    assert found.strip()


def test_an_unknown_fragment_is_404(ui: TestClient, seeded: dict[str, str]) -> None:
    assert ui.get("/ui/fragment/outcomes").status_code == HTTPStatus.NOT_FOUND


def test_scotts_own_session_never_shows_its_text(ui: TestClient, seeded: dict[str, str]) -> None:
    """A manual seat shows "Manual session": never its task, prompt, question, done-when or blocker,
    on any page or fragment, nor the item it holds, nor its history."""
    paths = [
        "/ui", "/ui/seats", f"/ui/items/{seeded['mine']}", f"/ui/items/{seeded['blocked']}",
        "/ui/fragment/board", "/ui/fragment/seats", f"/ui/fragment/item?id={seeded['mine']}",
    ]  # fmt: skip
    for path in paths:
        page = body(ui, path)
        for secret in SECRETS:
            assert secret not in page, f"{secret} leaked on {path}"
        assert "redhat/secret-repo" not in page, f"the private item's repo leaked on {path}"
    assert "Manual session" in body(ui, f"/ui/items/{seeded['mine']}")


def test_the_static_files_are_served(ui: TestClient) -> None:
    css, js = ui.get("/ui/static/desk.css"), ui.get("/ui/static/desk.js")
    assert "--ai:" in css.text and css.headers["content-type"].startswith("text/css")
    assert "fragment" in js.text and js.headers["content-type"].startswith("text/javascript")


@pytest.mark.parametrize("header", [None, "", "wrong-secret", FRONT + "x", FRONT[:-1]])
def test_without_the_front_secret_every_ui_path_is_404(
    ui: TestClient, seeded: dict[str, str], header: str | None
) -> None:
    """A vhost that does not set the secret sees /ui as a path that does not exist, CSS and JS too."""
    if header is None:
        del ui.headers["X-Ashigaru-Front"]
    else:
        ui.headers["X-Ashigaru-Front"] = header
    for path in (
        "/ui", "/ui/seats", f"/ui/items/{seeded['working']}", "/ui/fragment/board",
        "/ui/static/desk.css", "/ui/static/desk.js",
    ):  # fmt: skip
        response = ui.get(path)
        assert response.status_code == HTTPStatus.NOT_FOUND, path
        assert response.json() == {"detail": "Not Found"}, "the same 404 as an unknown path"


def test_without_a_front_secret_set_the_ui_is_off(client: TestClient) -> None:
    assert client.get("/ui", headers={"X-Ashigaru-Front": ""}).status_code == HTTPStatus.NOT_FOUND
    assert client.get("/ui", headers={"X-Ashigaru-Front": FRONT}).status_code == HTTPStatus.NOT_FOUND


def test_only_the_uis_own_static_files_are_served(ui: TestClient) -> None:
    assert ui.get("/ui/static/__init__.py").status_code == HTTPStatus.NOT_FOUND
    assert ui.get("/ui/static/..%2F__init__.py").status_code == HTTPStatus.NOT_FOUND


def test_the_ui_leaves_the_api_keys_alone(ui: TestClient) -> None:
    """The front secret opens /ui only: /v1 still wants its API key."""
    assert ui.get("/v1/status").status_code == HTTPStatus.UNAUTHORIZED


@pytest.mark.parametrize(
    ("burn", "size", "width", "tone"),
    [(None, 3, None, None), (1.5, 3, 25, ""), (3.0, 3, 50, ""), (4.5, 3, 75, "warn"), (9.0, 3, 100, "bad")],
)
def test_the_meter_is_full_at_twice_the_estimate(
    burn: float | None, size: int, width: int | None, tone: str | None
) -> None:
    from ashigaru.desk import ui as pages

    found = pages._meter({"burn": burn, "size": size})
    assert (found and found["width"], found and found["tone"]) == (width, tone)


def test_a_private_item_no_seat_holds_reads_as_yours(ui: TestClient, seeded: dict[str, str]) -> None:
    assert "Manual item" in body(ui, "/ui")


def test_manual_sessions_are_not_reminders_on_the_board(ui: TestClient, seeded: dict[str, str]) -> None:
    """Scott works his manual sessions as he has time: no NEEDS YOU row for a seat's question, but
    the Working station tags his item manual and the Seats page lists his seat."""
    page = body(ui, "/ui")
    assert "A seat asked you a question" not in page
    assert ">manual<" in page.replace(" ", "")
    assert "Manual session" in body(ui, "/ui/seats")
