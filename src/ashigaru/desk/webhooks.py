"""POST /webhook/<forge>, the door every forge posts to, and GET /v1/ci/wait, the long-poll on what
it brings. Only /webhook/ is reachable from the internet; Cloudflare and the proxy block the rest.

A delivery carries no API key: the named forge's adapter checks its signature
against each of that forge's configured secrets, and a delivery none verifies
(or one to a forge with no adapter or no secret) gets 401 with nothing of it
echoed. A delivery is remembered by a digest of what was signed (the forge, the
event and the body), not by a delivery id the signature does not cover, in the
same transaction as what it changed: a replay or redelivery is a no-op, and a
delivery that failed half way is processed whole when the forge retries.

Intake is held (no lane, mode manual, for Josui to assign) unless the forge
says its author may write to the repo, or until a sender who may write adds a
lane, which is a maintainer's approval. The checks run before the transaction,
so no write lock waits on the forge's API. A delivery judged against a row that moved before it
was applied (a grant would be lost) is rolled back whole, unrecorded, and judged again, up to RETRIES
times, then applied with the grants stripped: the delivery is never held by a stale judging.
"""

import dataclasses
import hashlib
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from http import HTTPStatus
from typing import Annotated, Any

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, status
from fastapi import Query as Param
from starlette.concurrency import run_in_threadpool

from . import automerge, ci, cuts, intake, store, subjects, writeback
from .api import Conn, Who, errors
from .forges import FORGES, Delivery, Forge, IntakeItem, Token, Writer
from .model import CIResult, CIWait, Kind, Problem, WebhookAck

MAX_BODY = 2 * 1024 * 1024
"""Issue, PR and CI payloads are tens of KB; nothing this Desk takes needs more."""

UNVERIFIED = "unverified delivery"
RETRIES = 3
"""How many times a delivery judged against a row that moved is judged again before it is applied
without what that judging granted."""

router = APIRouter()


def secrets(configured: Mapping[str, Sequence[bytes]]) -> dict[str, list[bytes]]:
    """Each adapter's secrets (more than one while a secret rotates), refusing a forge with no adapter."""
    unknown = sorted(set(configured) - set(FORGES))
    if unknown:
        raise ValueError(f"no forge adapter named {', '.join(unknown)}")
    return {name: [secret for secret in values if secret] for name, values in configured.items()}


async def _body(request: Request) -> bytes:
    too_large = HTTPException(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "delivery too large")
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > MAX_BODY:
        raise too_large
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY:
            raise too_large
        chunks.append(chunk)
    return b"".join(chunks)


def digest(source: str, event: str, body: bytes) -> str:
    """What a delivery is remembered by: only signed bytes, plus the route and event it came by."""
    return hashlib.sha256(b"\0".join((source.encode(), event.encode(), body))).hexdigest()


@dataclasses.dataclass(frozen=True)
class Access:
    """What judging intake asks the forge with: its API token, and the accounts (the app's own bot,
    which the forge never calls a writer) whose own subjects are trusted as a writer's. Only as an
    author: such an account's lane label approves nothing."""

    token: Token
    authors: frozenset[str] = frozenset()


def _judge(adapter: Forge, access: Access, item: IntakeItem, existing: dict[str, Any] | None) -> IntakeItem:
    """Ask the forge only what can change how the item is queued: for a new or still-held subject,
    whether its author writes (asked again while held and never trusted, at the head it was held at,
    so a failed check is retried on the next delivery), then whether an event that adds a lane, or
    a push from the held head, comes from a writer; for
    a trusted one, whether the sender of a push from the approved head, or of an event removing its
    lane, writes.
    Whether a head withdraws an approval is upsert's call, against the row it writes."""
    asked: dict[str, bool] = {}

    def writes(account: str | None) -> bool:
        if not (item.repo and account):
            return False
        if account not in asked:
            asked[account] = adapter.may_write(item.repo, account, access.token)
        return asked[account]

    def authored(account: str | None) -> bool:
        return account in access.authors or writes(account)

    if existing is None and item.closed:
        return item
    if existing is None:
        if authored(item.author):
            return dataclasses.replace(item, author_writes=True)
        approval = intake.lane(item.approves_lane)
        return dataclasses.replace(item, approved=True) if approval and writes(item.sender) else item
    if intake.held(existing):
        return _judge_held(item, existing, writes, authored)
    return _judge_trusted(item, existing, writes) if intake.trusted(existing) else item


def _judge_trusted(
    item: IntakeItem, existing: dict[str, Any], writes: Callable[[str | None], bool]
) -> IntakeItem:
    """A trusted item: a writer removing its approved lane, or pushing from its approved head."""
    extra = existing["extra"]
    unlabeled = item.revokes_lane is not None and item.revokes_lane == extra.get("approved_lane")
    if unlabeled and writes(item.sender):
        return dataclasses.replace(item, revoked=True)
    pushed = item.head_before is not None and item.head_before == extra.get("approved_head")
    return dataclasses.replace(item, pushed_by_writer=True) if pushed and writes(item.sender) else item


def _judge_held(
    item: IntakeItem,
    existing: dict[str, Any],
    writes: Callable[[str | None], bool],
    authored: Callable[[str | None], bool],
) -> IntakeItem:
    """A held item: a writer's push from the head it was held at moves that head; the author check is
    retried only at that head (a PR with no head on file, or a delivery with none, never qualifies;
    an issue has no head), never after a withdrawal; else only a writer's lane label trusts it."""
    held_head = existing["extra"].get("held_head")
    pushed = item.head is not None and item.head_before is not None and item.head_before == held_head
    pushed = pushed and writes(item.sender)
    at_held_head = pushed or (item.head is not None and item.head == held_head)
    if item.kind != Kind.STORY:
        at_held_head = True
    retry = not (intake.was_approved(existing) or intake.withdrawn(existing))
    if retry and at_held_head and authored(item.author):
        return dataclasses.replace(item, author_writes=True)
    if intake.lane(item.approves_lane) and writes(item.sender):
        return dataclasses.replace(item, approved=True)
    return dataclasses.replace(item, pushed_by_writer=True) if pushed else item


def _judged(db_path: str, adapter: Forge, access: Access, signed: str, delivery: Delivery) -> Delivery:
    """The delivery with its intake judged, unless it was already processed. Each item carries the
    version of the row it was judged against, so upsert can tell when that row moved underneath."""
    conn = store.connect(db_path)
    try:
        if store.delivery_seen(conn, adapter.name, signed):
            return delivery
        existing = [store.item_by_subject(conn, item.subject_key) for item in delivery.intake]
        versions = [store.last_event(conn, found["id"]) if found else 0 for found in existing]
        named = [
            found is None and intake.by_pr(conn, item.subject_key)
            for item, found in zip(delivery.intake, existing, strict=True)
        ]
        folds = [
            intake.may_fold(conn, found, item) for item, found in zip(delivery.intake, existing, strict=True)
        ]
        others = [
            set() if owned else intake.elsewhere(conn, item)
            for item, owned in zip(delivery.intake, named, strict=True)
        ]
    finally:
        conn.close()
    items = tuple(
        dataclasses.replace(
            item if owned else _judge(adapter, access, item, found),
            judged_at=version,
            links=fold and _writes_to(adapter, access, item.repo, item.author),
            crosses=frozenset(repo for repo in repos if _writes_to(adapter, access, repo, item.author)),
        )
        for item, found, version, owned, fold, repos in zip(
            delivery.intake, existing, versions, named, folds, others, strict=True
        )
    )
    return dataclasses.replace(delivery, intake=items)


def _writes_to(adapter: Forge, access: Access, repo: str | None, author: str | None) -> bool:
    """The author may name an item in the repo: a trusted author, or a writer there by the forge."""
    if author in access.authors:
        return True
    return bool(repo and author and adapter.may_write(repo, author, access.token))


class Stale(Exception):
    """A delivery was judged against a row that has since moved, so what the judging granted would be lost."""


def _moved(conn: sqlite3.Connection, item: IntakeItem) -> bool:
    """The item carries a grant, and the row it was judged against is no longer the row as it stands."""
    granted = item.author_writes or item.approved or item.pushed_by_writer
    if not granted or item.judged_at is None:
        return False
    found = store.item_by_subject(conn, item.subject_key)
    return item.judged_at != (store.last_event(conn, found["id"]) if found else 0)


def _apply(
    db_path: str, source: str, signed: str, delivery: Delivery, *, again: bool = False
) -> tuple[list[ci.Key], bool]:
    """Record and apply one delivery in one transaction. Returns the commits whose CI changed, and
    whether the delivery was new. With `again`, raises Stale, having recorded nothing, when an item was
    judged against a row that has moved since."""
    conn = store.connect(db_path)
    try:
        with store.transaction(conn):
            if not store.record_delivery(conn, source, signed, delivery.event):
                return [], False
            if again and any(_moved(conn, item) for item in delivery.intake):
                raise Stale
            commits = [ci.record(conn, update, source) for update in delivery.ci]
            for item in delivery.intake:
                intake.upsert(conn, item)
                if subjects.record(conn, item, "webhook"):
                    subjects.settle(conn, item.subject_key)
        return commits, True
    finally:
        conn.close()


def _name(db_path: str, adapter: Forge, token: Token, keys: list[str]) -> None:
    """Write the item's id into each subject the delivery brought, where it is due (writeback.py),
    after the answer is sent: the forge may be waiting on it (RT's scrip runs inside the ticket's
    own update), so the Desk never calls it back first. A write that fails is logged, and the next
    sweep run tries again."""
    conn = store.connect(db_path)
    try:
        writeback.name(conn, adapter, token, keys)
    finally:
        conn.close()


@router.post(
    "/webhook/{forge}",
    tags=["webhooks"],
    responses={
        400: {"model": Problem, "description": "Verified, but not a delivery the adapter can read."},
        401: {"model": Problem, "description": "No secret configured for this forge verifies the signature."},
        413: {"model": Problem, "description": "Larger than any delivery the Desk takes."},
    },
)
async def webhook(request: Request, forge: str, after: BackgroundTasks) -> WebhookAck:
    """A forge's webhook delivery, authenticated by its signature rather than an API key. CI events
    update the commit's result and wake its waiters; issue, PR, review and ticket events upsert queue
    items, record the subject's state, and settle the items it moves (subjects.py). For a forge the
    Desk writes back to, a trusted item's id is then written into its subject (writeback.py)."""
    body = await _body(request)
    adapter: Forge | None = request.app.state.forges.get(forge)
    configured: list[bytes] = request.app.state.webhook_secrets.get(forge, [])
    if adapter is None or not any(adapter.verify(request.headers, body, secret) for secret in configured):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, UNVERIFIED)
    try:
        delivery = adapter.parse(request.headers, body)
    except ValueError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error)) from error
    signed = digest(adapter.name, delivery.event, body)
    state = request.app.state
    access = Access(state.forge_tokens.get(forge, ""), state.forge_authors.get(forge, frozenset()))
    parsed, tries = delivery, 0
    while True:
        if parsed.intake:
            delivery = await run_in_threadpool(_judged, state.db_path, adapter, access, signed, parsed)
        try:
            commits, new = await run_in_threadpool(
                _apply, state.db_path, adapter.name, signed, delivery, again=tries < RETRIES
            )
            break
        except Stale:
            tries += 1
    request.app.state.waiters.notify(commits)
    if new and delivery.intake:
        writeback.kick()
    if new:
        automerge.kick()
        cuts.kick()
    if new and delivery.intake and isinstance(adapter, Writer):
        keys = [item.subject_key for item in delivery.intake]
        after.add_task(_name, state.db_path, adapter, access.token, keys)
    return WebhookAck(duplicate=not new, handled=bool(delivery.ci or delivery.intake))


@router.get("/v1/ci/wait", tags=["ci"], responses=errors(401))
async def ci_wait(request: Request, conn: Conn, who: Who, query: Annotated[CIWait, Param()]) -> CIResult:
    """desk_wait: the commit's CI result as soon as it is no longer pending, or as it stands when
    `timeout` runs out (status still `pending`; wait again). A CI webhook delivery for the commit is
    what ends the wait; the forge is asked only which checks `branch` requires and what they reported,
    before a result is success."""
    waiters: ci.Waiters = request.app.state.waiters
    return await waiters.wait(conn, query.repo, query.sha, query.timeout, query.branch)
