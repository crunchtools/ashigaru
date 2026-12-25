"""The web UI at /ui: each page renders from a seeded Desk, Red Hat (Vertex) work never shows its
text, and nothing is served without the front secret the WireGuard vhost sets."""

import hashlib
import json
import re
import sqlite3
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from functools import partial
from html import unescape
from http import HTTPStatus
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import up_seat
from fastapi.testclient import TestClient

from ashigaru.cli import __main__ as cli_main
from ashigaru.cli.client import Desk
from ashigaru.desk import auth, dispatch, releases, store
from ashigaru.desk import ui as ui_module
from ashigaru.desk.api import create_app

FRONT = "front-secret-for-the-wg-vhost"
SECRETS = ("SECRET-TASK-RH", "SECRET-PROMPT-RH", "SECRET-QUESTION-RH", "SECRET-DONE-RH", "SECRET-REASON-RH")
"""Text only Scott's Red Hat work carries: none of it may reach any page."""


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
        "blocked": put(
            conn,
            task="File the Jira",
            state="blocked",
            mode="manual",
            lane="vertex",
            blocked_reason=SECRETS[4],
        ),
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
    for label in (
        "Needs you",
        "Intake",
        "Triage",
        "Waiting for a free seat",
        "Working",
        "Finished",
        "Shipped Recently (24 Hours)",
    ):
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


def test_the_board_leads_with_needs_you_then_needs_prime_folded(
    ui: TestClient, seeded: dict[str, str]
) -> None:
    """a2309: only NEEDS YOU and NEEDS PRIME head the board, Scott's waits listed under NEEDS YOU with
    the id, the wait's age and why; NEEDS PRIME is folded. Red Hat work shows its label, never its task."""
    page = body(ui, "/ui")
    assert "Waiting on" not in page
    assert page.index("Needs you") < page.index("Intake")
    needs = page.split("Needs you", 1)[1].split("Intake", 1)[0]
    assert f'href="/ui/items/{seeded["blocked"]}"' in needs
    assert "Manual item" in needs and "File the Jira" not in needs
    assert any(unit in needs for unit in ("now", " min", " h", " d"))
    for secret in SECRETS:
        assert secret not in needs


def test_needs_prime_is_folded_and_its_heading_matches_needs_you(
    ui: TestClient, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """a2309: NEEDS PRIME is a closed <details> whose heading is the same h2 as NEEDS YOU; a wait on a
    seat or a machine is the Working column's, and an id NEEDS YOU already lists is not repeated."""
    waits_on = {"prime": "Rebase the audit", "seat": "Seat at work", "machine": "Checks running"}
    waiting = [
        {
            "owner": owner,
            "items": [
                {
                    "id": f"a9{n}",
                    "task": task,
                    "state": "working",
                    "seat": None,
                    "mode": "auto",
                    "waiting_since": "2026-01-01T00:00:00Z",
                    "waiting_why": "why",
                }
            ],
        }
        for n, (owner, task) in enumerate(waits_on.items())
    ]
    real = dispatch.status
    monkeypatch.setattr(dispatch, "status", lambda *a, **k: {**real(*a, **k), "waiting": waiting})
    page = body(ui, "/ui")
    assert '<details class="attn prime">' in page and '<details class="attn prime" open' not in page
    assert '<summary class="attn-head"><h2>Needs Prime</h2>' in page and "Prime has to act" in page
    assert '<div class="attn-head"><h2>Needs you</h2>' in page
    folded = page.split("Needs Prime", 1)[1].split("</details>", 1)[0]
    assert "Rebase the audit" in folded
    assert "Seat at work" not in page and "Checks running" not in page


def test_a_wait_needs_you_already_lists_is_not_repeated() -> None:
    def wait(ident: str, state: str | None = "working") -> dict[str, Any]:
        return {"id": ident, "task": ident, "state": state, "seat": None, "mode": "auto"}

    groups: list[Mapping[str, Any]] = [
        {"owner": "scott", "items": [wait("a1"), wait("a2")]},
        {"owner": "seat", "items": [wait("a3"), wait("o/r#4", None)]},
    ]
    found = ui_module._waiting(groups, set(), {"a1"}, set())
    assert [row["id"] for row in found["scott"]] == ["a2"]
    assert [row["id"] for row in found["prime"]] == ["o/r#4"]


def test_a_stranded_pr_waits_on_prime_and_links_to_the_forge(
    ui: TestClient, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An open PR with no item left has no state, seat or mode: it lists under NEEDS PRIME, whoever the
    wait names, linked to the PR."""
    stranded = {
        "id": "crunchtools/ashigaru#12",
        "task": "Wire the audit",
        "state": None,
        "seat": None,
        "mode": None,
        "pr": "crunchtools/ashigaru#12",
        "waiting_on": "seat",
        "waiting_since": "2026-01-01T00:00:00Z",
        "waiting_why": "open PR, its items closed (a1): merge or close it",
    }
    real = dispatch.status
    waiting = [{"owner": "seat", "items": [stranded]}]
    monkeypatch.setattr(dispatch, "status", lambda *a, **k: {**real(*a, **k), "waiting": waiting})
    page = body(ui, "/ui")
    folded = page.split("Needs Prime", 1)[1].split("</details>", 1)[0]
    assert "1 waiting" in folded
    assert 'href="https://github.com/crunchtools/ashigaru/pull/12"' in folded
    assert "Wire the audit" in folded and "merge or close it" not in page, "why it waits is behind the click"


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


def test_a_seat_between_turns_is_waiting_and_a_long_task_stays_in_its_card(
    ui: TestClient, conn: sqlite3.Connection
) -> None:
    """A seat holding working auto work between turns reads "waiting", not "paused"; a task with no
    break in it (a test name) wraps inside its card instead of spilling into the next seat."""
    word = "test_an_openssh_key_of_another_type_matches_by_its_private_half[ecdsa]"
    up_seat(conn, "Exedore 3 - Max", lane="exedore-max", turn="idle")
    put(conn, task=word, seat="Exedore 3 - Max", state="working", mode="auto", repo="crunchtools/trentina")
    page = body(ui, "/ui/seats")
    card = re.search(r'<span class="who">Exedore 3 · Max</span>(.*?)<div class="meta">', page, re.S)
    assert card, page
    assert '<span class="pill warn">waiting</span>' in card.group(1) and word[:40] in card.group(1)
    assert ">paused<" not in page
    css = ui.get("/ui/static/desk.css").text
    rules = dict(re.findall(r"^(\.seats?[^{]*?)\s*\{([^}]*)\}", css, re.M))
    assert "overflow-wrap: anywhere" in rules[".seat .task"]
    assert "min-width: 0" in rules[".seat"] and "minmax(0, 1fr)" in rules[".seat"]
    assert "flex: none" in rules[".seat .nm .pill"]


@pytest.mark.parametrize("page", ["board", "seats", "item"])
def test_a_fragment_is_the_live_part_alone(ui: TestClient, seeded: dict[str, str], page: str) -> None:
    found = body(ui, f"/ui/fragment/{page}" + (f"?id={seeded['working']}" if page == "item" else ""))
    assert "<html" not in found and "<header" not in found
    assert found.strip()


def test_an_unknown_fragment_is_404(ui: TestClient, seeded: dict[str, str]) -> None:
    assert ui.get("/ui/fragment/outcomes").status_code == HTTPStatus.NOT_FOUND


def test_scotts_own_session_never_shows_its_text(ui: TestClient, seeded: dict[str, str]) -> None:
    """A Vertex seat shows "Manual session": never its task, prompt, question, done-when or blocker,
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
        "/ui/static/desk.css", "/ui/static/desk.js", "/ui/static/sw.js", "/ui/static/manifest.webmanifest",
        "/ui/static/icon-192.png", "/ui/static/offline.html",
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
    """Scott works his manual sessions as he has time: no NEEDS YOU row for a seat's question, and
    the Seats page lists his seat."""
    page = body(ui, "/ui")
    assert "A seat asked you a question" not in page
    assert "Manual session" in body(ui, "/ui/seats")


def test_scotts_sessions_are_working_cards_and_no_strip(ui: TestClient, conn: sqlite3.Connection) -> None:
    """Scott's own sessions are Working cards like the fleet's work, every open item in exactly one
    station (spec 002, rule 2); the Your sessions strip stays gone (a2317)."""
    up_seat(conn, HOLDER, lane=WORKING_LANE, turn="active")
    up_seat(conn, "Exedore 2 - Max", lane=WORKING_LANE)
    mine = put(conn, task="Tidy my dotfiles", state="working", mode="manual", lane=WORKING_LANE, seat=HOLDER)
    fleet = put(conn, task="Retry PyPI timeouts", state="working", mode="auto", seat="Exedore 2 - Max")
    page = body(ui, "/ui")
    assert 'class="sessions"' not in page and "Your sessions" not in page
    working = page.split('class="pipe"', 1)[1].split("Finished", 1)[0]
    assert f'href="/ui/items/{mine}"' in working and f'href="/ui/items/{fleet}"' in working


def needs_you(page: str) -> str:
    """The board's Needs you block alone."""
    block = page.split("<h2>Needs you</h2>", 1)[1]
    return block.split('class="attn prime"', 1)[0].split('class="pipe"', 1)[0]


def test_a_manual_item_blocked_on_scott_needs_him(ui: TestClient, conn: sqlite3.Connection) -> None:
    """A manual item blocked on Scott is under Needs you, held by his seat or by none, an RT ticket
    assigned whole (an outcome, which no wait lists) too: its row carries the ask, beside its card
    (a2565)."""
    up_seat(conn, HOLDER, lane=WORKING_LANE)
    seated = put(
        conn, kind="outcome", task="Publish the host config", state="blocked", mode="manual",
        lane=WORKING_LANE, seat=HOLDER, blocked_on="scott", blocked_reason="Waits for Scott to sign off",
    )  # fmt: skip
    loose = put(conn, task="Book the venue", state="blocked", mode="manual", blocked_reason="Pick a date")
    shown = needs_you(body(ui, "/ui"))
    assert f'href="/ui/items/{seated}"' in shown and f'href="/ui/items/{loose}"' in shown


def test_prime_blocking_its_own_item_on_scott_from_the_cli_puts_it_under_needs_you(
    ui: TestClient,
    conn: sqlite3.Connection,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`ashigaru update aN --state blocked --blocked-on scott`, run by Prime on auto work a seat holds,
    reaches the Desk and makes the item Scott's: in status's needs_you, which the CLI prints as WAITING
    ON SCOTT, and under Needs you on the board, where a block naming nobody would wait on Prime (a2573)."""
    store.create_identity(conn, "Josui Prime", "admin")
    _, token = auth.mint(conn, "Josui Prime")
    up_seat(conn, HOLDER, lane=WORKING_LANE)
    work = put(
        conn, task="Rotate the gateway key", state="working", mode="auto", lane=WORKING_LANE, seat=HOLDER
    )

    def forward(request: httpx.Request) -> httpx.Response:
        answer = ui.request(request.method, request.url.path, params=request.url.params,
                            content=request.content, headers=dict(request.headers))  # fmt: skip
        return httpx.Response(answer.status_code, headers=answer.headers, content=answer.content)

    monkeypatch.setenv("HOME", str(tmp_path))
    for name in ("ASHIGARU_API_KEY_FILE", "ASHIGARU_SEAT", "XDG_STATE_HOME", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ASHIGARU_URL", "http://127.0.0.1")
    monkeypatch.setenv("ASHIGARU_API_KEY", token)
    monkeypatch.setattr(cli_main, "Desk", partial(Desk, transport=httpx.MockTransport(forward)))

    reason = "Needs Scott to approve the key rotation"
    assert (
        cli_main.main(
            ["update", work, "--state", "blocked", "--blocked-on", "scott", "--blocked-reason", reason]
        )
        == 0
    )
    assert (store.get_item(conn, work) or {})["blocked_on"] == "scott"
    capsys.readouterr()
    assert cli_main.main(["status", "--json"]) == 0
    board = json.loads(capsys.readouterr().out)
    assert [row["work"] for row in board["needs_you"]] == [work] and board["prime"] == []
    assert cli_main.main(["status"]) == 0
    scotts = capsys.readouterr().out.split("WAITING ON SCOTT", 1)[1].split("\n\n", 1)[0]
    assert work in scotts and reason in scotts
    assert f'href="/ui/items/{work}"' in needs_you(body(ui, "/ui"))


def test_an_outcome_a_seat_works_has_a_working_card(ui: TestClient, conn: sqlite3.Connection) -> None:
    """An outcome assigned whole, as an RT ticket is, is work under way: the Working station carries
    it, and Finished once it is in review. An unseated outcome a split made a parent is what its
    children serve, not a card (a2565, a2716)."""
    up_seat(conn, SEAT, lane=WORKING_LANE)
    outcome = {"kind": "outcome", "state": "working", "mode": "auto"}
    working = put(conn, **outcome, task="Wake covers Needs Prime", seat=SEAT)
    served = put(conn, **outcome, task="Serve the fleet")
    put(conn, task="Serve one seat", state="queued", mode="auto", parent=served)
    stations = body(ui, "/ui").split('class="pipe"', 1)[1]
    assert f'href="/ui/items/{working}"' in stations.split("Finished", 1)[0]
    assert f'href="/ui/items/{served}"' not in stations
    with store.transaction(conn):
        store.update_item(conn, working, {"state": "review"}, "Josui Prime", "test")
    finished = body(ui, "/ui").split('class="pipe"', 1)[1].split("Finished", 1)[1]
    assert f'href="/ui/items/{working}"' in finished


def test_an_unsplit_outcome_nobody_holds_has_a_card_in_its_stage(
    ui: TestClient, conn: sqlite3.Connection
) -> None:
    """An outcome nobody split, as an RT ticket Prime holds blocked is, sits in its stage like any
    story: every open item in exactly one bucket, not only its NEEDS row (a2716)."""
    held = put(
        conn, kind="outcome", task="Rotate the RT key", state="blocked", mode="auto",
        blocked_reason="Waits on the vault",
    )  # fmt: skip
    assert held in {row["id"] for row in store.check(conn)}
    stations = body(ui, "/ui").split('class="pipe"', 1)[1]
    assert f'href="/ui/items/{held}"' in stations.split("Finished", 1)[0]


def test_scotts_session_offers_only_wont_do(conn: sqlite3.Connection) -> None:
    """A session is his to run: the only button the Desk puts on it is Won't do. Work Prime runs on a
    seat keeps its full set."""
    up_seat(conn, HOLDER, lane=WORKING_LANE)
    mine = {
        "id": "a1", "task": "Tidy my dotfiles", "state": "blocked", "mode": "manual",
        "lane": WORKING_LANE, "seat": HOLDER, "question": "Which shell?",
    }  # fmt: skip
    assert [act["verb"] for act in ui_module.offered(conn, mine, {HOLDER})] == ["wontdo"]
    assert [act["verb"] for act in ui_module.offered(conn, mine, set())] == ["wontdo"]
    auto = {**mine, "mode": "auto"}
    assert "ask" in [act["verb"] for act in ui_module.offered(conn, auto, set())]


# Scott's unblock buttons, behind his sign-in

ORIGIN = {"Origin": "https://desk.test"}
SEAT = "Exedore 2 - Max"
HOLDER = "Exedore 1 - Max"
VERBS = ("approve", "return", "requeue", "reassign", "wontdo", "ask")


class Keys:
    """The keys the sign-in tests present: Scott's own, and one a seat holds."""

    def __init__(self, scott: str, scott_id: str, seat: str) -> None:
        self.scott, self.scott_id, self.seat = scott, scott_id, seat


@pytest.fixture
def keys(conn: sqlite3.Connection) -> Keys:
    store.create_identity(conn, "Scott", "admin")
    scott_id, scott = auth.mint(conn, "Scott")
    store.create_identity(conn, SEAT, "seat")
    _, seat = auth.mint(conn, SEAT)
    return Keys(scott, scott_id, seat)


@pytest.fixture
def https(db: Path, conn: sqlite3.Connection) -> Iterator[TestClient]:
    """The UI over https, so the Secure session cookie round-trips."""
    app = create_app(db)
    app.state.ui_front = FRONT
    with TestClient(app, base_url="https://desk.test") as client:
        client.headers["X-Ashigaru-Front"] = FRONT
        yield client


@pytest.fixture
def signed(https: TestClient, keys: Keys) -> TestClient:
    """A client signed in as Scott through the sign-in form."""
    response = https.post("/ui/signin", data={"key": keys.scott}, headers=ORIGIN, follow_redirects=False)
    assert response.status_code == HTTPStatus.SEE_OTHER
    return https


@pytest.fixture
def desk(conn: sqlite3.Connection) -> dict[str, str]:
    """Two seats in the Exedore lane, and one item for each way Scott can unblock."""
    up_seat(conn, HOLDER, lane="exedore-max", turn="active")
    up_seat(conn, SEAT, lane="exedore-max")
    return {
        "intake": put(
            conn,
            task="Triage o/r#5 (from github; read it at the ref)",
            state="triage",
            mode="manual",
            ref="https://github.com/o/r/issues/5",
            subject_key="o/r#5",
            extra={"trusted": False, "title": "Add a gravel filter"},
        ),
        "large": put(
            conn,
            task="Rework the sweep",
            state="triage",
            mode="auto",
            lane="exedore-max",
            size=8,
            extra={"triage": {"awaiting": "approval", "size": 8}},
        ),
        "blocked": put(
            conn,
            task="Wire the audit",
            state="blocked",
            mode="auto",
            lane="exedore-max",
            seat=HOLDER,
            blocked_reason="stuck",
        ),
        "queued": put(conn, task="Tidy the docs", state="queued", mode="auto", lane="exedore-max"),
    }


def row(conn: sqlite3.Connection, item_id: str) -> dict[str, Any]:
    found = store.get_item(conn, item_id)
    assert found is not None
    return found


def post(client: TestClient, conn: sqlite3.Connection, item_id: str, verb: str, **fields: str) -> Any:
    """Press a button as the page would: the item's current version, a redirect not followed."""
    form = {"version": str(row(conn, item_id)["version"]), **fields}
    return client.post(f"/ui/items/{item_id}/{verb}", data=form, headers=ORIGIN, follow_redirects=False)


def status_line(page: str) -> str:
    found = re.search(r'role="status">(.*?)(?: <a href="[^"]*">Reload</a>)?</p>', page, re.S)
    assert found, "the page has no status line"
    return unescape(found.group(1))


def lands(client: TestClient, response: Any, said: str) -> None:
    """The action redirected, and the page it landed on says `said` in its status line."""
    assert response.status_code == HTTPStatus.SEE_OTHER, response.text
    page = client.get(response.headers["location"])
    assert page.status_code == HTTPStatus.OK
    assert status_line(page.text) == said


def test_approving_a_held_intake_trusts_it_and_hands_it_to_prime(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    found = post(signed, conn, desk["intake"], "approve", lane="exedore-max")
    after = row(conn, desk["intake"])
    assert after["extra"]["trusted"] is True
    assert (after["lane"], after["mode"], after["state"]) == ("exedore-max", "auto", "triage")
    lands(signed, found, "Approved for Exedore. Prime sizes it at triage.")


def test_approving_a_large_item_queues_it(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    found = post(signed, conn, desk["large"], "approve", lane="exedore-max")
    assert row(conn, desk["large"])["state"] == "queued"
    lands(signed, found, "Approved. It goes to the next free Exedore seat.")


def test_sending_an_item_back_keeps_it_in_triage_with_the_note(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    found = post(signed, conn, desk["large"], "return", note="Split it in two")
    after = row(conn, desk["large"])
    assert after["state"] == "triage" and after["note"] == "Split it in two"
    assert "awaiting" not in after["extra"]["triage"]
    assert after["extra"]["triage"]["returned_by"] == "Scott"
    lands(signed, found, "Sent back to triage. Prime reads your note on its next round.")


def test_requeueing_a_blocked_item_frees_its_seat(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    found = post(signed, conn, desk["blocked"], "requeue")
    after = row(conn, desk["blocked"])
    assert after["state"] == "queued" and after["seat"] is None
    lands(signed, found, "Requeued. It goes to the next free Exedore seat.")


def test_reassigning_a_queued_item_gives_it_to_that_seat(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    found = post(signed, conn, desk["queued"], "reassign", seat=SEAT)
    assert row(conn, desk["queued"])["seat"] == SEAT
    lands(signed, found, "Reassigned to Exedore 2 · Max.")


def test_reassigning_without_a_seat_is_422_and_changes_nothing(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    before = row(conn, desk["queued"])
    found = post(signed, conn, desk["queued"], "reassign")
    assert found.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Pick a seat first." in found.text
    assert row(conn, desk["queued"]) == before


def test_wont_do_closes_the_item(signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]) -> None:
    found = post(signed, conn, desk["queued"], "wontdo")
    assert row(conn, desk["queued"])["state"] == "wontdo"
    lands(signed, found, "Closed as won't do.")


def test_asking_prime_leaves_a_note_by_scott(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    found = post(signed, conn, desk["blocked"], "ask", note="  Is the   token   rotated? ")
    assert row(conn, desk["blocked"])["note"] == "Is the token rotated?"
    assert store.latest_events(conn, desk["blocked"], 1)[0]["actor"] == "Scott"
    lands(signed, found, "Asked. Prime picks it up on its next round.")


def test_a_note_is_required_for_asking(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    found = post(signed, conn, desk["blocked"], "ask", note="   ")
    assert found.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert "Write a note first." in found.text


def test_an_action_from_the_item_page_returns_to_the_item_page(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    found = post(signed, conn, desk["queued"], "ask", note="Hurry", back="item")
    assert found.headers["location"].startswith(f"/ui/items/{desk['queued']}?said=asked")


@pytest.fixture
def untagged(conn: sqlite3.Connection, desk: dict[str, str]) -> dict[str, str]:
    """Version 1.4.0 of o/r is untagged past its grace, and an item's release lease named it, then ended
    without merging: a release in flight holds its version."""
    first_seen = (datetime.now(UTC) - releases.GRACE - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    item_id = desk["queued"]
    with store.transaction(conn):
        store.set_mark(conn, releases.UNTAGGED, json.dumps({"o/r": {"1.4.0": first_seen}}), "desk")
        lease = releases.start(conn, "o/r", "1.4.0", item_id, "Josui Prime")
        releases.end(conn, lease["id"], "Josui Prime", "closed")
    return {"id": item_id, "repo": "o/r", "version": "1.4.0"}


def test_an_untagged_version_shows_the_release_button_on_its_item_not_the_board(
    signed: TestClient, https: TestClient, untagged: dict[str, str]
) -> None:
    assert "Ask Prime to release" not in body(signed, "/ui"), "Prime's item, not Scott's NEEDS YOU"
    page = body(signed, f"/ui/items/{untagged['id']}")
    assert "Ask Prime to release" in page
    assert f'action="/ui/items/{untagged["id"]}/release"' in page
    assert 'name="repo" value="o/r"' in page and 'name="release" value="1.4.0"' in page


def test_history_times_carry_their_utc_instant_for_the_browser_to_localize(
    signed: TestClient, desk: dict[str, str]
) -> None:
    page = body(signed, f"/ui/items/{desk['queued']}")
    found = re.search(
        r'<time datetime="(\d{4}-\d\d-\d\dT\d\d:\d\d[^"]*)">(\d\d-\d\d \d\d:\d\d UTC)</time>', page
    )
    assert found, "a history line's time names its instant and says UTC until the script localizes it"


def test_the_static_files_carry_their_hash_so_a_deploy_reaches_a_cached_browser(signed: TestClient) -> None:
    files = b"".join(path.read_bytes() for path, _ in ui_module.STATIC.values())
    stamp = hashlib.sha256(files).hexdigest()[:10]
    page = body(signed, "/ui")
    assert f'href="/ui/static/desk.css?v={stamp}"' in page
    assert f'src="/ui/static/desk.js?v={stamp}"' in page
    assert f'data-sw="/ui/static/sw.js?v={stamp}"' in page, "a deploy installs a new service worker"


def test_asking_for_a_release_notes_the_item_that_leased_it(
    signed: TestClient, conn: sqlite3.Connection, untagged: dict[str, str]
) -> None:
    found = post(signed, conn, untagged["id"], "release", repo="o/r", release="1.4.0")
    assert "release o/r 1.4.0" in row(conn, untagged["id"])["note"]
    lands(signed, found, f"Asked. Prime picks up the release on its next round, from {untagged['id']}.")


def test_a_release_that_is_no_longer_untagged_is_409(
    signed: TestClient, conn: sqlite3.Connection, untagged: dict[str, str]
) -> None:
    found = post(signed, conn, untagged["id"], "release", repo="o/r", release="9.9.9")
    assert found.status_code == HTTPStatus.CONFLICT
    assert row(conn, untagged["id"])["note"] is None


@pytest.mark.parametrize("verb", VERBS)
def test_an_action_without_a_session_is_403_and_changes_nothing(
    https: TestClient, keys: Keys, conn: sqlite3.Connection, desk: dict[str, str], verb: str
) -> None:
    before = row(conn, desk["blocked"])
    found = post(https, conn, desk["blocked"], verb, note="x", lane="exedore-max", seat=SEAT)
    assert found.status_code == HTTPStatus.FORBIDDEN
    assert "Sign in" in found.text
    assert row(conn, desk["blocked"]) == before


@pytest.mark.parametrize("verb", VERBS)
@pytest.mark.parametrize(
    "origin", [None, "https://evil.test", "http://desk.test.evil.test", "http://desk.test", "null"]
)
def test_an_action_from_another_origin_is_403(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str], verb: str, origin: str | None
) -> None:
    before = row(conn, desk["blocked"])
    headers = {} if origin is None else {"Origin": origin}
    found = signed.post(
        f"/ui/items/{desk['blocked']}/{verb}",
        data={"version": str(before["version"]), "note": "x", "lane": "exedore-max", "seat": SEAT},
        headers=headers,
    )
    assert found.status_code == HTTPStatus.FORBIDDEN
    assert row(conn, desk["blocked"]) == before


@pytest.mark.parametrize("verb", VERBS)
def test_an_action_without_the_front_header_is_404(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str], verb: str
) -> None:
    before = row(conn, desk["blocked"])
    del signed.headers["X-Ashigaru-Front"]
    found = post(signed, conn, desk["blocked"], verb, note="x")
    assert found.status_code == HTTPStatus.NOT_FOUND
    assert row(conn, desk["blocked"]) == before


def test_sign_in_without_the_front_header_is_404(https: TestClient, keys: Keys) -> None:
    del https.headers["X-Ashigaru-Front"]
    found = https.post("/ui/signin", data={"key": keys.scott}, headers=ORIGIN)
    assert found.status_code == HTTPStatus.NOT_FOUND


def test_sign_in_from_another_origin_is_403(https: TestClient, keys: Keys) -> None:
    found = https.post("/ui/signin", data={"key": keys.scott}, headers={"Origin": "https://evil.test"})
    assert found.status_code == HTTPStatus.FORBIDDEN
    assert "set-cookie" not in found.headers


def test_a_seats_own_key_cannot_sign_in(https: TestClient, keys: Keys) -> None:
    found = https.post("/ui/signin", data={"key": keys.seat}, headers=ORIGIN, follow_redirects=False)
    assert found.status_code == HTTPStatus.FORBIDDEN
    assert "set-cookie" not in found.headers


def test_an_unknown_key_cannot_sign_in(https: TestClient, keys: Keys) -> None:
    found = https.post("/ui/signin", data={"key": "ash_nope_nope"}, headers=ORIGIN, follow_redirects=False)
    assert found.status_code == HTTPStatus.FORBIDDEN
    assert "set-cookie" not in found.headers


def test_scotts_key_signs_in_and_out(https: TestClient, keys: Keys, desk: dict[str, str]) -> None:
    found = https.post("/ui/signin", data={"key": keys.scott}, headers=ORIGIN, follow_redirects=False)
    assert found.status_code == HTTPStatus.SEE_OTHER and found.headers["location"] == "/ui?said=signed-in"
    assert "Signed in on this device." in status_line(https.get("/ui?said=signed-in").text)
    assert "Signed in on this device." in status_line(https.get("/ui/seats?said=signed-in").text)
    out = https.post("/ui/signout", headers=ORIGIN, follow_redirects=False)
    assert out.status_code == HTTPStatus.SEE_OTHER
    assert "Sign in to act" in body(https, f"/ui/items/{desk['blocked']}")


def test_a_revoked_key_ends_its_session(
    signed: TestClient, keys: Keys, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    with store.transaction(conn):
        store.revoke_key(conn, keys.scott_id)
    before = row(conn, desk["blocked"])
    found = post(signed, conn, desk["blocked"], "wontdo")
    assert found.status_code == HTTPStatus.FORBIDDEN
    assert row(conn, desk["blocked"]) == before
    assert "Sign in to act" in body(signed, f"/ui/items/{desk['blocked']}")


def test_an_expired_session_or_a_disabled_identity_cannot_act(
    signed: TestClient, keys: Keys, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    before = row(conn, desk["blocked"])
    conn.execute("UPDATE ui_sessions SET expires_at = '2000-01-01T00:00:00Z'")
    assert post(signed, conn, desk["blocked"], "wontdo").status_code == HTTPStatus.FORBIDDEN
    conn.execute("UPDATE ui_sessions SET expires_at = '2999-01-01T00:00:00Z'")
    with store.transaction(conn):
        store.retire_identity(conn, "Scott")
    assert post(signed, conn, desk["blocked"], "wontdo").status_code == HTTPStatus.FORBIDDEN
    assert row(conn, desk["blocked"]) == before


def test_approving_a_held_pr_ties_the_approval_to_the_head_it_was_held_at(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    held = put(
        conn,
        task="Triage o/r#6 (from github; read it at the ref)",
        state="triage",
        mode="manual",
        subject_key="o/r#6",
        extra={"trusted": False, "title": "Bump a pin", "held_head": "abc123"},
    )
    lands(
        signed,
        post(signed, conn, held, "approve", lane="dolza-max"),
        "Approved for Dolza Max. Prime sizes it at triage.",
    )
    extra = row(conn, held)["extra"]
    assert (extra["approved_head"], extra["approved_by"], extra["approved_lane"]) == (
        "abc123",
        "Scott",
        "dolza-max",
    )


def test_a_form_over_the_limit_is_413_and_changes_nothing(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    before = row(conn, desk["blocked"])
    found = post(signed, conn, desk["blocked"], "ask", note="x" * 20_000)
    assert found.status_code == HTTPStatus.REQUEST_ENTITY_TOO_LARGE
    assert row(conn, desk["blocked"]) == before


def test_a_stale_version_is_409_with_a_reload_and_changes_nothing(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    before = row(conn, desk["blocked"])
    found = signed.post(
        f"/ui/items/{desk['blocked']}/requeue",
        data={"version": str(before["version"] - 1), "back": "item"},
        headers=ORIGIN,
    )
    assert found.status_code == HTTPStatus.CONFLICT
    assert status_line(found.text) == "It changed since you loaded it."
    assert f'<a href="/ui/items/{desk["blocked"]}">Reload</a>' in found.text
    assert row(conn, desk["blocked"]) == before


def test_a_form_without_a_version_is_422(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    found = signed.post(f"/ui/items/{desk['blocked']}/requeue", data={}, headers=ORIGIN)
    assert found.status_code == HTTPStatus.UNPROCESSABLE_ENTITY
    assert row(conn, desk["blocked"])["state"] == "blocked"


def test_an_unknown_verb_or_item_is_404(signed: TestClient, desk: dict[str, str]) -> None:
    unknown_verb = signed.post(f"/ui/items/{desk['blocked']}/delete", data={}, headers=ORIGIN)
    assert unknown_verb.status_code == HTTPStatus.NOT_FOUND
    assert signed.post("/ui/items/a999/ask", data={}, headers=ORIGIN).status_code == HTTPStatus.NOT_FOUND


def test_a_held_intake_shows_its_title_in_needs_you_and_its_source_on_its_page(
    ui: TestClient, desk: dict[str, str]
) -> None:
    page = body(ui, "/ui")
    needs = page.split("Needs you", 1)[1].split("Intake", 1)[0]
    assert "Add a gravel filter" in needs and f'href="/ui/items/{desk["intake"]}"' in needs
    assert "https://github.com/o/r/issues/5" not in needs
    assert 'href="https://github.com/o/r/issues/5"' in body(ui, f"/ui/items/{desk['intake']}")
    assert "Manual item" not in page


def test_unsigned_pages_offer_sign_in_and_no_forms(ui: TestClient, desk: dict[str, str]) -> None:
    assert "<form" not in body(ui, "/ui")
    page = body(ui, f"/ui/items/{desk['blocked']}")
    assert "Sign in to act" in page
    assert "<form" not in page


def test_signed_pages_carry_the_forms(signed: TestClient, desk: dict[str, str]) -> None:
    """a2718: the board's cards carry no forms; what answers a NEEDS row is on the page its card opens."""
    board = body(signed, "/ui")
    assert "Sign in to act" not in board and 'action="/ui/items/' not in board
    assert f'action="/ui/items/{desk["intake"]}/approve"' in body(signed, f"/ui/items/{desk['intake']}")
    assert f'action="/ui/items/{desk["large"]}/return"' in body(signed, f"/ui/items/{desk['large']}")
    assert f'action="/ui/items/{desk["blocked"]}/requeue"' in body(signed, f"/ui/items/{desk['blocked']}")
    item_page = body(signed, f"/ui/items/{desk['queued']}")
    assert f'action="/ui/items/{desk["queued"]}/reassign"' in item_page
    assert f'action="/ui/items/{desk["queued"]}/wontdo"' in item_page


def test_the_session_cookie_is_locked_down_and_stored_only_as_a_hash(
    https: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    found = https.post("/ui/signin", data={"key": keys.scott}, headers=ORIGIN, follow_redirects=False)
    cookie = found.headers["set-cookie"]
    flags = {part.strip().lower() for part in cookie.split(";")}
    assert {"httponly", "secure", "samesite=strict", "path=/"} <= flags
    name, value = cookie.split(";")[0].split("=", 1)
    assert name == "__Host-desk-session" and "domain" not in cookie.lower()
    stored = [tuple(r) for r in conn.execute("SELECT * FROM ui_sessions")]
    assert len(stored) == 1
    assert value not in "".join(str(cell) for cell in stored[0])
    assert stored[0][0] == auth.digest(value)
    assert keys.scott not in "".join(str(cell) for cell in stored[0])


# The health light and the Now line

WORKING_LANE = "exedore-max"


def ago(**delta: int) -> str:
    return (datetime.now(UTC) - timedelta(**delta)).strftime("%Y-%m-%dT%H:%M:%SZ")


def quiet_for(conn: sqlite3.Connection, item_id: str, seat: str, **delta: int) -> None:
    """Age everything the seat said on the item, so its last sign of life is `delta` ago."""
    when = ago(**delta)
    conn.execute("UPDATE items SET assigned_at = ? WHERE id = ?", (when, item_id))
    conn.execute("UPDATE events SET at = ? WHERE item_id = ?", (when, item_id))
    conn.execute(
        "UPDATE seats SET turn = 'idle', turn_started_at = ?, turn_ended_at = ?, said_at = ? WHERE name = ?",
        (when, when, when, seat),
    )


def reported(conn: sqlite3.Connection, item_id: str, note: str) -> None:
    with store.transaction(conn):
        store.update_item(conn, item_id, {"state": "working", "note": note}, HOLDER)


def test_a_working_card_shows_its_light_and_its_page_the_now_line(
    ui: TestClient, conn: sqlite3.Connection
) -> None:
    up_seat(conn, HOLDER, lane=WORKING_LANE)
    work = put(conn, task="Wire the audit", state="working", mode="auto", lane=WORKING_LANE, seat=HOLDER)
    reported(conn, work, "Wiring the audit step. More to come.")
    quiet_for(conn, work, HOLDER, minutes=45)
    board = body(ui, "/ui")
    assert 'class="light warn"' in board and "stalled" in board
    assert "Now:" not in board, "a2718: the Now line is behind the click"
    page = body(ui, f"/ui/items/{work}")
    assert '<div class="now">Now: Wiring the audit step. · 45 min</div>' in page


def test_a_private_item_shows_no_now_text_on_the_card_or_the_page(
    ui: TestClient, conn: sqlite3.Connection
) -> None:
    up_seat(conn, "Dolza 1 - Vertex", lane="vertex")
    up_seat(conn, "Dolza 2 - Vertex", lane="vertex")
    manual = put(conn, task="Mine", state="working", mode="manual", lane="vertex", seat="Dolza 2 - Vertex")
    red_hat = put(conn, task="Theirs", state="working", mode="auto", lane="vertex", seat="Dolza 1 - Vertex")
    for work, seat in ((manual, "Dolza 2 - Vertex"), (red_hat, "Dolza 1 - Vertex")):
        with store.transaction(conn):
            store.update_item(conn, work, {"state": "working", "note": "SECRET-NOW-RH"}, seat)
    for path in ("/ui", f"/ui/items/{manual}", f"/ui/items/{red_hat}"):
        page = body(ui, path)
        assert "SECRET-NOW-RH" not in page and "Now:" not in page
    assert 'class="light' in body(ui, "/ui")


def test_the_item_page_shows_the_light_and_now_line(ui: TestClient, conn: sqlite3.Connection) -> None:
    up_seat(conn, HOLDER, lane=WORKING_LANE)
    work = put(conn, task="Wire the audit", state="working", mode="auto", lane=WORKING_LANE, seat=HOLDER)
    reported(conn, work, "Wiring the audit step")
    quiet_for(conn, work, HOLDER, minutes=5)
    page = body(ui, f"/ui/items/{work}")
    assert 'class="light ok"' in page and "moving" in page
    assert "Now: Wiring the audit step · 5 min" in page
    assert "Now:" in body(ui, f"/ui/fragment/item?id={work}")


def test_a_stuck_item_asks_for_a_requeue_an_ask_or_a_close(
    signed: TestClient, conn: sqlite3.Connection
) -> None:
    up_seat(conn, HOLDER, lane=WORKING_LANE)
    work = put(conn, task="Wire the audit", state="working", mode="auto", lane=WORKING_LANE, seat=HOLDER)
    quiet_for(conn, work, HOLDER, hours=3)
    page = body(signed, "/ui")
    needs = page.split("Needs you", 1)[1].split("Intake", 1)[0]
    assert "A seat is stuck" in needs and 'class="light bad"' in page
    assert f'href="/ui/items/{work}"' in needs
    item_page = body(signed, f"/ui/items/{work}")
    for verb in ("requeue", "ask", "wontdo"):
        assert f'action="/ui/items/{work}/{verb}"' in item_page


def test_a_row_prime_acts_on_sits_under_needs_prime_with_an_ask(
    signed: TestClient, conn: sqlite3.Connection
) -> None:
    up_seat(conn, HOLDER, lane=WORKING_LANE)
    work = put(
        conn,
        task="Wire the audit",
        state="blocked",
        mode="auto",
        lane=WORKING_LANE,
        seat=HOLDER,
        blocked_reason="needs a rebase",
        blocked_on="prime",
    )
    page = body(signed, "/ui")
    needs, handled = page.split("Needs you", 1)[1].split("Needs Prime", 1)
    assert f'/ui/items/{work}"' not in needs
    handled = handled.split('class="pipe"', 1)[0]
    assert f'href="/ui/items/{work}"' in handled
    assert f'action="/ui/items/{work}/' not in handled
    assert f'action="/ui/items/{work}/ask"' in body(signed, f"/ui/items/{work}")


def test_a_row_prime_left_for_a_day_returns_to_needs_you_marked(
    signed: TestClient, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(dispatch, "ESCALATE_AFTER", timedelta(0))
    up_seat(conn, HOLDER, lane=WORKING_LANE)
    work = put(
        conn,
        task="Wire the audit",
        state="blocked",
        mode="auto",
        lane=WORKING_LANE,
        seat=HOLDER,
        blocked_reason="needs a rebase",
        blocked_on="prime",
    )
    page = body(signed, "/ui")
    assert "Needs Prime" not in page
    needs = page.split("Needs you", 1)[1].split("Intake", 1)[0]
    assert f'href="/ui/items/{work}"' in needs
    assert "Prime hasn&#39;t acted" in needs


# About, Where it is, and the quieter history

PR = "crunchtools/ashigaru#42"
HEAD = "a" * 40
ABOUT = "Scott can read what a piece of work is for without asking anyone. It saves a round trip to Prime."


def where(page: str) -> str:
    """The Where it is paragraph's text, tags stripped."""
    found = re.search(r'<div class="where">.*?<p>(.*?)</p>', page, re.S)
    assert found, "the page has a Where it is paragraph"
    return unescape(re.sub(r"<[^>]+>", "", found[1]))


def with_pr(conn: sqlite3.Connection, item_id: str, state: str = "open", *, draft: bool = False) -> None:
    conn.execute("UPDATE items SET pr = ? WHERE id = ?", (PR, item_id))
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, draft, source, seen_at)"
        " VALUES (?, 'crunchtools/ashigaru', 'story', ?, ?, ?, 'test', 'x')",
        (PR, state, HEAD, int(draft)),
    )


def check(conn: sqlite3.Connection, name: str, verdict: str) -> None:
    with store.transaction(conn):
        store.write_check(
            conn,
            {
                "repo": "crunchtools/ashigaru",
                "sha": HEAD,
                "key": f"workflow:{name}",
                "name": name,
                "verdict": verdict,
                "run": "1",
                "url": None,
                "source": "github",
                "updated_at": ago(minutes=1),
            },
        )


@pytest.fixture
def working(conn: sqlite3.Connection) -> str:
    up_seat(conn, HOLDER, lane=WORKING_LANE)
    return put(conn, task="Wire the audit", state="working", mode="auto", lane=WORKING_LANE, seat=HOLDER)


def test_the_item_page_says_what_the_work_is_above_the_facts(
    ui: TestClient, conn: sqlite3.Connection
) -> None:
    work = put(conn, task="Wire the audit", mode="auto", summary=ABOUT, done_when="the PR is green")
    page = body(ui, f"/ui/items/{work}")
    assert "About" in page and "Scott can read what a piece of work is for" in page
    assert page.index("Scott can read what") < page.index('<dl class="facts">')
    assert "About" not in body(ui, f"/ui/items/{put(conn, task='No summary yet', mode='auto')}")


@pytest.mark.parametrize(
    ("fields", "said"),
    [
        ({"state": "triage"}, "Waiting for triage"),
        ({"state": "queued"}, "Waiting for a seat"),
        ({"state": "review"}, "The seat says it is finished; Prime is checking it · no PR yet"),
        ({"state": "done"}, "Done"),
        ({"state": "wontdo"}, "Closed: won't do"),
    ],
)
def test_where_it_is_starts_with_the_state_in_words(
    ui: TestClient, conn: sqlite3.Connection, fields: dict[str, Any], said: str
) -> None:
    assert where(body(ui, f"/ui/items/{put(conn, task='Some work', mode='auto', **fields)}")) == said


def test_a_queued_item_says_how_many_it_waits_on(ui: TestClient, conn: sqlite3.Connection) -> None:
    first, second = put(conn, task="One", mode="auto"), put(conn, task="Two", mode="auto")
    waits = put(conn, task="Three", mode="auto", after=[first, second])
    assert where(body(ui, f"/ui/items/{waits}")) == "Waiting for a seat, after 2 other items"


def test_working_with_no_pr_says_so_with_the_light_and_its_age(
    ui: TestClient, conn: sqlite3.Connection, working: str
) -> None:
    quiet_for(conn, working, HOLDER, minutes=5)
    assert (
        where(body(ui, f"/ui/items/{working}")) == "A seat is working on it · no PR yet · moving, 5 min ago"
    )


@pytest.mark.parametrize(
    ("pr", "said"),
    [
        (("open", False), "PR open · checks not started"),
        (("open", True), "draft PR open · checks not started"),
        (("merged", False), "PR merged"),
        (("closed", False), "PR closed unmerged"),
    ],
)
def test_where_it_is_names_the_pr_state(
    ui: TestClient, conn: sqlite3.Connection, working: str, pr: tuple[str, bool], said: str
) -> None:
    state, draft = pr
    with_pr(conn, working, state, draft=draft)
    assert f"A seat is working on it · {said}" in where(body(ui, f"/ui/items/{working}"))


def test_a_pr_the_desk_has_not_seen_says_so(ui: TestClient, conn: sqlite3.Connection, working: str) -> None:
    conn.execute("UPDATE items SET pr = ? WHERE id = ?", (PR, working))
    assert "PR named, not yet seen by the Desk" in where(body(ui, f"/ui/items/{working}"))


@pytest.mark.parametrize(
    ("checks", "said"),
    [
        ({"CI (push)": "pending", "Gatehouse": "success"}, "checks running (1 of 2 left)"),
        ({"CI (push)": "success", "Gatehouse": "skipped"}, "checks green"),
        ({"CI (push)": "success", "Gatehouse": "failure"}, "checks red: Gatehouse"),
        (
            {"a": "failure", "b": "cancelled", "c": "failure", "d": "failure"},
            "checks red: a, b, c and 1 more",
        ),
    ],
)
def test_where_it_is_reads_the_checks_on_the_head_the_desk_saw(
    ui: TestClient, conn: sqlite3.Connection, working: str, checks: dict[str, str], said: str
) -> None:
    with_pr(conn, working)
    for name, verdict in checks.items():
        check(conn, name, verdict)
    assert f"PR open · {said}" in where(body(ui, f"/ui/items/{working}"))


def test_a_merged_pr_says_nothing_of_its_checks(
    ui: TestClient, conn: sqlite3.Connection, working: str
) -> None:
    with_pr(conn, working, "merged")
    check(conn, "CI (push)", "failure")
    assert "checks" not in where(body(ui, f"/ui/items/{working}"))


def test_where_it_is_says_nothing_of_findings_the_desk_does_not_hold(
    ui: TestClient, conn: sqlite3.Connection, working: str
) -> None:
    """The Desk stores no review findings: it neither counts them nor guesses. A failing reviewer
    check is named with the other checks."""
    with_pr(conn, working)
    check(conn, "Gatehouse", "failure")
    said = where(body(ui, f"/ui/items/{working}"))
    assert "checks red: Gatehouse" in said
    assert "raised" not in said and "answered" not in said and "finding" not in said


def test_where_it_is_names_the_release_in_flight(ui: TestClient, conn: sqlite3.Connection) -> None:
    work = put(conn, task="Ship it", mode="auto", state="review")
    with store.transaction(conn):
        releases.start(conn, "o/r", "1.4.0", work, "Josui Prime")
    assert "release o/r 1.4.0 in flight" in where(body(ui, f"/ui/items/{work}"))


def test_where_it_is_carries_the_seats_last_report(
    ui: TestClient, conn: sqlite3.Connection, working: str
) -> None:
    reported(conn, working, "Answering the reviewer's last two points")
    page = body(ui, f"/ui/items/{working}")
    section = page.split('<div class="where">', 1)[1].split('<div class="steps"', 1)[0]
    assert "Now: Answering the reviewer&#39;s last two points" in section


def test_bookkeeping_is_behind_show_all(ui: TestClient, conn: sqlite3.Connection, working: str) -> None:
    with store.transaction(conn):
        store.update_item(conn, working, {"check_after": ago(minutes=-30)}, "Josui Prime")
        store.update_item(conn, working, {"verified_by": "Josui Prime", "extra": {"k": 1}}, "Josui Prime")
    reported(conn, working, "Wiring the audit step")
    page = body(ui, f"/ui/items/{working}")
    shown, everything = page.split('<details class="all-history">', 1)
    assert "Wiring the audit step" in shown and "Josui Prime: created" in shown
    assert "changed check_after" not in shown and "verified_by" not in shown
    assert "Show all" in everything
    assert "changed check_after" in everything and "changed extra, verified_by" in everything


def test_a_long_history_line_opens_to_its_whole_text(
    ui: TestClient, conn: sqlite3.Connection, working: str
) -> None:
    told = "Wiring the audit step <b>now</b>. " + "Then the retries. " * 20 + "And the very end."
    reported(conn, working, told)
    page = body(ui, f"/ui/items/{working}")
    line = page.split('<details class="whole">', 1)[1].split("</details>", 1)[0]
    clipped, whole = line.split("</summary>", 1)
    assert "…" in clipped and "And the very end." not in clipped
    assert "And the very end.”" in whole, "the whole text, unclipped"
    assert "&lt;b&gt;now&lt;/b&gt;" in whole and "<b>now</b>" not in page, "escaped as the page escapes"


def test_a_short_history_line_has_nothing_to_open(
    ui: TestClient, conn: sqlite3.Connection, working: str
) -> None:
    reported(conn, working, "Wiring the audit step")
    page = body(ui, f"/ui/items/{working}")
    assert "Wiring the audit step" in page and '<details class="whole">' not in page


def test_a_history_with_no_bookkeeping_has_no_show_all(ui: TestClient, conn: sqlite3.Connection) -> None:
    page = body(ui, f"/ui/items/{put(conn, task='Plain', mode='auto')}")
    assert "Josui Prime: created" in page and "Show all" not in page


def test_a_history_of_only_bookkeeping_says_so(ui: TestClient, conn: sqlite3.Connection) -> None:
    work = put(conn, task="Plain", mode="auto")
    with store.transaction(conn):
        store.update_item(conn, work, {"check_after": ago(minutes=-30)}, "Josui Prime")
    conn.execute(
        "DELETE FROM events WHERE item_id = ? AND json_extract(patch, '$.created_at') IS NOT NULL", (work,)
    )
    page = body(ui, f"/ui/items/{work}")
    assert "Only bookkeeping so far." in page and "Show all 1" in page


def test_a_private_item_shows_no_about_and_no_where_it_is(ui: TestClient, conn: sqlite3.Connection) -> None:
    up_seat(conn, "Dolza 1 - Vertex", lane="vertex")
    up_seat(conn, "Dolza 2 - Vertex", lane="vertex")
    manual = put(
        conn, task="Mine", state="working", mode="manual", lane="vertex", seat="Dolza 2 - Vertex",
        summary="SECRET-ABOUT-RH",
    )  # fmt: skip
    red_hat = put(
        conn, task="Theirs", state="working", mode="auto", lane="vertex", seat="Dolza 1 - Vertex",
        summary="SECRET-ABOUT-RH",
    )  # fmt: skip
    for work in (manual, red_hat):
        conn.execute("UPDATE items SET pr = ? WHERE id = ?", (PR, work))
        for path in (f"/ui/items/{work}", f"/ui/fragment/item?id={work}"):
            page = body(ui, path)
            assert "SECRET-ABOUT-RH" not in page and "About" not in page
            assert "Where it is" not in page and "PR open" not in page and "no PR yet" not in page
        assert 'class="light' in body(ui, f"/ui/items/{work}"), "the light carries no text"


def test_scott_answers_a_question_from_the_item_page_and_it_leaves_needs_you(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    store.update_item(conn, desk["queued"], {"question": "Rent the GPU or buy it?"}, "Josui Prime")
    conn.commit()
    board = signed.get("/ui").text
    assert "A question for you" in board and "Josui Prime asks: Rent the GPU or buy it?" in board
    page = signed.get(f"/ui/items/{desk['queued']}").text
    assert 'class="question"' in page and "Josui Prime asked just now" in page
    assert 'action="/ui/items/' + desk["queued"] + '/answer"' in page
    found = post(signed, conn, desk["queued"], "answer", note="Rent it for a month.")
    after = row(conn, desk["queued"])
    assert (after["question"], after["question_by"]) == (None, None)
    assert after["note"] == "Scott answers “Rent the GPU or buy it?”: Rent it for a month."
    lands(signed, found, "Answered. Prime reads it on its next round.")
    assert "A question for you" not in signed.get("/ui").text


def test_answering_with_no_open_question_is_409(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    found = post(signed, conn, desk["queued"], "answer", note="Yes")
    assert found.status_code == HTTPStatus.CONFLICT and "has no open question" in found.text


# Work Prime handed Scott, and a blocked item (a2194)


def test_work_prime_handed_scott_and_his_max_hold_show_their_text_and_a_vertex_hold_does_not(
    ui: TestClient, conn: sqlite3.Connection
) -> None:
    """Only Vertex stays private: Scott's typed prompt on a Max seat is his item's title, on the board
    and on its page; the same prompt on a Vertex seat shows only the private label."""
    up_seat(conn, HOLDER, lane=WORKING_LANE)
    up_seat(conn, "Dolza 1 - Vertex", lane="vertex")
    handed = put(
        conn,
        task="Rotate the deploy key",
        state="blocked",
        mode="manual",
        lane=WORKING_LANE,
        filed_by="josui",
        blocked_reason="needs Scott's key",
        extra={"triage": {"size": 2}},
    )
    hold = put(conn, task="Tidy my dotfiles", state="working", mode="manual", lane=WORKING_LANE, seat=HOLDER)
    red_hat = put(
        conn, task="SECRET-TASK-RH", state="working", mode="manual", lane="vertex", seat="Dolza 1 - Vertex"
    )
    page = body(ui, f"/ui/items/{handed}")
    assert "Rotate the deploy key" in page and "its text stays off this page" not in page
    mine = body(ui, f"/ui/items/{hold}")
    assert "<h2>Tidy my dotfiles</h2>" in mine, "his prompt is the title"
    assert "its text stays off this page" not in mine and "Manual session" not in mine
    assert "Tidy my dotfiles" in body(ui, "/ui/seats")
    vertex = body(ui, f"/ui/items/{red_hat}")
    assert "SECRET-TASK-RH" not in vertex and "its text stays off this page" in vertex
    assert "Manual session" in vertex and "SECRET-TASK-RH" not in body(ui, "/ui")


def test_a_manual_item_has_no_meter_on_its_page(conn: sqlite3.Connection) -> None:
    """Scott's own work has no envelope, so no meter; auto work past twice its estimate says the stop
    rule returns it to triage."""
    row = {"burn": 22.0, "size": 5, "mode": "manual"}
    manual, auto = ui_module._big_meter(conn, row), ui_module._big_meter(conn, {**row, "mode": "auto"})
    assert manual is None
    assert auto and "returns it to triage" in auto["detail"]


TRIAGED = {"triage": {"size": "M"}}


@pytest.mark.parametrize(
    ("fields", "title"),
    [
        ({"extra": TRIAGED}, "Rotate the deploy key"),
        ({"filed_by": "Josui Prime"}, "Rotate the deploy key"),
        ({}, "Rotate the deploy key"),
        ({"extra": TRIAGED, "lane": "vertex"}, "Manual session"),
    ],
)
def test_a_handed_over_manual_card_keeps_its_task_and_has_no_meter(
    conn: sqlite3.Connection, fields: dict[str, Any], title: str
) -> None:
    """Prime's item handed to Scott on his seat and his own typed prompt read the task, as an auto card
    does; Red Hat work stays private. No manual card carries a burn meter: he has no envelope."""
    row = {
        "id": "a1", "task": "Rotate the deploy key", "state": "working", "mode": "manual",
        "seat": HOLDER, "size": 5, "burn": 22.0, **fields,
    }  # fmt: skip
    card = ui_module._card(row, owned={HOLDER}, sealed=False, roster={}, conn=conn)
    assert card["title"] == title
    assert card["meter"] is None and card["pill"]["text"] == "manual"
    if fields.get("lane"):
        return
    auto = ui_module._card({**row, "mode": "auto"}, owned=set(), sealed=False, roster={}, conn=conn)
    assert auto["meter"] and auto["title"] == "Rotate the deploy key"


def test_the_board_titles_a_handed_over_manual_card_with_its_task(
    ui: TestClient, conn: sqlite3.Connection
) -> None:
    up_seat(conn, HOLDER, lane=WORKING_LANE)
    handed = put(
        conn, task="Rotate the deploy key", seat=HOLDER, state="working", mode="manual", size=5, extra=TRIAGED
    )
    for path in ("/ui/seats", f"/ui/items/{handed}"):
        page = body(ui, path)
        assert "Rotate the deploy key" in page and "Manual session" not in page, path
        assert 'class="meter' not in page, path


@pytest.mark.parametrize(
    ("fields", "who"),
    [
        ({"mode": "manual"}, "Scott"),
        ({"mode": "auto", "blocked_on": "prime", "seat": HOLDER}, "Prime"),
        ({"mode": "auto", "blocked_on": "seat", "seat": HOLDER}, "Exedore 1 · Max"),
    ],
)
def test_a_blocked_item_reads_blocked_and_on_whom_never_working(
    ui: TestClient, conn: sqlite3.Connection, fields: dict[str, Any], who: str
) -> None:
    up_seat(conn, HOLDER, lane=WORKING_LANE)
    work = put(
        conn,
        task="Wire the audit",
        state="blocked",
        lane=WORKING_LANE,
        filed_by="josui",
        blocked_reason="needs a key",
        **fields,
    )
    steps = body(ui, f"/ui/items/{work}").split('<div class="steps"', 1)[1].split("</div>\n  </div>", 1)[0]
    assert f'class="step blocked"><b></b>Blocked on {who}<' in steps and "Working" not in steps
    pipe = body(ui, "/ui").split('class="pipe"', 1)[1]
    card = pipe.split(f'href="/ui/items/{work}"', 1)[1].split("</a>", 1)[0]
    assert f"Blocked on {who}" in card and ">blocked" in card


# A seat's page: /cc and /clear typed into its pane, and the pane shown while the page is open


def seat_url(name: str) -> str:
    return "/ui/seats/" + name.replace(" ", "%20")


def press(client: TestClient, name: str, verb: str, **fields: str) -> Any:
    return client.post(f"{seat_url(name)}/{verb}", data=fields, headers=ORIGIN, follow_redirects=False)


def pending(conn: sqlite3.Connection, name: str) -> list[tuple[str, str | None, str]]:
    rows = conn.execute("SELECT line, item, by FROM pane_actions WHERE seat = ? ORDER BY id", (name,))
    return [tuple(found) for found in rows]


def test_every_seat_on_the_seats_page_opens_its_page(ui: TestClient, seeded: dict[str, str]) -> None:
    seats = body(ui, "/ui/seats")
    for name in ("Exedore 1 - Max", "Exedore 2 - Max", "Dolza 1 - Vertex", "Breetai 1 - Max"):
        assert f'href="{seat_url(name)}"' in seats
    page = body(ui, seat_url("Exedore 1 - Max"))
    assert "Exedore 1 · Max" in page and f'href="/ui/items/{seeded["working"]}"' in page
    assert ui.get(seat_url("Nobody 9 - Max")).status_code == HTTPStatus.NOT_FOUND


def test_a_seat_page_signed_out_offers_sign_in_not_buttons(ui: TestClient, seeded: dict[str, str]) -> None:
    page = body(ui, seat_url("Exedore 2 - Max"))
    assert "Sign in to act" in page and "/ui/seats/Exedore%202%20-%20Max/clear" not in page


def test_cc_on_a_seat_holding_auto_work_sends_cc_seat(
    signed: TestClient, conn: sqlite3.Connection, desk: dict[str, str]
) -> None:
    """/cc on a seat Prime runs is the wrap it asks for, /cc seat; it lands on the item's history and the
    seat's page."""
    lands(
        signed,
        press(signed, HOLDER, "cc"),
        "Sent. Exedore 1 · Max types it within seconds if it is up; untaken, it expires in two minutes.",
    )
    assert pending(conn, HOLDER) == [("/cc seat", desk["blocked"], "Scott")]
    history = body(signed, f"/ui/items/{desk['blocked']}")
    assert "typed /cc seat on Exedore 1 - Max" in history
    assert "waiting for the seat" in body(signed, seat_url(HOLDER))


def test_cc_on_scotts_own_session_sends_plain_cc(signed: TestClient, conn: sqlite3.Connection) -> None:
    up_seat(conn, HOLDER, lane=WORKING_LANE)
    mine = put(conn, task="Tidy my dotfiles", state="working", mode="manual", lane=WORKING_LANE, seat=HOLDER)
    assert press(signed, HOLDER, "cc").status_code == HTTPStatus.SEE_OTHER
    assert press(signed, SEAT, "clear").status_code == HTTPStatus.SEE_OTHER
    assert pending(conn, HOLDER) == [("/cc", mine, "Scott")]
    assert pending(conn, SEAT) == [("/clear", None, "Scott")]


def test_clear_mid_flight_asks_for_a_confirmation_naming_the_item(
    signed: TestClient, conn: sqlite3.Connection
) -> None:
    """A /clear that would end an auto item under way names it and asks; unconfirmed, or confirmed for
    another item, it is 409 and nothing is queued."""
    up_seat(conn, HOLDER, lane=WORKING_LANE, turn="active")
    working = put(conn, task="Wire the audit", state="working", mode="auto", lane=WORKING_LANE, seat=HOLDER)
    page = body(signed, seat_url(HOLDER))
    assert f"is working {working}, “Wire the audit”" in unescape(page)
    assert f'name="confirmed" value="{working}"' in page
    for fields in ({}, {"confirmed": "a999"}):
        refused = press(signed, HOLDER, "clear", **fields)
        assert refused.status_code == HTTPStatus.CONFLICT
        assert "confirm the /clear first" in status_line(refused.text)
    assert pending(conn, HOLDER) == []
    assert press(signed, HOLDER, "clear", confirmed=working).status_code == HTTPStatus.SEE_OTHER
    assert pending(conn, HOLDER) == [("/clear", working, "Scott")]


def test_only_cc_and_clear_are_ever_queued(signed: TestClient, conn: sqlite3.Connection) -> None:
    """No free text reaches a pane: any other verb is 404, and a line field is ignored."""
    up_seat(conn, SEAT, lane=WORKING_LANE)
    for verb in ("compact", "send", "rm"):
        assert press(signed, SEAT, verb, line="rm -rf /").status_code == HTTPStatus.NOT_FOUND
    assert press(signed, SEAT, "cc", line="rm -rf /").status_code == HTTPStatus.SEE_OTHER
    assert pending(conn, SEAT) == [("/cc", None, "Scott")]


def test_a_seat_press_needs_his_sign_in_and_the_page_origin(
    https: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    up_seat(conn, SEAT, lane=WORKING_LANE)
    assert press(https, SEAT, "clear").status_code == HTTPStatus.FORBIDDEN
    https.post("/ui/signin", data={"key": keys.scott}, headers=ORIGIN, follow_redirects=False)
    elsewhere = https.post(f"{seat_url(SEAT)}/clear", headers={"Origin": "https://evil.test"})
    assert elsewhere.status_code == HTTPStatus.FORBIDDEN
    assert pending(conn, SEAT) == []


def test_a_seat_page_shows_its_pane_and_keeps_it_watched(
    signed: TestClient, conn: sqlite3.Connection
) -> None:
    from ashigaru.desk import panes

    up_seat(conn, SEAT, lane=WORKING_LANE)
    assert not panes.watched(conn, SEAT)
    page = body(signed, seat_url(SEAT))
    assert 'data-every="3000"' in page and "Nothing yet" in page
    assert panes.watched(conn, SEAT)
    panes.shot(conn, SEAT, "\x1b[1m❯ hello\x1b[0m <b>\n\n")
    shown = body(signed, "/ui/fragment/seat?id=Exedore%202%20-%20Max")
    assert '<pre class="pane"' in shown and "❯ hello &lt;b&gt;</pre>" in shown


def test_a_long_pane_line_scrolls_the_pane_not_the_page(signed: TestClient, conn: sqlite3.Connection) -> None:
    """On a phone a pane line wider than the screen scrolls inside the pane, kept as a terminal
    draws it; no ancestor grows to fit it. A grid item's min-width is auto, so the panel's column
    has to be minmax(0, 1fr) or it widens to the longest line and the page scrolls sideways."""
    from ashigaru.desk import panes

    up_seat(conn, SEAT, lane=WORKING_LANE)
    body(signed, seat_url(SEAT))
    panes.shot(conn, SEAT, "│ " + "x" * 300 + " │\n")
    page = body(signed, seat_url(SEAT))
    assert re.search(r'<main id="live"[^>]*>\s*<div class="panel[^"]*">.*<pre class="pane"', page, re.S), page
    css = signed.get("/ui/static/desk.css").text
    rules = dict(re.findall(r"^(#live|\.panel|\.pane)\s*\{([^}]*)\}", css, re.M))
    assert "min-width: 0" in rules["#live"]
    assert "min-width: 0" in rules[".panel"] and "grid-template-columns: minmax(0, 1fr)" in rules[".panel"]
    assert "overflow: auto" in rules[".pane"] and "white-space: pre" in rules[".pane"]


def test_signed_out_a_seat_page_shows_no_pane_and_starts_no_watch(
    ui: TestClient, conn: sqlite3.Connection
) -> None:
    """A terminal can hold anything: the front secret alone shows none of it."""
    from ashigaru.desk import panes

    up_seat(conn, SEAT, lane=WORKING_LANE)
    panes.shot(conn, SEAT, "SECRET-PANE-TEXT")
    for path in (seat_url(SEAT), "/ui/fragment/seat?id=Exedore%202%20-%20Max"):
        page = body(ui, path)
        assert "SECRET-PANE-TEXT" not in page and "Sign in to see its pane" in page
        assert "data-every" not in page
    assert not panes.watched(conn, SEAT)


def test_a_vertex_seat_page_never_shows_or_watches_its_pane(
    ui: TestClient, seeded: dict[str, str], conn: sqlite3.Connection
) -> None:
    from ashigaru.desk import panes

    name = "Dolza 1 - Vertex"
    panes.shot(conn, name, "SECRET-PANE-RH")
    page = body(ui, seat_url(name))
    assert "never leaves its host" in page and "data-every" not in page
    assert not panes.watched(conn, name)
    assert conn.execute("SELECT count(*) FROM panes").fetchone()[0] == 0
    for secret in (*SECRETS, "SECRET-PANE-RH"):
        assert secret not in page


def test_an_item_needs_prime_lists_is_counted_once(
    ui: TestClient, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An item past its envelope is both a NEEDS PRIME row and a wait on Prime: Needs Prime counts it
    once, so the panel never says more is waiting on Prime than there is work."""
    late = {
        "id": "a91",
        "task": "Rebase the audit",
        "state": "working",
        "seat": None,
        "mode": "auto",
        "waiting_since": "2026-01-01T00:00:00Z",
        "waiting_why": "past its envelope",
    }
    need = {"why": "over-envelope", "work": "a91", "mode": "auto", "seat": None, "text": "past it"}
    real = dispatch.status
    monkeypatch.setattr(
        dispatch,
        "status",
        lambda *a, **k: {**real(*a, **k), "prime": [need], "waiting": [{"owner": "prime", "items": [late]}]},
    )
    folded = body(ui, "/ui").split("Needs Prime", 1)[1].split("</details>", 1)[0]
    assert "1 waiting" in folded


def test_needs_prime_leaves_an_item_a_working_or_finished_card_shows(
    ui: TestClient, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    """a2425: an item past its estimate on a Working card, and one in Finished, are not repeated under
    Needs Prime, as a NEEDS row or a wait: the card's pill carries it, so Needs Prime counts only what
    needs Prime. A row whose item no card shows still lists."""
    working = put(conn, task="Rebase the audit", lane="exedore-max", state="working", mode="auto")
    review = put(conn, task="Merge the audit", lane="exedore-max", state="review", mode="auto")
    queued = put(conn, task="Wire the audit", lane="exedore-max", state="queued", mode="auto")

    def late(ident: str) -> dict[str, Any]:
        return {"id": ident, "task": ident, "state": "working", "seat": None, "mode": "auto",
                "waiting_since": "2026-01-01T00:00:00Z", "waiting_why": "past its envelope"}  # fmt: skip

    needs = [{"why": "over-envelope", "work": ident, "mode": "auto", "seat": None, "text": "past it"}
             for ident in (working, queued)]  # fmt: skip
    waits = [{"owner": "prime", "items": [late(working), late(review)]}]
    real = dispatch.status
    monkeypatch.setattr(
        dispatch, "status", lambda *a, **k: {**real(*a, **k), "prime": needs, "waiting": waits}
    )
    page = body(ui, "/ui")
    folded = page.split("Needs Prime", 1)[1].split("</details>", 1)[0]
    assert "1 waiting" in folded and queued in folded
    assert working not in folded and review not in folded
    assert working in page and review in page, "the cards still show them"


def test_a_working_card_no_seat_holds_names_prime(ui: TestClient, conn: sqlite3.Connection) -> None:
    """a2442: work Prime holds itself, working on no seat, is a card Needs Prime does not repeat, so the
    card names Prime in the seat's place and carries the Prime pill; a seat's card and a blocked one
    keep theirs."""
    up_seat(conn, HOLDER, lane=WORKING_LANE)
    mine = put(conn, task="Rebase the audit", lane=WORKING_LANE, state="working", mode="auto")
    seated = put(conn, task="Wire the audit", lane=WORKING_LANE, state="working", mode="auto", seat=HOLDER)
    stuck = put(conn, task="Merge the audit", lane=WORKING_LANE, state="blocked", mode="auto")
    (working,) = [s for s in ui_module.board(conn)["stations"] if s["label"] == "Working"]
    cards = {card["id"]: card for card in working["cards"]}
    assert cards[mine]["seat"] == "Josui Prime" and cards[mine]["pill"] == {"text": "Prime", "tone": "ai"}
    assert cards[seated]["seat"] == "Exedore 1 · Max"
    assert cards[seated]["pill"] != cards[mine]["pill"]
    assert cards[stuck]["seat"].startswith("Blocked on") and cards[stuck]["pill"]["tone"] == "bad"
    page = body(ui, "/ui")
    assert '<span class="s">Josui Prime</span>' in page and '<span class="pill ai">Prime</span>' in page


def test_every_card_on_the_board_carries_the_same_fields_at_one_fixed_size(
    ui: TestClient,
    signed: TestClient,
    conn: sqlite3.Connection,
    seeded: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """a2718: a station's card, a NEEDS YOU or NEEDS PRIME row and a wait are one card: the same keys,
    the same rows rendered, at one fixed width and height with the title clamped, so no card's height
    follows its title, its pill, its seat or the seal."""
    put(conn, task="Wire the audit into every station " * 20, state="proposed", lane=WORKING_LANE)
    source = "https://example.com/o/r/issues/77"
    put(conn, task="Triage o/r#77", state="triage", mode="manual", ref=source, subject_key="o/r#77",
        extra={"trusted": False, "title": "Add a sand filter"})  # fmt: skip

    def late(ident: str, task: str) -> dict[str, Any]:
        return {"id": ident, "task": task, "state": "working", "seat": None, "mode": "auto",
                "waiting_since": "2026-01-01T00:00:00Z", "waiting_why": "past its envelope"}  # fmt: skip

    need = {
        "why": "over-envelope",
        "work": seeded["blocked"],
        "mode": "auto",
        "seat": None,
        "text": "past it",
    }
    waits = [
        {"owner": "scott", "items": [late("a97", "Yours")]},
        {"owner": "prime", "items": [late("a98", "Its")]},
    ]
    real = dispatch.status
    monkeypatch.setattr(
        dispatch, "status", lambda *a, **k: {**real(*a, **k), "prime": [need], "waiting": waits}
    )
    board = ui_module.board(conn)
    groups = {name: board[name] for name in ("needs", "waiting_you", "prime", "waiting_prime")}
    groups |= {station["label"]: station["cards"] for station in board["stations"]}
    assert all(groups.values()), [name for name, cards in groups.items() if not cards]
    cards = [card for found in groups.values() for card in found]
    assert {tuple(card) for card in cards} == {ui_module.CARD}
    session = next(card for card in groups["Working"] if card["id"] == seeded["mine"])
    assert tuple(session) == ui_module.CARD and session["title"] == "Manual session", "Scott's own too"
    assert all(card["seat"] and card["id"] and card["href"] for card in cards), "a dash, never an empty row"
    silent = {"why": "silent", "seat": "Exedore 2 - Max"}
    assert ui_module._need(conn, silent, set()) | {"pill": None} == {
        "id": "-", "title": "A seat went silent", "href": ui_module.seat_href("Exedore 2 - Max"),
        "seat": "Exedore 2 · Max", "pill": None, "light": None, "meter": None, "sealed": False,
    }  # fmt: skip
    page = body(ui, "/ui")
    shown = page.count('<a class="card')
    assert shown == len(cards)
    for row in ('class="t"', 'class="who"', 'class="meta"', 'class="slot"', 'class="meter'):
        assert page.count(row) == shown, row
    css = ui.get("/ui/static/desk.css").text
    rules = dict(re.findall(r"^([^{\n]*?)\s*\{([^}]*)\}", css, re.M))
    card = rules[".card, a.card"]
    assert "height: var(--card-h)" in card and "width: var(--card-w)" in card and "overflow: hidden" in card
    assert "-webkit-line-clamp: 2" in rules[".card .t"]
    for grid in (".attn-list", ".pipe"):
        assert "repeat(auto-fill, var(--card-w))" in rules[grid], grid
    board_page = body(signed, "/ui")
    cards_html = re.findall(r'<a class="card.*?</a>', board_page, re.S)
    assert len(cards_html) == shown and "Add a sand filter" in board_page
    for html in cards_html:
        assert "<form" not in html and "<button" not in html and 'class="btn' not in html, html
        assert source not in html and "Source:" not in html, html
    assert "<form" not in board_page.split('class="attn"', 1)[1].split('<p class="label">', 1)[0]
    with pytest.raises(TypeError, match="not a card field: why"):
        ui_module._face("a1", "Wire it", "/ui/items/a1", why="stuck")


def test_a_release_pr_in_flight_is_not_under_needs_prime(ui: TestClient, conn: sqlite3.Connection) -> None:
    """a2425: the Desk's own release PR, its items closed while its lease is in flight, is not an open
    PR whose items closed: with nothing else waiting, Needs Prime does not show."""
    done = put(conn, task="Ship it", lane="exedore-max")
    with store.transaction(conn):
        store.update_item(conn, done, {"state": "done"}, "Josui Prime")
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, title, source, seen_at)"
        " VALUES ('o/r#1027', 'o/r', 'story', 'open', 'abc', 'chore(release): 6.41.1', 'test', ?)",
        (store.now(),),
    )
    with store.transaction(conn):
        store.link_subject(conn, "o/r#1027", done, "Josui Prime")
    conn.execute(
        "INSERT INTO releases (repo, version, item, started_at, started_by, pr)"
        " VALUES ('o/r', '6.41.1', ?, ?, 'test', 'o/r#1027')",
        (done, store.now()),
    )
    page = body(ui, "/ui")
    assert "Needs Prime" not in page and "o/r#1027" not in page
