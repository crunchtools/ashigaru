"""The shapes every forge adapter maps into, and the protocol it implements."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from ..model import Kind, Verdict


class Gone(ValueError):
    """The forge answered 404 for a subject it was asked to read: it no longer exists (deleted, transferred).
    A ValueError, so a caller that does not tell it apart treats it as one it could not read."""


@dataclass(frozen=True)
class CIUpdate:
    """One check of one commit, as the forge last reported it.

    `key` is stable across re-runs of the same check, so a re-run replaces it.
    `run` names this run and sorts as text in run order (a re-run after its
    original); `updated_at` (the forge's clock, UTC) orders deliveries of one
    run that arrive out of order.
    """

    repo: str
    sha: str
    key: str
    name: str
    verdict: Verdict
    run: str
    updated_at: str
    url: str | None = None


@dataclass(frozen=True)
class IntakeItem:
    """One unit of incoming work, whatever its source. `subject_key` dedupes it in the queue."""

    subject_key: str
    title: str
    ref: str
    source: str
    repo: str | None
    kind: Kind
    closed: bool = False
    lane_hint: str | None = None
    labels: tuple[str, ...] = field(default_factory=tuple)
    author: str | None = None
    """Who opened the subject: if they may write to the repo, the work is claimable from the start."""
    sender: str | None = None
    """Who caused this event; it counts only when the event is an approval (`approves_lane`)."""
    approves_lane: str | None = None
    """The lane this event explicitly gives the subject (on a forge with labels, adding a lane label). From
    a sender who may write, that is a maintainer's approval and makes a held item claimable."""
    revokes_lane: str | None = None
    """The lane this event explicitly takes away (removing a lane label). From a sender who may write,
    removing the approved lane withdraws the approval."""
    head: str | None = None
    """The content the subject stands at, where the forge versions it (a PR's head commit). Approval is
    tied to it: any delivery at another head withdraws the approval, unless a writer's push moved it."""
    head_before: str | None = None
    """The head a push moved the subject from, where the forge says. Only a writer's push from the
    approved head moves the approval with it."""
    merged: bool = False
    """The subject is a change the forge merged; `closed` is then true too."""
    draft: bool | None = None
    """A change still in draft; None where the forge has no drafts, or the event does not say."""
    review: str | None = None
    """The review this event submits or dismisses: approved, changes_requested or dismissed."""
    updated_at: str | None = None
    """When the forge last changed the subject (UTC), so an older delivery never overwrites a newer."""
    opened_at: str | None = None
    """When the subject was opened (UTC), where the forge says."""
    body: str = ""
    """The subject's text (an issue's or a PR's description), empty when it has none."""
    head_ref: str | None = None
    """A PR's head branch name, where the forge says."""
    invited: bool = True
    """False for a subject the forge says nobody has put on the Desk (an issue without the forge's
    opt-in label): intake never makes an item for it, though it links one that names an item."""
    author_writes: bool = False
    """Set by the Desk, never by an adapter's parse: the author may write to the repo."""
    approved: bool = False
    """Set by the Desk, never by an adapter's parse: the sender may write and this is an approval."""
    revoked: bool = False
    """Set by the Desk, never by an adapter's parse: a writer removed the approved lane."""
    pushed_by_writer: bool = False
    """Set by the Desk, never by an adapter's parse: a writer pushed from the approved head to `head`."""
    links: bool = False
    """Set by the Desk, never by an adapter's parse: the author may name the item the subject belongs to
    (a writer, or a trusted author). Asked only of a subject with an untouched item of its own that
    names another; a new subject's author is `author_writes`."""
    crosses: frozenset[str] = frozenset()
    """Set by the Desk, never by an adapter's parse: the repos, other than the subject's, that hold an
    item it names and that its author may write to (the forge says so, or the author is trusted), so
    a link to an item there counts. Any other repo's item is not the author's to name."""
    judged_at: int | None = None
    """Set by the Desk, never by an adapter's parse: the item's last event when it was judged, 0 when
    there was no item. A row that changed since loses whatever the judging granted."""


@dataclass(frozen=True)
class Found:
    """One subject a sweep search found."""

    item: IntakeItem
    association: str
    """The author's tie to the org, as the adapter maps it: OWNER and MEMBER count as writers; anything
    else (CONTRIBUTOR, NONE) does not."""
    body: str
    """The subject's text, empty when it has none."""


@dataclass(frozen=True)
class Search:
    """A sweep search's hits, oldest change first, and whether it read them all: False when the
    forge's cap cut it short, so the caller reads on from `reached`, the change time it read up to
    (the earliest of its cut searches', when it ran several), or else from the last hit."""

    hits: list[Found]
    complete: bool
    reached: str | None = None


@dataclass(frozen=True)
class Delivery:
    """A verified delivery, mapped. An event the adapter does not handle maps to neither."""

    event: str
    ci: tuple[CIUpdate, ...] = ()
    intake: tuple[IntakeItem, ...] = ()


@dataclass(frozen=True)
class Releases:
    """A repo's default branch CHANGELOG.md (None when it has none) and every tag name it has."""

    changelog: str | None
    tags: frozenset[str]


Token = str | Callable[[], str]
"""A forge API credential: a fixed token, or a source asked for the current one before each request
(an App's installation token, minted and renewed as it nears expiry)."""


def bearer(token: Token) -> str:
    """The token to send now. A source's own errors propagate: OSError when the forge would not mint
    one, ValueError when its answer could not be read."""
    return token if isinstance(token, str) else token()


class Forge(Protocol):
    name: str
    """The adapter's settings name: its secret is ASHIGARU_WEBHOOK_SECRET_<NAME>, its API token
    ASHIGARU_FORGE_TOKEN_<NAME> (or, for a forge in forges.APPS, an App's installation token), and
    deliveries come to /webhook/<name>."""

    def verify(self, headers: Mapping[str, str], body: bytes, secret: bytes) -> bool:
        """Timing-safe: True only when `body` was signed with `secret`."""
        ...

    def parse(self, headers: Mapping[str, str], body: bytes) -> Delivery:
        """Map a verified delivery. Raises ValueError for one it cannot read."""
        ...

    def may_write(self, repo: str, account: str, token: Token) -> bool:
        """True only when the forge says `account` may write to `repo`; False on any doubt (no
        answer, an error, a name it would not ask about)."""
        ...

    def required(
        self, repo: str, sha: str, branch: str | None, token: Token
    ) -> tuple[str, dict[str, Verdict]]:
        """The branch (`branch`, else the repo's default) and the verdict on `sha` of each check it
        requires, pending for one that has not reported. Raises OSError or ValueError when the forge
        cannot say."""
        ...

    def subject(self, repo: str, number: int, token: Token) -> IntakeItem:
        """One issue or PR as a delivery would have mapped it, read from the forge. Raises OSError or
        ValueError when the forge cannot say, `Gone` (a ValueError) when it answers 404."""
        ...

    def updated(self, org: str, since: str, token: Token) -> Search:
        """Every subject in `org` changed at or after `since` (a UTC time as ISO 8601 with a Z),
        oldest change first. Raises OSError or ValueError when the forge cannot say."""
        ...

    def locate(self, key: str) -> tuple[str, int] | None:
        """The (repo, number) `subject` reads for a subject key of this forge's; None for any other
        forge's key, so each forge reads back only its own subjects."""
        ...


class Releasing(Forge, Protocol):
    """A forge whose repos have a CHANGELOG and tags, for the sweep's release invariant."""

    def releases(self, repo: str, token: Token) -> Releases:
        """The repo's CHANGELOG.md on its default branch and its tags. Raises OSError or ValueError
        when the forge cannot say."""
        ...


class Hosted(Forge, Protocol):
    """A forge that runs at an address of the owner's choosing, not one fixed public API, and whose
    adapter takes only one scope's subjects (its ASHIGARU_FORGE_ORG_<FORGE>)."""

    def at(self, url: str, scope: str, link: str = "") -> Forge:
        """The adapter bound to the forge's API at `url` (ASHIGARU_FORGE_URL_<FORGE>) and to `scope`; one
        with no scope takes nothing. Its subjects' links point at `link`
        (ASHIGARU_FORGE_LINK_URL_<FORGE>), the address people use, `url` when none is given."""
        ...

    def account(self, name: str) -> str:
        """An account as the adapter compares it, for the trusted authors read from the environment."""
        ...


@runtime_checkable
class Writer(Protocol):
    """A forge whose subjects are the owner's own, so the Desk writes back to them: the one exception
    to "the Desk only reads a forge" (writeback.py). Both writes are idempotent and read the subject
    first; both raise OSError or ValueError when the forge would not take them."""

    def name_subject(self, key: str, item_id: str, title: str, token: Token) -> bool:
        """Put "(<item_id>)" at the end of the subject's title unless it is there already (in `title`,
        the Desk's last copy, or in the forge's own). True when it wrote."""
        ...

    def finish_subject(self, key: str, token: Token) -> bool:
        """Close the subject at the source, as done, unless it is closed already. True when it wrote."""
        ...


@dataclass(frozen=True)
class Pull:
    """What auto-merge reads of one open PR (automerge.py), at the moment it judges it."""

    author: str
    head_sha: str
    base: str
    """The branch it merges into, whose required checks it is judged by."""
    changed: int
    """Lines added plus lines removed, a file with no lines (a rename, a mode change, an empty file)
    counting as one."""
    open: bool
    draft: bool
    unread: tuple[str, ...] = ()
    """Files the forge shows no diff for: binary, or too large to show."""
    labels: frozenset[str] = frozenset()
    gatehouse: Verdict | None = None
    """What Gatehouse's own triage check reported on the head; None when it has not."""
    changes_requested: frozenset[str] = frozenset()
    """Reviewers whose latest review requests changes."""
    head_ref: str | None = None
    """The branch it merges from, where the forge says: a release PR's is `ashigaru/release-<version>`."""
    head_repo: str | None = None
    """The repo that branch lives in, lower case, where the forge says: a fork's PR names the fork."""


@runtime_checkable
class Merging(Forge, Protocol):
    """A forge the Desk may merge a PR on (automerge.py). `pull` and `merge` raise OSError or
    ValueError when the forge cannot say."""

    def can_merge(self, token: Token) -> bool:
        """The Desk's credential can mint a merge token of its own (an App), not a plain token."""
        ...

    def pull(self, repo: str, number: int, token: Token) -> Pull:
        """The PR as it stands now, its reviews and its head's Gatehouse check included."""
        ...

    def merge(self, repo: str, number: int, sha: str, token: Token) -> bool:
        """Squash-merge the PR only while its head is still `sha`, with a merge token minted for this
        merge alone. False when the forge refuses it as not mergeable or as moved; True when it
        merged."""
        ...


Tree = tuple[Callable[[str], str | None], tuple[str, ...]]
"""A default branch as cuts.py reads it: a file's text by repo-relative path (None when there is none),
and every file path the branch holds."""


@runtime_checkable
class Cutting(Merging, Protocol):
    """A forge the Desk cuts releases on (cuts.py). Each raises OSError or ValueError when the forge
    cannot say or will not take it."""

    def released_at(self, repo: str, token: Token) -> str | None:
        """When the repo's latest release was published (UTC, ISO 8601 with a Z), None when it has none."""
        ...

    def tree(self, repo: str, token: Token) -> Tree:
        """The repo's default branch, read lazily: what the release preflight reads."""
        ...

    def can_dispatch(self, token: Token) -> bool:
        """The Desk's credential can mint a dispatch token of its own (an App), not a plain token."""
        ...

    def dispatch(self, repo: str, inputs: Mapping[str, str], token: Token) -> None:
        """Run the repo's release workflow on its default branch with `inputs`, with a token minted for
        this dispatch alone."""
        ...

    def merged_commit(self, repo: str, number: int, token: Token) -> str | None:
        """The commit the PR merged as, 40 hex characters, lower case; None while it has not merged."""
        ...

    def merged_since(self, repo: str, since: str, token: Token) -> dict[int, str]:
        """Each PR of the repo merged at or after `since` (UTC, ISO 8601 with a Z), by number: when it
        merged, in the same form."""
        ...

    def release_pull(self, repo: str, version: str, token: Token) -> int | None:
        """The number of the repo's open PR from its own `ashigaru/release-<version>` branch, None when
        there is none."""
        ...

    def dispatched_since(self, repo: str, since: str, token: Token) -> bool:
        """A workflow_dispatch run of the release workflow was created at or after `since`: a dispatch
        that seemed to fail may have gone through."""
        ...


@runtime_checkable
class Filing(Protocol):
    """A forge the Desk files a ticket on (cuts.py: the deploy ticket a merged release hands over)."""

    def file_ticket(self, queue: str, subject: str, content: str, token: Token) -> str:
        """Create a ticket in `queue` and return its key (`RT#N`). Raises OSError or ValueError when
        the forge would not take it."""
        ...

    def find_ticket(self, queue: str, subject: str, token: Token) -> str | None:
        """The key (`RT#N`) of a ticket in `queue` whose subject is exactly `subject`, the newest when
        several; None when there is none. Raises OSError or ValueError when the forge cannot say."""
        ...


class AppForge(Forge, Protocol):
    """A forge whose API can be read as an App installed on an org, not with a person's token."""

    def app(self, app_id: str, key_pem: str, org: str) -> Callable[[], str]:
        """A source of the org installation's token, minted on first use and renewed as it nears
        expiry. Raises ValueError for an org it cannot name or a key it cannot sign with."""
        ...

    def workflow_token(self, org: str, audience: str) -> Callable[[str], str | None]:
        """A check of the OIDC tokens the forge's CI jobs carry: called with one, the repo it was issued
        to (`owner/name`, lowercase), or None for one the forge did not sign, not for `audience`,
        expired, or from a repo outside `org`. OSError when the forge's signing keys cannot be read."""
        ...

    def rerun_check(self, repo: str, sha: str, name: str, token: Token) -> list[int]:
        """Rerun the CI job behind each check named `name` on `sha`, with a token the App mints for that
        alone; the jobs it reran. ValueError for a token that is not an App's or no such check; the
        forge's refusal propagates as OSError."""
        ...


def payload_get(payload: Any, *path: str) -> Any:
    """payload[path[0]][path[1]]..., or None where any step is missing or not a mapping."""
    for step in path:
        if not isinstance(payload, Mapping):
            return None
        payload = payload.get(step)
    return payload
