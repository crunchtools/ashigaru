"""The Desk's REST API. Everything else (CLI, MCP, hooks, Josui) is a client of this.

Authority: an admin (Josui, Scott) writes anything. A seat reads everything and
writes only items whose `seat` is its own name, only SEAT_FIELDS, and only to
SEAT_STATES; Josui verifies and closes. A ci identity reads.
"""

import asyncio
import contextlib
import dataclasses
import sqlite3
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, Response, status
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from starlette.concurrency import run_in_threadpool
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from . import (
    auth,
    automerge,
    catalogue,
    changes,
    ci,
    cuts,
    dispatch,
    machines,
    panes,
    releases,
    store,
    subjects,
    sweep,
    triage,
    waits,
    writeback,
)
from . import outcomes as served
from .forges import Token
from .model import (
    CLOSED,
    MARK_NAME,
    SEAT_FIELDS,
    SEAT_ROW_FIELDS,
    SEAT_STATES,
    WRAP_STAGES,
    ApiKey,
    Assign,
    Billing,
    BillingLimits,
    Board,
    Catalogue,
    Changes,
    ChangesAck,
    CheckRow,
    Dismissal,
    DismissRequest,
    Event,
    FileChild,
    Holder,
    Identity,
    IdentityCreate,
    Item,
    ItemCreate,
    ItemFilter,
    ItemPatch,
    KeyCreate,
    Mark,
    MarkSet,
    MintedKey,
    NextItem,
    NextWait,
    OutcomeRow,
    PaneOrder,
    PaneReport,
    PaneWait,
    Problem,
    PushEvidence,
    PushReport,
    Queue,
    Release,
    ReleaseStart,
    Report,
    Role,
    Round,
    Seat,
    SeatPatch,
    SessionStart,
    SessionStarted,
    Split,
    SplitRequest,
    State,
    Subject,
    Sweep,
    SweepRun,
    TriageRequest,
    Usage,
    UsageReport,
    Verb,
    Wrap,
    WrapUp,
    legal_move,
)
from .model import subject_key as model_subject_key

VERSION = "3.0.0-dev"
bearer = HTTPBearer(auto_error=False, description="An API key: `Authorization: Bearer ash_<id>_<secret>`.")


def connection(request: Request) -> Iterator[sqlite3.Connection]:
    conn = store.connect(request.app.state.db_path)
    try:
        yield conn
    finally:
        conn.close()


Conn = Annotated[sqlite3.Connection, Depends(connection)]


def caller(
    request: Request, conn: Conn, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
) -> auth.Caller:
    """The key's identity. A request from the identity a seat is named for renews that seat's lease
    (`dispatch.renew`), whatever it asks: the CLI's calls, a `next` the Desk answers with nothing."""
    found = auth.authenticate(conn, credentials.credentials) if credentials else None
    if found is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing, unknown or revoked API key")
    held = request.headers.get("X-Ashigaru-Epoch", "").strip()
    session = request.headers.get("X-Ashigaru-Session") or None
    dispatch.renew(conn, found.name, dispatch.Own(int(held) if held.isdigit() else None, session, sent=True))
    return found


Who = Annotated[auth.Caller, Depends(caller)]


def quiet_caller(
    conn: Conn, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
) -> auth.Caller:
    """The key's identity, renewing nothing: the seat's pane poller runs beside Claude Code, not in it,
    so its asks prove the container up, not the session."""
    found = auth.authenticate(conn, credentials.credentials) if credentials else None
    if found is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing, unknown or revoked API key")
    return found


Quiet = Annotated[auth.Caller, Depends(quiet_caller)]


def admin(who: Who) -> auth.Caller:
    if not who.admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "admin only")
    return who


Admin = Annotated[auth.Caller, Depends(admin)]


def _found(value: dict[str, Any] | None, what: str) -> dict[str, Any]:
    if value is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no such {what}")
    return value


class ProblemError(HTTPException):
    """A 4xx whose body carries a `code` beside its detail (Problem), for a client that acts on it,
    and for a stale-session one the seat's current `session`."""

    def __init__(self, status_code: int, detail: str, code: str | None, session: str | None = None) -> None:
        super().__init__(status_code, detail)
        self.code = code
        self.session = session


async def _problem(request: Request, error: Exception) -> JSONResponse:
    code = error.code if isinstance(error, ProblemError) else None
    status_code = (
        error.status_code if isinstance(error, HTTPException) else status.HTTP_500_INTERNAL_SERVER_ERROR
    )
    body = {"detail": getattr(error, "detail", str(error)), "code": code}
    if code == "stale-session":
        body["session"] = error.session if isinstance(error, ProblemError) else None
    return JSONResponse(body, status_code=status_code)


# scott-rule
# Guards Scott's decision: no second seat on a PR, CI is the merge gate; refused 422
CONFLICT_STATUS = {
    "version": status.HTTP_412_PRECONDITION_FAILED,
    dispatch.SECOND_SEAT: status.HTTP_422_UNPROCESSABLE_ENTITY,
}
"""The status of a Conflict whose code is not 409's: the version the caller named moved (412), or the
item would be a second seat on another item's PR, which no retry or version makes right (422)."""
# /scott-rule


def _conflict(error: store.Conflict) -> ProblemError:
    """409 with the Conflict's code, or its CONFLICT_STATUS."""
    return ProblemError(
        CONFLICT_STATUS.get(error.code or "", status.HTTP_409_CONFLICT), str(error), error.code, error.session
    )


@dataclasses.dataclass(frozen=True)
class Guard:
    """What a write names about what it read: the seat session it comes from (X-Ashigaru-Session, and
    X-Ashigaru-Epoch from a 5.0 client; a seat's only) and the item version it was decided on
    (If-Match). Any may be absent; `sent` is whether it came over REST, where a seat naming neither
    session nor epoch is a 4.x client."""

    epoch: int | None = None
    version: int | None = None
    session: str | None = None
    sent: bool = False


def _number(value: str | None, what: str) -> int | None:
    """A header that names a number, or None when absent; 422 when it is not one."""
    if value is None:
        return None
    if not value.strip().isdigit():
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{what} is not a number: {value}")
    return int(value)


def guard(
    if_match: Annotated[
        str | None, Header(description="The item's `version` the write was decided on.")
    ] = None,
    epoch: Annotated[
        str | None, Header(alias="X-Ashigaru-Epoch", description="The seat session's epoch, from a 5.0 seat.")
    ] = None,
    session: Annotated[
        str | None,
        Header(
            alias="X-Ashigaru-Session",
            description="The seat's Claude Code session id, from its hooks and its CLI.",
        ),
    ] = None,
) -> Guard:
    """The request's Guard. An If-Match may carry an ETag's quotes and W/; either header that is not a
    number is 422."""
    tag = None if if_match is None else if_match.strip().removeprefix("W/").strip('"')
    return Guard(_number(epoch, "X-Ashigaru-Epoch"), _number(tag, "If-Match"), session or None, sent=True)


Guarded = Annotated[Guard, Depends(guard)]
UNGUARDED = Guard()
"""The Guard of a call that names nothing: an MCP tool's, or an internal one."""


WRAP_REPORT = {"memorized": True}
"""The one write a seat may make to its closed item: CC-DONE, while Josui wraps it (`wrap_report`)."""
WRAPPED_STATES = frozenset({State.DONE, State.WONTDO})


def wrap_report(item: Mapping[str, Any], fields: Mapping[str, Any] | None) -> bool:
    """Whether `fields` is the CC-DONE of /cc seat on an item Josui closed done or wontdo and is
    wrapping: Josui closes after the merge, then sends /cc seat, so the seat's report comes after."""
    return fields == WRAP_REPORT and item["state"] in WRAPPED_STATES and item["wrap"] in WRAP_STAGES


def writable_item(
    conn: sqlite3.Connection,
    item_id: str,
    who: auth.Caller,
    checked: Guard = UNGUARDED,
    fields: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """The item, if `who` may write it: admins any, a seat only its own and only while it is open.
    Once Josui closes an item (done, wontdo, abandoned) or clears it, a seat cannot reopen it; the one
    write it may still make is the CC-DONE of a wrap (`wrap_report`), naming the `fields` it sends. A
    seat naming its session (or a 5.0 client its epoch) must be in the current one, and the one that
    took the item; any caller
    naming a version must have read the item at it."""
    item = _found(store.get_item(conn, item_id), "item")
    try:
        dispatch.unmoved(item, checked.version)
        if who.admin:
            return item
        if who.role != Role.SEAT or item["seat"] != who.name:
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, f"{item_id} belongs to {item['seat'] or 'no seat'}"
            )
        closed = item["state"] in CLOSED or item["wrap"] == Wrap.CLEARED
        if closed and not wrap_report(item, fields):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, f"{item_id} is closed; only an admin may change it"
            )
        epoch = dispatch.fence(store.get_seat(conn, who.name), who.name, _own(who, who.name, checked))
        if epoch is not None and item["epoch"] not in (None, epoch):
            raise store.Conflict(
                f"{item_id} was taken in session {item['epoch']}, not this one ({epoch})",
                "stale-session",
            )
    except store.Conflict as error:
        raise _conflict(error) from error
    return item


def seat_may(who: auth.Caller, fields: dict[str, Any]) -> None:
    if who.admin:
        return
    refused = sorted(set(fields) - SEAT_FIELDS)
    if refused:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"a seat may not set: {', '.join(refused)}")
    if "state" in fields and fields["state"] not in SEAT_STATES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"a seat may not move an item to {fields['state']}")


def report_fields(report: Report) -> dict[str, Any]:
    """Map a DONE / BLOCKED / WORKING / CC-DONE report onto item fields."""
    by_verb: dict[Verb, dict[str, Any]] = {
        Verb.DONE: {"state": State.REVIEW, "result": report.text},
        Verb.BLOCKED: {"state": State.BLOCKED, "blocked_reason": report.text},
        Verb.WORKING: {"state": State.WORKING, "note": report.text},
        Verb.CC_DONE: {"memorized": True},
    }
    fields = by_verb[report.verb]
    if report.next is not None:
        fields["next"] = report.next
    if report.learned and report.learned.strip().lower() != "none":
        fields["learned"] = report.learned
    return {key: value for key, value in fields.items() if value is not None}


FIRST_SUMMARY = "first_summary"
"""A report's note that becomes the item's `summary` while it has none: not a field a seat may set."""


def _seat_checked(who: auth.Caller, item: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    """`fields` once `seat_may` has passed them, with the report's FIRST_SUMMARY turned into a `summary`
    when the item has none: derived after the check, so a seat still cannot set it by patch."""
    asked = {key: value for key, value in fields.items() if key != FIRST_SUMMARY}
    seat_may(who, asked)
    if fields.get(FIRST_SUMMARY) and not item["summary"]:
        asked["summary"] = fields[FIRST_SUMMARY]
    return asked


PR_FIELDS = ("pr", "ref", "subject_key")
"""The fields that can name a PR an item works on, which a patch is checked against (dispatch.one_seat)."""


def _placed(conn: sqlite3.Connection, item: dict[str, Any], fields: dict[str, Any]) -> None:
    """Check a patch that seats the item or names a PR (dispatch.one_seat), and give a move to another
    seat that seat's current session (`epoch`). Raises Conflict."""
    # scott-rule
    # Guards Scott's decision: no second seat on a PR, CI is the merge gate
    if fields.get("seat") or any(fields.get(field) for field in PR_FIELDS):
        dispatch.one_seat(conn, {**item, **fields})
    # /scott-rule
    if fields.get("seat") and fields["seat"] != item["seat"]:
        taker = store.get_seat(conn, fields["seat"])
        if taker is None:
            raise store.Conflict(f"seat {fields['seat']!r} has not reported", "unseen")
        fields["epoch"] = taker["epoch"]


def _moved(
    conn: sqlite3.Connection,
    item: dict[str, Any],
    fields: dict[str, Any],
    who: auth.Caller,
    request: dict[str, Any],
) -> dict[str, Any]:
    """`fields` once their state move is checked against rule 5 (model.TRANSITIONS): 409 `illegal-move`
    for a jump the table has no edge for, unless an admin forces it with a non-empty `reason`, which
    joins the note so the override is on the record. Triage keeps its own refusal (`untriaged`), and a
    shipped item its seal (store._seal), which no force opens."""
    leaving, entering = item["state"], fields.get("state", item["state"])
    if leaving == State.TRIAGE or legal_move(leaving, entering):
        return fields
    if leaving in CLOSED and store.release_of(conn, item["id"]):
        return fields
    why = (request.get("reason") or "").strip()
    if not (who.admin and request.get("force") and why):
        raise ProblemError(
            status.HTTP_409_CONFLICT,
            f"{item['id']} cannot move from {leaving} to {entering}; an admin may force it with a reason",
            "illegal-move",
        )
    moved = f"moved {leaving} to {entering} outside the usual path: {why}"
    return fields | {"note": "\n".join(filter(None, (fields.get("note", item["note"]), moved)))}


def _patch_item(
    conn: sqlite3.Connection, item_id: str, fields: dict[str, Any], who: auth.Caller, checked: Guard
) -> Item:
    """One write to an item. A move to another seat takes that seat's current session (`epoch`); the
    store refuses a seat that holds another open item (409 busy). A seat's move to review, by a DONE
    report or a patch, needs its evidence (`dispatch.unproven`): else 409 unproven, saying why, and
    nothing is written. An admin's move is Josui's override, kept in the item's events. A write that
    gives the item a seat, or names a PR (PR_FIELDS), on a PR another item owns is 422
    `second-seat-prohibited` (dispatch.one_seat), whoever sends it. Once a move to done has committed,
    the write-back wakes to close the item's subject at its source (writeback.kick). A move to done or
    wontdo while the item's PR or own subject is open is 409 `pr-open` unless `force` and a `reason`
    come with it (dispatch.pr_open); the reason joins the note. A state move off model.TRANSITIONS is 409
    `illegal-move` on the same terms (`_moved`)."""
    force, reason = fields.pop("force", None), fields.pop("reason", None)
    with store.transaction(conn):
        item = writable_item(conn, item_id, who, checked, fields)
        request = {"force": force, "reason": reason, "pr": fields.get("pr"), "note": fields.get("note")}
        request = {key: value for key, value in request.items() if value is not None}
        try:
            fields |= dispatch.pr_open(conn, item, fields.get("state"), request)
        except store.Conflict as error:
            raise _conflict(error) from error
        fields = dispatch.clear_request(item, _seat_checked(who, item, fields), store.now())
        fields = _moved(conn, item, fields, who, request)
        if item["state"] == State.TRIAGE:
            leaving = fields.get("state", State.TRIAGE)
            if not legal_move(State.TRIAGE, leaving) or fields.get("seat"):
                raise ProblemError(
                    status.HTTP_409_CONFLICT,
                    f"{item_id} is in triage: it leaves only for the queue, sized, or closed",
                    "untriaged",
                )
            if leaving == State.QUEUED and fields.get("size", item["size"]) is None:
                raise ProblemError(
                    status.HTTP_409_CONFLICT,
                    f"{item_id} has no size: triage sets its points before it is queued",
                    "unsized",
                )
        reviewing = fields.get("state") == State.REVIEW and item["state"] != State.REVIEW
        if reviewing and not who.admin and (why := dispatch.unproven(conn, item)):
            raise ProblemError(status.HTTP_409_CONFLICT, why, "unproven")
        try:
            fields = with_outcome(conn, fields, who.name)
            if fields.get("parent") == item_id:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "an item cannot serve itself")
            _placed(conn, item, fields)
            store.update_item(conn, item_id, fields, who.name)
        except store.Conflict as error:
            raise _conflict(error) from error
    if fields.get("state") == State.DONE:
        writeback.kick()
        cuts.kick()  # a close may drain a repo's queue
    return Item.model_validate(store.get_item(conn, item_id))


ERRORS = {
    401: "Missing, unknown or revoked API key.",
    403: "The caller's role, or its seat, may not do this.",
    404: "No such item, seat, identity or key.",
    410: "A route the Desk no longer serves (`code` retired); the detail says what replaced it.",
    409: (
        "A taken id or subject_key (the detail names the item holding it), an existing identity, a seat"
        " that holds another open item, a seat session the Desk has ended (`code` stale-session), a"
        " parent closed or released while a child is open (`code` children-open), a second release in"
        " flight for a repo (`code` release-in-flight), a state move rule 5 has no edge for (`code`"
        " illegal-move), or an item or seat not in a state to assign,"
        " claim, wrap or split."
    ),
    412: "The item moved since the version named in If-Match (`code` version): read it again.",
    422: (
        "A query or body the Desk cannot read, such as a time that is not one, or an item that would put"
        " a second seat on a PR another item owns (`code` second-seat-prohibited)."
    ),
}


def errors(*codes: int) -> dict[int | str, dict[str, Any]]:
    """The error responses a route can return, for the published contract."""
    return {code: {"model": Problem, "description": ERRORS[code]} for code in codes}


router = APIRouter()


@router.get("/healthz", tags=["meta"])
def healthz(conn: Conn) -> dict[str, Any]:
    """Unauthenticated. 200 when the database answers."""
    return {"ok": True, "schema": store.schema_version(conn)}


@router.get("/v1/me", tags=["identities"], responses=errors(401))
def me(who: Who) -> dict[str, str]:
    return {"name": who.name, "role": who.role, "key_id": who.key_id}


@router.get("/v1/items", tags=["items"], responses=errors(401))
def list_items(conn: Conn, who: Who, filters: Annotated[ItemFilter, Query()]) -> list[Item]:
    store.expire_proposed(conn)
    rows = catalogue.annotate(conn, store.list_items(conn, **filters.model_dump()))
    return [Item.model_validate(row) for row in rows]


def with_outcome(conn: sqlite3.Connection, fields: dict[str, Any], actor: str) -> dict[str, Any]:
    """The fields with `outcome`/`outcome_text` turned into the `parent` they name (served.resolve), or
    a null `parent` when both are sent as null; 422 for an outcome that is neither found nor given the
    text a new one needs."""
    if "outcome" not in fields and "outcome_text" not in fields:
        return fields
    name, text = fields.pop("outcome", None), fields.pop("outcome_text", None)
    if name is None and text is None:  # sent as null: the item serves no outcome
        return {**fields, "parent": None}
    try:
        return {**fields, "parent": served.resolve(conn, name, text, actor)}
    except served.Unknown as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error


@router.post(
    "/v1/items", tags=["items"], status_code=status.HTTP_201_CREATED, responses=errors(401, 403, 409, 422)
)
def create_item(conn: Conn, who: Admin, body: ItemCreate) -> Item:
    """Josui or Scott records work that has no issue, PR or ticket behind it, a finding above all, so
    nothing has to be filed to reach the Desk. It lands in `triage` whatever the body says, unassigned
    and seatless: triage sizes and queues it, and `assign` hands it out. A subject_key is intake's. 422
    `second-seat-prohibited` for one whose `ref` or `pr` is another item's PR (dispatch.one_seat)."""
    fields = body.model_dump(exclude_unset=True)
    if fields.get("assign") is not None or fields.get("seat"):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, "create records in triage; triage it, then assign it"
        )
    if fields.get("subject_key"):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "a subject_key comes from intake")
    fields.pop("assign", None)
    with store.transaction(conn):
        # scott-rule
        # Guards Scott's decision: no second seat on a PR, CI is the merge gate
        try:
            dispatch.one_seat(conn, fields)
        except store.Conflict as error:
            raise _conflict(error) from error
        # /scott-rule
        fields = with_outcome(conn, {**fields, "state": State.TRIAGE}, who.name)
        item_id = store.insert_item(conn, fields, who.name, "create")
    return Item.model_validate(store.get_item(conn, item_id))


@router.get("/v1/items/{item_id}", tags=["items"], responses=errors(401, 404))
def get_item(conn: Conn, who: Who, item_id: str) -> Item:
    (found,) = catalogue.annotate(conn, [_found(store.get_item(conn, item_id), "item")])
    return Item.model_validate(found)


@router.patch("/v1/items/{item_id}", tags=["items"], responses=errors(401, 403, 404, 409, 412))
def patch_item(conn: Conn, who: Who, item_id: str, body: ItemPatch, checked: Guarded = UNGUARDED) -> Item:
    """Only the fields sent change. A seat change takes the new seat and frees the old; a move to
    queued or proposed frees the seat. A move to done or wontdo while the item's PR or own subject is
    open is 409 `pr-open` unless `force` is sent with a non-empty `reason`, which is added to the note."""
    return _patch_item(conn, item_id, body.model_dump(exclude_unset=True), who, checked)


@router.post("/v1/items/{item_id}/report", tags=["items"], responses=errors(401, 403, 404, 409, 412))
def report(conn: Conn, who: Who, item_id: str, body: Report, checked: Guarded = UNGUARDED) -> Item:
    """The report contract. A seat's DONE moves to review (Josui verifies) only on evidence: the item's
    PR head has a passing push from the seat holding it, in the session that took it (`POST
    .../pushes`); else 409 unproven, saying why, and the item stays as it was (working). BLOCKED moves
    to blocked, WORKING to working; CC-DONE marks the learnings memorized. Learned: none is not
    recorded. A WORKING report's text is also the item's `summary` when it has none."""
    fields = report_fields(body)
    if body.verb == Verb.WORKING:
        fields[FIRST_SUMMARY] = body.text
    return _patch_item(conn, item_id, fields, who, checked)


@router.post(
    "/v1/items/{item_id}/pushes",
    tags=["items"],
    status_code=status.HTTP_201_CREATED,
    responses={
        **errors(401, 403, 404),
        409: {
            "model": Problem,
            "description": "`not-holder`: the seat does not hold the item, open; `stale-session`: the push"
            " comes from a session the Desk ended, or one other than the session that took the item.",
        },
    },
)
def report_push(
    conn: Conn, who: Who, item_id: str, body: PushReport, checked: Guarded = UNGUARDED
) -> PushEvidence:
    """A seat's push hook: record one push for the item the seat holds, the evidence a DONE needs.
    Seats only (403 otherwise). 409 not-holder unless the seat holds the item, open; 409
    stale-session from a session the Desk ended, or one other than the session that took the item."""
    if who.role != Role.SEAT:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only the seat holding the item reports its pushes")
    try:
        row = dispatch.record_push(conn, item_id, who.name, body.model_dump(), _own(who, who.name, checked))
    except KeyError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such item") from error
    except store.Conflict as error:
        raise _conflict(error) from error
    return PushEvidence.model_validate(row)


@router.get("/v1/items/{item_id}/pushes", tags=["items"], responses=errors(401, 404))
def list_pushes(conn: Conn, who: Who, item_id: str) -> list[PushEvidence]:
    """The push rows recorded for the item, oldest first: an admin's view has every seat's, anyone
    else's only the rows it pushed itself, so a seat can check its own evidence before its DONE."""
    try:
        rows = dispatch.pushes(conn, item_id, None if who.admin else who.name)
    except KeyError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such item") from error
    return [PushEvidence.model_validate(row) for row in rows]


@router.get(
    "/v1/items/{item_id}/holder",
    tags=["items"],
    responses={
        **errors(401, 403, 404),
        409: {
            "model": Problem,
            "description": "`not-holder`: the seat does not hold the item, open; `stale-session`: the"
            " request comes from a session the Desk ended, or one other than the session that took the item.",
        },
    },
)
def item_holder(conn: Conn, who: Who, item_id: str, checked: Guarded = UNGUARDED) -> Holder:
    """A seat's pre-push check: may this session push for the item? 200 when the seat holds it, open, in
    its current session, which took it; else the 409 a push row would get (`POST .../pushes`), so a
    stale seat's push stops before it leaves. Seats only (403 otherwise). Writes nothing."""
    if who.role != Role.SEAT:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only a seat holds an item to push for")
    try:
        found = dispatch.holder(conn, item_id, who.name, _own(who, who.name, checked))
    except KeyError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such item") from error
    except store.Conflict as error:
        raise _conflict(error) from error
    return Holder.model_validate(found)


RETIRED_FILE = (
    "file is retired: a child comes from a split (POST /v1/items/{id}/split, `ashigaru split`), which "
    "makes the item an outcome and mints its children in triage"
)


@router.post(
    "/v1/items/{item_id}/file",
    tags=["items"],
    status_code=status.HTTP_201_CREATED,
    responses=errors(401, 403, 410),
)
def file(conn: Conn, who: Admin, item_id: str, body: FileChild, checked: Guarded = UNGUARDED) -> Item:
    """Retired: always 410 (`code` retired), recording nothing, so a work tree has one way to grow, the
    split (`ashigaru file`, `desk_file`). The body is still read as before, so a client sees the refusal,
    not a validation error. A seat files nothing: what it finds goes to Prime with its report."""
    raise ProblemError(status.HTTP_410_GONE, RETIRED_FILE, "retired")


@router.post(
    "/v1/items/{item_id}/split",
    tags=["items"],
    status_code=status.HTTP_201_CREATED,
    responses=errors(401, 403, 404, 409, 412),
)
def split(conn: Conn, who: Admin, item_id: str, body: SplitRequest, checked: Guarded = UNGUARDED) -> Split:
    """Admin, triage's split of a big item, in one transaction: the item becomes an outcome (kind
    outcome, working), keeping its id and subject, and each child is minted under it, a story in
    `triage` with its own id, its task and size, in the item's repo and lane. 409 `unsplittable` for an
    item closed, held by a seat, a child itself (a tree is one level deep), or being released. The
    parent closes only once every child has, and then closes on its own. Takes `If-Match`."""
    with store.transaction(conn):
        item = writable_item(conn, item_id, who, checked)
        wanted = [child.model_dump(exclude_none=True) for child in body.children]
        try:
            minted = served.split(conn, item, wanted, who.name)
        except store.Conflict as error:
            raise _conflict(error) from error
    return Split(
        outcome=Item.model_validate(store.get_item(conn, item_id)),
        children=[Item.model_validate(store.get_item(conn, child)) for child in minted],
    )


@router.get("/v1/triage", tags=["items"], responses=errors(401))
def triage_queue(conn: Conn, who: Who) -> list[Item]:
    """The items in triage, oldest first: what waits for Prime's verdict, and what waits for Scott's."""
    rows = store.list_items(conn, state=[State.TRIAGE], limit=1000, offset=0)
    return [Item.model_validate(row) for row in sorted(rows, key=lambda row: (row["created_at"], row["id"]))]


@router.post("/v1/items/{item_id}/triage", tags=["items"], responses=errors(401, 403, 404, 409, 412, 422))
def triage_item(
    conn: Conn, who: Admin, item_id: str, body: TriageRequest, checked: Guarded = UNGUARDED
) -> Item:
    """Admin, the verdict that moves an item out of triage (triage.ruling): a duplicate closes wontdo;
    a hold, or an M or L Scott has not approved, stays in triage for Scott (NEEDS YOU); anything else is
    queued, sized, in its lane, with its review tier. Intake's own task must be replaced. 409 `not-triage`
    for an item elsewhere and `too-big` for an XL (split it); 422 for a missing task, size or lane, a size
    off the scale, or a duplicate or fix that is not an item. Takes `If-Match`."""
    with store.transaction(conn):
        item = writable_item(conn, item_id, who, checked)
        try:
            fields = triage.ruling(conn, item, body, who.name)
            store.update_item(conn, item_id, fields, who.name, source="triage")
        except triage.Unfit as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(error)) from error
        except store.Conflict as error:
            raise _conflict(error) from error
    return Item.model_validate(store.get_item(conn, item_id))


@router.get("/v1/catalogue", tags=["views"], responses=errors(401))
def read_catalogue(conn: Conn, who: Who) -> Catalogue:
    """The sizes' envelopes (median hours, and cost once enough actuals have one) that triage sizes
    against and the stop rule enforces, Josui's reference items, and the shipped items later work fixed,
    by size, repo, seat and whether Scott approved them."""
    return catalogue.catalogue(conn)


@router.get("/v1/items/{item_id}/events", tags=["items"], responses=errors(401, 404))
def item_events(
    conn: Conn,
    who: Who,
    item_id: str,
    after: Annotated[int, Query(ge=0, description="Return events with seq above this.")] = 0,
    limit: Annotated[int, Query(ge=1, le=1000)] = 200,
) -> list[Event]:
    """The item's history, oldest first, a page at a time: pass the last seq as `after` for the next."""
    _found(store.get_item(conn, item_id), "item")
    return [Event.model_validate(row) for row in store.events(conn, item_id, after, limit)]


@router.get("/v1/check", tags=["views"], responses=errors(401))
def check(conn: Conn, who: Who, show_all: Annotated[bool, Query(alias="all")] = False) -> list[CheckRow]:
    """The check table alone, as `items` in /v1/work: open items, blocked first, then newest. `all`
    includes closed and cleared items."""
    store.expire_proposed(conn)
    rows = catalogue.annotate(conn, store.check(conn, show_all))
    machines.mark(conn, rows)
    waits.annotate(conn, rows)
    return [CheckRow.model_validate(row) for row in rows]


Since = Annotated[str | None, Query(description="Start the catch-up at this time instead of the sweep mark.")]


def lookup(request: Request) -> ci.Required:
    """The forge's required-check lookup the CI waiters use, which the round asks of a hung check."""
    required: ci.Required = request.app.state.waiters.required
    return required


Lookup = Annotated[ci.Required, Depends(lookup)]


def mine(who: auth.Caller, seat: dict[str, Any]) -> dict[str, Any]:
    """A seat row as `who` may read it: `waiting_on` is what a seat said to Scott, so only an admin
    and the seat itself see it."""
    return seat if who.admin or seat["name"] == who.name else {**seat, "waiting_on": None}


def _round(
    conn: sqlite3.Connection, who: auth.Caller, show_all: bool, since: str | None, required: ci.Required
) -> Round:
    try:
        found = dispatch.work(conn, show_all, since, required)
        return Round.model_validate({**found, "seats": [mine(who, seat) for seat in found["seats"]]})
    except ValueError as error:
        what = "since" if since is not None else "the sweep mark"
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"{what} is not a time: {error}") from error


@router.get("/v1/work", tags=["views"], responses=errors(401, 422))
def work(
    conn: Conn,
    who: Who,
    required: Lookup,
    show_all: Annotated[bool, Query(alias="all")] = False,
    since: Since = None,
) -> Round:
    """`ashigaru work`, the whole check round in one call: the check table (open items unless `all`),
    the seats with how many are up and how many items are open, the queue, and the forge catch-up
    from the org webhook's intake after the sweep mark. It leaves the mark alone; like every view of
    the queue, it abandons proposed children past their expiry."""
    return _round(conn, who, show_all, since, required)


@router.post("/v1/work", tags=["views"], responses=errors(401, 403, 422))
def advance(
    conn: Conn,
    who: Admin,
    required: Lookup,
    show_all: Annotated[bool, Query(alias="all")] = False,
    since: Since = None,
) -> Round:
    """`ashigaru work --advance`, admin: the same round, then the sweep mark moves to its catch-up's
    `until`, the last event it covered, so the next round starts after it and nothing is lost or
    repeated, even when this one was truncated. Only forward: when it is already there, or a concurrent
    round moved it further, it stays and `advanced` is false. `since` is 422: a round read from a time could
    move the mark past events it never read."""
    if since is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "since cannot be used with advance")
    found = _round(conn, who, show_all, since, required)
    moved = store.advance_mark(conn, dispatch.SWEEP, found.catch_up.until, who.name)
    return found.model_copy(update={"catch_up": found.catch_up.model_copy(update={"advanced": moved})})


@router.get("/v1/status", tags=["views"], responses=errors(401))
def board(conn: Conn, who: Who) -> Board:
    """`ashigaru status`, the board a person reads: each busy seat with its work, how long it has held
    it, its last check-in and its whole task; the free and missing seats by name; how many seats are
    up and items open; NEEDS YOU: Scott's blocked work and subjects held for his approval; and PRIME
    IS HANDLING (`prime`), the rows Prime acts on, until a day without Prime acting brings one back to
    NEEDS YOU (`escalated`)."""
    found = dispatch.status(conn)
    return Board.model_validate({**found, "changes": changes.read(conn, who.name)})


@router.get("/v1/changes", tags=["views"], responses=errors(401, 422))
def changed(conn: Conn, who: Who, since: Since = None) -> Changes:
    """`ashigaru changes`: each item someone else changed after the caller's own seen mark (else the
    last day, or from `since`), once, last changed first, with the fields that moved, who moved them
    and its NEXT now. It leaves the mark alone."""
    try:
        return Changes.model_validate(changes.read(conn, who.name, since))
    except ValueError as error:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, f"since is not a time: {error}") from error


@router.post("/v1/changes", tags=["views"], responses=errors(401))
def ack(conn: Conn, who: Who, body: ChangesAck | None = None) -> Changes:
    """`ashigaru changes --ack`: the same look, then the caller's seen mark moves to its `until`, only
    forward, so the next look starts after it; with `until`, no further than that event, the end of
    the look the caller was shown. `acked` is false when it was already there."""
    return Changes.model_validate(changes.ack(conn, who.name, body.until if body else None))


@router.get("/v1/subjects/{key:path}", tags=["views"], responses=errors(401, 404))
def subject(conn: Conn, who: Who, key: str) -> Subject:
    """The forge's own state of an issue or PR, by owner/repo#N or its URL (encode the `#`): open,
    closed or merged, head, draft, review, title and labels, as the webhook last said."""
    return Subject.model_validate(_found(subjects.get(conn, model_subject_key(key) or key), "subject"))


@router.post("/v1/subjects/{key:path}/dismiss", tags=["views"], responses=errors(401, 403, 404, 409, 422))
def dismiss(conn: Conn, who: Admin, key: str, body: DismissRequest) -> Dismissal:
    """Admin, `ashigaru dismiss`: drop a stray open PR that no open item holds from the stranded list
    (`GET /status`'s `stranded_prs`), with the reason. 404 when the Desk has no such subject; 409
    `held` while an open item holds it. It stays dropped through every re-read of the subject."""
    try:
        return Dismissal.model_validate(
            subjects.dismiss(conn, model_subject_key(key) or key, body.reason.strip(), who.name)
        )
    except KeyError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such subject") from error
    except store.Conflict as error:
        raise _conflict(error) from error


def sweep_view(sweeper: sweep.Sweeper | None, conn: sqlite3.Connection, requested: bool = False) -> Sweep:
    """The sweep as `ashigaru sweep` shows it, for the REST route and the MCP tool alike."""
    return Sweep(
        configured=sweeper is not None,
        every=sweeper.settings.every if sweeper else None,
        running=bool(sweeper and sweeper.running),
        requested=requested,
        last=SweepRun.model_validate(found) if (found := sweep.last(conn)) else None,
    )


def sweep_start(sweeper: sweep.Sweeper | None, conn: sqlite3.Connection) -> Sweep:
    """Wake the timer; call it on the event loop. 409 when no timer runs."""
    if sweeper is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "no sweep runs here: set the forge's token and org")
    sweeper.request()
    return sweep_view(sweeper, conn, requested=True)


@router.get("/v1/sweep", tags=["views"], responses=errors(401))
def sweep_state(request: Request, conn: Conn, who: Who) -> Sweep:
    """`ashigaru sweep`: whether the timer that reads the forge back runs here, how often, whether a
    run is under way, and the last run's counts and error."""
    return sweep_view(request.app.state.sweeper, conn)


@router.post(
    "/v1/sweep",
    tags=["views"],
    responses={
        **errors(401, 403),
        409: {"model": Problem, "description": "No sweep runs here: the forge's token or org is not set."},
    },
)
async def sweep_now(request: Request, conn: Conn, who: Admin) -> Sweep:
    """`ashigaru sweep --run`, admin: wake the timer for a run now, and return at once; the run's
    counts land in `last` when it finishes. 409 when no timer runs (no forge token or org)."""
    return sweep_start(request.app.state.sweeper, conn)


@router.get("/v1/queue", tags=["views"], responses=errors(401))
def queue(conn: Conn, who: Who) -> Queue:
    """`ashigaru queue`: queued items with the state of each item they wait on, then proposed children
    with their expiry."""
    return Queue.model_validate(dispatch.queue(conn))


@router.get("/v1/seats", tags=["seats"], responses=errors(401))
def list_seats(conn: Conn, who: Who) -> list[Seat]:
    """Every seat, then each seat identity that never checked in. `missing` marks those, and any seat
    whose row has not changed in a day."""
    return [Seat.model_validate(mine(who, row)) for row in dispatch.seats(conn)]


@router.get("/v1/seats/{name}", tags=["seats"], responses=errors(401, 404))
def get_seat(conn: Conn, who: Who, name: str) -> Seat:
    return Seat.model_validate(mine(who, _found(dispatch.seat(conn, name), "seat")))


OCCUPANCY = ("status", "item", "owner")
"""A seat row's fields its items decide: no one writes them, so they never disagree with the items."""


def _own(who: auth.Caller, name: str, checked: Guard) -> dispatch.Own | None:
    """The request is the seat's own, from the session named, or None for an admin's."""
    if who.role != Role.SEAT or who.name != name:
        return None
    return dispatch.Own(checked.epoch, checked.session, checked.sent)


@router.patch(
    "/v1/seats/{name}",
    tags=["seats"],
    responses={
        **errors(401, 403),
        409: {
            "model": Problem,
            "description": "`derived`: the write would change status, item or owner, which follow the seat's"
            " items; `stale-session`: the seat's own write came from a session the Desk has ended.",
        },
    },
)
def patch_seat(conn: Conn, who: Who, name: str, body: SeatPatch, checked: Guarded = UNGUARDED) -> Seat:
    """Created on first report. A seat writes only turn, task and waiting_on on its own row, which
    renews its lease; Josui sets its lane. Status, item and owner (Scott's manual hold) are what the
    seat's open item says: a write that would change one is 409 (assign, claim, update or wrap the
    item instead). `since` is the Desk's: it moves when status does. The Desk infers what happened in
    the seat from the report: a turn starting acknowledges Josui's item, unless it is Scott's first
    typed prompt (turn active with a task), which hands an unstarted item back and opens his manual
    item, holding the seat; a /clear (task null) ends what the session held."""
    own_seat(who, name)
    fields = body.model_dump(exclude_unset=True)
    refused = sorted(set(fields) - SEAT_ROW_FIELDS)
    if refused and not who.admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"a seat may not set: {', '.join(refused)}")
    current = store.get_seat(conn, name) or {**store.SEAT_DEFAULTS, "status": "free"}
    derived = sorted(key for key in OCCUPANCY if key in fields and fields[key] != current[key])
    if derived:
        raise ProblemError(
            status.HTTP_409_CONFLICT,
            f"{', '.join(derived)} follow the seat's items: change the item",
            "derived",
        )
    fields = {key: value for key, value in fields.items() if key not in OCCUPANCY}
    try:
        return Seat.model_validate(
            dispatch.report_seat(conn, name, fields, who.name, _own(who, name, checked))
        )
    except store.Conflict as error:
        raise _conflict(error) from error


@router.post(
    "/v1/seats/{name}/session",
    tags=["seats"],
    responses={
        **errors(401, 403),
        409: {
            "model": Problem,
            "description": "`stale-session`: a resume of a session the Desk has ended (its lease ran out, or"
            " a newer session started), or a rejoin of a session the seat has had before; the session must"
            " not act on what it remembers.",
        },
    },
)
def start_session(conn: Conn, who: Who, name: str, body: SessionStart) -> SessionStarted:
    """The seat's SessionStart hook. A new session (startup, clear) becomes the seat's current one,
    which every later request names as X-Ashigaru-Session, at the next epoch, and ends the one
    before: Josui's item it was working is blocked (cleared before its wrap), Scott's hold ends on a
    clear, and the task is dropped for the new session's first typed prompt to set. A resume stays
    the seat's current session while its lease is live; any other resume is 409 stale-session, and
    the session must not act on what it remembers. A `rejoin` (a1709) registers a new session whose
    SessionStart request ran out of time: a no-op for the seat's current session, and 409
    stale-session for one the seat has had. The epoch answered is for 5.0 clients."""
    own_seat(who, name)
    try:
        epoch, seat = dispatch.start_session(conn, name, body, who.name)
    except store.Conflict as error:
        raise _conflict(error) from error
    return SessionStarted(epoch=epoch, seat=Seat.model_validate(dispatch.seat(conn, name)))


NEXT_TICK = 2.0
"""Seconds between a waiting seat's looks at the queue."""


@router.post(
    "/v1/seats/{name}/next",
    tags=["seats"],
    response_model=NextItem,
    responses={**errors(401, 403, 409), 204: {"description": "No work yet, or the switch is off."}},
)
async def next_item(
    request: Request, conn: Conn, who: Who, name: str, query: Annotated[NextWait, Query()]
) -> NextItem | Response:
    """The seat's `next` hook: claim the oldest queued auto item in the seat's lane whose `after` items
    are done, waiting up to `wait` seconds for one while the seat is idle. 204 when none came, the
    `autodispatch` mark is not `on`, or the client went away (nothing is claimed for a seat no longer
    listening, and a claim made as it left is handed back); 409 when the seat cannot take work, its
    `code` saying why: busy or held (for now: ask again later), unseen or no-lane, or stale-session for
    a session the Desk has ended. Asking renews the seat's lease. The seat's next turn acknowledges a
    claim; one not acknowledged in ACK_AFTER goes back to the queue. An item that would be a second
    seat on another item's PR is never claimed (dispatch.one_seat): the next ready one is. A busy seat
    whose auto item has gone `stalled` is answered once per stall with that item and a nudge as its `brief`
    (`dispatch.nudge`), which wakes the seat as a brief does; nothing is claimed. An idle seat's own
    wrap comes first (`dispatch.self_wrap`): an auto item that landed is answered with the /cc seat
    brief and moves to `wrapping`; once its CC-DONE is CLEAR_GRACE old, with `clear` and no brief, for
    the hook to type /clear, until the new session that closes the item starts."""
    own_seat(who, name)
    if name == dispatch.PRIME_SEAT:
        return await _prime_next(request, conn, query.wait)
    headers = request.headers
    own = _own(
        who, name, guard(epoch=headers.get("X-Ashigaru-Epoch"), session=headers.get("X-Ashigaru-Session"))
    )
    try:
        if own:
            await run_in_threadpool(dispatch.check_in, conn, name, own)
    except store.Conflict as error:
        raise _conflict(error) from error
    loop = asyncio.get_running_loop()
    until = loop.time() + query.wait
    while True:
        if await request.is_disconnected():
            return Response(status_code=status.HTTP_204_NO_CONTENT)
        try:
            item = await run_in_threadpool(dispatch.next_item, conn, name, own)
        except store.Conflict as error:
            raise _conflict(error) from error
        if item is not None and await request.is_disconnected():
            await run_in_threadpool(dispatch.hand_back, conn, item, name)
            return Response(status_code=status.HTTP_204_NO_CONTENT)
        if item is not None:
            return _seat_brief(conn, item)
        if loop.time() + NEXT_TICK > until:
            return Response(status_code=status.HTTP_204_NO_CONTENT)
        await asyncio.sleep(NEXT_TICK)


def _seat_brief(conn: Conn, item: dict[str, Any]) -> NextItem:
    """What `next` hands the seat with the item: its due /clear, the /cc seat brief of a landed item, a
    nudge for a stall, else the Desk's brief."""
    if item.get("clear"):
        return NextItem(item=Item.model_validate(item), clear=True)
    if item.get("wrap_brief"):
        return NextItem(item=Item.model_validate(item), brief=dispatch.wrap_brief(item))
    if item.get("nudge"):
        return NextItem(item=Item.model_validate(item), brief=dispatch.nudge_brief(item))
    fixed = store.get_item(conn, item["fixes"]) if item.get("fixes") else None
    return NextItem(item=Item.model_validate(item), brief=dispatch.brief(item, fixed))


async def _prime_next(request: Request, conn: Conn, wait: float) -> NextItem | Response:
    """Prime's `next`: no work is claimed for Prime; it waits up to `wait` for a wake
    (dispatch.prime_wake) and hands it back as the brief that rewakes Prime's session."""
    loop = asyncio.get_running_loop()
    until = loop.time() + wait
    while not await request.is_disconnected():
        brief = await run_in_threadpool(dispatch.prime_wake, conn, None, request.app.state.waiters.required)
        if brief is not None:
            return NextItem(brief=brief)
        if loop.time() + NEXT_TICK > until:
            break
        await asyncio.sleep(NEXT_TICK)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


PANE_TICK = 1.0
"""Seconds between a pane poll's looks for an action or a watch."""


def pane_seat(who: Quiet, name: str) -> str:
    """The seat named, for its own key or an admin's."""
    own_seat(who, name)
    return name


@router.post("/v1/seats/{name}/pane", tags=["seats"], responses=errors(401, 403, 422))
async def pane(
    request: Request,
    conn: Conn,
    name: Annotated[str, Depends(pane_seat)],
    body: PaneReport,
    query: Annotated[PaneWait, Query()],
) -> PaneOrder:
    """The seat's `ashigaru pane`: it reports the last action's outcome and, while watched, the pane's
    text, and is answered the next action Scott asked for (panes.take), or, waiting up to `wait` seconds
    for one, none. `watch` says Scott's page for the seat is open, so the seat sends its pane; a Vertex
    seat is `private`, never watched, and any text it sends is dropped. It renews no lease."""
    if body.done is not None:
        await run_in_threadpool(panes.done, conn, name, body.done.id, body.done.error)
    if body.screen is not None:
        await run_in_threadpool(panes.shot, conn, name, body.screen)
    loop = asyncio.get_running_loop()
    until = loop.time() + query.wait
    while not await request.is_disconnected():  # nothing is taken for a seat no longer listening
        action = await run_in_threadpool(panes.take, conn, name)
        watched = await run_in_threadpool(panes.watched, conn, name)
        if action is not None or watched or loop.time() + PANE_TICK > until:
            return PaneOrder.model_validate(
                {"action": action, "watch": watched, "private": panes.private(name)}
            )
        await asyncio.sleep(PANE_TICK)
    return PaneOrder(private=panes.private(name))


@router.post(
    "/v1/seats/{name}/usage",
    tags=["seats"],
    responses={
        **errors(401, 403),
        409: {
            "model": Problem,
            "description": "`stale-session`: the seat's own report came from a session the Desk has ended;"
            " nothing is booked and the lease is not renewed.",
        },
    },
)
def report_usage(conn: Conn, who: Who, name: str, body: UsageReport, checked: Guarded = UNGUARDED) -> Seat:
    """From the seat's hooks and status line: model, billing source, context, session tokens, and the
    session's running cost, of which the increase since the last report is booked to today's spend.
    A seat's lane decides its billing over the report's, so a seat key cannot pick what it bills. A
    seat's own report renews its lease; from a session the Desk has ended it is 409 stale-session."""
    own_seat(who, name)
    try:
        found = dispatch.report_usage(conn, name, body.model_dump(), _own(who, name, checked))
    except store.Conflict as error:
        raise _conflict(error) from error
    return Seat.model_validate(found)


@router.get("/v1/usage", tags=["views"], responses=errors(401))
def usage(conn: Conn, who: Who) -> Usage:
    """`ashigaru usage`: per seat context, tokens, turn time and model; spend by billing source today
    and this month (UTC), against the limits Josui set."""
    return Usage.model_validate(dispatch.usage(conn))


@router.put("/v1/billing/{billing}", tags=["views"], responses=errors(401, 403))
def set_limits(conn: Conn, who: Admin, billing: Billing, body: BillingLimits) -> Usage:
    """Admin: the daily and monthly limits `usage` reports spend against. Null clears one."""
    dispatch.set_limits(conn, billing, body.model_dump())
    return Usage.model_validate(dispatch.usage(conn))


@router.get("/v1/outcomes", tags=["views"], responses=errors(401))
def outcomes(conn: Conn, who: Who) -> list[OutcomeRow]:
    """`ashigaru outcomes`: each outcome with its stories' total, done, blocked and open counts."""
    return [OutcomeRow.model_validate(row) for row in dispatch.outcomes(conn)]


@router.post("/v1/items/{item_id}/assign", tags=["items"], responses=errors(401, 403, 404, 409, 412, 422))
def assign(conn: Conn, who: Admin, item_id: str, body: Assign, checked: Guarded = UNGUARDED) -> Item:
    """Admin: give an open item whose `after` items are all done to a seat, in the seat's current
    session. With no seat named, picks the seat in the lane that has been free longest, is idle and
    up (its lease live) and is not held by Scott; 409 when none is, or the seat named is missing. An
    item another seat holds is 409 `taken` unless If-Match names the version read; then that seat
    loses it, and if it was under way, its session. 422 `second-seat-prohibited` for an item that works
    on another item's PR (dispatch.one_seat)."""
    try:
        dispatch.assign(conn, item_id, body.model_dump(), who.name, checked.version)
    except KeyError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such item") from error
    except store.Conflict as error:
        raise _conflict(error) from error
    return Item.model_validate(store.get_item(conn, item_id))


@router.post("/v1/items/{item_id}/wrap", tags=["items"], responses=errors(401, 403, 404, 409, 412))
def wrap(conn: Conn, who: Admin, item_id: str, body: WrapUp, checked: Guarded = UNGUARDED) -> Item:
    """Admin: `wrapping` records that /cc seat was sent. `cleared` (the default) refuses with 409
    until the item is memorized (CC-DONE) or `learned` is sent, and while its seat is mid-turn,
    unless `force`; then it clears the wrap and closes an open item in `state`, freeing the seat.
    Forced or not, 409 while an up seat holding the item has started no session since it took it:
    the /clear has not landed, and the item stays `wrapping`. A forced close without the clear ends
    the seat's session. Closing as done or wontdo with the item's PR or own subject open is 409
    `pr-open` unless `force` comes with a non-empty `reason`, which is added to the note."""
    try:
        dispatch.wrap(conn, item_id, body.model_dump(), who.name, checked.version)
    except KeyError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such item") from error
    except dispatch.Refused as error:
        raise ProblemError(status.HTTP_409_CONFLICT, str(error), "not-ready") from error
    except store.Conflict as error:
        raise _conflict(error) from error
    return Item.model_validate(store.get_item(conn, item_id))


@router.post("/v1/items/{item_id}/claim", tags=["items"], responses=errors(401, 403, 404, 409, 412, 422))
def claim(conn: Conn, who: Who, item_id: str, checked: Guarded = UNGUARDED) -> Item:
    """desk_claim: the calling seat takes a queued, unowned, auto item in its lane whose `after` items
    are done. Atomic: of two seats claiming one item, one gets 409. The seat must be free, unheld and
    in a lane; an item with no lane is never claimed, only assigned. Josui Prime claims an auto item to
    work it itself (dispatch.prime_claim): working on no seat, so Prime's own seat keeps Scott's hold. 422
    `second-seat-prohibited` for an item that works on another item's PR (dispatch.one_seat)."""
    if who.role != Role.SEAT and who.name != dispatch.PRIME_SEAT:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only a seat or Prime claims; an admin assigns")
    try:
        if who.name == dispatch.PRIME_SEAT:
            dispatch.prime_claim(conn, item_id, who.name, checked.version)
        else:
            dispatch.claim(conn, item_id, who.name, _own(who, who.name, checked), checked.version)
    except KeyError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such item") from error
    except store.Conflict as error:
        raise _conflict(error) from error
    return Item.model_validate(store.get_item(conn, item_id))


@router.get("/v1/releases", tags=["releases"], responses=errors(401))
def list_releases(
    conn: Conn, who: Who, include_ended: Annotated[bool, Query(alias="all")] = False
) -> list[Release]:
    """`ashigaru release`: the release leases in flight, one per repo at most, newest first; `all` adds
    the ended ones, the newest 200 in all."""
    return [Release.model_validate(row) for row in releases.leases(conn, include_ended)]


@router.post(
    "/v1/releases",
    tags=["releases"],
    status_code=status.HTTP_201_CREATED,
    responses=errors(401, 403, 404, 409),
)
def start_release(conn: Conn, who: Admin, body: ReleaseStart) -> Release:
    """Admin: take the repo's release lease for the version, carrying the item (the triaged parent it
    ships, whose `(aN)` the release PR's title carries). 409 `release-in-flight` while the repo has
    one, naming it; 409 `children-open` while the item has an open child. The lease ends when that PR
    merges or closes, or with DELETE. The workflow_dispatch stays outside the Desk for now
    (releases.Dispatch is where it goes)."""
    try:
        lease = releases.take(conn, body.model_dump(), who.name)
    except KeyError as error:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such item") from error
    except store.Conflict as error:
        raise _conflict(error) from error
    return Release.model_validate(lease)


@router.delete("/v1/releases/{repo:path}", tags=["releases"], responses=errors(401, 403, 404))
def end_release(conn: Conn, who: Admin, repo: str, merged: bool = False) -> Release:
    """Admin, `ashigaru release --end`: end the repo's lease in flight by hand (`ended_why` ended); with
    `merged` (`--merged`), as released, for a release PR that merged where the Desk did not see it, so
    its item may close done. 404 when it has none."""
    with store.transaction(conn):
        held = releases.in_flight(conn, repo)
        why = "merged" if merged else "ended"
        ended = releases.end(conn, held["id"], who.name, why) if held else None
    return Release.model_validate(_found(ended, "release in flight for that repo"))


MarkName = Annotated[str, PathParam(pattern=MARK_NAME, description="e.g. sweep")]


@router.get("/v1/marks/{name}", tags=["views"], responses=errors(401, 404))
def get_mark(conn: Conn, who: Who, name: MarkName) -> Mark:
    """A named watermark, such as `sweep`: how far the last sweep reached. 404 until first set."""
    return Mark.model_validate(_found(store.get_mark(conn, name), "mark"))


@router.put("/v1/marks/{name}", tags=["views"], responses=errors(401, 403))
def set_mark(conn: Conn, who: Admin, name: MarkName, body: MarkSet) -> Mark:
    """Admin: set a watermark, replacing its value; the Desk stamps when and by whom."""
    store.set_mark(conn, name, body.value, who.name)
    return Mark.model_validate(store.get_mark(conn, name))


@router.get("/v1/identities", tags=["identities"], responses=errors(401, 403))
def list_identities(conn: Conn, who: Admin) -> list[Identity]:
    return [Identity.model_validate(row) for row in store.list_identities(conn)]


@router.post(
    "/v1/identities",
    tags=["identities"],
    status_code=status.HTTP_201_CREATED,
    responses=errors(401, 403, 409),
)
def create_identity(conn: Conn, who: Admin, body: IdentityCreate) -> Identity:
    try:
        return Identity.model_validate(store.create_identity(conn, body.name, body.role))
    except store.Conflict as error:
        raise _conflict(error) from error


@router.delete("/v1/identities/{name}", tags=["identities"], responses=errors(401, 403, 404, 409))
def retire_identity(conn: Conn, who: Admin, name: str) -> Identity:
    """Admin: retire an identity, as the Worker does when it removes a seat. Its keys and MCP codes
    are revoked and its seat leaves the board; its items and events keep its name. 409 while its seat
    holds open work. A later POST /v1/identities of the same name brings it back with no keys."""
    try:
        with store.transaction(conn):
            retired = store.retire_identity(conn, name)
    except store.Conflict as error:
        raise _conflict(error) from error
    return Identity.model_validate(_found(retired, "identity"))


def own_seat(who: auth.Caller, name: str) -> None:
    if not (who.admin or (who.role == Role.SEAT and who.name == name)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"{who.name} may not write seat {name}")


def self_or_admin(who: auth.Caller, name: str) -> None:
    if not (who.admin or who.name == name):
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"{who.name} may not manage keys of {name}")


@router.get("/v1/identities/{name}/keys", tags=["identities"], responses=errors(401, 403))
def list_keys(conn: Conn, who: Who, name: str) -> list[ApiKey]:
    """Key metadata only; secrets are never stored."""
    self_or_admin(who, name)
    return [ApiKey.model_validate(row) for row in store.list_keys(conn, name)]


@router.post(
    "/v1/identities/{name}/keys",
    tags=["identities"],
    status_code=status.HTTP_201_CREATED,
    responses=errors(401, 403, 404),
)
def mint_key(conn: Conn, who: Admin, name: str, body: KeyCreate) -> MintedKey:
    """Admin only. The token is in this response and nowhere else."""
    _found(store.get_identity(conn, name), "identity")
    key_id, token = auth.mint(conn, name, body.label)
    return MintedKey.model_validate({**_found(store.get_key(conn, key_id), "key"), "token": token})


@router.delete("/v1/identities/{name}/keys/{key_id}", tags=["identities"], responses=errors(401, 403, 404))
def revoke_key(conn: Conn, who: Who, name: str, key_id: str) -> ApiKey:
    """An admin revokes any key; an identity its own. Takes effect on the next request."""
    self_or_admin(who, name)
    key = store.get_key(conn, key_id)
    if key is None or key["identity"] != name:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "no such key")
    store.revoke_key(conn, key_id)
    return ApiKey.model_validate(store.get_key(conn, key_id))


def create_app(
    db_path: str | Path,
    trusted_proxies: Sequence[str] = (),
    webhook_secrets: Mapping[str, Sequence[bytes]] | None = None,
    forge_tokens: Mapping[str, Token] | None = None,
    forge_authors: Mapping[str, Sequence[str]] | None = None,
) -> FastAPI:
    """The service over one SQLite file, migrated before the first request.

    The client address and scheme come from X-Forwarded-For and X-Forwarded-Proto only when the
    request arrives from one of `trusted_proxies` (addresses or CIDRs); with none, never.
    `webhook_secrets` maps a forge adapter's name to its secrets; with none, every delivery is refused.
    `forge_tokens` maps it to an API token (or a source of one) for permission checks and required
    checks; with none, all
    intake is held and no commit's CI is success.
    `forge_authors` maps it to accounts whose own subjects are trusted as a writer's: the app's bot.
    `app.state.forges` maps it to its adapter, unbound (forges.FORGES), so a hosted forge takes
    nothing until serve sets it to the bound ones (forges.bound: its URL and scope).
    `app.state.ui_front` is the secret the WireGuard vhost sets in X-Ashigaru-Front; only a request
    carrying it sees the web UI at /ui, and with none (serve sets it from ASHIGARU_UI_FRONT_SECRET)
    every /ui path is 404.
    A `sweep.Sweeper` set as `app.state.sweeper` before startup runs while the app does (serve sets
    one when the forge has a token and an org); with none, nothing is swept. A `reconcile.Reconciler`
    set as `app.state.reconciler` runs the same way (serve always sets one), and a `phone.Phone` as
    `app.state.phone` (serve sets one when the ASHIGARU_MATRIX_* settings are all there).
    `app.state.rule_oidc` checks the CI jobs' OIDC tokens that ask Scott about a rule change
    (rules.Workflow; serve sets the default forge's for its org); with none, only a Desk key reads them.
    """
    from . import (
        mcp,  # imported here: its tools call this module's routes
        rules,
        ui,
        webhooks,
    )
    from .forges import DEFAULT, FORGES
    from .mcp import routes as mcp_routes

    conn = store.connect(db_path)
    store.migrate(conn)
    conn.close()
    mcp_lifespan, mcp_route = mcp.install(db_path)

    @contextlib.asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        finisher = writeback.Finisher(app.state.db_path, app.state.forges, app.state.forge_tokens)
        merger = writeback.Finisher(
            app.state.db_path, app.state.forges, app.state.forge_tokens, automerge.run, automerge.KICKS
        )

        cutter = writeback.Finisher(
            app.state.db_path,
            app.state.forges,
            app.state.forge_tokens,
            cuts.trusting(app.state.forge_authors),
            cuts.KICKS,
        )
        timers = [
            asyncio.create_task(each.loop())
            for each in (app.state.sweeper, app.state.reconciler, app.state.phone, finisher, merger, cutter)
            if each
        ]
        try:
            if mcp_lifespan is None:
                yield
            else:
                async with mcp_lifespan(app):
                    yield
        finally:
            for timer in timers:
                timer.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await timer

    app = FastAPI(
        title="Ashigaru Desk",
        version=VERSION,
        description="One queue for every source of change, one owner per item (docs/design/ashigaru-3.md).",
        lifespan=lifespan,
    )
    app.state.sweeper = None
    app.state.reconciler = None
    app.state.phone = None
    app.state.rule_oidc = None
    app.state.db_path = str(db_path)
    app.state.webhook_secrets = webhooks.secrets(webhook_secrets or {})
    app.state.forge_tokens = dict(forge_tokens or {})
    app.state.forge_authors = {forge: frozenset(names) for forge, names in (forge_authors or {}).items()}
    app.state.forges = dict(FORGES)
    app.state.waiters = ci.Waiters(ci.from_forge(FORGES[DEFAULT], app.state.forge_tokens.get(DEFAULT, "")))
    app.add_exception_handler(ProblemError, _problem)
    app.include_router(router)
    app.include_router(webhooks.router)
    app.include_router(rules.router)
    app.include_router(mcp_routes.router)
    ui.mount(app)
    app.state.mcp = mcp_route is not None
    if mcp_route is not None:
        app.router.routes.append(mcp_route)
    if trusted_proxies:
        app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=list(trusted_proxies))
    return app
