"""The web UI's writes: Scott's sign-in, and the unblock buttons on the Board and Item pages.

Every POST here passes three checks, in order: the front header (else the 404 an unknown path answers),
an Origin naming the Host it was sent to, and Scott's session (session.py); the last two refuse with
403. Sign-in itself needs the first two, and Scott's own key.

Each action calls what the API's route for it calls, as Scott, with the item's version from the page as
If-Match: approve is the triage verdict with Scott's approval (api.triage_item), or for a subject intake
held for a maintainer, the approval a lane label would give (intake.approve); requeue, won't do, ask
Prime, answer a question and send back to triage are item patches (api._patch_item); reassign is an
assign to a seat (api.assign). Their rules are theirs. An item that moved since the page was read
answers 409, "It changed since you loaded it", with a reload; any other refusal answers its own code and
says why. A done action redirects to the page it came from, whose status line says what happened
(`SAID`).

A seat's page posts /cc or /clear for its pane (panes.py): the same three checks, then the action is
queued for the seat to take; a /clear that would end an auto item mid-flight needs its confirmation.
"""

import sqlite3
from collections.abc import Callable
from typing import Annotated, Any
from urllib.parse import parse_qs

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse, RedirectResponse

from .. import api, auth, dispatch, intake, panes, releases, store
from ..model import Assign, Lane, State, TriageRequest
from . import LANES, STALE, TEMPLATES, Conn, Scott, page, seat_href, session

FORM_LIMIT = 16 * 1024
"""The largest form body read: a note, a lane, a seat, a version."""
NOTE_LIMIT = 2000

router = APIRouter(include_in_schema=False)


class Refused(HTTPException):
    """A write the UI refuses before it reaches the Desk: no session, or a form from another page.
    It answers a small page, not the API's JSON, offering the sign-in when that is what is missing."""

    def __init__(self, code: int, detail: str, sign_in: bool = False) -> None:
        super().__init__(code, detail)
        self.sign_in = sign_in


def refused(request: Request, error: Exception) -> HTMLResponse:
    shown = error if isinstance(error, Refused) else Refused(status.HTTP_403_FORBIDDEN, str(error))
    body = TEMPLATES.get_template("notice.html").render(
        title="Not done", text=shown.detail, sign_in=shown.sign_in, page="notice", updated=store.now()
    )
    return HTMLResponse(body, shown.status_code, headers={"Cache-Control": "no-store"})


async def form(request: Request) -> dict[str, str]:
    """The posted form's fields, the first value of each; a body past FORM_LIMIT is refused."""
    body = await request.body()
    if len(body) > FORM_LIMIT:
        raise Refused(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, "That form is too large.")
    parsed = parse_qs(body.decode("utf-8", "replace"), keep_blank_values=True)
    return {key: values[0] for key, values in parsed.items()}


def from_the_page(who: Scott, request: Request) -> str:
    """The front header, then an Origin naming the Host: the form came from the Desk's own page."""
    if not session.same_origin(request):
        raise Refused(status.HTTP_403_FORBIDDEN, "That form did not come from this Desk's own page.")
    return who


def signed(who: Annotated[str, Depends(from_the_page)], request: Request, conn: Conn) -> auth.Caller:
    """Scott, signed in on this device; else 403 with the way to sign in."""
    found = session.holder(conn, request)
    if found is None:
        raise Refused(status.HTTP_403_FORBIDDEN, "Sign in to act.", sign_in=True)
    return found


Fields = Annotated[dict[str, str], Depends(form)]
Signed = Annotated[auth.Caller, Depends(signed)]
Fronted = Annotated[str, Depends(from_the_page)]


# Sign-in


@router.get("/ui/signin", response_class=HTMLResponse)
def sign_in_page(who: Scott, request: Request, conn: Conn) -> HTMLResponse:
    signed_in = session.holder(conn, request) is not None
    body = TEMPLATES.get_template("signin.html").render(
        title="Sign in", page="signin", signed=signed_in, updated=store.now()
    )
    return HTMLResponse(body, headers={"Cache-Control": "no-store"})


@router.post("/ui/signin")
def sign_in(who: Fronted, conn: Conn, fields: Fields) -> Response:
    """Scott's own key opens a session for this device; any other key, a seat's included, is 403."""
    caller = auth.authenticate(conn, fields.get("key", "").strip())
    if not session.may_sign_in(caller) or caller is None:
        raise Refused(status.HTTP_403_FORBIDDEN, "That key cannot sign in here: only Scott's own key can.")
    response = RedirectResponse("/ui?said=signed-in", status.HTTP_303_SEE_OTHER)
    session.set_cookie(response, session.open_session(conn, caller))
    return response


@router.post("/ui/signout")
def sign_out(who: Signed, request: Request, conn: Conn) -> Response:
    session.close_session(conn, request)
    response = RedirectResponse("/ui?said=signed-out", status.HTTP_303_SEE_OTHER)
    session.clear_cookie(response)
    return response


# The actions

Action = Callable[[sqlite3.Connection, auth.Caller, dict[str, Any], dict[str, str], api.Guard], str]


def _approve(
    conn: sqlite3.Connection,
    who: auth.Caller,
    row: dict[str, Any],
    fields: dict[str, str],
    checked: api.Guard,
) -> str:
    if fields.get("lane") not in LANES:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "Pick a lane: Exedore, Dolza Max or Vertex."
        )
    lane = Lane(fields["lane"])
    if intake.held(row):
        api._patch_item(conn, row["id"], intake.approve(row, lane, who.name), who, checked)
    else:
        api.triage_item(
            conn, who, row["id"], TriageRequest.model_validate({"approve": True, "lane": lane}), checked
        )
    return "approved"


def _return(
    conn: sqlite3.Connection,
    who: auth.Caller,
    row: dict[str, Any],
    fields: dict[str, str],
    checked: api.Guard,
) -> str:
    """Back to triage with Scott's note: no longer waiting for him, so Prime sizes it again."""
    asked = row["extra"].get("triage", {})
    if row["state"] != State.TRIAGE or asked.get("awaiting") != "approval":
        raise api.ProblemError(
            status.HTTP_409_CONFLICT, f"{row['id']} is not waiting for your approval", None
        )
    triage = {key: value for key, value in asked.items() if key != "awaiting"}
    triage |= {"returned_by": who.name, "returned_at": store.now()}
    patch = {"note": _note(fields), "extra": {**row["extra"], "triage": triage}}
    api._patch_item(conn, row["id"], patch, who, checked)
    return "returned"


def _requeue(
    conn: sqlite3.Connection,
    who: auth.Caller,
    row: dict[str, Any],
    fields: dict[str, str],
    checked: api.Guard,
) -> str:
    api._patch_item(conn, row["id"], {"state": State.QUEUED}, who, checked)
    return "requeued"


def _reassign(
    conn: sqlite3.Connection,
    who: auth.Caller,
    row: dict[str, Any],
    fields: dict[str, str],
    checked: api.Guard,
) -> str:
    seat = fields.get("seat", "").strip()
    if not seat:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Pick a seat first.")
    api.assign(conn, who, row["id"], Assign.model_validate({"seat": seat}), checked)
    return "reassigned"


def _wontdo(
    conn: sqlite3.Connection,
    who: auth.Caller,
    row: dict[str, Any],
    fields: dict[str, str],
    checked: api.Guard,
) -> str:
    api._patch_item(conn, row["id"], {"state": State.WONTDO}, who, checked)
    return "wontdo"


def _ask(
    conn: sqlite3.Connection,
    who: auth.Caller,
    row: dict[str, Any],
    fields: dict[str, str],
    checked: api.Guard,
) -> str:
    """A note on the item, by Scott, which Prime's `changes` round lists."""
    api._patch_item(conn, row["id"], {"note": _note(fields)}, who, checked)
    return "asked"


def _answer(
    conn: sqlite3.Connection,
    who: auth.Caller,
    row: dict[str, Any],
    fields: dict[str, str],
    checked: api.Guard,
) -> str:
    """Scott's answer to the item's open question: it closes the question, and the note quotes both, so
    Prime's wake and the history carry the answer with what it answers."""
    if not row.get("question"):
        raise api.ProblemError(status.HTTP_409_CONFLICT, f"{row['id']} has no open question", None)
    note = f"Scott answers “{row['question']}”: {_note(fields)}"
    api._patch_item(conn, row["id"], {"question": None, "note": note}, who, checked)
    return "answered"


def _release(
    conn: sqlite3.Connection,
    who: auth.Caller,
    row: dict[str, Any],
    fields: dict[str, str],
    checked: api.Guard,
) -> str:
    """Ask Prime to release a merged, untagged version: a note on the item whose lease named it."""
    repo, version = fields.get("repo", ""), fields.get("release", "")
    untagged = any(found["repo"] == repo and found["version"] == version for found in releases.stranded(conn))
    if not untagged or releases.leased_by(conn, repo, version) != row["id"]:
        raise api.ProblemError(status.HTTP_409_CONFLICT, f"{repo} {version} no longer waits for a tag", None)
    note = f"Scott asks: release {repo} {version}. Its CHANGELOG heads it, but it has no tag."
    api._patch_item(conn, row["id"], {"note": note}, who, checked)
    return "release"


VERBS: dict[str, Action] = {
    "approve": _approve,
    "return": _return,
    "requeue": _requeue,
    "reassign": _reassign,
    "wontdo": _wontdo,
    "ask": _ask,
    "answer": _answer,
    "release": _release,
}


@router.post("/ui/items/{item_id}/{verb}")
def act(who: Signed, conn: Conn, fields: Fields, item_id: str, verb: str) -> Response:
    """One of Scott's actions on the item; `back` (board or item) is the page it returns to."""
    doing = VERBS.get(verb)
    row = store.get_item(conn, item_id)
    if doing is None or row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    back = "item" if fields.get("back") == "item" else "board"
    there = f"/ui/items/{row['id']}" if back == "item" else "/ui"
    try:
        said = doing(conn, who, row, fields, api.Guard(version=_version(fields)))
    except HTTPException as error:
        stale = getattr(error, "code", None) == "version"
        line = {
            "text": STALE if stale else str(error.detail),
            "tone": "bad",
            "reload": there if stale else None,
            "code": status.HTTP_409_CONFLICT if stale else error.status_code,
        }
        return page(conn, back, who, item_id, line)
    return RedirectResponse(f"{there}?said={said}&on={row['id']}", status.HTTP_303_SEE_OTHER)


@router.post("/ui/seats/{name}/{verb}")
def pane(who: Signed, conn: Conn, fields: Fields, name: str, verb: str) -> Response:
    """Scott's /cc or /clear for the seat's pane, which the seat's `ashigaru pane` takes and types
    (panes.py). A /clear that would end an auto item mid-flight needs the confirmation that names it:
    a form confirmed for another item, or none, answers 409 and the page asks again."""
    known = next((seat["name"] for seat in dispatch.seats(conn) if seat["name"] == name), None)
    if verb not in panes.VERBS or known is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not Found")
    name = known  # the roster's name, not the request's, is what the redirect carries
    holding = panes.held(conn, name)
    if panes.confirm(verb, holding) and holding is not None and fields.get("confirmed") != holding["id"]:
        line = {
            "text": f"{holding['id']} is under way on this seat: confirm the /clear first.",
            "tone": "bad",
            "code": status.HTTP_409_CONFLICT,
        }
        return page(conn, "seat", who, name, line)
    panes.ask(conn, name, verb, who.name)
    said = "typed-clear" if verb == "clear" else "typed-cc"
    return RedirectResponse(f"{seat_href(name)}?said={said}", status.HTTP_303_SEE_OTHER)


def _version(fields: dict[str, str]) -> int:
    value = fields.get("version", "").strip()
    if not value.isdigit():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "The form names no version: reload the page."
        )
    return int(value)


def _note(fields: dict[str, str]) -> str:
    note = " ".join(fields.get("note", "").split())
    if not note:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Write a note first.")
    if len(note) > NOTE_LIMIT:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, f"Keep the note under {NOTE_LIMIT} characters."
        )
    return note
