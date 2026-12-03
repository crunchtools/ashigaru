"""RT (Request Tracker 6): a scrip's signed POST, REST2 for the sweep, and the Desk's two writes.

Intake comes from a scrip on one queue (deploy/rt-scrip.pl: On Create, On Status Change, On
Correspond) that POSTs the ticket as JSON to /webhook/rt, signed as GitHub signs, HMAC-SHA256 over
the body in X-RT-Signature-256 (`sha256=<hex>`):

    {"event": "create", "transaction": 812, "id": 1234, "queue": "Professional",
     "subject": "...", "status": "new", "creator": "scott@example.com",
     "requestors": ["scott@example.com"], "created": "<UTC, ISO 8601, Z>",
     "last_updated": "<UTC, ISO 8601, Z>"}

A ticket is an outcome keyed `RT#N`. The adapter is bound to one queue (ASHIGARU_FORGE_ORG_RT) and
takes nothing from any other (filing, below, names its queue explicitly), nor anything when it has
none, nor a ticket RT's own scheduler opened (SCHEDULER: root, RT_System). Its author is the creator's
address; RT has no write permission the Desk could ask about, so trust is ASHIGARU_FORGE_AUTHORS_RT alone
(Scott's and Josui's addresses): anyone else's ticket (RT takes outside mail) is held for Scott, as
an outsider's GitHub issue is. Resolved, rejected and deleted are closed; anything else is open.
The ticket's text is never sent or read: the subject line is all intake keeps.

The sweep reads the queue back through REST2 (base ASHIGARU_FORGE_URL_RT + /REST/2.0, header
`Authorization: token <t>`): a TicketSQL search for the queue's tickets updated since the mark, and
each open item's ticket by id.

RT is ours, so the Desk writes to it (forges.Writer), the one exception to "the Desk only reads a
forge", and in three ways: through `_put` it appends " (aN)" to a trusted ticket's subject, and
resolves a ticket whose item the Desk closed done; and `file_ticket` (forges.Filing) files a deploy
ticket in the Deploy queue for a release that merged (cuts.py), which needs an RT token with
CreateTicket on that queue. Before filing, the Desk searches (`find_ticket`) for a ticket it may have
filed already.
"""

import dataclasses
import hashlib
import hmac
import json
import logging
import re
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any

from ..model import Kind, Verdict
from .base import Delivery, Forge, Found, IntakeItem, Search, Token, bearer

SIGNATURE = "x-rt-signature-256"
KEY = re.compile(r"^RT#(\d+)$")
CLOSED = frozenset({"resolved", "rejected", "deleted"})
"""RT's inactive statuses in the default lifecycle; anything else (new, open, stalled) is open."""
DONE = "resolved"
EVENTS = frozenset({"create", "status", "correspond"})
API = "/REST/2.0"
PAGE = 100
"""REST2's largest page."""
SEARCH_PAGES = 10
TIMEOUT = 10
FIELDS = {
    "fields": "Subject,Status,Queue,Creator,Created,LastUpdated",
    "fields[Queue]": "Name",
    "fields[Creator]": "Name,EmailAddress",
}
"""What a search returns of each ticket, the queue and creator expanded to their names."""
QUOTED = re.compile(r"['\"\\]")
"""What a queue name may not hold, as it is quoted into TicketSQL."""
LOG = logging.getLogger(__name__)


def _text(value: Any, what: str) -> str:
    if not isinstance(value, str | int) or isinstance(value, bool) or value == "":
        raise ValueError(f"no {what}")
    return str(value)


def _number(value: Any) -> int:
    found = _text(value, "ticket id")
    if not found.isdigit():
        raise ValueError("the ticket id is not a number")
    return int(found)


def _optional(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


SCHEDULER = frozenset({"root", "rt_system"})
"""RT's own accounts. A ticket one of them creates is RT's scheduler at work (Scott's recurring
checklists), not a request for the seats: intake takes none, from the scrip or the sweep."""


def _scheduled(author: str | None) -> bool:
    return (author or "").split("@", 1)[0] in SCHEDULER


def _who(value: Any) -> str | None:
    """A user as REST2 or the scrip names one: the address, else the name, lowercased and without the
    quotes RT keeps when an address was entered quoted (`"scott@example.com"`)."""
    if isinstance(value, Mapping):
        value = _optional(value.get("EmailAddress")) or _optional(value.get("Name")) or value.get("id")
    bare = value.strip().strip("\"'").strip().lower() if isinstance(value, str) else ""
    return bare or None


@dataclasses.dataclass(frozen=True)
class Names:
    """Where a ticket's fields are, in one shape or the other."""

    id: str
    subject: str
    status: str
    creator: str
    created: str
    updated: str


SCRIP = Names("id", "subject", "status", "creator", "created", "last_updated")
REST = Names("id", "Subject", "Status", "Creator", "Created", "LastUpdated")


class RT:
    name = "rt"

    def __init__(self, url: str = "", queue: str = "", link: str = "") -> None:
        self.url = url.rstrip("/")
        self.queue = queue.strip()
        self.link = (link or url).rstrip("/")

    def at(self, url: str, scope: str, link: str = "") -> Forge:
        """Bound to RT's web root for the API and one queue, its tickets linked at `link` (the public
        host people open, where the API may sit behind an access gate; `url` when none). Raises
        ValueError for a URL that is not http(s), so a bad setting stops `serve` instead of every
        read."""
        url, link = url.strip(), link.strip()
        for given in (url, link):
            if given and urllib.parse.urlsplit(given).scheme not in {"http", "https"}:
                raise ValueError("RT's URLs must be http(s)")
        return RT(url, scope, link)

    def account(self, name: str) -> str:
        """An address as RT may store it, in quotes and any case: bare and lowercased (`_who`)."""
        return _who(name) or ""

    # The delivery

    def verify(self, headers: Mapping[str, str], body: bytes, secret: bytes) -> bool:
        sent = headers.get(SIGNATURE, "")
        expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sent.encode(), expected.encode())

    def parse(self, headers: Mapping[str, str], body: bytes) -> Delivery:
        """The scrip's ticket, an outcome; none for another queue, or when the adapter has none."""
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("the payload is not JSON") from error
        if not isinstance(payload, Mapping):
            raise ValueError("the payload is not an object")
        event = _text(payload.get("event"), "event")
        if event not in EVENTS:
            return Delivery(f"ticket.{event}")
        found = self._item(payload, SCRIP)
        queue = payload.get("queue")
        mine = bool(self.queue and isinstance(queue, str) and queue.lower() == self.queue.lower())
        mine = mine and not _scheduled(found.author)
        return Delivery(f"ticket.{event}", intake=(found,) if mine else ())

    def _item(self, ticket: Mapping[str, Any], names: Names) -> IntakeItem:
        """A ticket as the scrip (SCRIP) or REST2 (REST, a search hit or GET /ticket/:id) names its
        fields, as an outcome."""
        number = _number(ticket.get(names.id))
        return IntakeItem(
            subject_key=f"RT#{number}",
            title=_text(ticket.get(names.subject), names.subject),
            ref=f"{self.link}/Ticket/Display.html?id={number}",
            source=self.name,
            repo=None,
            kind=Kind.OUTCOME,
            closed=_text(ticket.get(names.status), names.status).lower() in CLOSED,
            author=_who(ticket.get(names.creator)),
            updated_at=_optional(ticket.get(names.updated)),
            opened_at=_optional(ticket.get(names.created)),
        )

    def _ticket(self, ticket: Mapping[str, Any]) -> IntakeItem:
        return self._item(ticket, REST)

    # Trust and checks: RT has neither

    def may_write(self, repo: str, account: str, token: Token) -> bool:
        """Never: RT has no write permission to ask about; trust is ASHIGARU_FORGE_AUTHORS_RT."""
        return False

    def required(
        self, repo: str, sha: str, branch: str | None, token: Token
    ) -> tuple[str, dict[str, Verdict]]:
        raise ValueError("RT runs no checks")

    # The sweep's reads

    def locate(self, key: str) -> tuple[str, int] | None:
        found = KEY.match(key)
        return ("", int(found[1])) if found else None

    def _request(self, path: str, token: Token, method: str = "GET", body: Any = None) -> Any:
        """One REST2 call, parsed as JSON. HTTPError, OSError and ValueError propagate."""
        if not (self.url and token):
            raise ValueError("an RT URL and a token are needed")
        request = urllib.request.Request(
            f"{self.url}{API}{path}",
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={
                "Authorization": f"token {bearer(token)}",
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "ashigaru-desk",
            },
        )
        with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
            return json.load(response)

    def subject(self, repo: str, number: int, token: Token) -> IntakeItem:
        """The ticket, read by id (`repo` is unused: a ticket number is RT-wide). Read-only."""
        query = urllib.parse.urlencode({"fields[Queue]": "Name", "fields[Creator]": "Name,EmailAddress"})
        found = self._request(f"/ticket/{int(number)}?{query}", token)
        if not isinstance(found, Mapping):
            raise ValueError("the ticket is not an object")
        return self._ticket(found)

    def updated(self, org: str, since: str, token: Token) -> Search:
        """Every ticket in the queue `org` updated at or after `since`, oldest first, by TicketSQL.
        RT reads a time ending in Z as UTC. Not `complete` when SEARCH_PAGES full pages cut it
        short; `reached` is then the last hit's update. Read-only."""
        if not org or QUOTED.search(org) or not re.fullmatch(r"[0-9T:Z-]+", since):
            raise ValueError("a queue name and a UTC time are needed")
        found: list[Found] = []
        for page in range(1, SEARCH_PAGES + 1):
            query = urllib.parse.urlencode(
                {
                    "query": f"Queue = '{org}' AND LastUpdated >= '{since}'",
                    "orderby": "LastUpdated",
                    "order": "ASC",
                    "per_page": PAGE,
                    "page": page,
                    **FIELDS,
                }
            )
            listed = self._request(f"/tickets?{query}", token)
            items = listed.get("items") if isinstance(listed, Mapping) else None
            if not isinstance(items, list):
                raise ValueError("the search has no items")
            for ticket in items:
                if isinstance(ticket, Mapping):
                    hit = self._ticket(ticket)
                    if not _scheduled(hit.author):
                        found.append(Found(hit, "", ""))
            if len(items) < PAGE or not listed.get("next_page"):
                return Search(found, complete=True)
        return Search(found, complete=False, reached=found[-1].item.updated_at if found else None)

    # The writes: the one exception to "the Desk only reads a forge", all through _put

    def _put(self, number: int, fields: Mapping[str, str], token: Token) -> None:
        """The only call that changes RT: PUT /ticket/:id with `fields` (Subject, Status)."""
        self._request(f"/ticket/{int(number)}", token, method="PUT", body=dict(fields))
        LOG.info("RT#%s: set %s", number, ", ".join(sorted(fields)))

    def file_ticket(self, queue: str, subject: str, content: str, token: Token) -> str:
        """POST /ticket: a new ticket in `queue` (named here, not the bound intake queue), as `RT#N`.
        RT answers 201 with the new id."""
        body = {"Queue": queue, "Subject": subject, "Content": content, "ContentType": "text/plain"}
        found = self._request("/ticket", token, method="POST", body=body)
        number = found.get("id") if isinstance(found, Mapping) else None
        if isinstance(number, str) and number.isdigit():
            number = int(number)
        if not isinstance(number, int) or isinstance(number, bool):
            raise ValueError("RT answered with no ticket id")
        LOG.info("RT#%s: filed in %s", number, queue)
        return f"RT#{number}"

    def find_ticket(self, queue: str, subject: str, token: Token) -> str | None:
        """The newest ticket in `queue` whose subject is exactly `subject`, as `RT#N`; None when there
        is none. A TicketSQL search, its subject compared again here. Read-only."""
        if not queue or not subject or QUOTED.search(queue) or QUOTED.search(subject):
            raise ValueError("a queue and a subject without quotes are needed")
        query = urllib.parse.urlencode(
            {
                "query": f"Queue = '{queue}' AND Subject = '{subject}'",
                "orderby": "id",
                "order": "DESC",
                "per_page": 1,
                "fields": "Subject",
            }
        )
        listed = self._request(f"/tickets?{query}", token)
        items = listed.get("items") if isinstance(listed, Mapping) else None
        if not isinstance(items, list):
            raise ValueError("the search has no items")
        for ticket in items:
            number = ticket.get("id") if isinstance(ticket, Mapping) else None
            if isinstance(number, str) and number.isdigit():
                number = int(number)
            if (
                isinstance(ticket, Mapping)
                and ticket.get("Subject") == subject
                and isinstance(number, int)
                and not isinstance(number, bool)
            ):
                return f"RT#{number}"
        return None

    def _own(self, key: str) -> int:
        found = self.locate(key)
        if found is None:
            raise ValueError(f"{key} is not an RT ticket")
        return found[1]

    def name_subject(self, key: str, item_id: str, title: str, token: Token) -> bool:
        """Append " (aN)" to the ticket's subject, unless the Desk's copy or RT's own has it."""
        number, marker = self._own(key), f"({item_id})"
        if marker.lower() in title.lower():
            return False
        current = self.subject("", number, token).title
        if marker.lower() in current.lower():
            return False
        self._put(number, {"Subject": f"{current.rstrip()} {marker}"}, token)
        return True

    def finish_subject(self, key: str, token: Token) -> bool:
        """Resolve the ticket, unless RT has it closed already."""
        number = self._own(key)
        if self.subject("", number, token).closed:
            return False
        self._put(number, {"Status": DONE}, token)
        return True


FORGE = RT()
