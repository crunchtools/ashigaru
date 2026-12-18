"""The Desk's web UI, phase 1: read-only Board, Item and Seats pages for Scott at /ui.

Each vhost that serves /ui sets `X-Ashigaru-Front` to a secret the Desk holds
(ASHIGARU_UI_FRONT_SECRET), compared in constant time. Without the setting, or with the header
missing or wrong, every /ui path, the CSS and JS included, answers the 404 an unknown path does, so a
vhost that does not set it never shows the pages exist. /v1, /mcp and /webhook are untouched: their
API keys are their own. Write actions (phase 2) get their own sign-in.

The pages read what the views already compute: the board's NEEDS YOU (dispatch.status), the check
table with each item's burn (store.check, catalogue.annotate), the done items, an item's events, and
the seats (dispatch.seats). GET /ui/fragment/{page} answers the live part of a page alone, which a few
lines of JS swap in every 15 s, unless Scott is midway through a form.

Phase 2 puts Scott's unblock buttons on each NEEDS YOU row they answer and on the Item page (`actions`);
the forms post to actions.py, which needs his sign-in (session.py). Without one, the buttons are a
"Sign in to act" link. A subject held for his approval is not his session: its row shows its title and
source.

Only Vertex (Red Hat) work is private: its card says "Manual session", "Manual item" or "Red Hat
work" and no page shows its task, prompt, question or history text. That keeps Red Hat work off a page
a browser renders. Scott's typed prompt on any other seat is the item's title, on its card and its page.

Scott's sessions, the manual items his seats hold, are not the fleet's work: the board lists them in
one compact Your sessions strip (seat, title, idle or active) instead of as cards in Working, and the
only action they offer is Won't do.

Every seat on the Seats page opens its own page (`seat`): what it holds, the /cc and /clear buttons
(panes.py), and for Scott signed in its pane while the page is open, never a Vertex seat's.

Work under way carries a health light (health.py) and a Now line, what its seat is doing and how long
ago, on its card and its Item page. The light carries no text and shows for every item; the Now line
follows the same privacy rule as the task and is left out for Scott's own work.
"""

import hashlib
import hmac
import re
import sqlite3
from collections.abc import Callable, Mapping
from collections.abc import Set as AbstractSet
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from .. import auth, catalogue, ci, dispatch, health, machines, panes, releases, store, subjects, waits
from .. import outcomes as served
from ..model import (
    CLOSED,
    BlockedOn,
    CIResult,
    CIStatus,
    Health,
    Lane,
    Mode,
    SeatStatus,
    State,
    SubjectState,
    Wrap,
    size_label,
)
from . import access, session

HERE = Path(__file__).parent
TEMPLATES = Environment(
    loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(default=True), auto_reload=False
)
HEADER = "X-Ashigaru-Front"
"""The header the WireGuard vhost sets to the front secret; a request without it is a 404."""
STATIC = {
    "desk.css": (HERE / "static" / "desk.css", "text/css"),
    "desk.js": (HERE / "static" / "desk.js", "text/javascript"),
    "sw.js": (HERE / "static" / "sw.js", "text/javascript"),
    "manifest.webmanifest": (HERE / "static" / "manifest.webmanifest", "application/manifest+json"),
    "offline.html": (HERE / "static" / "offline.html", "text/html"),
    "icon.svg": (HERE / "static" / "icon.svg", "image/svg+xml"),
    "icon-32.png": (HERE / "static" / "icon-32.png", "image/png"),
    "icon-192.png": (HERE / "static" / "icon-192.png", "image/png"),
    "icon-512.png": (HERE / "static" / "icon-512.png", "image/png"),
    "icon-maskable-512.png": (HERE / "static" / "icon-maskable-512.png", "image/png"),
}
"""The UI's static files, by name: each one's fixed path and media type, so no request picks a path.
The manifest, the service worker and the icons make the Desk installable on a phone (tools/desk_icons.py
draws the icons)."""
SCOPE = "/ui"
"""The installed app's scope, and its service worker's: `/ui`, not `/ui/`, so it holds the board's own
URL, its start_url."""
FRESH = {
    "sw.js": {"Cache-Control": "no-cache", "Service-Worker-Allowed": SCOPE},
    "manifest.webmanifest": {"Cache-Control": "no-cache"},
}
"""Headers for the files a browser fetches by their bare name: it checks each time, so a deploy reaches
an installed app. sw.js may claim `/ui`, above its own directory."""
STAMP = hashlib.sha256(b"".join(path.read_bytes() for path, _ in STATIC.values())).hexdigest()[:10]
TEMPLATES.globals["stamp"] = STAMP
"""The static files' hash, on their URLs, so a deploy that changes them reaches a browser that cached them."""
UPDATED = "X-Desk-Updated"
"""The response header that says when a fragment's data was read, for the page's freshness line."""
PAGES = ("board", "item", "seats", "seat")
SHIPPED_FOR = timedelta(days=1)
"""How long a done item stays on the board's last station."""
SHIPPED_READ = 200
"""How many of the newest done items the board reads to find those of the last 24 hours."""
HISTORY = 60
"""How many of an item's latest events its page shows."""
TITLE_WIDTH = 140
TEXT_WIDTH = 240
OVER = 2.0
"""Burn past this many times the size is where the Desk stops a seat; the meter is full there."""
MINUTE, HOUR, DAY = 60, 3600, 86400
CONTEXT_WARN = 70
"""Context use past this percentage turns a seat's bar amber: clear it before a big job."""
PRIVATE = "Manual session"
PRIVATE_ITEM = "Manual item"
"""A manual item no seat of his holds."""
VERTEX_SEAT = " - Vertex"
"""How a Vertex seat's name ends: its work is Red Hat work, private whatever lane the item says."""
RED_HAT = "Red Hat work"
"""A Vertex-lane item Prime runs: private, but not Scott's manual work."""
REMINDERS = frozenset({"stale"})
"""NEEDS YOU rows that only remind Scott of his own manual sessions: he works them as he has time,
so the board leaves them out, at his word. The Seats page and the Working station show them."""
HOSTS = {
    "Exedore": "Crunchtools builds and code",
    "Dolza": "Host work, and Red Hat work on the Vertex seats",
}
"""What each host's seats are for, above its seats."""
STAGES = (
    ("Intake", (State.PROPOSED,), "Nothing new."),
    ("Triage", (State.TRIAGE,), "Nothing waits for triage."),
    ("Waiting for a free seat", (State.QUEUED,), "Nothing queued."),
    ("Working", (State.ASSIGNED, State.WORKING, State.BLOCKED), "No seat is working."),
    ("Finished", (State.REVIEW,), "Nothing waits to merge."),
    ("Shipped", (State.DONE,), "Nothing shipped in the last 24 hours."),
)
"""The pipeline, left to right: each stage's label, the states it holds, and what an empty station
says. The board's stations and an item's step bar both come from it; the board's last station holds
only the done items of the last 24 hours."""
STEP_OF = {state: i for i, (_, states, _) in enumerate(STAGES) for state in states}
HOT = ("Working", "Finished")
WORKING = next(states for label, states, _ in STAGES if label == "Working")
"""The states of the Working station: Scott's sessions in them go to the Your sessions strip."""
CARRIED = frozenset(state for label, states, _ in STAGES if label in HOT for state in states)
"""The states of the Working and Finished stations: a card there carries its item's wait on Prime."""
PRIME_HELD = frozenset(WORKING) - {State.BLOCKED}
"""The states in which an item no seat holds is Prime's own work (dispatch.prime_claim): its card names
Prime, since Needs Prime does not list what a card shows (a2425)."""
SHIPPED = "Shipped Recently (24 Hours)"
"""The board's last station: its done items carry the seal."""
NEEDS_TITLE = {
    "blocked": "Blocked",
    "held": "Held for your approval",
    "outsider": "An outsider's subject",
    "stale": "Your seat went quiet",
    "silent": "A seat went silent",
    "unlinked": "A PR names no item",
    "closed-upstream": "Closed at the source",
    "reopened-shipped": "Shipped work reopened",
    "triage-approval": "Approve a size",
    "triage-held": "Held at triage",
    "over-envelope": "Past its estimate",
    "checkpoint": "An XL is past twice its estimate",
    "stuck": "A seat is stuck",
    "question": "A question for you",
}
BAD = frozenset({"blocked", "stale", "silent", "over-envelope", "checkpoint", "stuck"})
AI = frozenset({"question"})
SPOKEN = ("question", "blocked_reason", "result", "next", "note")
"""An event's free-text fields: the history quotes them, unless the item is private."""
FIELDS = ("state", "seat", "pr", "lane", "mode", "size")
"""An event's short fields the history names with their values."""
QUIET = frozenset({"updated_at", "version", "epoch", "queued_at", "assigned_at", "closed_at", "cleared_at"})
BOOKKEEPING = QUIET | {"extra", "check_after", "verified_by", "wrap"}
"""An event that changes only these is the Desk's bookkeeping: the history keeps it behind Show all."""
WHERE = {
    State.PROPOSED: "Proposed, not yet approved",
    State.TRIAGE: "Waiting for triage",
    State.QUEUED: "Waiting for a seat",
    State.ASSIGNED: "Handed to a seat, not started yet",
    State.WORKING: "A seat is working on it",
    State.BLOCKED: "Blocked",
    State.REVIEW: "The seat says it is finished; Prime is checking it",
    State.DONE: "Done",
    State.WONTDO: "Closed: won't do",
    State.ABANDONED: "Abandoned",
}
"""Where it is, first: its state in words."""
PR_SAID = {
    SubjectState.OPEN: "PR open",
    SubjectState.MERGED: "PR merged",
    SubjectState.CLOSED: "PR closed unmerged",
}
UNDER_WAY = frozenset({State.ASSIGNED, State.WORKING, State.BLOCKED, State.REVIEW})
"""The states where an item with no PR says so ("no PR yet"): once work is under way, its absence is news."""
FAILING_NAMED = 3
"""How many failing checks Where it is names before it counts the rest."""
LANES: dict[str, str] = {Lane.EXEDORE_MAX: "Exedore", Lane.DOLZA_MAX: "Dolza Max", Lane.VERTEX: "Vertex"}
"""The lanes Scott approves work into, and what the buttons call them."""
ROW_ACTS = {
    "held": ("approve", "wontdo"),
    "triage-held": ("approve", "wontdo"),
    "triage-approval": ("approve", "return"),
    "blocked": ("requeue", "ask", "wontdo"),
    "over-envelope": ("requeue", "ask", "wontdo"),
    "checkpoint": ("requeue", "ask", "wontdo"),
    "stuck": ("requeue", "ask", "wontdo"),
    "question": ("answer",),
}
"""The actions each NEEDS YOU row carries, of those its item allows (`actions`)."""
PRIME_ACTS = ("ask",)
"""The one action a PRIME IS HANDLING row carries: Scott's nudge to Prime."""
LIGHTS = {
    Health.MOVING: ("ok", "moving"),
    Health.CI: ("ai", "waiting on CI"),
    Health.STALLED: ("warn", "stalled"),
    Health.STUCK: ("bad", "stuck"),
    Health.QUIET: ("idle", "quiet"),
}
"""Each light's tone and label."""
NOWABLE = frozenset({State.ASSIGNED, State.WORKING, State.BLOCKED})
"""The states a Now line shows for."""
REQUEUES = frozenset({State.ASSIGNED, State.WORKING, State.BLOCKED})
REASSIGNS = frozenset({State.QUEUED, *REQUEUES})
STALE = "It changed since you loaded it."

router = APIRouter(include_in_schema=False)


def mount(app: Any) -> None:
    """Serve the UI on `app`. Until serve sets `app.state.ui_front` (ASHIGARU_UI_FRONT_SECRET), every
    /ui path is 404."""
    from . import actions  # its routes read this module's pages

    app.state.ui_front = None
    app.state.ui_access = None
    app.include_router(router)
    app.include_router(actions.router)
    app.add_exception_handler(actions.Refused, actions.refused)


def front(request: Request) -> str:
    """Scott, for a request a vhost fronted: its header matches the front secret. Anything else is the
    404 an unknown path answers. First, where Cloudflare Access applies (access.py), its token must be
    valid, else 403."""
    checks: access.Access | None = request.app.state.ui_access
    if checks and checks.applies(request) and not checks.valid(request.headers.get(access.HEADER, "")):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Forbidden")
    secret: str | None = request.app.state.ui_front
    given = request.headers.get(HEADER, "")
    if not secret or not hmac.compare_digest(given.encode(), secret.encode()):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    return "Scott"


def connection(request: Request) -> Any:
    conn = store.connect(request.app.state.db_path)
    try:
        yield conn
    finally:
        conn.close()


Conn = Annotated[sqlite3.Connection, Depends(connection)]
Scott = Annotated[str, Depends(front)]


Said = Annotated[str, Query()]


@router.get("/ui", response_class=HTMLResponse)
def board_page(who: Scott, request: Request, conn: Conn, said: Said = "", on: Said = "") -> HTMLResponse:
    """The board, its buttons shown when this device is signed in, and what the last action did."""
    signed = session.holder(conn, request)
    return page(conn, "board", signed, status_line=told(conn, said, on))


@router.get("/ui/seats", response_class=HTMLResponse)
def seats_page(who: Scott, request: Request, conn: Conn, said: Said = "") -> HTMLResponse:
    """Every seat by host, and what the last action did (sign-in and sign-out land here too)."""
    signed = session.holder(conn, request)
    return page(conn, "seats", signed, status_line=told(conn, said, ""))


@router.get("/ui/seats/{name}", response_class=HTMLResponse)
def seat_page(who: Scott, request: Request, conn: Conn, name: str, said: Said = "") -> HTMLResponse:
    """One seat: what it holds, its pane, and the /cc and /clear buttons."""
    signed = session.holder(conn, request)
    line = {"text": TYPED[said].format(seat=_seat_label(name)), "tone": "ok"} if said in TYPED else None
    return page(conn, "seat", signed, name, line)


@router.get("/ui/items/{item_id}", response_class=HTMLResponse)
def item_page(who: Scott, request: Request, conn: Conn, item_id: str, said: Said = "") -> HTMLResponse:
    """One item, its buttons shown when this device is signed in, and what the last action did."""
    signed = session.holder(conn, request)
    return page(conn, "item", signed, item_id, told(conn, said, item_id))


def page(
    conn: sqlite3.Connection,
    name: str,
    signed: auth.Caller | None,
    item_id: str = "",
    status_line: dict[str, Any] | None = None,
) -> HTMLResponse:
    """A whole page, `board`, `seats`, `item` or `seat` (`item_id` names the item or the seat), with the
    line that says what an action did; a refused action's line carries the status `code` the page
    answers with."""
    found = _found(conn, name, item_id, signed is not None)
    shown = {"item": found.get("item", {}).get("id"), "seat": found.get("seat", {}).get("label")}.get(name)
    fragment = f"/ui/fragment/{name}" + (f"?id={quote(item_id, safe='')}" if name in ("item", "seat") else "")
    context = {**found, "title": shown or name.title(), "fragment": fragment, "page": name}
    context |= {"signed": signed is not None, "status_line": status_line}
    return _render(f"{name}.html", context, (status_line or {}).get("code", status.HTTP_200_OK))


@router.get("/ui/fragment/{page}", response_class=HTMLResponse)
def fragment(
    who: Scott, request: Request, conn: Conn, page: str, item_id: Annotated[str, Query(alias="id")] = ""
) -> HTMLResponse:
    """The live part of a page alone, for the poll; `id` names the item for `item`, the seat for `seat`."""
    signed = session.holder(conn, request)
    if page not in PAGES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    shown = _found(conn, page, item_id, signed is not None)
    return _render(f"{page}_body.html", {**shown, "signed": signed is not None, "page": page})


def _found(conn: sqlite3.Connection, page: str, ident: str, signed: bool) -> dict[str, Any]:
    """A page's data: `ident` names the item, or the seat, whose pane only a signed-in Scott sees."""
    views: dict[str, Callable[[], dict[str, Any]]] = {
        "item": lambda: item(conn, ident),
        "seat": lambda: seat(conn, ident, signed),
        "board": lambda: board(conn),
        "seats": lambda: seats(conn),
    }
    return views[page]()


@router.get("/ui/static/{name}")
def static_file(who: Scott, name: str) -> FileResponse:
    """The CSS, the JS and what installs the Desk, behind the same front as the pages."""
    if name not in STATIC:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    path, media = STATIC[name]
    return FileResponse(path, media_type=media, headers=FRESH.get(name))


def _render(template: str, context: dict[str, Any], code: int = status.HTTP_200_OK) -> HTMLResponse:
    updated = store.now()
    body = TEMPLATES.get_template(template).render(**context, updated=updated)
    return HTMLResponse(body, code, headers={UPDATED: updated, "Cache-Control": "no-store"})


def told(conn: sqlite3.Connection, said: str, item_id: str) -> dict[str, Any] | None:
    """The status line after an action (SAID), from what the item is now: `said` names the action,
    `on` its item. None for nothing said, or a word no action says."""
    needs_item = said == "approved" or "{" in SAID.get(said, "")
    row = store.get_item(conn, item_id) if item_id and needs_item else None
    if said == "approved" and row is not None and row["state"] == State.TRIAGE:
        said = "approved-triage"
    if said not in SAID or (row is None and "{" in SAID[said]):
        return None
    lane = LANES.get(row["lane"], row["lane"] or "") if row else ""
    seat = _seat_label(row["seat"]) if row and row.get("seat") else "a seat"
    return {"text": SAID[said].format(lane=lane, seat=seat, id=row["id"] if row else ""), "tone": "ok"}


SAID = {
    "approved": "Approved. It goes to the next free {lane} seat.",
    "approved-triage": "Approved for {lane}. Prime sizes it at triage.",
    "returned": "Sent back to triage. Prime reads your note on its next round.",
    "requeued": "Requeued. It goes to the next free {lane} seat.",
    "reassigned": "Reassigned to {seat}.",
    "wontdo": "Closed as won't do.",
    "asked": "Asked. Prime picks it up on its next round.",
    "answered": "Answered. Prime reads it on its next round.",
    "release": "Asked. Prime picks up the release on its next round, from {id}.",
    "signed-in": "Signed in on this device.",
    "signed-out": "Signed out.",
}
"""What the status line says after each action, by the word the action redirects with."""
TYPED = {
    "typed-cc": "Sent. {seat} types it within seconds if it is up; untaken, it expires in two minutes.",
    "typed-clear": "Sent. {seat} types /clear in seconds if it is up; untaken, it expires in two minutes.",
}
"""What the seat page's status line says after a /cc or /clear, by the word it redirects with."""


# The pages' data


def board(conn: sqlite3.Connection) -> dict[str, Any]:
    """NEEDS YOU, a station per stage (the last, the done items of the last 24 hours, sealed), and the
    tally."""
    found, roster = dispatch.status(conn, settle=False), _roster(conn)
    owned = _owners(roster)
    # An outcome a seat holds is work under way too, though the check table leaves outcomes out (a2565).
    work = [
        *store.check(conn, limit=dispatch.QUEUE_LIMIT),
        *store.check(conn, query=store.CHECK_SEATED_OUTCOMES),
    ]
    checked = catalogue.annotate(conn, work) + _shipped(conn)
    mine = [row for row in checked if row["state"] in WORKING and his_session(row, owned)]
    held = [row for row in checked if row not in mine]
    summary = found["summary"]
    needs = [_need(conn, need, owned) for need in found["needs_you"] if not _reminder(need)]
    # Every item once: a Prime row whose item a Working or Finished card shows is not repeated, its
    # card's pill and light carry it (a2425), save a blocked item's, whose row carries the ask; a wait
    # whose item a NEEDS row (Scott's or Prime's) already lists is not repeated either, or an item past
    # its envelope counted twice under Needs Prime.
    carded = {row["id"] for row in held if row["state"] in CARRIED and row["state"] != State.BLOCKED}
    prime = [
        _need(conn, need, owned, PRIME_ACTS)
        for need in found.get("prime", [])
        if need.get("work") not in carded
    ]
    waiting = _waiting(found.get("waiting", []), owned, {need["ident"] for need in needs + prime}, carded)
    return {
        "needs": needs,
        "waiting_you": waiting["scott"],
        "prime": prime,
        "waiting_prime": waiting["prime"],
        "stations": [
            _station(
                SHIPPED if State.DONE in states else label,
                [row for row in held if row["state"] in states],
                empty,
                partial(_card, owned=owned, roster=roster, conn=conn),
            )
            for label, states, empty in STAGES
        ],
        "tally": f"{summary['up']} of {summary['seats']} seats up · {summary['open']} open",
    }


def _waiting(
    groups: list[Mapping[str, Any]], owned: set[str], listed: AbstractSet[str], carded: AbstractSet[str]
) -> dict[str, list[dict[str, Any]]]:
    """The waits that join NEEDS YOU (`scott`) and NEEDS PRIME (`prime`), longest first, skipping
    any id a NEEDS row already lists, and a wait on Prime whose item a Working or Finished card shows
    (`carded`). An open PR whose items closed (no state) is Prime's; a wait on a seat or a machine is
    the Working column's, so it gets no row."""
    rows: dict[str, list[dict[str, Any]]] = {"scott": [], "prime": []}
    for group in groups:
        for item in group["items"]:
            owner = "prime" if item.get("state") is None else group["owner"]
            shown = owner == "prime" and item["id"] in carded
            if owner in rows and item["id"] not in listed and not shown:
                rows[owner].append(_waiter(item, owned))
    return rows


def _waiter(item: Mapping[str, Any], owned: set[str]) -> dict[str, Any]:
    """One WAITING row, the whole item as the check table read it. An open PR whose items closed has
    no item (no state): it links to the forge and carries its title."""
    found = item.get("state") is not None
    hidden = found and private(item)
    shown = _clip(_title(item), TITLE_WIDTH) if item.get("task") else ""
    task = _private_title(item, owned) if found and untitled(item) else shown
    return {
        "id": item["id"],
        "href": f"/ui/items/{item['id']}" if found else _forge_url(item["id"], "pull") or "/ui",
        "age": _age(item.get("waiting_since")),
        "why": "" if hidden else item.get("waiting_why") or "",
        "task": task or item["id"],
    }


def _reminder(need: Mapping[str, Any]) -> bool:
    """A row that only points Scott at his own manual work: a quiet hold. A blocked manual item is no
    reminder: it waits on him, and no station shows it, his session being off the board (a2565)."""
    return need["why"] in REMINDERS


def _shipped(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    since = (datetime.now(UTC) - SHIPPED_FOR).strftime("%Y-%m-%dT%H:%M:%SZ")
    done = store.list_items(conn, limit=SHIPPED_READ, state=State.DONE)
    return [row for row in done if row["kind"] != "outcome" and (row["closed_at"] or "") >= since]


def _station(
    label: str, rows: list[dict[str, Any]], empty: str, card: Callable[..., dict[str, Any]]
) -> dict[str, Any]:
    sealed = label == SHIPPED
    return {
        "label": label,
        "count": len(rows),
        "hot": label in HOT and bool(rows),
        "quiet": not rows,
        "empty": empty,
        "cards": [card(row, sealed=sealed) for row in rows],
    }


def _card(
    row: dict[str, Any],
    *,
    owned: set[str],
    sealed: bool,
    roster: Mapping[str, Mapping[str, Any]],
    conn: sqlite3.Connection,
) -> dict[str, Any]:
    """A station's card: the task (or Your session), the seat, one pill (blocked, past its estimate,
    waiting on triage or another item, Prime's own work, else its size), the light, the Now line and the
    burn meter, which manual work never shows: Scott's own sessions have no envelope. Work under way on
    no seat is Prime's, and its card says so in the seat's place."""
    manual = row.get("mode") == Mode.MANUAL or row.get("seat") in owned
    prime = row["state"] in PRIME_HELD and not row.get("seat")
    meter = None if sealed or manual else _meter(row)
    state, triage = row["state"], (row.get("extra") or {}).get("triage", {})
    sized = {"text": f"{size_label(row['size'])} · {row['size']}", "tone": ""} if row.get("size") else None
    pills = (
        (sealed, None),
        (state == State.BLOCKED, {"text": f"blocked {_age(row.get('since'))}".strip(), "tone": "bad"}),
        (manual and not held(row), {"text": "manual", "tone": "ai"}),
        (bool(meter and meter["ratio"] > 1), {"text": "past its estimate", "tone": "warn"}),
        (state == State.TRIAGE and bool(triage.get("awaiting")), {"text": "needs you", "tone": "warn"}),
        (
            state == State.QUEUED and bool(row.get("after")),
            {"text": f"waits on {', '.join(row.get('after') or [])}", "tone": "idle"},
        ),
        (prime, {"text": "Prime", "tone": "ai"}),
    )
    pill = next((shown for applies, shown in pills if applies), sized)
    return {
        "id": row["id"],
        "title": _private_title(row, owned) if untitled(row) else _clip(_title(row), TITLE_WIDTH),
        "href": f"/ui/items/{row['id']}",
        "seat": f"Blocked on {waits_on(row)}"
        if state == State.BLOCKED
        else _seat_label(row["seat"])
        if row.get("seat")
        else waits.PRIME_SEAT
        if prime
        else None,
        "pill": pill,
        "light": _light(conn, row, roster.get(row.get("seat") or "")),
        "now": _now(conn, row, roster.get(row.get("seat") or ""), private(row)),
        "meter": meter,
        "sealed": sealed,
    }


def _roster(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """Every seat row by name."""
    return {seat["name"]: seat for seat in dispatch.seats(conn)}


def _owners(roster: Mapping[str, Mapping[str, Any]]) -> set[str]:
    """The seats Scott holds."""
    return {name for name, seat in roster.items() if seat["owner"]}


def _owned(conn: sqlite3.Connection) -> set[str]:
    return _owners(_roster(conn))


def _light(
    conn: sqlite3.Connection, row: Mapping[str, Any], seat: Mapping[str, Any] | None
) -> dict[str, str] | None:
    """The item's health light, from its seat: tone, label and when the seat was last heard. None when
    it is not under way on a seat the Desk knows. It carries no text, so private work shows it too."""
    found = health.light(conn, dict(row), dict(seat)) if seat else None
    if found is None:
        return None
    tone, label = LIGHTS[found["health"]]
    heard = _age(found["heard_at"])
    return {
        "tone": tone,
        "label": label,
        "heard": "just now" if heard == "now" else f"{heard} ago" if heard else "",
        "title": f"Last heard {heard}" + ("" if heard == "now" else " ago"),
    }


def _now(
    conn: sqlite3.Connection, row: Mapping[str, Any], seat: Mapping[str, Any] | None, hidden: bool
) -> dict[str, str] | None:
    """What the seat is doing and how long ago; None for private work, which shows no text, and for
    work with nothing said yet."""
    if hidden or row.get("state") not in NOWABLE:
        return None
    found = health.now_line(conn, dict(row), dict(seat) if seat else None)
    return {"text": found["now"], "age": _age(found["now_at"])} if found["now"] else None


def private(row: Mapping[str, Any]) -> bool:
    """Red Hat work: in the Vertex lane or on a Vertex seat. Everything else, Scott's own typed prompt
    on a Max seat included, shows its text."""
    seat = row.get("seat") or ""
    return row.get("lane") == Lane.VERTEX or seat.endswith(VERTEX_SEAT)


def untitled(row: Mapping[str, Any]) -> bool:
    """Work whose card hides its task: Red Hat work, or work with no task to show."""
    return private(row) or not row.get("task")


def his_session(row: Mapping[str, Any], owned: AbstractSet[str]) -> bool:
    """Scott's session: manual work a seat holds, or any work on a seat he holds, unless it is a
    subject still waiting for his approval."""
    seat = row.get("seat")
    return bool(seat) and (row.get("mode") == Mode.MANUAL or seat in owned) and not held(row)


def inferred(row: Mapping[str, Any]) -> bool:
    """A hold the Desk opened from Scott's typed prompt on a seat (dispatch._prompted): manual work no
    one filed and triage never saw."""
    extra = row.get("extra") or {}
    return row.get("mode") == Mode.MANUAL and not row.get("filed_by") and "triage" not in extra


def waits_on(row: Mapping[str, Any]) -> str:
    """Who a blocked item waits on, as dispatch.who_acts reads it: Scott for his manual work or a
    block on him, its seat for a block on the seat, else Prime."""
    if row.get("mode") == Mode.MANUAL or row.get("blocked_on") == BlockedOn.SCOTT:
        return "Scott"
    if row.get("blocked_on") == BlockedOn.SEAT:
        return _seat_label(row["seat"]) if row.get("seat") else "its seat"
    return "Prime"


def held(row: Mapping[str, Any]) -> bool:
    """Waiting, seatless, for Scott's approval: a subject intake held for a maintainer's, or an item
    triage held for his."""
    extra = row.get("extra") or {}
    waiting = extra.get("trusted") is False or extra.get("triage", {}).get("awaiting") == "held"
    return waiting and not row.get("seat") and row.get("state") in (State.TRIAGE, State.QUEUED)


def _title(row: Mapping[str, Any]) -> str:
    """The item's task, or for a held subject its source's title: intake's task only says to read it."""
    title = (row.get("extra") or {}).get("title") if held(row) else None
    return str(title or row["task"])


def _private_title(row: Mapping[str, Any], owned: AbstractSet[str] = frozenset()) -> str:
    """Manual session or item for Scott's own work, Red Hat work for a Vertex item Prime runs."""
    manual = row.get("mode") == Mode.MANUAL or row.get("seat") in owned
    return (PRIVATE if row.get("seat") else PRIVATE_ITEM) if manual else RED_HAT


def _meter(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """Points burned against the size: full width is twice the envelope, the tick at the envelope;
    `ratio` is burn over size. None before triage sized it or calibration gave it a burn."""
    burn, size = row.get("burn"), row.get("size")
    if burn is None or not size:
        return None
    ratio = burn / size
    tone = "bad" if ratio >= OVER else "warn" if ratio > 1 else ""
    return {
        "width": round(min(ratio, OVER) / OVER * 100),
        "tone": tone,
        "title": f"{burn:.1f} of {size} points",
        "ratio": ratio,
    }


def _need(
    conn: sqlite3.Connection, need: Mapping[str, Any], owned: set[str], acts: tuple[str, ...] | None = None
) -> dict[str, Any]:
    """A NEEDS YOU row, with the actions that answer it: `acts` where given (PRIME IS HANDLING's rows
    all offer the same), else its reason's."""
    why, work = need["why"], need.get("work")
    row = store.get_item(conn, work) if work else None
    order = ROW_ACTS.get(why, ()) if acts is None else acts
    asked = [a for a in offered(conn, row, owned, need) if a["verb"] in order] if row is not None else []
    return {
        **_need_text(need, row, owned),
        "title": NEEDS_TITLE.get(why, why),
        "ident": need.get("work") or (_seat_label(need["seat"]) if need.get("seat") else ""),
        "tone": "bad" if why in BAD else "ai" if why in AI else "",
        "escalated": bool(need.get("escalated")),
        "href": _need_href(need, row),
        "target": {"id": row["id"], "version": row["version"]} if row is not None else None,
        "actions": sorted(asked, key=lambda a: order.index(a["verb"])),
    }


def _need_href(need: Mapping[str, Any], row: Mapping[str, Any] | None) -> str:
    """Where a NEEDS YOU row leads: its item, else its seat's page, or the subject at its source."""
    if row is not None:
        return f"/ui/items/{row['id']}"
    if need.get("seat"):
        return seat_href(need["seat"])
    ref = need.get("ref") or need.get("url") or ""
    return ref if ref.startswith("https://") else "/ui"


def _need_text(need: Mapping[str, Any], row: Mapping[str, Any] | None, owned: set[str]) -> dict[str, Any]:
    """What a NEEDS YOU row says: nothing of Scott's own sessions, a held subject's title and source,
    else the task and why it waits."""
    if need.get("seat") in owned or private(row or need):
        seat = need.get("seat")
        return {"text": f"{_seat_label(seat)}: {PRIVATE.lower()}" if seat else PRIVATE_ITEM, "source": None}
    if row is not None and held(row):
        ref = row.get("ref") or ""
        source = {"text": row.get("subject_key") or ref, "href": ref} if ref.startswith("https://") else None
        return {"text": _clip(_title(row), TEXT_WIDTH), "source": source}
    told = _clip(" ".join(part for part in (need.get("task"), need.get("text")) if part), TEXT_WIDTH)
    return {"text": told or None, "source": None}


def offered(
    conn: sqlite3.Connection,
    row: Mapping[str, Any],
    owned: AbstractSet[str],
    need: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """What Scott can do to the item from here, gentlest first. Each is a form actions.py answers:
    `verb`, its button `label` and `tone`, a `blurb` for the Item page, what it asks for (`input`: a
    lane, a note or a seat), and the inline `confirm` it takes when it closes the item or takes it
    from a seat."""
    state, extra = row["state"], row.get("extra") or {}
    named = _private_title(row, owned) if private(row) else _clip(_title(row), TITLE_WIDTH)
    lane = LANES.get(row.get("lane") or "", row.get("lane") or "its lane")
    holder = _seat_label(row["seat"]) if row.get("seat") else None
    awaiting = extra.get("triage", {}).get("awaiting") if state == State.TRIAGE else None
    auto = row.get("mode") == Mode.AUTO
    free = _free_seats(conn, row.get("lane")) if auto and state in REASSIGNS else []
    untagged = releases.stranded_by(conn, row["id"]) if need is None else None
    chosen = row.get("lane") or Lane.EXEDORE_MAX
    lanes = [{"value": value, "label": label, "selected": value == chosen} for value, label in LANES.items()]
    seats = [{"value": name, "label": _seat_label(name), "selected": False} for name in free]
    moves = f"Frees {holder} and gives it to" if holder else "Gives it to"
    mine = his_session(row, owned)
    offers = (
        (
            bool(row.get("question")) and state not in CLOSED,
            (
                "answer",
                "Answer",
                "Answers the question; Prime reads it on its next round.",
                "primary",
                "note",
            ),
        ),
        (
            bool(awaiting or held(row)),
            ("approve", "Approve", "Queue it in the lane you pick.", "primary", "lane"),
        ),
        (
            awaiting == "approval",
            ("return", "Send back to triage", "Prime sizes it again, with your note.", "", "note"),
        ),
        (auto and state in REQUEUES, ("requeue", "Requeue", f"{moves} the next free {lane} seat.", "", None)),
        (bool(free), ("reassign", "Reassign", f"Pick a free {lane} seat yourself.", "", "seat")),
        (
            untagged is not None,
            ("release", "Ask Prime to release", "Prime cuts or tags it on its next round.", "", None),
        ),
        (True, ("ask", "Ask Prime", "Prime picks it up on its next round.", "", "note")),
        (
            state not in CLOSED and row.get("wrap") != Wrap.CLEARED,
            ("wontdo", "Won't do", "Closes it without shipping.", "danger", None),
        ),
    )
    more: dict[str, dict[str, Any]] = {
        "approve": {"options": lanes},
        "requeue": {"confirm": f"Requeue “{named}”? {holder} loses its work on it." if holder else None},
        "reassign": {
            "options": seats,
            "confirm": f"{holder} loses “{named}” and its work on it." if holder else None,
        },
        "release": {"repo": (untagged or {}).get("repo"), "version": (untagged or {}).get("version")},
        "wontdo": {"confirm": f"Close “{named}” as won't do?"},
    }
    return [
        _act(*shown) | more.get(shown[0], {})
        for applies, shown in offers
        if applies and (shown[0] == "wontdo" or not mine)
    ]


def _act(verb: str, label: str, blurb: str, tone: str, needs: str | None) -> dict[str, Any]:
    return {"verb": verb, "label": label, "blurb": blurb, "tone": tone, "input": needs, "confirm": None}


def _free_seats(conn: sqlite3.Connection, lane: str | None) -> list[str]:
    """The seats in the lane that are up, free and not Scott's: the ones an assign takes."""
    return sorted(
        seat["name"]
        for seat in dispatch.seats(conn)
        if lane
        and seat.get("lane") == lane
        and seat["status"] == SeatStatus.FREE
        and not seat["missing"]
        and not seat["owner"]
    )


def item(conn: sqlite3.Connection, item_id: str) -> dict[str, Any]:
    """One item: its phase, burn, facts and history; 404 for none."""
    found = store.get_item(conn, item_id)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such item")
    (found,) = catalogue.annotate(conn, [found])
    roster = _roster(conn)
    owned = _owners(roster)
    hidden = private(found)
    holder = roster.get(found.get("seat") or "")
    events = [_event(event, hidden) for event in store.latest_events(conn, found["id"], HISTORY)]
    return {
        "item": {
            "id": found["id"],
            "version": found["version"],
            "actions": offered(conn, found, owned),
            "repo": None if hidden else found["repo"],
            "title": _private_title(found, owned) if untitled(found) else _title(found),
            "about": None if hidden else found.get("summary"),
            "question": None if hidden else _question(found),
            "where": None if hidden else _where(conn, found),
            "pills": [pill for pill in (_state_pill(found), _size_pill(found)) if pill],
            "steps": _steps(found),
            "light": _light(conn, found, holder),
            "now": _now(conn, found, holder, hidden),
            "meter": _big_meter(conn, found),
            "facts": [] if hidden else _facts(conn, found),
            "history": [event for event in events if not event["quiet"]],
            "all_history": events if any(event["quiet"] for event in events) else [],
            "private": hidden,
        }
    }


def _question(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """The open question for Scott, who asked it and how long ago; none once answered or withdrawn,
    or once the item closed."""
    if not row.get("question") or row["state"] in CLOSED:
        return None
    age = _age(row.get("question_at"))
    when = "just now" if age == "now" else f"{age} ago" if age else ""
    return {"text": row["question"], "by": row.get("question_by") or "Prime", "when": when}


def _where(conn: sqlite3.Connection, row: Mapping[str, Any]) -> str:
    """Where it is, in words, from what the Desk holds: its state, its PR and the PR's checks on the
    head the Desk last saw, and the release in flight that ships it. The Desk holds nothing of a
    review's findings, so it says nothing of them; a failing reviewer check is named with the rest."""
    state = State(row["state"])
    said = [WHERE[state] + (f" {_age(row['since'])}" if state == State.BLOCKED and row.get("since") else "")]
    if state == State.QUEUED and row.get("after"):
        waits = len(row["after"])
        said[0] += f", after {waits} other item{'s' if waits > 1 else ''}"
    said.extend(_pr_said(conn, row["pr"]) if row.get("pr") else ["no PR yet"] if state in UNDER_WAY else [])
    if lease := releases.releasing(conn, row["id"]):
        said.append(f"release {lease} in flight")
    return " · ".join(said)


def _pr_said(conn: sqlite3.Connection, pr: str) -> list[str]:
    """The PR's state and, while it is open, its checks on the head the Desk last saw."""
    found = subjects.get(conn, pr)
    if found is None:
        return ["PR named, not yet seen by the Desk"]
    said = PR_SAID[SubjectState(found["state"])]
    if found["state"] != SubjectState.OPEN:
        return [said]
    said = "draft " + said if found.get("draft") else said
    if not found.get("head_sha"):
        return [said]
    return [said, _checks_said(ci.result(conn, pr.split("#", 1)[0], found["head_sha"]))]


def _checks_said(result: CIResult) -> str:
    """Not started, running, green, or red and which."""
    if not result.checks:
        return "checks not started"
    if result.status == CIStatus.PENDING:
        return f"checks running ({len(result.pending)} of {len(result.checks)} left)"
    if result.status == CIStatus.SUCCESS:
        return "checks green"
    named = ", ".join(result.failing[:FAILING_NAMED])
    more = len(result.failing) - FAILING_NAMED
    return f"checks red: {named}" + (f" and {more} more" if more > 0 else "")


def _state_pill(row: Mapping[str, Any]) -> dict[str, str]:
    state = row["state"]
    tone = {State.BLOCKED: "bad", State.DONE: "ok", State.REVIEW: ""}.get(
        state, "idle" if state in CLOSED else ""
    )
    text = {State.WONTDO: "won't do", State.REVIEW: "finished"}.get(state, str(state))
    if state == State.BLOCKED and row.get("since"):
        text = f"blocked {_age(row['since'])}"
    return {"text": text, "tone": tone}


def _size_pill(row: Mapping[str, Any]) -> dict[str, str] | None:
    size = row.get("size")
    return {"text": f"{size_label(size)} · {size} points", "tone": ""} if size else None


def _steps(row: Mapping[str, Any]) -> list[dict[str, str]]:
    """The step bar: a blocked item's step reads blocked, and on whom, never Working."""
    state = row["state"]
    now = STEP_OF.get(State(state))
    blocked = state == State.BLOCKED
    return [
        {
            "label": f"Blocked on {waits_on(row)}" if blocked and i == now else label,
            "status": ""
            if now is None
            else "done"
            if i < now or state == State.DONE
            else ("blocked" if blocked else "now")
            if i == now
            else "",
        }
        for i, (label, _, _) in enumerate(STAGES)
    ]


def _big_meter(conn: sqlite3.Connection, row: Mapping[str, Any]) -> dict[str, Any] | None:
    """The Item page's meter; none for manual work, which has no envelope."""
    meter = None if row.get("mode") == Mode.MANUAL else _meter(row)
    if meter is None:
        return None
    envelope = catalogue.envelopes(conn).get(size_label(row["size"]))
    hours = (
        f" · its {envelope.size} envelope is {envelope.hours:.1f} h" if envelope and envelope.hours else ""
    )
    ratio = meter["ratio"]
    detail = (
        "Past twice its estimate: the Desk returns it to triage."
        if ratio >= OVER
        else "Past its estimate."
        if ratio > 1
        else None
    )
    return {**meter, "caption": f"{row['burn']:.1f} of {row['size']} points{hours}", "detail": detail}


def _facts(conn: sqlite3.Connection, row: Mapping[str, Any]) -> list[tuple[str, str, str | None]]:
    facts: list[tuple[str, str, str | None]] = []
    if row.get("seat"):
        held = dispatch.seat(conn, row["seat"])
        when = (
            f" · {'active' if held and held['turn'] == 'active' else 'idle'} {_age(held['updated_at'])}"
            if held
            else ""
        )
        facts.append(("Seat", _seat_label(row["seat"]) + when, None))
    if row["state"] == State.BLOCKED and row.get("blocked_reason"):
        facts.append(("Blocked on", row["blocked_reason"], None))
    if row.get("pr"):
        found = subjects.get(conn, row["pr"])
        said = f" · {found['state']}" if found else ""
        facts.append(("Pull request", row["pr"] + said, _forge_url(row["pr"], "pull")))
    if row.get("ref"):
        facts.append(("Source", row["ref"], row["ref"] if row["ref"].startswith("https://") else None))
    if row.get("done_when"):
        facts.append(("Done when", row["done_when"], None))
    item = dict(row)
    machines.mark(conn, [item])
    if step := served.step(item, store.now()):
        facts.append(("Next", step, None))
    if row.get("result") and row["state"] in (State.REVIEW, *CLOSED):
        facts.append(("Result", row["result"], None))
    return facts


def _forge_url(key: str, kind: str) -> str | None:
    owner_repo, _, number = key.partition("#")
    return (
        f"https://github.com/{owner_repo}/{kind}/{number}" if "/" in owner_repo and number.isdigit() else None
    )


def _event(event: Mapping[str, Any], hidden: bool) -> dict[str, Any]:
    """One history line: who, and what moved; free text only when the item is not private. `quiet`
    when it changed only BOOKKEEPING. `full` is the line with its quotes unclipped, when clipping cut
    one, for the page to open on a tap."""
    patch = event["patch"]
    shown = [key for key in FIELDS if not (hidden and key == "pr")]
    named = [f"{key} {patch[key]}" for key in shown if patch.get(key) not in (None, "")]
    if "created_at" in patch:
        named.insert(0, "created")
    if patch.get("pane"):
        named.append(f"typed {patch['pane']}")
    said = [] if hidden else [str(patch[key]).strip() for key in SPOKEN if patch.get(key)]
    spoken = [f"“{_clip(text, TEXT_WIDTH)}”" for text in said]
    rest = sorted(set(patch) - set(FIELDS) - set(SPOKEN) - QUIET - {"created_at", "pane"})
    if not named and not spoken:
        named = [("changed " + ", ".join(rest)) if rest else "touched"]
    when = re.match(r"\d{4}-(\d\d-\d\d)T(\d\d:\d\d)", event["at"])
    head = f"{event['actor']}: "
    return {
        "at": f"{when[1]} {when[2]} UTC" if when else event["at"],
        "iso": event["at"],
        "text": head + " · ".join([*named, *spoken]),
        "full": head + " · ".join([*named, *(f"“{text}”" for text in said)])
        if any(len(" ".join(text.split())) > TEXT_WIDTH for text in said)
        else None,
        "quiet": set(patch) <= BOOKKEEPING,
    }


def seats(conn: sqlite3.Connection) -> dict[str, Any]:
    """Every seat by host, the hosts in the order their first seat sorts."""
    roster = dispatch.seats(conn)
    tasks = {row["id"]: row for row in store.check(conn, limit=dispatch.QUEUE_LIMIT)}
    hosts: dict[str, list[dict[str, Any]]] = {}
    for seat in roster:
        hosts.setdefault(_host(seat["name"]), []).append(seat)
    return {
        "hosts": [
            {
                "name": name,
                "blurb": " · ".join(
                    part
                    for part in (
                        HOSTS.get(name, ""),
                        f"{sum(not s['missing'] for s in held)} of {len(held)} up",
                    )
                    if part
                ),
                "seats": [_seat(seat, tasks) for seat in sorted(held, key=lambda s: s["name"])],
            }
            for name, held in hosts.items()
        ]
    }


def _seat(seat: Mapping[str, Any], tasks: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    work = tasks.get(seat["item"] or "", {})
    if seat["owner"]:
        shown = work and not untitled(work)
        pill, task = {"text": "manual", "tone": "ai"}, _clip(work["task"], TITLE_WIDTH) if shown else PRIVATE
    elif seat["missing"]:
        pill = {"text": "missing", "tone": "idle"}
        task = f"Last seen {_age(seat['updated_at'])} ago" if seat.get("updated_at") else "Never checked in"
    elif seat["status"] != "busy":
        pill, task = {"text": "free", "tone": "ok"}, "Waiting for work"
    else:
        pill = _busy_pill(seat, work)
        task = _private_title(work) if private(work) else _clip(work.get("task") or "Working", TITLE_WIDTH)
    used, window = seat.get("context_used"), seat.get("context_window")
    pct = round(100 * used / window) if used is not None and window else None
    seen = _age(seat.get("updated_at"))
    return {
        "name": _seat_label(seat["name"]),
        "href": seat_href(seat["name"]),
        "pill": pill,
        "task": task,
        "context": None if pct is None else {"pct": pct, "tone": "warn" if pct > CONTEXT_WARN else ""},
        "meta_left": ""
        if seat["missing"]
        else f"{'active' if seat['turn'] == 'active' else 'seen'} {seen}".strip(),
        "meta_right": "" if seat["missing"] else f"${seat.get('session_cost_usd') or 0:.2f}",
        "missing": bool(seat["missing"]),
    }


def _busy_pill(seat: Mapping[str, Any], work: Mapping[str, Any]) -> dict[str, str]:
    state = work.get("state")
    if state == State.BLOCKED:
        return {"text": "blocked", "tone": "bad"}
    if state == State.REVIEW:
        return {"text": "finished", "tone": ""}
    if seat["turn"] != "active":
        return {"text": "waiting", "tone": "warn"}
    return {"text": "working", "tone": "ok"}


def seat(conn: sqlite3.Connection, name: str, signed: bool = False) -> dict[str, Any]:
    """One seat: its card, what it holds, its latest /cc and /clear, the buttons and, for Scott signed
    in, its pane: a terminal can hold anything, so the front secret alone shows none of it. His read
    keeps the pane watched (panes.watch); 404 for a seat the Desk does not know."""
    found = next((row for row in dispatch.seats(conn) if row["name"] == name), None)
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such seat")
    tasks = {row["id"]: row for row in store.check(conn, limit=dispatch.QUEUE_LIMIT)}
    holding = panes.held(conn, name)
    owned = _owned(conn)
    if signed:
        panes.watch(conn, name)
    shot = panes.screen(conn, name) if signed else None
    return {
        "seat": {
            **_seat(found, tasks),
            "label": _seat_label(name),
            "private": panes.private(name),
            "item": None if holding is None else _held_link(holding, owned),
            "screen": None if shot is None else {**shot, "age": _age(shot["at"])},
            "buttons": [_pane_button(name, verb, holding, owned) for verb in panes.VERBS],
            "sent": [_sent(row) for row in panes.recent(conn, name)],
        }
    }


def _held_link(holding: Mapping[str, Any], owned: AbstractSet[str]) -> dict[str, Any]:
    """The item a seat holds, as its page links it: its title only where its card would show one."""
    named = _private_title(holding, owned) if untitled(holding) else _clip(_title(holding), TITLE_WIDTH)
    return {"id": holding["id"], "href": f"/ui/items/{holding['id']}", "title": named}


def _pane_button(
    name: str, verb: str, holding: dict[str, Any] | None, owned: AbstractSet[str]
) -> dict[str, Any]:
    """A /cc or /clear button: the line it types, and the inline confirmation a /clear takes when it would
    end an auto item mid-flight, naming the item."""
    typed = panes.line(verb, holding)
    named = (
        ""
        if holding is None
        else _private_title(holding, owned)
        if private(holding)
        else _clip(_title(holding), TITLE_WIDTH)
    )
    asks = holding is not None and panes.confirm(verb, holding)
    return {
        "verb": verb,
        "label": typed,
        "url": f"{seat_href(name)}/{verb}",
        "blurb": BLURBS[typed],
        "tone": "danger" if verb == "clear" else "",
        "confirm": f"{_seat_label(name)} is working {holding['id']}, “{named}”. {MID_FLIGHT}"
        if asks and holding
        else None,
        "item": holding["id"] if asks and holding else "",
    }


MID_FLIGHT = "/clear ends that session mid-flight."
BLURBS = {
    "/cc seat": "Wraps the seat's item the way Prime asks: saves what it learned, reports CC-DONE.",
    "/cc": "Wraps your session: saves what it learned and summarizes it.",
    "/clear": "Starts a fresh session on the seat.",
}
"""What each line does, beside its button."""


def _sent(row: Mapping[str, Any]) -> dict[str, Any]:
    """One of the seat's latest actions: what, by whom, when, and how it went."""
    if row["done_at"] and not row["error"]:
        outcome = {"text": "typed", "tone": "ok"}
    elif row["error"]:
        outcome = {"text": "expired" if row["error"] == "expired" else "not typed", "tone": "bad"}
    else:
        outcome = {"text": "taken" if row["taken_at"] else "waiting for the seat", "tone": "idle"}
    return {
        "line": row["line"],
        "by": row["by"],
        "at": row["asked_at"],
        "item": row["item"],
        "outcome": outcome,
        "error": row["error"] if row["error"] and row["error"] != "expired" else None,
    }


def seat_href(name: str) -> str:
    """The seat's page, its name URL-encoded whole, so it never leaves /ui/seats/."""
    return f"/ui/seats/{quote(name, safe='')}"


# Words


def _host(name: str) -> str:
    return name.split(" ", 1)[0]


def _seat_label(name: str) -> str:
    """`Exedore 1 - Max` as `Exedore 1 · Max`."""
    return name.replace(" - ", " · ")


def _clip(value: Any, width: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= width else text[: width - 1] + "…"


def _age(stamp: str | None) -> str:
    """How long ago, in the largest whole unit: `now`, `4 min`, `3 h`, `2 d`; empty for none."""
    if not stamp:
        return ""
    seconds = (datetime.now(UTC) - catalogue.parse(stamp)).total_seconds()
    if seconds < MINUTE:
        return "now"
    if seconds < HOUR:
        return f"{int(seconds // MINUTE)} min"
    if seconds < DAY:
        return f"{int(seconds // HOUR)} h"
    return f"{int(seconds // DAY)} d"
