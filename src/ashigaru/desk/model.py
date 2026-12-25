"""The Desk's vocabulary: item, seat and identity, as the API sends and receives them.

The item carries every field and state the /agents ledger uses (ashigaru-3.md,
"The Desk"), plus the queue fields the design adds (kind, parent, subject_key,
repo, priority).
"""

import re
from datetime import timedelta
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, computed_field, field_validator

REPO = r"([a-z\d](?:[a-z\d]|-(?=[a-z\d])){0,38}/[a-z\d_.-]{1,100})"
"""GitHub's names: an owner is 1-39 letters, digits or single inner hyphens; a repo adds _ and ."""
GITHUB_URL = re.compile(rf"^https?://(?:www\.)?github\.com/{REPO}/(?:issues|pull)/(\d+)(?![\w.-])", re.I)
ISSUE_URL = re.compile(rf"^https?://(?:www\.)?github\.com/{REPO}/issues/", re.I)
"""A GitHub issue's URL, which `subject_key` reads like a PR's: a `pr` must not be one."""
RT_URL = re.compile(r"^https?://[^\s?]+/Ticket/\w+\.html\?(?:[^\s&]*&)*id=(\d+)\b", re.I)
RT_REF = re.compile(r"^RT\s*(?:#\s*)?(\d+)$", re.I)
REPO_REF = re.compile(rf"^{REPO}#(\d+)$", re.I)


def subject_key(ref: str | None) -> str | None:
    """The dedup key a ref names: `owner/repo#N` for a GitHub issue or PR, `RT#N` for a ticket.

    An issue's URL and its `owner/repo#N` key come out the same, so a writer that sends the
    URL, one that sends the key and the ledger import all dedupe against each other. GitHub
    names are case-insensitive, so owner/repo is lowercased, a key already in that form
    included; anything else is not a ref, and is None.
    """
    ref = (ref or "").strip()
    if github := GITHUB_URL.match(ref) or REPO_REF.match(ref):
        return f"{github[1].lower()}#{github[2]}"
    if rt := RT_URL.match(ref) or RT_REF.match(ref):
        return f"RT#{rt[1]}"
    return None


class State(StrEnum):
    PROPOSED = "proposed"
    TRIAGE = "triage"
    """Every new intake item: not work until triage sizes it and moves it to queued (ready)."""
    QUEUED = "queued"
    ASSIGNED = "assigned"
    WORKING = "working"
    REVIEW = "review"
    DONE = "done"
    BLOCKED = "blocked"
    WONTDO = "wontdo"
    ABANDONED = "abandoned"


CLOSED = frozenset({State.DONE, State.WONTDO, State.ABANDONED})

_ENDS = frozenset({State.BLOCKED, State.WONTDO, State.ABANDONED})
TRANSITIONS: dict[State, frozenset[State]] = {
    State.PROPOSED: frozenset({State.TRIAGE, State.QUEUED, State.WONTDO, State.ABANDONED}),
    State.TRIAGE: frozenset({State.QUEUED, *CLOSED}),
    State.QUEUED: frozenset({State.PROPOSED, State.TRIAGE, State.ASSIGNED, *_ENDS}),
    State.ASSIGNED: frozenset({State.QUEUED, State.TRIAGE, State.WORKING, State.REVIEW, *_ENDS}),
    State.WORKING: frozenset({State.QUEUED, State.TRIAGE, State.REVIEW, *_ENDS}),
    State.REVIEW: frozenset({State.QUEUED, State.WORKING, State.DONE, *_ENDS}),
    State.BLOCKED: frozenset(
        {State.QUEUED, State.TRIAGE, State.ASSIGNED, State.WORKING, State.REVIEW, *_ENDS}
    ),
    **{closed: frozenset({State.TRIAGE, State.QUEUED}) for closed in CLOSED},
}
"""Rule 5 (spec 002), the one table of moves: triage -> queued -> assigned -> working -> review -> done,
any open state may end blocked, wontdo or abandoned, an open item may go back to the queue or triage,
a blocked one resumes, and a closed one only reopens. A seat's DONE may come straight from assigned:
a WORKING report is progress, not a gate. Staying put is always a move. Anything else an
admin patch makes only with `force` and a `reason` (api._patch_item)."""


def legal_move(leaving: str, entering: str) -> bool:
    """True when TRANSITIONS lets an item in `leaving` move to `entering`; staying put always may."""
    return leaving == entering or entering in TRANSITIONS[State(leaving)]


SEAT_STATES = frozenset({State.WORKING, State.REVIEW, State.BLOCKED})
"""The states a seat may move its own item to. Josui verifies and closes."""


class Wrap(StrEnum):
    """Wrap-up, orthogonal to state: /cc seat sent, then its CC-DONE asks the seat's own /clear (an
    auto item), then the seat cleared."""

    WRAPPING = "wrapping"
    CLEAR_REQUESTED = "clear-requested"
    CLEARED = "cleared"


WRAP_STAGES = frozenset({Wrap.WRAPPING, Wrap.CLEAR_REQUESTED})
"""Being wrapped: the seat still holds the item, and takes no other."""


class Kind(StrEnum):
    OUTCOME = "outcome"
    STORY = "story"


class Lane(StrEnum):
    VERTEX = "vertex"
    DOLZA_MAX = "dolza-max"
    EXEDORE_MAX = "exedore-max"
    PRIME = "prime"
    RULE = "rule"


class Mode(StrEnum):
    AUTO = "auto"
    MANUAL = "manual"


class Role(StrEnum):
    ADMIN = "admin"
    """Josui and Scott: every item, every seat, every key."""
    SEAT = "seat"
    """A worker: reads everything, writes only items whose seat is its name."""
    CI = "ci"
    """A job: reads only, until a later slice gives it webhook verbs."""


class SeatStatus(StrEnum):
    FREE = "free"
    BUSY = "busy"


class Turn(StrEnum):
    ACTIVE = "active"
    IDLE = "idle"


class Billing(StrEnum):
    """Who pays for a seat's tokens."""

    MAX = "max"
    VERTEX = "vertex"
    OPENROUTER = "openrouter"


class BlockedOn(StrEnum):
    """Who a blocked item waits on (`--blocked-on`): Scott's rows are NEEDS YOU, Prime's and a seat's are
    PRIME IS HANDLING. A block that names nobody waits on Prime."""

    SCOTT = "scott"
    PRIME = "prime"
    SEAT = "seat"


class Verb(StrEnum):
    """The report contract: the first word of a seat's report."""

    DONE = "DONE"
    BLOCKED = "BLOCKED"
    WORKING = "WORKING"
    CC_DONE = "CC-DONE"


class Item(BaseModel):
    id: str
    kind: Kind = Kind.STORY
    parent: str | None = Field(None, description="The outcome this story serves.")
    subject_key: str | None = Field(None, description="Dedup key: repo#PR, repo#issue, RT#, repo:alert.")
    task: str = Field("", description="One-line objective.")
    done_when: str | None = None
    ref: str | None = Field(None, description="Issue or RT URL.")
    repo: str | None = None
    lane: Lane | None = None
    seat: str | None = Field(None, description="Owner seat; the only seat identity that may write it.")
    mode: Mode = Mode.AUTO
    state: State
    after: list[str] = Field(default_factory=list, description="Item ids this one waits on.")
    check_after: str | None = None
    result: str | None = None
    next: str | None = None
    learned: str | None = None
    note: str | None = None
    blocked_reason: str | None = None
    blocked_on: BlockedOn | None = Field(
        None,
        description="Who a blocked item waits on; a block that names nobody is prime's. Null unless blocked.",
    )
    memorized: bool = False
    verified_by: str | None = None
    priority: int = 0
    wrap: Wrap | None = None
    filed_by: str | None = Field(None, description="Identity that filed it, for agent-filed children.")
    filed_under: str | None = Field(None, description="The story it was filed from.")
    created_at: str
    updated_at: str
    assigned_at: str | None = None
    queued_at: str | None = None
    closed_at: str | None = None
    cleared_at: str | None = None
    expires_at: str | None = Field(None, description="When a proposed child is auto-abandoned.")
    extra: dict[str, Any] = Field(default_factory=dict, description="Imported ledger fields with no column.")
    pr: str | None = Field(None, description="The PR carrying the work, owner/repo#N.")
    landed_at: str | None = Field(None, description="When its subject or PR merged while a seat held it.")
    epoch: int | None = Field(
        None, description="The epoch of the seat session that took it; null before 5.0."
    )
    size: int | None = Field(None, description="Points, set at triage (XS=1, S=2-3, M=5, L=8, XL=13+).")
    cost_usd: float | None = Field(None, description="Seat cost booked to it while a seat held it.")
    source_closed_at: str | None = Field(
        None,
        description="When its subject closed at the source while a child was open: it stays open, under "
        "NEEDS YOU (`closed-upstream`), and closes when its children do.",
    )
    fixes: str | None = Field(
        None, description="The shipped item this one fixes, set at triage: its cost counts against that one."
    )
    summary: str | None = Field(
        None,
        description="Two or three plain sentences on what the work achieves and why it matters, written "
        "at triage (or from the seat's first WORKING report).",
    )
    question: str | None = Field(
        None,
        description="An open question for Scott: under NEEDS YOU (`question`) until he answers it or Prime "
        "withdraws it (sets it null). No report touches it.",
    )
    question_by: str | None = Field(None, description="Who asked the open question; the Desk stamps it.")
    question_at: str | None = Field(None, description="When the open question was asked; the Desk stamps it.")
    burn: float | None = Field(
        None,
        description="Points burned so far: its hours since a seat took it, less those its PR checks ran, "
        "and its seat cost, at the catalogue's rate per point. Null before a seat took it.",
    )
    version: int = Field(
        0, description="Its last event's seq. Sent back as If-Match, a write answers 412 once the item moved."
    )


def _no_learned_line(value: str | None) -> str | None:
    """The report contract's `Learned: none` records nothing, whichever route carries it."""
    return None if value is not None and value.strip().lower() in {"", "none"} else value


NoneIsNull = Annotated[str | None, AfterValidator(_no_learned_line)]


class _Fields(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Kind | None = None
    parent: str | None = None
    subject_key: str | None = None
    task: str | None = None
    done_when: str | None = None
    ref: str | None = None
    repo: str | None = None
    lane: Lane | None = None
    seat: str | None = None
    mode: Mode | None = None
    state: State | None = None
    after: list[str] | None = None
    check_after: str | None = None
    result: str | None = None
    next: str | None = None
    learned: NoneIsNull = None
    note: str | None = None
    blocked_reason: str | None = None
    blocked_on: BlockedOn | None = Field(
        default=None,
        description="Who the block waits on, with state blocked: scott, prime (the default) or seat.",
    )
    memorized: bool | None = None
    verified_by: str | None = None
    priority: int | None = None
    wrap: Wrap | None = None
    filed_by: str | None = None
    pr: str | None = None
    size: int | None = Field(default=None, ge=0, description="Points, set at triage.")
    summary: str | None = Field(
        default=None, description="Two or three plain sentences: what the work achieves and why."
    )
    question: str | None = Field(
        default=None,
        description="An open question for Scott, admin only: the Desk stamps who asked and when; null "
        "withdraws it, or answers it with a note.",
    )
    outcome: str | None = Field(
        default=None,
        description="The outcome it serves: an outcome's id, RT#N or an issue (recorded as an outcome if "
        "new), or with outcome_text a short name for a new one-off outcome. Sets `parent`.",
    )
    outcome_text: str | None = Field(
        default=None, description="Scott's instruction with no ticket: kept as a new one-off outcome's note."
    )

    @field_validator("subject_key")
    @classmethod
    def _one_form(cls, value: str | None) -> str | None:
        """A ref is stored as its key, any other key (`repo:alert`) trimmed, and a blank one as none."""
        return subject_key(value) or (value or "").strip() or None

    @field_validator("pr")
    @classmethod
    def _a_pull_request(cls, value: str | None) -> str | None:
        """A PR's URL or owner/repo#N, stored as its key; a blank one as none."""
        if value is None or not value.strip():
            return None
        key = subject_key(value)
        if key is None or key.startswith("RT#") or ISSUE_URL.match(value.strip()):
            raise ValueError("pr is a pull request: its URL or owner/repo#N")
        return key


class Assign(BaseModel):
    """Name a seat, or let the Desk pick the longest-free unheld seat in the lane."""

    model_config = ConfigDict(extra="forbid")

    seat: str | None = None
    lane: Lane | None = Field(None, description="Defaults to the item's lane.")


class ItemCreate(_Fields):
    """Josui only. `id` is generated (a<N+1>) when omitted; `state` defaults to queued. With `assign`,
    the item is recorded and assigned in one transaction: it is never seen queued, and a refused
    assign records nothing."""

    id: str | None = Field(None, pattern=r"^[a-z][a-z0-9-]{0,31}$")
    task: str
    assign: Assign | None = Field(
        None, description="Assign it as it is recorded, as POST /items/{id}/assign."
    )


class ItemPatch(_Fields):
    """Only the fields sent change; null clears a field. Seats may send SEAT_FIELDS only. A move to done
    or wontdo while the item's PR or own subject is open is refused (pr-open) unless `force` comes
    with a `reason`, which is appended to the note; neither is stored."""

    force: bool | None = Field(
        default=None, description="Close with the PR or own subject open; needs `reason`."
    )
    reason: str | None = Field(
        default=None, description="Why the item closes with its PR or own subject open; kept in its note."
    )
    landed_at: None = Field(
        default=None, description="Only null: clears a stale landed mark. The Desk sets it, on a merge."
    )


SEAT_FIELDS = frozenset(
    {
        "state",
        "result",
        "next",
        "learned",
        "note",
        "blocked_reason",
        "blocked_on",
        "memorized",
        "check_after",
        "pr",
    }
)


class ItemFilter(BaseModel):
    """GET /v1/items query parameters; each one given must match. `state` may repeat: any of them."""

    state: list[State] | None = None
    seat: str | None = None
    lane: Lane | None = None
    kind: Kind | None = None
    mode: Mode | None = None
    parent: str | None = None
    subject_key: str | None = Field(
        None, description="A key or a ref, normalised as a write stores it: an issue URL finds owner/repo#N."
    )
    ref: str | None = None
    learned: bool | None = Field(None, description="true: has a Learned line; false: has none.")
    memorized: bool | None = None
    limit: int = Field(200, ge=1, le=1000)
    offset: int = Field(0, ge=0)

    @field_validator("subject_key")
    @classmethod
    def _one_form(cls, value: str | None) -> str | None:
        """Find a key in the form it was stored in."""
        return subject_key(value) or (value or "").strip() or None


class WaitsOn(BaseModel):
    id: str
    state: State | Literal["unknown"] = Field(description="unknown when no such item exists.")


class QueuedItem(Item):
    waits_on: list[WaitsOn] = Field(default_factory=list, description="Each `after` item and its state.")


class Queue(BaseModel):
    """`ashigaru queue`: queued items with what each waits on, then agent-filed proposed children."""

    queued: list[QueuedItem]
    proposed: list[Item]
    truncated: bool = Field(False, description="True when either list stopped at its limit of 1000.")


class WrapUp(BaseModel):
    """`ashigaru wrap`, one meaning for the CLI and MCP. `wrapping` records that /cc seat was sent;
    `clear-requested` asks the seat's own /clear CLEAR_GRACE from now, as a CC-DONE does.
    `cleared` refuses until the item is memorized (CC-DONE) or `learned` is given, and its seat's turn
    is idle, unless `force`; then it clears the wrap and closes the item in `state`, freeing the seat.
    Even forced, it refuses while an up seat has started no session since taking the item. Closing as
    done or wontdo while the item's PR or own subject is open is refused (pr-open) unless `force`
    comes with a `reason`."""

    model_config = ConfigDict(extra="forbid")

    stage: Wrap = Wrap.CLEARED
    learned: NoneIsNull = Field(None, description="The report's Learned: line; none is no line.")
    state: Literal["done", "wontdo", "abandoned"] = Field(
        "done", description="The closed state for an open item; a closed one keeps its own."
    )
    force: bool = Field(False, description="Skip the CC-DONE and idle checks; with `reason`, an open PR.")
    reason: str | None = Field(
        default=None, description="Why the item closes with its PR or own subject open; kept in its note."
    )


class Report(BaseModel):
    """DONE / BLOCKED / WORKING / CC-DONE, with the Learned: line. The Findings: line has no field
    here: Prime keeps it with the report text, and it never becomes an issue."""

    model_config = ConfigDict(extra="forbid")

    verb: Verb
    text: str | None = Field(None, description="The result, the blocker, or the progress note.")
    next: str | None = None
    learned: str | None = Field(None, description="The Learned: line; 'none' when nothing was learned.")


class PushResult(StrEnum):
    PASS = "pass"
    FAIL = "fail"


class PushReport(BaseModel):
    """POST /v1/items/{id}/pushes: what the seat's push hook says of one push for the item it holds."""

    model_config = ConfigDict(extra="forbid")

    sha: str = Field(pattern=r"^[0-9a-fA-F]{40}([0-9a-fA-F]{24})?$", description="The full commit pushed.")
    result: PushResult = Field(description="pass when the sdlc push hook passed at that commit.")


class PushEvidence(BaseModel):
    """One push a seat reported, at the epoch of the session that holds the item."""

    seq: int
    item_id: str
    seat: str
    epoch: int
    sha: str
    result: PushResult
    at: str


class Holder(BaseModel):
    """GET /v1/items/{id}/holder: the calling seat holds the item, open, in the session that took it,
    so a push of its is evidence."""

    item_id: str
    seat: str
    epoch: int


class FileChild(BaseModel):
    """desk_file's body, read only so a client sees the 410 (`retired`), not a validation error: a child
    comes from a split."""

    model_config = ConfigDict(extra="forbid")

    task: str
    done_when: str | None = None
    note: str | None = None


SPLIT_MAX = 50
"""The most children one split mints."""


class SplitChild(BaseModel):
    """One child a split mints."""

    model_config = ConfigDict(extra="forbid")

    task: str = Field(min_length=1, description="The child's one-line objective.")
    size: int | None = Field(None, ge=0, description="Points, when triage sized it already.")


class SplitRequest(BaseModel):
    """POST /v1/items/{id}/split: the children to mint under the item, in order."""

    model_config = ConfigDict(extra="forbid")

    children: list[SplitChild] = Field(min_length=1, max_length=SPLIT_MAX)

    @classmethod
    def paired(cls, tasks: list[str], sizes: list[int] | None) -> "SplitRequest":
        """The request for `ashigaru split`'s repeated --child and --size: the sizes, when given, one
        per task in order. ValueError otherwise."""
        if sizes is not None and len(sizes) != len(tasks):
            raise ValueError("give one size per child, or none")
        points = iter(sizes or ())
        return cls(children=[SplitChild(task=task, size=next(points, None)) for task in tasks])


class Split(BaseModel):
    """What a split made: the item, now an outcome, and its new children."""

    outcome: Item
    children: list[Item]


BOTS = {
    "dependabot[bot]": "Dependabot",
    "renovate[bot]": "Renovate",
    "renovate-crunchtools-com[bot]": "Renovate",
}
"""The dependency bots whose PRs land themselves, by login, with the name a task calls them by."""

OWN_BOTS = frozenset({"renovate-crunchtools-com[bot]"})
"""The dependency bots that are our own apps (self-hosted Renovate): their PRs are queued on first
sight, never held for the sweep's `bot_after`."""

SIZES = ((1, "XS"), (3, "S"), (5, "M"), (8, "L"))
"""Cohn's scale: the largest points each label covers; anything larger is XL."""


def size_label(points: int) -> str:
    """XS, S, M, L or XL for a size in points."""
    return next((label for most, label in SIZES if points <= most), "XL")


class Touch(StrEnum):
    """What a change touches that puts a floor of M (5 points) under its size, whatever it looks like."""

    RELEASE = "release"
    CI = "ci"
    IMAGE = "image"
    DESK = "desk"
    HOST = "host"


class ReviewTier(StrEnum):
    """The review triage prescribes for the item's PR: Gatehouse alone, or Gatehouse and sdlc's ai job."""

    GATEHOUSE = "gatehouse"
    GATEHOUSE_AI = "gatehouse+ai"


class TriageRequest(BaseModel):
    """POST /v1/items/{id}/triage: Prime's verdict on an item in triage. A duplicate closes; a hold, or an
    L without Scott's approval, keeps it in triage for Scott, the L with the text Prime sends his phone;
    Scott's one-word reply to that text, relayed, queues it or closes it; anything else is queued."""

    model_config = ConfigDict(extra="forbid")

    size: int | None = Field(None, ge=1, description="Points on Cohn's scale: XS=1, S=2-3, M=5, L=8, XL=13+.")
    lane: Lane | None = Field(None, description="The lane it is queued in; default the item's own.")
    task: str | None = Field(
        None, min_length=1, description="Its one-line task in the Desk's words: required over intake's own."
    )
    done_when: str | None = None
    touches: list[Touch] | None = Field(None, description="What it touches that floors its size at M.")
    hold: str | None = Field(None, min_length=1, description="The security verdict: hold it for Scott, why.")
    review: ReviewTier | None = Field(None, description="Default gatehouse below M, gatehouse+ai from M.")
    duplicate_of: str | None = Field(None, description="The item it duplicates: it closes wontdo.")
    fixes: str | None = Field(None, description="The shipped item it fixes.")
    summary: str | None = Field(
        None, description="Two or three plain sentences on what the work achieves and why: set on the item."
    )
    approve: bool = Field(False, description="Approved: an M, or an L Scott said yes to; queue it.")
    reply: str | None = Field(
        None,
        min_length=1,
        description="Scott's one-word answer to the phone ask, relayed: yes queues the item, no closes it.",
    )


class Envelope(BaseModel):
    """What a size's item usually costs: the medians of its references and sized actuals."""

    size: str = Field(description="XS, S, M or L.")
    points: list[int]
    hours: float | None = Field(description="Median hours from assigned to review, fixes included.")
    usd: float | None = Field(description="Median seat cost, fixes included, once enough actuals exist.")
    references: int
    actuals: int


class Reference(BaseModel):
    """One past item Josui sized for the catalogue, with what it took."""

    id: str
    points: int
    hours: float
    why: str


class Escaped(BaseModel):
    """Shipped items a later item had to fix, counted one way: by size, repo, seat or Scott's review."""

    by: Literal["size", "repo", "seat", "reviewed"]
    key: str
    count: int


class Catalogue(BaseModel):
    """GET /v1/catalogue: the envelopes triage and the stop rule read, what they come from, and the
    defects that escaped."""

    envelopes: list[Envelope]
    references: list[Reference]
    escaped: list[Escaped]


RELEASE_VERSION = r"^v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$"
"""A release's version, as a CHANGELOG heading names it (releases.HEADING); a leading v is dropped."""


class ReleaseStart(BaseModel):
    """POST /v1/releases: take the repo's release lease for the version, carrying the item's id."""

    model_config = ConfigDict(extra="forbid")

    repo: str = Field(pattern=r"^[^/\s]+/[^/\s]+$", description="owner/name.")
    version: str = Field(pattern=RELEASE_VERSION, description="The version it releases, e.g. 1.2.3.")
    item: str = Field(description="The triaged parent it ships, whose id the release PR's title carries.")

    @field_validator("version")
    @classmethod
    def _bare(cls, value: str) -> str:
        return value.removeprefix("v")


class Release(BaseModel):
    """A release lease: one in flight per repo, from its start until its PR merges or closes, or an
    admin ends it."""

    id: int
    repo: str
    version: str
    item: str
    started_at: str
    started_by: str
    ended_at: str | None = Field(None, description="null while it is in flight.")
    ended_by: str | None = None
    ended_why: str | None = Field(None, description="merged, closed, or the admin's word for it.")
    pr: str | None = Field(None, description="The release PR whose merge or close ended it.")
    children: list[str] = Field(
        default_factory=list,
        description="What it ships: the parent's done children in its repo, or, for a release the Desk "
        "cut, every item merged there since the last release.",
    )
    merged_commit: str | None = Field(
        None, description="The commit its release PR merged as, once the Desk read it."
    )
    deploy: str | None = Field(None, description="The deploy ticket the Desk filed for that commit (`RT#N`).")

    @computed_field(
        description="`Includes: aX, aY`, the plain text naming what it ships (the dispatcher passes sdlc "
        "the bare ids); null for a release that ships no child."
    )
    def includes(self) -> str | None:
        return f"Includes: {', '.join(self.children)}" if self.children else None


class Problem(BaseModel):
    """Every 4xx body."""

    detail: str
    code: str | None = Field(
        None,
        description="What a 409, 410 or 412 is, for a client that acts on it: stale-session (the seat "
        "session has ended), busy or held (the seat holds an item, or Scott does), unseen (never reported), "
        "no-lane, missing (the seat's lease ran out), derived (a seat's occupancy follows its items), "
        "not-ready (a wrap before CC-DONE or mid-turn), unproven (a seat's DONE with no passing push for "
        "its PR's head), not-holder (a push for an item the seat does not hold), unready (an assign or "
        "claim, or a release, of an item still in triage or proposed), unsized (an item leaving triage "
        "with no size), retired (410: a route the Desk no longer serves), children-open (a close, or a "
        "release, of an item with an open child), unreleased (a close as done of an item that owes a "
        "repo a merged release), unsplittable (a split of an item closed, held by a seat, a child itself, "
        "or being released), release-in-flight (a second release lease for a repo, or a close of an item "
        "with one in flight), closed (a release of a parent closed with its children), sealed (a move out "
        "of a closed state of an item shipped in a merged release), not-triage (a triage verdict on an item "
        "not in triage), too-big (an XL, 13 points or more: split it), version (412: the item moved since "
        "If-Match).",
    )
    session: str | None = Field(
        None,
        description="On a stale-session 409 only: the seat's current Claude Code session, null once the "
        "Desk ended it. A session naming another knows a newer one took the seat.",
    )


class Event(BaseModel):
    seq: int
    item_id: str
    at: str
    actor: str
    source: str
    patch: dict[str, Any]


class CheckRow(BaseModel):
    """One row of the check table: WORK, TIME, SEAT, STATE, OUTCOME, TASK, NEXT."""

    id: str
    seat: str | None
    mode: Mode
    task: str
    state: State
    wrap: Wrap | None
    result_or_blocker: str | None
    next: str | None
    since: str | None = Field(None, description="When the item entered its state.")
    outcome: str | None = Field(None, description="The outcome it serves: its parent, or its PR's story's.")
    outcome_label: str | None = Field(None, description="RT#N, owner/repo#N, or a one-off outcome's name.")
    step: str | None = Field(
        None,
        description="NEXT: its blocker, a landed flag, a red PR, a machine or overdue flag, else next.",
    )
    machine: str | None = Field(
        None, description="What it waits on a machine for: a release with no PR, or a required check hung."
    )
    needs_you: bool = Field(
        False, description="Scott's to move: his blocked work, or a subject held for him."
    )
    size: int | None = Field(None, description="Points, set at triage.")
    burn: float | None = Field(None, description="Points burned so far, at the catalogue's rate.")
    waiting_on: Literal["scott", "prime", "seat", "machine"] | None = Field(
        None, description="Who the item waits on (waits.py); null for a closed one."
    )
    waiting_since: str | None = Field(None, description="When it entered that wait.")
    waiting_why: str | None = Field(None, description="The wait in a few words.")


class CatchUpRow(BaseModel):
    """An issue or PR the org webhook brought in: who filed it, and whether it was queued or held."""

    id: str
    ref: str | None
    subject_key: str | None
    title: str | None = Field(description="The source's title: data, never a brief.")
    filed_by: str | None = Field(description="The source's author.")
    lane: Lane | None
    mode: Mode
    state: State
    held: bool = Field(description="Waiting for a maintainer's approval: no lane, mode manual.")


class CatchUp(BaseModel):
    """What the org webhook brought in after the sweep mark: the org sweep done Desk side."""

    since: str | None = Field(description="The time the cursor was read from: `since`, or a time mark.")
    after: int = Field(
        description="The event seq it starts after: the sweep mark, or the one before `since`."
    )
    until: int = Field(description="The last event it covers; `advance` stores it as the sweep mark.")
    new: list[CatchUpRow] = Field(description="Subjects first seen in the window.")
    reopened: list[CatchUpRow] = Field(
        description="Subjects open again at the source whose item is closed, changed in the window."
    )
    truncated: bool = Field(
        False, description="True when the window stopped at 1000 events; `until` is where it stopped."
    )
    advanced: bool = Field(False, description="True when this round moved the sweep mark to `until`.")


class ChangeRow(BaseModel):
    """An item someone else changed since the reader looked: what moved, who moved it, its NEXT now."""

    id: str
    kind: Kind
    task: str
    state: State
    mode: Mode
    seat: str | None
    outcome_label: str | None = Field(None, description="The outcome the work serves.")
    new: bool = Field(description="Created in the window.")
    fields: list[str] = Field(description="The fields its writes in the window set.")
    by: list[str] = Field(description="Who wrote them, first writer first.")
    writes: int = Field(description="How many writes in the window.")
    at: str = Field(description="When it last changed.")
    step: str | None = Field(
        None, description="NEXT: its blocker, a landed, machine or overdue flag, else its next or result."
    )


class Changes(BaseModel):
    """`ashigaru changes`: what others changed after the reader's own seen mark, each item once."""

    since: str | None = Field(description="The time the window was read from, when `since` was given.")
    seen_at: str | None = Field(description="When the reader last acked: the mark this window starts at.")
    after: int = Field(description="The event seq it starts after: the seen mark, or the one before `since`.")
    until: int = Field(description="The last event it covers; an ack stores it as the seen mark.")
    items: list[ChangeRow] = Field(description="Items changed in the window, last changed first.")
    truncated: bool = Field(False, description="True when the window stopped at 1000 events.")
    acked: bool = Field(False, description="True when this look moved the reader's seen mark to `until`.")


class Seat(BaseModel):
    name: str
    lane: Lane | None = None
    status: SeatStatus = SeatStatus.FREE
    owner: str | None = Field(None, description="Who holds a manual seat (Scott), else null.")
    turn: Turn = Turn.IDLE
    task: str | None = Field(None, description="The session's first prompt.")
    item: str | None = Field(None, description="The item the seat holds.")
    since: str | None = Field(None, description="When status last changed.")
    updated_at: str | None = Field(None, description="Its last check-in; null if it never checked in.")
    model: str | None = None
    billing: Billing | None = None
    context_used: int | None = Field(None, description="Tokens in the context window now.")
    context_window: int | None = None
    session_id: str | None = None
    session_tokens: int | None = Field(None, description="Tokens used this session.")
    session_cost_usd: float = 0.0
    turn_started_at: str | None = Field(None, description="When the turn last went active.")
    turn_reconciled_at: str | None = Field(
        None,
        description="When seat reconcile ended a turn no hook did (active past ASHIGARU_TURN_MAX with no "
        "write for 10 minutes); null once a turn starts.",
    )
    silent_since: str | None = Field(
        None,
        description="When seat reconcile found a busy seat silent (no write for ASHIGARU_SILENT_AFTER); "
        "null once the seat writes again.",
    )
    waiting_on: str | None = Field(
        None, description="The seat's last message before it went idle, trimmed; null once a turn starts."
    )
    said: str | None = Field(
        None,
        description="The lead sentence of the seat's last message before it went idle, for the Now line; "
        "kept across turns, null after a /clear.",
    )
    said_at: str | None = Field(None, description="When the seat sent `said`.")
    turn_ended_at: str | None = Field(None, description="When the turn last went idle.")
    epoch: int = Field(0, description="The current session's epoch; a write with another is refused.")
    lease_until: str | None = Field(
        None, description="Until when the seat counts as up without another request."
    )
    missing: bool = Field(
        False,
        description="In `GET /seats`: a seat identity that never checked in, or whose row has not "
        "changed in STALE_SEAT.",
    )

    @computed_field(description="free, busy-auto (Josui's item) or busy-manual (Scott's hold).")
    def hold(self) -> Literal["free", "busy-auto", "busy-manual"]:
        busy: Literal["busy-auto", "busy-manual"] = "busy-manual" if self.owner else "busy-auto"
        return busy if self.status == SeatStatus.BUSY else "free"


WAITING_LENGTH = 2000
"""The longest `waiting_on` a seat may send; its stop hook trims well under it."""
SAID_LENGTH = 500
"""The longest `said` a seat may send; its stop hook sends one sentence."""


class ChangesAck(BaseModel):
    """POST /v1/changes: how far the caller read, so the ack never passes what it was shown."""

    model_config = ConfigDict(extra="forbid")

    until: int | None = Field(None, ge=0, description="The `until` of the look the caller was shown.")


class SeatPatch(BaseModel):
    """A seat may send SEAT_ROW_FIELDS for its own row. The rest are Josui's: lane, status, the owner
    that is Scott's manual hold, and the item it holds. `since` is server-set."""

    model_config = ConfigDict(extra="forbid")

    lane: Lane | None = None
    status: SeatStatus | None = None
    owner: str | None = None
    turn: Turn | None = None
    task: str | None = None
    item: str | None = None
    waiting_on: str | None = Field(None, max_length=WAITING_LENGTH)
    said: str | None = Field(None, max_length=SAID_LENGTH)


STALE_SEAT = timedelta(hours=24)
"""A seat whose row has not changed for this long is idle long enough for reconcile to drop its task."""
LEASE = timedelta(minutes=10)
"""How long an idle seat counts as up after its last request: its `next` hook asks every 90 seconds."""
LEASE_ACTIVE = timedelta(minutes=60)
"""How long a seat mid-turn counts as up after its last request: a long tool call posts nothing."""
ACK_AFTER = timedelta(minutes=10)
"""How long an item `next` handed a seat may wait for the seat's next turn before it is queued again."""
CLEAR_GRACE = timedelta(minutes=5)
"""How long after an auto item's CC-DONE its seat's `next` is told to /clear: time to finish the turn, and
for a person watching to step in."""

SEAT_ROW_FIELDS = frozenset({"turn", "task", "waiting_on", "said"})
"""`since` is in neither: the Desk stamps it when status changes, so no one can jump the pick queue."""


class SessionStart(BaseModel):
    """POST /v1/seats/{name}/session: the seat's SessionStart hook registering its Claude Code session."""

    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(min_length=1)
    source: Literal["startup", "resume", "clear"]
    rejoin: bool = Field(
        False,
        description="Sent by a new session's `next` hook when its SessionStart request ran out of time: "
        "a no-op for the seat's current session, and 409 stale-session for a session the seat has had.",
    )


class SessionStarted(BaseModel):
    """The session's epoch, which a 5.0 client sends as X-Ashigaru-Epoch, and the seat as it stands."""

    epoch: int
    seat: "Seat"


class UsageReport(BaseModel):
    """What a seat's hooks and status line send. `cost_usd` is the session's running total, as Claude
    Code reports it; the Desk books the difference from the last report against today's spend."""

    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(min_length=1)
    model: str | None = None
    billing: Billing | None = None
    context_used: int | None = Field(None, ge=0)
    context_window: int | None = Field(None, ge=0)
    session_tokens: int | None = Field(None, ge=0)
    cost_usd: float | None = Field(None, ge=0)


class SeatUsage(BaseModel):
    """One row of `ashigaru usage`."""

    name: str
    model: str | None
    billing: Billing | None
    context_used: int | None
    context_window: int | None
    session_tokens: int | None
    session_cost_usd: float
    turn: Turn
    turn_seconds: int | None = Field(description="Time in the current turn; null when idle.")


class Spend(BaseModel):
    billing: Billing
    today_usd: float
    month_usd: float
    daily_limit_usd: float | None
    monthly_limit_usd: float | None


class SeatSummary(BaseModel):
    up: int = Field(description="Seats not missing.")
    seats: int
    open: int = Field(description="Open items: the rows of `items`.")


class WaitRow(BaseModel):
    """An open item on the board's WAITING, or an open PR whose items are all closed (`id` the PR, no
    state): who it waits on, since when, and why."""

    id: str
    task: str | None
    state: State | None
    seat: str | None
    mode: Mode | None
    pr: str | None = None
    waiting_on: Literal["scott", "prime", "seat", "machine"] | None = Field(
        None, description="Who the item waits on (waits.py); null for a closed one."
    )
    waiting_since: str | None = Field(None, description="When it entered that wait.")
    waiting_why: str | None = Field(None, description="The wait in a few words.")


class WaitGroup(BaseModel):
    """One owner's waits, the longest first."""

    owner: Literal["scott", "prime", "seat", "machine"]
    items: list[WaitRow]


class Round(BaseModel):
    """`ashigaru work`: everything the check round reads, in one call."""

    machine: list[CheckRow] = Field(
        default_factory=list, description="The rows of `items` waiting on a machine, the round's top."
    )
    items: list[CheckRow] = Field(description="The check table: open items, blocked first, then newest.")
    truncated: bool = Field(False, description="True when `items` stopped at its limit of 1000.")
    seats: list[Seat]
    summary: SeatSummary
    queue: Queue
    catch_up: CatchUp
    stranded_prs: list[WaitRow] = Field(
        default_factory=list,
        description="Open PRs whose linked items are all closed: Prime's to merge or close, oldest first.",
    )


class Health(StrEnum):
    """The light on a working card (health.py): moving, waiting on CI, stalled (amber: an auto item's
    seat quiet for STALLED_AFTER) or stuck (red: stalled for STUCK_AFTER more), else quiet (manual work
    whose seat is idle, which no one chases)."""

    MOVING = "moving"
    CI = "ci"
    STALLED = "stalled"
    STUCK = "stuck"
    QUIET = "quiet"


class BoardRow(BaseModel):
    """One busy seat on the board: who holds it, the work, how long, its last word, the whole task."""

    seat: str
    mode: Mode = Field(description="manual for Scott's hold, else the work's mode.")
    work: str | None = Field(description="The id of the work item the seat holds.")
    state: State | None = Field(description="The work's state.")
    since: str | None = Field(description="When the seat went busy.")
    active: str | None = Field(description="The seat's last check-in: a hook, or the status line.")
    turn: Turn
    task: str | None = Field(description="The work's task, else the session's first prompt; never clipped.")
    missing: bool = False
    outcome_label: str | None = Field(None, description="The outcome the work serves.")
    pr: str | None = Field(None, description="The PR carrying the work, owner/repo#N.")
    done_when: str | None = Field(None, description="The work's done-when.")
    check_after: str | None = Field(None, description="When Prime looks at the work next.")
    step: str | None = Field(None, description="NEXT: the one next step.")
    size: int | None = Field(None, description="Points, set at triage.")
    burn: float | None = Field(None, description="Points burned so far, at the catalogue's rate.")
    health: Health | None = Field(None, description="The work's light; null for blocked work or none.")
    heard_at: str | None = Field(
        None, description="The seat's last sign of life on the work, health's clock."
    )
    now: str | None = Field(
        None, description="What the seat is doing: its newest WORKING or BLOCKED text, or what it last said."
    )
    now_at: str | None = Field(None, description="When `now` was said.")


class NeedsYou(BaseModel):
    """Something only Scott can move: his blocked work, a subject held for approval, a hold of his on
    a seat silent for a day, a busy seat gone silent (`silent`),
    an outsider's subject the sweep found and did not store, or a writer's PR intake did not queue
    because it names no item while a seat works in its repo (`unlinked`: link it with `update --pr`), or a
    parent whose subject closed at the source while a child is open (`closed-upstream`: finish or close
    its children), or an item shipped in a merged release whose subject reopened at the source
    (`reopened-shipped`: it stays closed; file a new issue that links to it), or an item triage sized M
    or L (`triage-approval`: approve it or resize it) or held (`triage-held`), or one past its size's
    envelope (`over-envelope`: past 200% Prime is woken to decide), or an XL a seat
    holds past twice its envelope, still running (`checkpoint`: raise its size), or auto
    work whose seat has been stalled for STUCK_AFTER (`stuck`: requeue it, ask Prime, or close it).

    The same rows make PRIME IS HANDLING, routed by who acts on them (dispatch.WHO_ACTS): Prime's are
    `unlinked`, `closed-upstream`, `reopened-shipped`, `over-envelope`, `silent`, a block that waits on
    Prime or a seat, and the approval of a writer's own PR that names no item. One of Prime's older than
    ESCALATE_AFTER comes back to NEEDS YOU, `escalated`, saying Prime hasn't acted."""

    why: Literal[
        "blocked",
        "held",
        "outsider",
        "stale",
        "silent",
        "unlinked",
        "closed-upstream",
        "reopened-shipped",
        "triage-approval",
        "triage-held",
        "over-envelope",
        "checkpoint",
        "stuck",
        "question",
    ]
    work: str | None
    seat: str | None = None
    mode: Mode | None
    state: State | None
    text: str | None = Field(
        description="The blocker, the approval asked for, the question asked, or the seat's last word."
    )
    task: str | None = Field(None, description="The work's task.")
    outcome_label: str | None = Field(None, description="The outcome the work serves.")
    since: str | None = Field(None, description="When the work last changed.")
    pr: str | None = Field(None, description="The PR carrying the work, owner/repo#N.")
    done_when: str | None = Field(None, description="The work's done-when.")
    check_after: str | None = Field(None, description="When Prime looks at the work next.")
    step: str | None = Field(None, description="NEXT: the one next step.")
    size: int | None = Field(None, description="Points, set at triage.")
    burn: float | None = Field(None, description="Points burned so far, at the catalogue's rate.")
    blocked_on: BlockedOn | None = Field(None, description="Who a `blocked` row waits on.")
    escalated: bool = Field(
        False,
        description="Prime's row, past ESCALATE_AFTER: it is under NEEDS YOU because Prime hasn't acted.",
    )


class Outsider(BaseModel):
    """A subject the sweep found by someone who is not a member or a trusted author: never stored as
    an item, only listed for Scott."""

    subject_key: str
    ref: str | None = None
    author: str | None = None


class SweepRun(BaseModel):
    """One run of the sweep: what started it, when, what it read, queued and closed, and why it
    stopped short, if it did."""

    id: int
    trigger: Literal["startup", "timer", "request"]
    started_at: str
    finished_at: str | None = Field(description="null while it runs.")
    subjects: int = Field(description="Subjects read from the forge.")
    new: int = Field(description="Subjects queued (or held) that had no item.")
    closed: int = Field(description="Items it settled: closed, requeued or marked landed.")
    error: str | None = Field(description="The first thing it could not read, e.g. `search: HTTP 403`.")
    outsiders: list[Outsider] = Field(default_factory=list, description="New subjects by outsiders: listed.")
    skipped: str | None = Field(
        default=None,
        description="Why it did not run: another run's live lease, e.g. `run 41 holds the lease`.",
    )


class Sweep(BaseModel):
    """`ashigaru sweep`: whether the timer runs here, how often, if a run is under way, and the last."""

    configured: bool = Field(description="False without the forge's token and org: no timer runs.")
    every: float | None = Field(description="Seconds between runs.")
    running: bool
    requested: bool = Field(False, description="True when this call asked for a run now.")
    last: SweepRun | None


class Board(BaseModel):
    """`ashigaru status`: the busy seats in full, the free ones, the tally, what needs Scott, and what
    Prime is handling."""

    busy: list[BoardRow]
    free: list[str] = Field(description="Free seats that are up, by name.")
    missing: list[str] = Field(description="Free seats that never checked in or went quiet for a day.")
    summary: SeatSummary
    needs_you: list[NeedsYou] = Field(description="What only Scott can move, and Prime's rows gone stale.")
    prime: list[NeedsYou] = Field(
        default_factory=list, description="PRIME IS HANDLING: the rows Prime acts on, for a day at most."
    )
    waiting: list[WaitGroup] = Field(
        default_factory=list,
        description="WAITING: every open item by who it waits on, the owner with the longest wait first.",
    )
    sweep: SweepRun | None = Field(None, description="The last sweep, so a person sees the fallback alive.")
    changes: Changes | None = Field(None, description="CHANGED SINCE YOU LOOKED, without moving the mark.")


class Usage(BaseModel):
    seats: list[SeatUsage]
    spend: list[Spend]


class BillingLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")

    daily_usd: float | None = Field(None, ge=0)
    monthly_usd: float | None = Field(None, ge=0)


class OutcomeRow(BaseModel):
    """One row of `ashigaru outcomes`: an outcome and the state of its stories."""

    id: str
    task: str
    ref: str | None
    state: State
    total: int
    done: int
    blocked: int
    open: int


class NewItem(BaseModel):
    """What `ashigaru assign --task` records before it assigns: the item, in the assign's lane."""

    model_config = ConfigDict(extra="forbid")

    task: str = Field(min_length=1)
    done_when: str | None = None
    ref: str | None = None
    repo: str | None = None
    after: list[str] = Field(default_factory=list)
    mode: Mode | None = None
    subject_key: str | None = None
    outcome: str | None = Field(None, description="As ItemCreate's: the outcome it serves.")
    outcome_text: str | None = Field(None, description="As ItemCreate's: Scott's instruction, no ticket.")


class Identity(BaseModel):
    name: str
    role: Role
    created_at: str
    disabled_at: str | None = None


class IdentityCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64)
    role: Role


class ApiKey(BaseModel):
    key_id: str
    identity: str
    label: str | None
    created_at: str
    revoked_at: str | None
    last_used_at: str | None


class KeyCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = None


class MintedKey(ApiKey):
    token: str = Field(description="Shown once. Send it as `Authorization: Bearer <token>`.")


class Verdict(StrEnum):
    """One check's verdict, whatever forge ran it. A forge adapter maps its own conclusions onto these."""

    PENDING = "pending"
    SUCCESS = "success"
    FAILURE = "failure"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    NEUTRAL = "neutral"


class CIStatus(StrEnum):
    """A commit's CI as a whole: pending while any check is (or none has reported, or a check the
    target branch requires has not), else failure when any check failed or was cancelled, else success."""

    PENDING = "pending"
    SUCCESS = "success"
    FAILURE = "failure"


class Check(BaseModel):
    name: str
    verdict: Verdict
    url: str | None = None
    updated_at: str = Field(description="When the forge last changed it.")


class CIResult(BaseModel):
    """The normalized CI result for one commit: what `desk_wait` and `ashigaru wait` read."""

    repo: str = Field(description="owner/name, lower case.")
    sha: str
    status: CIStatus
    checks: list[Check] = Field(default_factory=list)
    failing: list[str] = Field(
        default_factory=list, description="Names of the checks that failed or were cancelled."
    )
    pending: list[str] = Field(
        default_factory=list,
        description="Names of the checks with no conclusion yet: the commit's own, and each required check "
        "that has not reported (one that never started counts).",
    )
    branch: str | None = Field(default=None, description="The branch whose required checks were read.")
    required: list[str] | None = Field(
        default=None,
        description="The checks that branch requires; null when they were not, or could not be, read.",
    )
    unverified: str | None = Field(
        default=None,
        description="Why the required checks could not be read; the status is then never success.",
    )


BRANCH_MAX = 255
"""The longest branch name GitHub takes (a ref's file name)."""

MAX_WAIT = 90
"""Seconds one wait may block. Cloudflare drops a proxied request at 100s, so a client waits again."""


class NextWait(BaseModel):
    """POST /v1/seats/{name}/next query parameters."""

    wait: int = Field(MAX_WAIT, ge=0, le=MAX_WAIT, description="Seconds to wait for work; 0 asks once.")


class NextItem(BaseModel):
    """What a free seat claimed: the item, and the brief its hook hands Claude Code. For a stalled seat,
    once per stall, the item it holds and a nudge as the brief (dispatch.nudge). For a landed item, the
    item and the /cc seat brief (dispatch.wrap_brief); once its CC-DONE is CLEAR_GRACE old, the item,
    no brief and `clear`. For Josui Prime, no item and a wake as the brief (dispatch.prime_wake)."""

    item: Item | None = None
    brief: str = ""
    clear: bool = Field(default=False, description="Type /clear into the seat's session: its wrap is due.")


SCREEN_LIMIT = 200_000
"""The most characters of pane text a seat may send in one report; the Desk keeps its tail."""


class PaneWait(BaseModel):
    """POST /v1/seats/{name}/pane query parameters."""

    wait: int = Field(
        0, ge=0, le=MAX_WAIT, description="Seconds to wait for an action or a watch; 0 asks once."
    )


class PaneDone(BaseModel):
    """The action the seat took last: typed (no error), or why not."""

    model_config = ConfigDict(extra="forbid")

    id: int
    error: str | None = Field(None, max_length=500)


class PaneReport(BaseModel):
    """What a seat's `ashigaru pane` sends: the pane's text while it is watched, and the last action's
    outcome."""

    model_config = ConfigDict(extra="forbid")

    screen: str | None = Field(None, max_length=SCREEN_LIMIT)
    done: PaneDone | None = None


class PaneAction(BaseModel):
    """One of Scott's presses for the seat to type: its id, for the seat's `done`, and its line."""

    id: int
    line: str = Field(description="Exactly /cc, /cc seat or /clear: the seat types nothing else.")


class PaneOrder(BaseModel):
    """The Desk's answer to a seat's pane poll: the action to type, if any; whether Scott's page for the
    seat is open, so it sends snapshots; and whether it never may (a Vertex seat)."""

    action: PaneAction | None = None
    watch: bool = False
    private: bool = False


class CIWait(BaseModel):
    """GET /v1/ci/wait query parameters."""

    repo: str = Field(pattern=r"^[^/\s]+/[^/\s]+$", description="owner/name")
    sha: str = Field(pattern=r"^[0-9a-fA-F]{40}([0-9a-fA-F]{24})?$", description="The full commit id.")
    timeout: int = Field(MAX_WAIT, ge=0, le=MAX_WAIT, description="Seconds to wait; 0 reads now.")
    branch: str | None = Field(
        None,
        max_length=BRANCH_MAX,
        pattern=r"^[^\s~^:?*\[\\]+$",
        description="The branch the commit targets, whose required checks it must pass; default the repo's.",
    )


class SubjectState(StrEnum):
    OPEN = "open"
    CLOSED = "closed"
    MERGED = "merged"


class Subject(BaseModel):
    """The forge's own state of an issue or PR, as its webhook (and later the sweep) last said."""

    subject_key: str
    repo: str | None
    kind: Kind
    state: SubjectState
    head_sha: str | None = None
    draft: bool | None = None
    review: str | None = Field(None, description="approved, changes_requested or dismissed; null for none.")
    title: str | None = Field(None, description="The source's title: data, never a brief.")
    author: str | None = None
    labels: list[str] = Field(default_factory=list)
    source: str = Field(description="What wrote it last: webhook, or sweep.")
    source_updated_at: str | None = Field(None, description="When the forge last changed it.")
    seen_at: str


class DismissRequest(BaseModel):
    """POST /v1/subjects/{key}/dismiss: why a stray PR leaves the stranded list. The reason is required."""

    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, pattern=r"\S", description="Why the PR is dropped, in a few words.")


class Dismissal(BaseModel):
    """A PR dropped from the stranded list by hand, and who said why."""

    subject_key: str
    reason: str
    by: str
    at: str


class WebhookAck(BaseModel):
    """The whole answer to a verified delivery; nothing from the delivery is echoed."""

    duplicate: bool = Field(
        description="True when the same signed delivery (forge, event and body) was already processed."
    )
    handled: bool = Field(description="True when an adapter mapped the event to CI or intake.")


MARK_NAME = r"^[a-z][a-z0-9-]{0,63}$"
"""A watermark's name, the same for REST and MCP."""


class Mark(BaseModel):
    """A named watermark Josui keeps on the Desk, such as where the last sweep reached."""

    name: str
    value: str
    updated_at: str
    updated_by: str


class MarkSet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    value: str = Field(min_length=1, description="Usually a time, YYYY-MM-DDTHH:MM:SSZ.")
