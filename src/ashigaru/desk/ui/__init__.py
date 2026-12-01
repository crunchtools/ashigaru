"""The Desk's web UI, phase 1: read-only Board, Item and Seats pages for Scott at /ui.

Only the WireGuard-only vhost serves /ui: it sets `X-Ashigaru-Front` to a secret the Desk holds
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

Scott's own sessions are his: a seat he holds (`owner`), and any item it holds, is manual, or sits in
the Vertex lane, shows as "Your session" with its id, state and meter, never its task, prompt,
question or history text. That keeps his Red Hat work off a page a browser renders.
"""

import hashlib
import hmac
import re
import sqlite3
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import FileResponse, HTMLResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape

from .. import auth, catalogue, dispatch, releases, store, subjects
from .. import outcomes as served
from ..model import CLOSED, Lane, Mode, SeatStatus, State, Wrap, size_label
from . import session

HERE = Path(__file__).parent
TEMPLATES = Environment(
    loader=FileSystemLoader(HERE / "templates"), autoescape=select_autoescape(default=True), auto_reload=False
)
HEADER = "X-Ashigaru-Front"
"""The header the WireGuard vhost sets to the front secret; a request without it is a 404."""
STATIC = {
    "desk.css": (HERE / "static" / "desk.css", "text/css"),
    "desk.js": (HERE / "static" / "desk.js", "text/javascript"),
}
"""The UI's static files, by name: each one's fixed path and media type, so no request picks a path."""
STAMP = hashlib.sha256(b"".join(path.read_bytes() for path, _ in STATIC.values())).hexdigest()[:10]
TEMPLATES.globals["stamp"] = STAMP
"""The static files' hash, on their URLs, so a deploy that changes them reaches a browser that cached them."""
UPDATED = "X-Desk-Updated"
"""The response header that says when a fragment's data was read, for the page's freshness line."""
PAGES = ("board", "item", "seats")
SHIPPED_FOR = timedelta(days=1)
"""How long a done item stays on the board's last station."""
SHIPPED_READ = 200
"""How many of the newest done items the board reads to find the last day's."""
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
RED_HAT = "Red Hat work"
"""A Vertex-lane item Prime runs: private, but not Scott's manual work."""
REMINDERS = frozenset({"waiting", "stale"})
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
    ("Queued", (State.QUEUED,), "Nothing queued."),
    ("Working", (State.ASSIGNED, State.WORKING, State.BLOCKED), "No seat is working."),
    ("Finished", (State.REVIEW,), "Nothing waits to merge."),
    ("Shipped", (State.DONE,), "Nothing shipped today."),
)
"""The pipeline, left to right: each stage's label, the states it holds, and what an empty station
says. The board's stations and an item's step bar both come from it; the board's last station holds
only the done items of the last day."""
STEP_OF = {state: i for i, (_, states, _) in enumerate(STAGES) for state in states}
HOT = ("Working", "Finished")
SHIPPED = "Shipped today"
"""The board's last station: its done items carry the seal."""
NEEDS_TITLE = {
    "blocked": "Blocked",
    "held": "Held for your approval",
    "waiting": "A seat asked you a question",
    "outsider": "An outsider's subject",
    "stale": "Your seat went quiet",
    "silent": "A seat went silent",
    "unlinked": "A PR names no item",
    "untagged": "Version never published",
    "closed-upstream": "Closed at the source",
    "reopened-shipped": "Shipped work reopened",
    "triage-approval": "Approve a size",
    "triage-held": "Held at triage",
    "over-envelope": "Past its estimate",
}
BAD = frozenset({"blocked", "stale", "silent", "over-envelope"})
AI = frozenset({"waiting"})
SPOKEN = ("blocked_reason", "result", "next", "note")
"""An event's free-text fields: the history quotes them, unless the item is private."""
FIELDS = ("state", "seat", "pr", "lane", "mode", "size")
"""An event's short fields the history names with their values."""
QUIET = frozenset({"updated_at", "version", "epoch", "queued_at", "assigned_at", "closed_at", "cleared_at"})
LANES: dict[str, str] = {Lane.EXEDORE_MAX: "Exedore", Lane.DOLZA_MAX: "Dolza Max", Lane.VERTEX: "Vertex"}
"""The lanes Scott approves work into, and what the buttons call them."""
ROW_ACTS = {
    "held": ("approve", "wontdo"),
    "triage-held": ("approve", "wontdo"),
    "triage-approval": ("approve", "return"),
    "blocked": ("requeue", "ask", "wontdo"),
    "over-envelope": ("requeue", "ask", "wontdo"),
    "untagged": ("release",),
}
"""The actions each NEEDS YOU row carries, of those its item allows (`actions`)."""
REQUEUES = frozenset({State.ASSIGNED, State.WORKING, State.BLOCKED})
REASSIGNS = frozenset({State.QUEUED, *REQUEUES})
STALE = "It changed since you loaded it."

router = APIRouter(include_in_schema=False)


def mount(app: Any) -> None:
    """Serve the UI on `app`. Until serve sets `app.state.ui_front` (ASHIGARU_UI_FRONT_SECRET), every
    /ui path is 404."""
    from . import actions  # its routes read this module's pages

    app.state.ui_front = None
    app.include_router(router)
    app.include_router(actions.router)
    app.add_exception_handler(actions.Refused, actions.refused)


def front(request: Request) -> str:
    """Scott, for a request the WireGuard vhost fronted: its header matches the front secret. Anything
    else is the 404 an unknown path answers."""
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
    """A whole page, `board`, `seats` or `item`, with the line that says what an action did; a refused
    action's line carries the status `code` the page answers with."""
    found = item(conn, item_id) if name == "item" else board(conn) if name == "board" else seats(conn)
    shown = found["item"]["id"] if name == "item" else name.title()
    fragment = f"/ui/fragment/item?id={shown}" if name == "item" else f"/ui/fragment/{name}"
    context = {**found, "title": shown, "fragment": fragment, "page": name}
    context |= {"signed": signed is not None, "status_line": status_line}
    return _render(f"{name}.html", context, (status_line or {}).get("code", status.HTTP_200_OK))


@router.get("/ui/fragment/{page}", response_class=HTMLResponse)
def fragment(
    who: Scott, request: Request, conn: Conn, page: str, item_id: Annotated[str, Query(alias="id")] = ""
) -> HTMLResponse:
    """The live part of a page alone, for the poll; `id` names the item for `item`."""
    signed = session.holder(conn, request)
    if page not in PAGES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    context = item(conn, item_id) if page == "item" else board(conn) if page == "board" else seats(conn)
    return _render(f"{page}_body.html", {**context, "signed": signed is not None, "page": page})


@router.get("/ui/static/{name}")
def static_file(who: Scott, name: str) -> FileResponse:
    """desk.css and desk.js, behind the same front as the pages."""
    if name not in STATIC:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    path, media = STATIC[name]
    return FileResponse(path, media_type=media)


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
    "release": "Asked. Prime picks up the release on its next round, from {id}.",
    "signed-in": "Signed in on this device.",
    "signed-out": "Signed out.",
}
"""What the status line says after each action, by the word the action redirects with."""


# The pages' data


def board(conn: sqlite3.Connection) -> dict[str, Any]:
    """NEEDS YOU, a station per stage (the last, the done items of the last day, sealed), and the
    tally."""
    found, owned = dispatch.status(conn, settle=False), _owned(conn)
    held = catalogue.annotate(conn, store.check(conn, limit=dispatch.QUEUE_LIMIT)) + _shipped(conn)
    summary = found["summary"]
    return {
        "needs": [_need(conn, need, owned) for need in found["needs_you"] if not _reminder(need, owned)],
        "stations": [
            _station(
                SHIPPED if State.DONE in states else label,
                [row for row in held if row["state"] in states],
                empty,
                owned,
            )
            for label, states, empty in STAGES
        ],
        "tally": f"{summary['up']} of {summary['seats']} seats up · {summary['open']} open",
    }


def _reminder(need: Mapping[str, Any], owned: set[str]) -> bool:
    """A row that only points Scott at his own manual work: a seat's question, a quiet hold, or his
    own blocked manual item."""
    manual = need.get("mode") == Mode.MANUAL or need.get("seat") in owned
    return need["why"] in REMINDERS or (manual and need["why"] == "blocked")


def _shipped(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    since = (datetime.now(UTC) - SHIPPED_FOR).strftime("%Y-%m-%dT%H:%M:%SZ")
    done = store.list_items(conn, limit=SHIPPED_READ, state=State.DONE)
    return [row for row in done if row["kind"] != "outcome" and (row["closed_at"] or "") >= since]


def _station(label: str, rows: list[dict[str, Any]], empty: str, owned: set[str]) -> dict[str, Any]:
    sealed = label == SHIPPED
    return {
        "label": label,
        "count": len(rows),
        "hot": label in HOT and bool(rows),
        "quiet": not rows,
        "empty": empty,
        "cards": [_card(row, owned, sealed) for row in rows],
    }


def _card(row: dict[str, Any], owned: set[str], sealed: bool) -> dict[str, Any]:
    """A station's card: the task (or Your session), the seat, one pill (blocked, past its estimate,
    waiting on triage or another item, else its size) and the burn meter."""
    meter = None if sealed else _meter(row)
    state, triage = row["state"], (row.get("extra") or {}).get("triage", {})
    sized = {"text": f"{size_label(row['size'])} · {row['size']}", "tone": ""} if row.get("size") else None
    pills = (
        (sealed, None),
        (
            (row.get("mode") == Mode.MANUAL or row.get("seat") in owned) and not held(row),
            {"text": "manual", "tone": "ai"},
        ),
        (state == State.BLOCKED, {"text": f"blocked {_age(row.get('since'))}".strip(), "tone": "bad"}),
        (bool(meter and meter["ratio"] > 1), {"text": "past its estimate", "tone": "warn"}),
        (state == State.TRIAGE and bool(triage.get("awaiting")), {"text": "needs you", "tone": "warn"}),
        (
            state == State.QUEUED and bool(row.get("after")),
            {"text": f"waits on {', '.join(row.get('after') or [])}", "tone": "idle"},
        ),
    )
    pill = next((shown for applies, shown in pills if applies), sized)
    return {
        "id": row["id"],
        "title": _private_title(row, owned) if private(row, owned) else _clip(_title(row), TITLE_WIDTH),
        "href": f"/ui/items/{row['id']}",
        "seat": _seat_label(row["seat"]) if row.get("seat") else None,
        "pill": pill,
        "meter": meter,
        "sealed": sealed,
    }


def _owned(conn: sqlite3.Connection) -> set[str]:
    """The seats Scott holds."""
    return {seat["name"] for seat in dispatch.seats(conn) if seat["owner"]}


def private(row: Mapping[str, Any], owned: AbstractSet[str]) -> bool:
    """Scott's own: held by a seat he holds, manual, or in the Vertex (Red Hat) lane. A subject held for
    his approval is manual only until he approves it: it is not his session."""
    mine = row.get("seat") in owned or row.get("mode") == Mode.MANUAL
    return row.get("lane") == Lane.VERTEX or (mine and not held(row))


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


def _need(conn: sqlite3.Connection, need: Mapping[str, Any], owned: set[str]) -> dict[str, Any]:
    """A NEEDS YOU row, with the actions that answer it: for an untagged version, a note to the item
    whose release lease named it, when one did."""
    why, work = need["why"], need.get("work")
    if why == "untagged":
        work = releases.leased_by(conn, need.get("repo") or "", need.get("version") or "")
    row = store.get_item(conn, work) if work else None
    order = ROW_ACTS.get(why, ())
    asked = [a for a in offered(conn, row, owned, need) if a["verb"] in order] if row is not None else []
    return {
        **_need_text(need, row if work == need.get("work") else None, owned),
        "title": NEEDS_TITLE.get(why, why),
        "ident": need.get("work") or (_seat_label(need["seat"]) if need.get("seat") else ""),
        "tone": "bad" if why in BAD else "ai" if why in AI else "",
        "href": _need_href(need, row),
        "target": {"id": row["id"], "version": row["version"]} if row is not None else None,
        "actions": sorted(asked, key=lambda a: order.index(a["verb"])),
    }


def _need_href(need: Mapping[str, Any], row: Mapping[str, Any] | None) -> str:
    """Where a NEEDS YOU row leads: its item, else the item whose release lease named the version,
    else the version's release notes, a seat's row on the Seats page, or the subject at its source."""
    if row is not None:
        return f"/ui/items/{row['id']}"
    if need["why"] == "untagged":
        return f"https://github.com/{need.get('repo')}/blob/HEAD/CHANGELOG.md"
    if need.get("seat"):
        return "/ui/seats"
    ref = need.get("ref") or need.get("url") or ""
    return ref if ref.startswith("https://") else "/ui"


def _need_text(need: Mapping[str, Any], row: Mapping[str, Any] | None, owned: set[str]) -> dict[str, Any]:
    """What a NEEDS YOU row says: nothing of Scott's own sessions, a held subject's title and source,
    else the task and why it waits."""
    if need.get("seat") in owned or need["why"] == "waiting" or private(row or need, owned):
        seat = need.get("seat")
        return {"text": f"{_seat_label(seat)}: {PRIVATE.lower()}" if seat else PRIVATE_ITEM, "source": None}
    if row is not None and held(row):
        ref = row.get("ref") or ""
        source = {"text": row.get("subject_key") or ref, "href": ref} if ref.startswith("https://") else None
        return {"text": _clip(_title(row), TEXT_WIDTH), "source": source}
    if need["why"] == "untagged":
        told = f"{need.get('repo')} {need.get('version')} is in its release notes but was never published."
        return {"text": told, "source": None}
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
    named = _private_title(row, owned) if private(row, owned) else _clip(_title(row), TITLE_WIDTH)
    lane = LANES.get(row.get("lane") or "", row.get("lane") or "its lane")
    holder = _seat_label(row["seat"]) if row.get("seat") else None
    awaiting = extra.get("triage", {}).get("awaiting") if state == State.TRIAGE else None
    auto = row.get("mode") == Mode.AUTO
    free = _free_seats(conn, row.get("lane")) if auto and state in REASSIGNS else []
    untagged = need if need is not None and need["why"] == "untagged" else None
    chosen = row.get("lane") or Lane.EXEDORE_MAX
    lanes = [{"value": value, "label": label, "selected": value == chosen} for value, label in LANES.items()]
    seats = [{"value": name, "label": _seat_label(name), "selected": False} for name in free]
    moves = f"Frees {holder} and gives it to" if holder else "Gives it to"
    offers = (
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
    return [_act(*shown) | more.get(shown[0], {}) for applies, shown in offers if applies]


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
    owned = _owned(conn)
    hidden = private(found, owned)
    events = store.latest_events(conn, found["id"], HISTORY)
    return {
        "item": {
            "id": found["id"],
            "version": found["version"],
            "actions": offered(conn, found, owned),
            "repo": None if hidden else found["repo"],
            "title": _private_title(found) if hidden else _title(found),
            "pills": [pill for pill in (_state_pill(found), _size_pill(found)) if pill],
            "steps": _steps(found["state"]),
            "meter": _big_meter(conn, found),
            "facts": [] if hidden else _facts(conn, found),
            "history": [_event(event, hidden) for event in events],
            "private": hidden,
        }
    }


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


def _steps(state: str) -> list[dict[str, str]]:
    now = STEP_OF.get(State(state))
    return [
        {
            "label": label,
            "status": ""
            if now is None
            else "done"
            if i < now or state == State.DONE
            else "now"
            if i == now
            else "",
        }
        for i, (label, _, _) in enumerate(STAGES)
    ]


def _big_meter(conn: sqlite3.Connection, row: Mapping[str, Any]) -> dict[str, Any] | None:
    meter = _meter(row)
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
    if step := served.step(dict(row), store.now()):
        facts.append(("Next", step, None))
    if row.get("result") and row["state"] in (State.REVIEW, *CLOSED):
        facts.append(("Result", row["result"], None))
    return facts


def _forge_url(key: str, kind: str) -> str | None:
    owner_repo, _, number = key.partition("#")
    return (
        f"https://github.com/{owner_repo}/{kind}/{number}" if "/" in owner_repo and number.isdigit() else None
    )


def _event(event: Mapping[str, Any], hidden: bool) -> dict[str, str]:
    """One history line: who, and what moved; free text only when the item is not private."""
    patch = event["patch"]
    shown = [key for key in FIELDS if not (hidden and key == "pr")]
    named = [f"{key} {patch[key]}" for key in shown if patch.get(key) not in (None, "")]
    if "created_at" in patch:
        named.insert(0, "created")
    spoken = [] if hidden else [f"“{_clip(patch[key], TEXT_WIDTH)}”" for key in SPOKEN if patch.get(key)]
    rest = sorted(set(patch) - set(FIELDS) - set(SPOKEN) - QUIET - {"created_at"})
    if not named and not spoken:
        named = [("changed " + ", ".join(rest)) if rest else "touched"]
    when = re.match(r"\d{4}-(\d\d-\d\d)T(\d\d:\d\d)", event["at"])
    return {
        "at": f"{when[1]} {when[2]} UTC" if when else event["at"],
        "iso": event["at"],
        "text": f"{event['actor']}: " + " · ".join([*named, *spoken]),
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
        pill, task = {"text": "manual", "tone": "ai"}, PRIVATE
    elif seat["missing"]:
        pill = {"text": "missing", "tone": "idle"}
        task = f"Last seen {_age(seat['updated_at'])} ago" if seat.get("updated_at") else "Never checked in"
    elif seat["status"] != "busy":
        pill, task = {"text": "free", "tone": "ok"}, "Waiting for work"
    else:
        pill = _busy_pill(seat, work)
        task = (
            _private_title(work)
            if private(work, set())
            else _clip(work.get("task") or "Working", TITLE_WIDTH)
        )
    used, window = seat.get("context_used"), seat.get("context_window")
    pct = round(100 * used / window) if used is not None and window else None
    seen = _age(seat.get("updated_at"))
    return {
        "name": _seat_label(seat["name"]),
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
        return {"text": "paused", "tone": "warn"}
    return {"text": "working", "tone": "ok"}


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
