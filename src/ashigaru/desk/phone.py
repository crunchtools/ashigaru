"""Scott's phone: the Desk sends an L's approval ask itself and takes his one-word answer back, and
the same for a change to his rules (rules.py).

A verdict that leaves an L waiting for Scott carries the text that asks him (`extra.triage.phone`,
triage.phone_ask). Every EVERY seconds, one pass (`run`):

1. reads the room since the last pass (/sync, from the `phone` mark) and takes each answer of
   Scott's (`answer`): "yes" or "no", alone or with the item's id ("yes a2246"). A bare word answers
   an ask only when the Desk's last message in the room was that ask and no other waits on him: the
   room is the one his texts to Josui Prime arrive in, so a bare word after someone else spoke is not
   the Desk's, and one after the Desk's own reply, or with two asks out, is ambiguous, so the Desk
   asks which. An answer applies as
   triage's `reply` (triage.ruling), relayed by the Desk, and the Desk says what it did. The first
   pass only finds where the room is: nothing said before the Desk was watching is an answer;
2. sends each ask not yet sent (`asks`) and records it (`sent`) on the item. Its transaction id is
   the item and its verdict's time, so a pass that dies between the send and the record sends it
   again only as the same message, which the homeserver drops;
3. reruns the scott-rules check of each rule change he answered (`rerun`), so it reads his answer.

A rule change's ask has the id `r<n>`, an item's `a<n>`; both wait on him the same way. His answer to
a rule change approves or declines that one PR head and nothing else: no API, CLI or MCP route does.

The room is the one Josui's RCS bridge carries to Scott's phone; the Desk posts as its own bot, whose
token is kept in OpenBao and mounted into the container as a file. Without the homeserver, the room,
the token and Scott's ID (serve's ASHIGARU_MATRIX_* settings), nothing is sent, and Prime relays
Scott's answer by hand (`ashigaru triage --reply`), as before.
"""

import asyncio
import dataclasses
import http.client
import ipaddress
import json
import logging
import re
import sqlite3
import urllib.parse
from collections.abc import Callable, Iterable
from http import HTTPStatus
from typing import Any, Protocol

from starlette.concurrency import run_in_threadpool

from . import rules, store, triage
from .model import State, TriageRequest

EVERY = 60.0
"""Seconds between passes: an answer from his phone lands within a minute."""
ACTOR = "desk"
MARK = "phone"
"""The mark holding where the room was read to, and whether the Desk spoke last."""
TIMEOUT = 20.0
PAGE = 50
"""The most of the room's new messages one pass reads: a minute of Scott's texts is far fewer."""
ANSWER = re.compile(r"^\s*(?P<word>yes|y|no|n)\b[\s.!,]*(?P<item>[ar]\d+)?[\s.!]*$", re.IGNORECASE)
"""An answer: the one word, then the ask's id if he named it. Anything else is not for the Desk."""
YES = ("yes", "y")
LOG = logging.getLogger(__name__)

ASKS = f"""
    SELECT *, {store.VERSION} FROM items
    WHERE state = 'triage' AND json_extract(extra, '$.triage.awaiting') = 'approval'
      AND json_extract(extra, '$.triage.phone') IS NOT NULL
    ORDER BY created_at, id
"""
"""Every item waiting on Scott's answer to a phone ask, sent or not."""


@dataclasses.dataclass(frozen=True)
class Settings:
    homeserver: str
    room: str
    token: str = dataclasses.field(repr=False)
    scott: str
    """Scott's ID in the room: the bridge's stand-in for his number."""
    every: float = EVERY


class Room(Protocol):
    """The one room, as a pass uses it: `sync` returns its new messages, oldest first, and where to read
    from next; `send` posts a text and returns its event id."""

    def sync(self, since: str | None) -> tuple[list[dict[str, Any]], str]: ...

    def send(self, text: str, txn: str) -> str: ...

    def me(self) -> str: ...


Rerun = Callable[[str, str], None]
"""Rerun the scott-rules check on a repo's commit; raises when the forge refuses."""


class Unsafe(ValueError):
    """A homeserver the bot's token may not be sent to: not https, and not a local address."""


def checked(homeserver: str) -> str:
    """The homeserver, if the token may go to it: https, or http to a loopback or private address (the
    bridge's local homeserver on its podman network). Unsafe otherwise."""
    url = urllib.parse.urlsplit(homeserver)
    if url.scheme == "https" and url.hostname:
        return homeserver
    try:
        local = url.scheme == "http" and ipaddress.ip_address(url.hostname or "").is_private
    except ValueError:
        local = False
    if not local:
        raise Unsafe(f"{homeserver}: the token goes only over https, or over http to a local address")
    return homeserver


class Matrix:
    """Room over the Matrix client-server API, standard library only."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.base = checked(settings.homeserver).rstrip("/") + "/_matrix/client/v3"
        self._me: str | None = None

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """One request to the homeserver named, over http.client, which follows no redirect: the token
        never leaves for another host. Raises OSError on any answer but 200."""
        url = urllib.parse.urlsplit(self.base + path)
        kind = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
        connection = kind(url.netloc, timeout=TIMEOUT)
        headers = {"Authorization": f"Bearer {self.settings.token}", "Content-Type": "application/json"}
        try:
            payload = json.dumps(body).encode() if body is not None else None
            connection.request(method, url.path + (f"?{url.query}" if url.query else ""), payload, headers)
            response = connection.getresponse()
            answered = response.read()
        finally:
            connection.close()
        if response.status != HTTPStatus.OK:
            raise OSError(f"{method} {url.path}: {response.status} {answered[:200]!r}")
        return dict(json.loads(answered))

    def me(self) -> str:
        if self._me is None:
            self._me = str(self._call("GET", "/account/whoami")["user_id"])
        return self._me

    def sync(self, since: str | None) -> tuple[list[dict[str, Any]], str]:
        room = {"rooms": [self.settings.room], "timeline": {"types": ["m.room.message"], "limit": PAGE}}
        shape = {"room": room, "presence": {"types": []}, "account_data": {"types": []}}
        query = {"timeout": "0", "filter": json.dumps(shape)} | ({"since": since} if since else {})
        found = self._call("GET", "/sync?" + urllib.parse.urlencode(query))
        joined = found.get("rooms", {}).get("join", {}).get(self.settings.room, {})
        return list(joined.get("timeline", {}).get("events", [])), str(found["next_batch"])

    def send(self, text: str, txn: str) -> str:
        room, txn = (urllib.parse.quote(part, safe="") for part in (self.settings.room, txn))
        body = {"msgtype": "m.text", "body": text}
        return str(self._call("PUT", f"/rooms/{room}/send/m.room.message/{txn}", body)["event_id"])


# A pass


def _mark(conn: sqlite3.Connection) -> dict[str, Any]:
    found = store.get_mark(conn, MARK)
    return json.loads(found["value"]) if found else {}


def asks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every item waiting on Scott's answer to a phone ask, oldest first."""
    return [store.decode(row) for row in conn.execute(ASKS).fetchall()]


def txn(item: dict[str, Any]) -> str:
    """The send's transaction id: one per verdict, so a resend is the same message."""
    return f"{item['id']}-{item['extra']['triage']['at']}"


def sent(conn: sqlite3.Connection, item_id: str, event: str) -> None:
    """Record the ask sent on the item, unless its verdict changed meanwhile. The caller holds the
    transaction."""
    item = store.get_item(conn, item_id)
    if item is None or item["state"] != State.TRIAGE or "phone" not in item["extra"].get("triage", {}):
        return
    record = item["extra"]["triage"] | {"phone_sent": {"at": store.now(), "event": event}}
    store.update_item(conn, item_id, {"extra": {**item["extra"], "triage": record}}, ACTOR, source="phone")


@dataclasses.dataclass
class Last:
    """Who spoke last in the room: the Desk (`desk`), and if its message was an ask, whose (`ask`)."""

    desk: bool = False
    ask: str | None = None


def _chosen(conn: sqlite3.Connection, named: str, last: Last) -> tuple[str | None, str | None]:
    """The ask an answer is for, else what the Desk says back instead (None: it was not for the Desk)."""
    waiting = list(_asked(conn).values())
    if named:
        return (
            (named, None) if named in waiting else (None, f"{named} is not waiting on you: nothing changed.")
        )
    if not last.desk or not waiting:
        return None, None  # a bare yes to whoever spoke last, not to the Desk
    if waiting == [last.ask]:
        return waiting[0], None
    return None, f"Which one? Reply yes or no with its number: {', '.join(waiting)}."


def _ruled(conn: sqlite3.Connection, approval: str, word: str) -> str:
    """His answer to a rule change: that head approved or declined, its check rerun after the pass."""
    yes = word.lower() in YES
    store.rule_answered(conn, int(approval.removeprefix(rules.ID)), yes, triage.SCOTT)
    return f"Got it: {approval} {'approved' if yes else 'declined'}; its check runs again."


def answer(conn: sqlite3.Connection, body: str, last: Last) -> str | None:
    """Apply one message of Scott's, if it is an answer: what the Desk says back, else None. The caller
    holds the transaction."""
    said = ANSWER.match(body)
    if said is None:
        return None
    named, instead = _chosen(conn, (said["item"] or "").lower(), last)
    if named is None:
        return instead
    if named.startswith(rules.ID):
        return _ruled(conn, named, said["word"])
    chosen = store.get_item(conn, named)
    if chosen is None:
        return f"{named} is not waiting on you: nothing changed."
    try:
        fields = triage.ruling(conn, chosen, TriageRequest.model_validate({"reply": said["word"]}), ACTOR)
    except (triage.Unfit, store.Conflict) as error:
        return f"Could not apply that to {chosen['id']}: {error}"
    store.update_item(conn, chosen["id"], fields, ACTOR, source="triage")
    done = "queued" if fields.get("state") == State.QUEUED else "closed"
    return f"Got it: {chosen['id']} {done}."


def _asked(conn: sqlite3.Connection) -> dict[str, str]:
    """Each sent ask's event, and what it asks about: an item, then a rule change, oldest first."""
    items = {
        item["extra"]["triage"]["phone_sent"]["event"]: item["id"]
        for item in asks(conn)
        if "phone_sent" in item["extra"]["triage"]
    }
    return items | {
        row["sent_event"]: f"{rules.ID}{row['id']}" for row in store.rule_asks(conn) if row["sent_event"]
    }


def _spoke(event: dict[str, Any], me: str, asked: dict[str, str]) -> Last:
    """Who spoke last once `event` is said: the Desk, with the item if it was an ask, or someone else."""
    if event.get("sender") != me:
        return Last()
    return Last(desk=True, ask=asked.get(str(event.get("event_id"))))


def heard(
    conn: sqlite3.Connection, events: Iterable[dict[str, Any]], me: str, scott: str, last: Last
) -> tuple[list[str], Last]:
    """Take Scott's answers among the room's new messages, in order: what the Desk says back to each,
    and who spoke last after them. The caller holds the transaction."""
    replies, asked = [], _asked(conn)
    for event in events:
        sender, content = event.get("sender"), event.get("content") or {}
        if sender == scott and content.get("msgtype") == "m.text":
            reply = answer(conn, str(content.get("body", "")), last)
            if reply is not None:
                replies.append(reply)
        last = _spoke(event, me, asked)
    return replies, last


def rerun(conn: sqlite3.Connection, again: Rerun | None) -> list[str]:
    """Rerun the check of each rule change Scott answered, once: the rule changes whose check it reran.
    A refusal is kept on the approval and logged, never retried: Scott reruns it by hand."""
    done = []
    for row in store.rule_reruns(conn):
        error = _rerun_one(row, again)
        if error is None:
            done.append(f"{rules.ID}{row['id']}")
        with store.transaction(conn):
            store.rule_rerun(conn, row["id"], error)
    return done


def _rerun_one(row: dict[str, Any], again: Rerun | None) -> str | None:
    """Rerun one approval's check: None when it ran, else why not, logged."""
    if again is None:
        return _refused(row, "the Desk has no App to rerun checks with")
    try:
        again(row["repo"], row["sha"])
    except (OSError, ValueError) as failed:
        return _refused(row, failed)
    return None


def _refused(row: dict[str, Any], failed: str | Exception) -> str:
    """Log why a check was not rerun, and return it to keep on the approval."""
    why = str(failed)[:500] or type(failed).__name__
    LOG.error(
        "could not rerun %s on %s %s: %s (the App needs Actions: write)",
        rules.CHECK,
        row["repo"],
        row["sha"],
        why,
    )
    return why


def _send_rules(conn: sqlite3.Connection, room: Room) -> list[str]:
    sent_now = []
    for row in store.rule_asks(conn):
        if row["sent_event"] is None:
            event = room.send(rules.ask_text(row), f"{rules.ID}{row['id']}")
            with store.transaction(conn):
                store.rule_sent(conn, row["id"], event)
            sent_now.append(f"{rules.ID}{row['id']}")
    return sent_now


def run(db_path: str, room: Room, scott: str, again: Rerun | None = None) -> dict[str, list[str]]:
    """One pass: take Scott's answers, send the asks not yet sent, then rerun the checks of the rule
    changes he answered (`again`). What it applied, sent and reran."""
    conn = store.connect(db_path)
    try:
        me = room.me()
        mark = _mark(conn)
        events, since = room.sync(mark.get("since"))
        with store.transaction(conn):
            first = "since" not in mark
            last = Last(**mark.get("last", {}))
            replies, last = heard(conn, [] if first else events, me, scott, last)
            if first:  # where the room is, nothing more: what came before is not an answer
                last = _spoke(events[-1], me, _asked(conn)) if events else Last()
            mark = {"since": since, "last": dataclasses.asdict(last)}
            store.set_mark(conn, MARK, json.dumps(mark), ACTOR)
        done: dict[str, list[str]] = {"replied": replies, "sent": [], "reran": rerun(conn, again)}
        for n, text in enumerate(replies):
            room.send(text, f"reply-{since}-{n}")
        pending = [item for item in asks(conn) if "phone_sent" not in item["extra"]["triage"]]
        for item in pending:
            event = room.send(item["extra"]["triage"]["phone"], txn(item))
            with store.transaction(conn):
                sent(conn, item["id"], event)
            done["sent"].append(item["id"])
        done["sent"] += _send_rules(conn, room)
        return done  # what it sent comes back in the next sync, in order, and is the Desk's last word
    finally:
        conn.close()


class Phone:
    """The timer: a pass at startup, then every `settings.every` seconds; lives on the event loop."""

    def __init__(self, db_path: str, settings: Settings, room: Room, again: Rerun | None = None) -> None:
        self.db_path, self.settings, self.room, self.again = db_path, settings, room, again

    async def loop(self) -> None:
        while True:
            try:
                await run_in_threadpool(run, self.db_path, self.room, self.settings.scott, self.again)
            except Exception:  # the timer outlives any one pass; an unsent ask goes on the next
                LOG.exception("the phone pass failed")
            await asyncio.sleep(self.settings.every)
