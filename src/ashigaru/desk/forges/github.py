"""GitHub: X-Hub-Signature-256, X-GitHub-Delivery, and the events the Desk takes.

CI comes from `workflow_run` (requested, in_progress, completed: one check per
workflow and triggering event) and `check_suite` completed (one check per App
that is not GitHub Actions, whose suites `workflow_run` already names better).
An org webhook receives only `completed` for check suites, so another App's
check appears once it finishes.

Intake comes from `issues` (an outcome), `pull_request` (a story) and `pull_request_review` (the same
story, plus the review it submits or dismisses), keyed `owner/name#number`; GitHub numbers issues and PRs
from one sequence. A label `lane:<lane>` is the lane hint.

`required_checks` names the status checks a branch requires (rulesets, org ones included, and classic
protection), each with the App it must come from, and `reported` what each name and App has said on a
commit; `GitHub.required` joins them by exact name and App, a required check nobody has reported being
pending. Errors propagate: the caller turns them into "could not read".
"""

import base64
import dataclasses
import hashlib
import hmac
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any, cast

from ..model import Kind, Verdict, subject_key
from .base import (
    CIUpdate,
    Delivery,
    Found,
    Gone,
    IntakeItem,
    Pull,
    Releases,
    Search,
    Token,
    Tree,
    bearer,
    payload_get,
)

SIGNATURE = "x-hub-signature-256"
EVENT = "x-github-event"
API = "https://api.github.com"
WRITERS = frozenset({"admin", "maintain", "write"})
"""Collaborator permissions that may write. GitHub reports `maintain` as write and `triage` as read
in this field; `maintain` is named so the rule does not depend on that mapping."""
ACCOUNT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$")
"""A person's login. A bot's (`name[bot]`) never matches, so a bot's intake is always held."""
REPO = re.compile(r"^[a-z0-9_.-]+/[a-z0-9_.-]+$")
ACTIONS_APP = "github-actions"
LANE_LABEL = "lane:"
DESK_LABEL = "desk"
"""The label that puts an issue on the Desk, Scott's call: an issue without it is not `invited`."""
REVIEWS = frozenset({"approved", "changes_requested"})
NOT_A_COLLABORATOR = 404
NOT_FOUND = 404
RULES_TTL = 60.0
"""Seconds a branch's required checks are remembered."""
PAGE = 100
SEARCH_PAGES = 10
"""Search returns at most 1000 results: ten pages of PAGE."""
SEARCHED = ("issue", "pr")
"""The `is:` qualifiers a sweep searches by, one search each: GitHub refuses a search with neither."""
SWEEP_TIMEOUT = 10
MERGE_METHOD = "squash"
GATEHOUSE = ("sdlc / gate (pull_request_target)", 15368)
"""The check that carries Gatehouse's verdict: sdlc's gate job, run on the PR's own event, and the App
that must run it, GitHub Actions, as the org's sdlc fleet CI ruleset pins it. The gate run on a review
comment, a same-named status or another App's check run is not Gatehouse."""
EMPTY_BLOB = "e69de29bb2d1d6434b8b29ae775ad8c2e48c5391"
"""Git's blob of an empty file: an empty file added or removed shows no diff, and is no binary."""
NO_LINES = frozenset({"renamed", "changed"})
"""A file's status when it may change without a line changed: a rename, or a mode change."""
FILE_PAGES = 30
"""GitHub lists a PR's first 3000 files; each one past them still counts a line."""
STANDING = frozenset({"APPROVED", "CHANGES_REQUESTED", "DISMISSED"})
"""The review states that set where a reviewer stands; a comment leaves it as it was."""
WORKFLOW = "ci.yml"
"""The workflow file a release is dispatched to: the repo's own CI, which cuts the release."""
SHA = re.compile(r"^[0-9a-fA-F]{40}$")
MERGE_REFUSED = frozenset({405, 409})
"""What PUT .../merge answers for a PR that cannot merge now (405) or whose head moved (409)."""
LOG = logging.getLogger(__name__)

CONCLUSIONS = {
    "success": Verdict.SUCCESS,
    "failure": Verdict.FAILURE,
    "cancelled": Verdict.CANCELLED,
    "skipped": Verdict.SKIPPED,
    "neutral": Verdict.NEUTRAL,
    "timed_out": Verdict.FAILURE,
    "action_required": Verdict.FAILURE,
    "startup_failure": Verdict.FAILURE,
    "stale": Verdict.FAILURE,
}
"""Anything GitHub adds later that is not here counts as a failure, never as a pass."""


def _verdict(status: Any, conclusion: Any) -> Verdict:
    return CONCLUSIONS.get(str(conclusion), Verdict.FAILURE) if status == "completed" else Verdict.PENDING


def _headers(token: Token) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {bearer(token)}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "ashigaru-desk",
    }


def _get(url: str, token: Token, timeout: int = 5) -> Any:
    """An authenticated GET, parsed as JSON. HTTPError, OSError and ValueError propagate."""
    request = urllib.request.Request(url, headers=_headers(token))
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.load(response)


def _read_subject(url: str, repo: str, number: int, token: Token) -> Any:
    """One read of a subject, issue or PR detail alike: a 404 is `Gone`, any other failure raises."""
    try:
        return _get(url, token, SWEEP_TIMEOUT)
    except urllib.error.HTTPError as error:
        if error.code == NOT_FOUND:
            raise Gone(f"{repo}#{number} is gone: the forge answered 404") from error
        raise


def _items(found: Any, key: str | None = None) -> list[Mapping[str, Any]]:
    """The mappings in a list (or in `found[key]`); anything else is skipped."""
    if key is not None:
        found = found.get(key) if isinstance(found, Mapping) else None
    return [item for item in found if isinstance(item, Mapping)] if isinstance(found, list) else []


Requirement = tuple[str, int | None]
"""A required check: its exact name, and the App that must report it (None: any App or a commit status)."""


def _app(value: Any) -> int | None:
    """A required App id; absent, null or -1 (GitHub's "any source") is any."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def _contexts(found: Any, app: str) -> list[Requirement]:
    """Each `{context, <app>}` entry as a Requirement: ruleset entries name the App `integration_id`,
    classic protection's `app_id`."""
    return [(c, _app(item.get(app))) for item in _items(found) if isinstance(c := item.get("context"), str)]


_rules: dict[tuple[str, str | None], tuple[float, tuple[str, tuple[Requirement, ...]]]] = {}
_clock = time.monotonic


def _valid(repo: str, token: Token) -> str:
    repo = repo.lower()
    if not (token and REPO.match(repo)):
        raise ValueError("a repo as owner/name and a token are needed")
    return repo


def _utc(stamp: str) -> str:
    """A GitHub time as UTC `YYYY-MM-DDTHH:MM:SSZ`; ValueError for text that is not one."""
    return datetime.fromisoformat(stamp).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _default_branch(base: str, token: Token) -> str:
    found = _get(base, token)
    name = found.get("default_branch") if isinstance(found, Mapping) else None
    if not isinstance(name, str) or not name:
        raise ValueError("no default_branch")
    return name


def _ruleset_checks(base: str, quoted: str, token: Token) -> set[Requirement]:
    """Every `required_status_checks` rule on the branch, repo and org rulesets alike, all pages."""
    names: set[Requirement] = set()
    page = 1
    while True:
        rules = _items(_get(f"{base}/rules/branches/{quoted}?per_page={PAGE}&page={page}", token))
        for rule in rules:
            parameters = rule.get("parameters")
            if rule.get("type") == "required_status_checks" and isinstance(parameters, Mapping):
                names.update(_contexts(parameters.get("required_status_checks"), "integration_id"))
        if len(rules) < PAGE:
            return names
        page += 1


def _classic_checks(base: str, quoted: str, token: Token) -> set[Requirement]:
    """The branch's classic protection: its `checks`, and the legacy `contexts` GitHub mirrors them
    into, kept only for a name `checks` does not carry; none when it is unprotected."""
    classic = payload_get(_get(f"{base}/branches/{quoted}", token), "protection", "required_status_checks")
    checks = set(_contexts(payload_get(classic, "checks"), "app_id"))
    legacy = payload_get(classic, "contexts")
    named = {check for check, _ in checks}
    return checks | {
        (c, None)
        for c in (legacy if isinstance(legacy, list) else ())
        if isinstance(c, str) and c not in named
    }


def required_checks(repo: str, branch: str | None, token: Token) -> tuple[str, tuple[Requirement, ...]]:
    """The branch (the default one when None) and the sorted checks it requires, by ruleset (org
    rulesets included) or classic protection, each with the App it must come from; remembered for
    RULES_TTL seconds."""
    repo = _valid(repo, token)
    now = _clock()
    hit = _rules.get((repo, branch))
    if hit and now - hit[0] < RULES_TTL:
        return hit[1]
    base = f"{API}/repos/{repo}"
    name = _default_branch(base, token) if branch is None else branch
    quoted = urllib.parse.quote(name, safe="")
    names = _ruleset_checks(base, quoted, token) | _classic_checks(base, quoted, token)
    result = (name, tuple(sorted(names, key=lambda need: (need[0], need[1] or 0))))
    _rules[(repo, branch)] = (now, result)
    return result


STATUSES = {"success": Verdict.SUCCESS, "pending": Verdict.PENDING}
"""A commit status's state; failure and error (and anything new) count as a failure."""
PASSING = (Verdict.SUCCESS, Verdict.SKIPPED, Verdict.NEUTRAL)


def _combine(verdicts: list[Verdict]) -> Verdict:
    """One name, several entries: any pending is pending, else any failure or cancel fails, else the
    first pass (success preferred)."""
    if Verdict.PENDING in verdicts:
        return Verdict.PENDING
    if Verdict.FAILURE in verdicts or Verdict.CANCELLED in verdicts:
        return Verdict.FAILURE
    if Verdict.SUCCESS in verdicts:
        return Verdict.SUCCESS
    return next((v for v in verdicts if v in PASSING), Verdict.FAILURE)


def _pages(url: str, key: str, token: Token) -> list[Mapping[str, Any]]:
    """Every entry under `key` across the pages of `url` (which takes `&page=`), up to `total_count`."""
    entries: list[Mapping[str, Any]] = []
    page = 1
    while True:
        found = _get(f"{url}&page={page}", token)
        batch = _items(found, key)
        entries += batch
        total = found.get("total_count") if isinstance(found, Mapping) else None
        if len(batch) < PAGE or (isinstance(total, int) and len(entries) >= total):
            return entries
        page += 1


def reported(repo: str, sha: str, token: Token) -> dict[Requirement, Verdict]:
    """What each check has reported on the commit, by name and the App that ran it: check runs
    (latest) and commit statuses (App None). Never cached."""
    repo = _valid(repo, token)
    base = f"{API}/repos/{repo}/commits/{urllib.parse.quote(sha, safe='')}"
    seen: dict[Requirement, list[Verdict]] = {}
    for run in _pages(f"{base}/check-runs?per_page={PAGE}&filter=latest", "check_runs", token):
        if isinstance(name := run.get("name"), str):
            app = _app(payload_get(run, "app", "id"))
            seen.setdefault((name, app), []).append(_verdict(run.get("status"), run.get("conclusion")))
    # The combined status: GitHub already keeps only the latest status of each context.
    for status in _pages(f"{base}/status?per_page={PAGE}", "statuses", token):
        if isinstance(context := status.get("context"), str):
            seen.setdefault((context, None), []).append(
                STATUSES.get(str(status.get("state")), Verdict.FAILURE)
            )
    return {name: _combine(verdicts) for name, verdicts in seen.items()}


def _ordinal(value: Any, what: str) -> str:
    """A GitHub id or attempt number, zero-padded so that text order is number order."""
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"no {what}")
    return f"{value:020d}"


def _repo(payload: Mapping[str, Any]) -> str:
    full_name = payload_get(payload, "repository", "full_name")
    if not isinstance(full_name, str) or "/" not in full_name:
        raise ValueError("no repository.full_name")
    return full_name.lower()


def _text(value: Any, what: str) -> str:
    if not isinstance(value, str | int) or isinstance(value, bool) or value == "":
        raise ValueError(f"no {what}")
    return str(value)


def workflow_run(payload: Mapping[str, Any]) -> tuple[CIUpdate, ...]:
    run = payload.get("workflow_run")
    if not isinstance(run, Mapping):
        raise ValueError("no workflow_run")
    trigger = _text(run.get("event"), "workflow_run.event")
    attempt = _ordinal(run.get("run_attempt") or 1, "workflow_run.run_attempt")
    return (
        CIUpdate(
            repo=_repo(payload),
            sha=_text(run.get("head_sha"), "workflow_run.head_sha").lower(),
            key=f"workflow:{_text(run.get('workflow_id'), 'workflow_run.workflow_id')}:{trigger}",
            name=f"{_text(run.get('name'), 'workflow_run.name')} ({trigger})",
            verdict=_verdict(run.get("status"), run.get("conclusion")),
            run=f"{_ordinal(run.get('id'), 'workflow_run.id')}:{attempt}",
            updated_at=_text(run.get("updated_at"), "workflow_run.updated_at"),
            url=run.get("html_url") if isinstance(run.get("html_url"), str) else None,
        ),
    )


def check_suite(payload: Mapping[str, Any]) -> tuple[CIUpdate, ...]:
    suite = payload.get("check_suite")
    if not isinstance(suite, Mapping):
        raise ValueError("no check_suite")
    found = suite.get("app")
    app: Mapping[str, Any] = found if isinstance(found, Mapping) else {}
    if payload.get("action") != "completed" or app.get("slug") == ACTIONS_APP:
        return ()
    return (
        CIUpdate(
            repo=_repo(payload),
            sha=_text(suite.get("head_sha"), "check_suite.head_sha").lower(),
            key=f"app:{_text(app.get('id'), 'check_suite.app.id')}",
            name=_text(app.get("name") or app.get("slug"), "check_suite.app.name"),
            verdict=_verdict(suite.get("status"), suite.get("conclusion")),
            run=_ordinal(suite.get("id"), "check_suite.id"),
            updated_at=_text(suite.get("updated_at"), "check_suite.updated_at"),
        ),
    )


def _draft(thing: Mapping[str, Any]) -> bool | None:
    return draft if isinstance(draft := thing.get("draft"), bool) else None


def _review(payload: Mapping[str, Any]) -> str | None:
    """The review a `pull_request_review` event submits or dismisses; a plain comment, or any other
    action, changes nothing."""
    action = payload.get("action")
    if action == "dismissed":
        return "dismissed"
    state = payload_get(payload, "review", "state")
    if action == "submitted" and isinstance(state, str) and state.lower() in REVIEWS:
        return state.lower()
    return None


def _intake(
    payload: Mapping[str, Any], subject: str, kind: Kind, *, review: bool = False
) -> tuple[IntakeItem, ...]:
    if payload.get("action") == "deleted":
        return ()
    thing = payload.get(subject)
    if not isinstance(thing, Mapping):
        raise ValueError(f"no {subject}")
    found = _item(
        thing, _repo(payload), kind, subject, merged_in=thing if subject == "pull_request" else None
    )
    return (
        dataclasses.replace(
            found,
            sender=sender if isinstance(sender := payload_get(payload, "sender", "login"), str) else None,
            approves_lane=_lane_label(payload, "labeled"),
            revokes_lane=_lane_label(payload, "unlabeled"),
            review=_review(payload) if review else None,
            head_before=before.lower()
            if payload.get("action") == "synchronize" and isinstance(before := payload.get("before"), str)
            else None,
        ),
    )


def _item(thing: Mapping[str, Any], repo: str, kind: Kind, what: str, *, merged_in: Any) -> IntakeItem:
    """The IntakeItem for an issue or PR mapping, whichever way it reached us (a webhook, a fetch, a
    search). `merged_in` is the mapping that says whether a PR merged (None for an issue): `merged` is
    true there, or (some payloads omit it) `merged_at` is a non-empty string. What only a delivery
    knows (sender, lane changes, review, head_before) the delivery's caller adds."""
    labels = tuple(
        label["name"]
        for label in thing.get("labels") or ()
        if isinstance(label, Mapping) and isinstance(label.get("name"), str)
    )
    lanes = [label[len(LANE_LABEL) :] for label in labels if label.startswith(LANE_LABEL)]
    merged_at = merged_in.get("merged_at") if isinstance(merged_in, Mapping) else None
    merged = isinstance(merged_in, Mapping) and (
        merged_in.get("merged") is True or (isinstance(merged_at, str) and merged_at != "")
    )
    return IntakeItem(
        subject_key=_subject_key(repo, _text(thing.get("number"), f"{what}.number")),
        title=_text(thing.get("title"), f"{what}.title"),
        ref=_text(thing.get("html_url"), f"{what}.html_url"),
        source="github",
        repo=repo,
        kind=kind,
        closed=thing.get("state") == "closed",
        lane_hint=lanes[0] if lanes else None,
        labels=labels,
        author=author if isinstance(author := payload_get(thing, "user", "login"), str) else None,
        merged=merged,
        draft=_draft(thing) if kind is Kind.STORY else None,
        updated_at=updated if isinstance(updated := thing.get("updated_at"), str) else None,
        opened_at=opened if isinstance(opened := thing.get("created_at"), str) else None,
        head=head.lower() if isinstance(head := payload_get(thing, "head", "sha"), str) else None,
        body=body if isinstance(body := thing.get("body"), str) else "",
        head_ref=ref if isinstance(ref := payload_get(thing, "head", "ref"), str) else None,
        invited=kind is Kind.STORY or any(label.casefold() == DESK_LABEL for label in labels),
    )


def _subject_key(repo: str, number: str) -> str:
    """The queue's dedupe key, in the one form every writer uses (model.subject_key)."""
    key = subject_key(f"{repo}#{number}")
    if key is None:
        raise ValueError(f"{repo}#{number} is not an owner/repo#N subject")
    return key


def _lane_label(payload: Mapping[str, Any], action: str) -> str | None:
    """The lane a `labeled` event adds or an `unlabeled` one removes, when its label is `lane:<lane>`."""
    label = payload_get(payload, "label", "name")
    matched = payload.get("action") == action and isinstance(label, str) and label.startswith(LANE_LABEL)
    return label[len(LANE_LABEL) :] if matched else None


def _hit(thing: Mapping[str, Any]) -> Found | None:
    """One search result as a Found; None for one in a repo we cannot name."""
    url = str(thing.get("repository_url"))
    repo = url.removeprefix(f"{API}/repos/").lower()
    pull = thing.get("pull_request")
    if not REPO.match(repo):
        return None
    association = thing.get("author_association")
    found = _item(
        thing, repo, Kind.STORY if isinstance(pull, Mapping) else Kind.OUTCOME, "issue", merged_in=pull
    )
    return Found(found, association if isinstance(association, str) else "", found.body)


class GitHub:
    name = "github"

    def verify(self, headers: Mapping[str, str], body: bytes, secret: bytes) -> bool:
        sent = headers.get(SIGNATURE, "")
        expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
        return hmac.compare_digest(sent.encode(), expected.encode())

    def parse(self, headers: Mapping[str, str], body: bytes) -> Delivery:
        event = headers.get(EVENT, "")
        if not event:
            raise ValueError("no event name")
        try:
            payload = json.loads(body)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ValueError("the payload is not JSON; set the webhook's content type to JSON") from error
        if not isinstance(payload, Mapping):
            raise ValueError("the payload is not an object")
        if event == "workflow_run":
            return Delivery(event, ci=workflow_run(payload))
        if event == "check_suite":
            return Delivery(event, ci=check_suite(payload))
        if event == "issues":
            return Delivery(event, intake=_intake(payload, "issue", Kind.OUTCOME))
        if event == "pull_request":
            return Delivery(event, intake=_intake(payload, "pull_request", Kind.STORY))
        if event == "pull_request_review":
            return Delivery(event, intake=_intake(payload, "pull_request", Kind.STORY, review=True))
        return Delivery(event)

    def app(self, app_id: str, key_pem: str, org: str) -> Callable[[], str]:
        """The org installation's token, as github_app mints it (PyJWT and cryptography are loaded
        only when an App is configured)."""
        from .github_app import InstallationToken

        return InstallationToken(app_id, key_pem, org)

    def workflow_token(self, org: str, audience: str) -> Callable[[str], str | None]:
        """GitHub Actions OIDC tokens, checked against GitHub's JWKS (github_app.WorkflowToken)."""
        from .github_app import WorkflowToken

        return WorkflowToken(org, audience)

    def rerun_check(self, repo: str, sha: str, name: str, token: Token) -> list[int]:
        """Rerun the GitHub Actions job behind each check run on `sha` named `name`, alone or as
        `<workflow> / name` (an Actions check run's id is its job's), with a token the App mints for it
        alone (github_app.ACTIONS: the App needs Actions: write). The jobs it reran. A plain token, a sha
        that is not one, or no such check run is a ValueError; GitHub's refusal propagates (HTTPError)."""
        mint = _minting(token, "actions_token", "only an App's Actions token reruns a check")
        base = f"{API}/repos/{_valid(repo, token)}"
        jobs = _actions_jobs(base, sha, name, token)
        held = mint()
        for job in jobs:
            _write("POST", f"{base}/actions/jobs/{job}/rerun", held, {})
        return jobs

    def may_write(self, repo: str, account: str, token: Token) -> bool:
        """The collaborator permission API: write, maintain or admin. A bot, an outsider (404), a
        failed call or a name that is not a plain account or repo is no; a failure is logged with
        its status or type, never the token or the response."""
        if not (token and REPO.match(repo) and ACCOUNT.match(account)):
            return False
        try:
            # Inside the try: an App's token is minted here, and a failure to mint is a no too.
            request = urllib.request.Request(
                f"{API}/repos/{repo}/collaborators/{account}/permission",
                headers=_headers(token),
            )
            with urllib.request.urlopen(request, timeout=5) as response:
                found = json.load(response)
        except urllib.error.HTTPError as error:
            # 404 is GitHub's answer for an account that is not a collaborator: an ordinary no.
            level = logging.DEBUG if error.code == NOT_A_COLLABORATOR else logging.WARNING
            LOG.log(level, "permission check for %s on %s: HTTP %s", account, repo, error.code)
            return False
        except (OSError, ValueError) as error:
            LOG.warning("permission check for %s on %s failed: %s", account, repo, type(error).__name__)
            return False
        return isinstance(found, Mapping) and found.get("permission") in WRITERS

    def locate(self, key: str) -> tuple[str, int] | None:
        """(owner/repo, N) for an `owner/repo#N` key; None for any other (RT#N, repo:alert)."""
        repo, _, number = key.partition("#")
        return (repo, int(number)) if "/" in repo and number.isdigit() else None

    def subject(self, repo: str, number: int, token: Token) -> IntakeItem:
        """One issue or PR as a delivery would have mapped it, read from the API; a PR takes a second
        call for its merged, draft and head. `Gone` on a 404. Read-only."""
        if not (token and REPO.match(repo)):
            raise ValueError("a repo as owner/name and a token are needed")
        base = f"{API}/repos/{repo}"
        found = _read_subject(f"{base}/issues/{int(number)}", repo, number, token)
        if not isinstance(found, Mapping):
            raise ValueError("the issue is not an object")
        if "pull_request" not in found:
            return _item(found, repo, Kind.OUTCOME, "issue", merged_in=None)
        pull = _read_subject(f"{base}/pulls/{int(number)}", repo, number, token)
        if not isinstance(pull, Mapping):
            raise ValueError("the pull request is not an object")
        return _item(pull, repo, Kind.STORY, "pull_request", merged_in=pull)

    def updated(self, org: str, since: str, token: Token) -> Search:
        """Every issue and PR in `org` changed at or after `since`, oldest change first, by search.
        GitHub's search refuses (422) a query that does not say `is:issue` or `is:pull-request`, so
        it runs once for each and merges the hits. Not `complete` when the cap of SEARCH_PAGES full
        pages cut either short; `reached` is then the earliest change time a cut search read up to,
        so the caller reads on from there and loses nothing from either. A hit whose repository is
        not owner/name is skipped. Read-only."""
        if not (token and ACCOUNT.match(org)):
            raise ValueError("an org login and a token are needed")
        found: list[Found] = []
        cut: list[str] = []
        for kind in SEARCHED:
            read: list[Found] = []
            for page in range(1, SEARCH_PAGES + 1):
                query = urllib.parse.urlencode(
                    {
                        "q": f"org:{org} is:{kind} updated:>={since}",
                        "sort": "updated",
                        "order": "asc",
                        "per_page": PAGE,
                        "page": page,
                    }
                )
                hits = _items(_get(f"{API}/search/issues?{query}", token, SWEEP_TIMEOUT), "items")
                read += [hit for thing in hits if (hit := _hit(thing)) is not None]
                if len(hits) < PAGE:
                    break
            else:
                cut.append(read[-1].item.updated_at or since if read else since)
            found += read
        found.sort(key=lambda hit: hit.item.updated_at or "")
        return Search(found, complete=not cut, reached=min(cut) if cut else None)

    def releases(self, repo: str, token: Token) -> Releases:
        """CHANGELOG.md on the default branch (contents API; a 404 is none) and every tag, a page of
        PAGE at a time; a repo the forge answers 404 for (deleted, or out of the token's reach) has
        neither. Read-only."""
        base = f"{API}/repos/{_valid(repo, token)}"
        try:
            found = _get(f"{base}/contents/CHANGELOG.md", token, SWEEP_TIMEOUT)
        except urllib.error.HTTPError as error:
            if error.code != NOT_FOUND:
                raise
            found = None
        changelog = None
        if isinstance(found, Mapping):
            if found.get("encoding") != "base64" or not isinstance(found.get("content"), str):
                raise ValueError("CHANGELOG.md is not a base64 file")
            changelog = base64.b64decode(found["content"]).decode("utf-8", "replace")
        tags: set[str] = set()
        page = 1
        while True:
            try:
                listed = _get(f"{base}/tags?per_page={PAGE}&page={page}", token, SWEEP_TIMEOUT)
            except urllib.error.HTTPError as error:
                if error.code != NOT_FOUND:
                    raise
                return Releases(None, frozenset())
            if not isinstance(listed, list):
                raise ValueError("the tags are not a list")
            tags |= {name for tag in _items(listed) if isinstance(name := tag.get("name"), str)}
            if len(listed) < PAGE:
                return Releases(changelog, frozenset(tags))
            page += 1

    def required(
        self, repo: str, sha: str, branch: str | None, token: Token
    ) -> tuple[str, dict[str, Verdict]]:
        """The branch and each required check's verdict on `sha`; one nobody has reported is pending.
        Names match exactly, and a check required from an App counts only that App's check runs, as
        GitHub's merge gate does: a same-named status or another App's run does not satisfy it."""
        name, wanted = required_checks(repo, branch, token)
        by_name: dict[str, list[tuple[int | None, Verdict]]] = {}
        for (check, app), verdict in (reported(repo, sha, token) if wanted else {}).items():
            by_name.setdefault(check, []).append((app, verdict))
        verdicts: dict[str, list[Verdict]] = {}
        for check, app in wanted:
            matched = [v for a, v in by_name.get(check, []) if app is None or a == app]
            verdicts.setdefault(check, []).append(_combine(matched) if matched else Verdict.PENDING)
        return name, {check: _combine(found) for check, found in verdicts.items()}

    def can_merge(self, token: Token) -> bool:
        """An App's token source, which mints a merge token per merge; a plain token merges nothing."""
        return callable(getattr(token, "merge_token", None))

    def pull(self, repo: str, number: int, token: Token) -> Pull:
        """The PR, its files, its reviews and its head's Gatehouse check (GATEHOUSE, its App pinned)."""
        base = f"{API}/repos/{_valid(repo, token)}/pulls/{int(number)}"
        found = _get(base, token, SWEEP_TIMEOUT)
        if not isinstance(found, Mapping):
            raise ValueError("the pull request is not an object")
        sha, author = payload_get(found, "head", "sha"), payload_get(found, "user", "login")
        into = payload_get(found, "base", "ref")
        if not (isinstance(sha, str) and isinstance(author, str) and isinstance(into, str)):
            raise ValueError("the pull request has no head, base or author")
        added, removed, count = (found.get(key) for key in ("additions", "deletions", "changed_files"))
        if not (isinstance(added, int) and isinstance(removed, int) and isinstance(count, int)):
            raise ValueError("the pull request has no size")
        lines, unread = _files(base, count, token)
        return Pull(
            author=author,
            head_sha=sha.lower(),
            base=into,
            changed=max(added + removed, lines),
            open=found.get("state") == "open" and not found.get("merged"),
            draft=bool(found.get("draft")),
            unread=unread,
            labels=frozenset(label["name"] for label in _items(found.get("labels")) if "name" in label),
            gatehouse=reported(repo, sha, token).get(GATEHOUSE),
            changes_requested=_changes_requested(base, token),
            head_ref=head_ref if isinstance(head_ref := payload_get(found, "head", "ref"), str) else None,
            head_repo=home.lower()
            if isinstance(home := payload_get(found, "head", "repo", "full_name"), str)
            else None,
        )

    def merge(self, repo: str, number: int, sha: str, token: Token) -> bool:
        """PUT .../merge, squash, pinned to `sha`, with a token the App mints for this merge alone
        (github_app.MERGE: the App needs Contents: write). A plain token is a ValueError: it never
        merges. 405 and 409 are a refusal (False); any other error propagates."""
        mint = _minting(token, "merge_token", "only an App's merge token merges")
        url = f"{API}/repos/{_valid(repo, token)}/pulls/{int(number)}/merge"
        try:
            found = _write("PUT", url, mint(), {"sha": sha, "merge_method": MERGE_METHOD})
        except urllib.error.HTTPError as error:
            if error.code in MERGE_REFUSED:
                return False
            raise
        return isinstance(found, Mapping) and found.get("merged") is True

    def released_at(self, repo: str, token: Token) -> str | None:
        """When the latest release was published, as UTC `YYYY-MM-DDTHH:MM:SSZ`; None when there is none
        (a 404). Read-only."""
        try:
            found = _get(f"{API}/repos/{_valid(repo, token)}/releases/latest", token, SWEEP_TIMEOUT)
        except urllib.error.HTTPError as error:
            if error.code != NOT_FOUND:
                raise
            return None
        published = found.get("published_at") if isinstance(found, Mapping) else None
        if not isinstance(published, str):
            raise ValueError("the release has no published_at")
        return _utc(published)

    def tree(self, repo: str, token: Token) -> Tree:
        """The default branch's every file path, in one listing, and a reader of each file's text (the
        contents API, a path at a time, kept; a 404 is None; a path not listed is None unasked). A
        truncated listing is a ValueError: the tree is too large to read whole. Read-only."""
        base = f"{API}/repos/{_valid(repo, token)}"
        branch = _default_branch(base, token)
        listed = _get(
            f"{base}/git/trees/{urllib.parse.quote(branch, safe='')}?recursive=1", token, SWEEP_TIMEOUT
        )
        if not isinstance(listed, Mapping) or not isinstance(listed.get("tree"), list):
            raise ValueError("the tree is not a listing")
        if listed.get("truncated"):
            raise ValueError("the tree is too large to read whole")
        paths = tuple(
            sorted(
                path
                for entry in _items(listed["tree"])
                if entry.get("type") == "blob" and isinstance(path := entry.get("path"), str)
            )
        )
        known, read = frozenset(paths), dict[str, str | None]()

        def text(path: str) -> str | None:
            if path not in known:
                return None
            if path not in read:
                url = f"{base}/contents/{urllib.parse.quote(path)}?ref={urllib.parse.quote(branch, safe='')}"
                try:
                    found = _get(url, token, SWEEP_TIMEOUT)
                except urllib.error.HTTPError as error:
                    if error.code != NOT_FOUND:
                        raise
                    found = None
                if found is None:
                    read[path] = None
                elif (
                    not isinstance(found, Mapping)
                    or found.get("encoding") != "base64"
                    or not isinstance(found.get("content"), str)
                ):
                    raise ValueError(f"{path} is not a base64 file")
                else:
                    read[path] = base64.b64decode(found["content"]).decode("utf-8", "replace")
            return read[path]

        return text, paths

    def can_dispatch(self, token: Token) -> bool:
        """An App's token source, which mints a dispatch token per dispatch; a plain token dispatches
        nothing."""
        return callable(getattr(token, "dispatch_token", None))

    def dispatch(self, repo: str, inputs: Mapping[str, str], token: Token) -> None:
        """POST .../actions/workflows/WORKFLOW/dispatches on the default branch with `inputs`, with a
        token the App mints for this dispatch alone (github_app.DISPATCH: the App needs Actions:
        write). A plain token is a ValueError. GitHub's 204 (or a 200) is done; any error propagates."""
        mint = getattr(token, "dispatch_token", None)
        if not callable(mint):
            raise ValueError("only an App's dispatch token dispatches")
        base = f"{API}/repos/{_valid(repo, token)}"
        request = urllib.request.Request(
            f"{base}/actions/workflows/{WORKFLOW}/dispatches",
            data=json.dumps({"ref": _default_branch(base, token), "inputs": dict(inputs)}).encode(),
            headers={**_headers(mint()), "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=SWEEP_TIMEOUT):
            pass

    def merged_commit(self, repo: str, number: int, token: Token) -> str | None:
        """The commit the PR merged as (lower case), None while it has not merged. Read-only."""
        found = _get(f"{API}/repos/{_valid(repo, token)}/pulls/{int(number)}", token, SWEEP_TIMEOUT)
        if not isinstance(found, Mapping):
            raise ValueError("the pull request is not an object")
        sha = found.get("merge_commit_sha")
        if found.get("merged") is True and isinstance(sha, str) and SHA.match(sha):
            return sha.lower()
        return None

    def merged_since(self, repo: str, since: str, token: Token) -> dict[int, str]:
        """Each PR merged at or after `since`, by number, with when it merged (UTC, `...Z`): the closed
        PRs by last update, newest first, until a page is short or ends before `since` (a PR merges no
        later than it updates). More than SEARCH_PAGES pages is a ValueError, never a partial answer.
        Read-only."""
        base, floor = f"{API}/repos/{_valid(repo, token)}", _utc(since)
        merged: dict[int, str] = {}
        for page in range(1, SEARCH_PAGES + 1):
            pulls = _items(
                _get(
                    f"{base}/pulls?state=closed&sort=updated&direction=desc&per_page={PAGE}&page={page}",
                    token,
                    SWEEP_TIMEOUT,
                )
            )
            for pull in pulls:
                at, number = pull.get("merged_at"), pull.get("number")
                if (
                    isinstance(at, str)
                    and isinstance(number, int)
                    and not isinstance(number, bool)
                    and _utc(at) >= floor
                ):
                    merged[number] = _utc(at)
            touched = pulls[-1].get("updated_at") if pulls else None
            if len(pulls) < PAGE or (isinstance(touched, str) and _utc(touched) < floor):
                return merged
        raise ValueError("too many closed pull requests to read")

    def release_pull(self, repo: str, version: str, token: Token) -> int | None:
        """The number of the repo's open PR from its own `ashigaru/release-<version>` branch (a fork's
        is no release), None when there is none. Read-only."""
        repo = _valid(repo, token)
        query = urllib.parse.urlencode(
            {"state": "open", "head": f"{repo.split('/')[0]}:ashigaru/release-{version}", "per_page": 10}
        )
        for pull in _items(_get(f"{API}/repos/{repo}/pulls?{query}", token, SWEEP_TIMEOUT)):
            full_name, number = payload_get(pull, "head", "repo", "full_name"), pull.get("number")
            if (
                isinstance(full_name, str)
                and full_name.lower() == repo
                and isinstance(number, int)
                and not isinstance(number, bool)
            ):
                return number
        return None

    def dispatched_since(self, repo: str, since: str, token: Token) -> bool:
        """A workflow_dispatch run of WORKFLOW was created at or after `since` (UTC, `...Z`). Read-only,
        with a token the App mints for this read alone (github_app.RUNS: READ holds no Actions); a plain
        token reads with itself."""
        query = urllib.parse.urlencode({"event": "workflow_dispatch", "created": f">={since}", "per_page": 1})
        url = f"{API}/repos/{_valid(repo, token)}/actions/workflows/{WORKFLOW}/runs?{query}"
        mint = getattr(token, "runs_token", None)
        found = _get(url, mint() if callable(mint) else token, SWEEP_TIMEOUT)
        count = found.get("total_count") if isinstance(found, Mapping) else None
        if not isinstance(count, int) or isinstance(count, bool):
            raise ValueError("the runs have no total_count")
        return count > 0


def _minting(token: Token, kind: str, refused: str) -> Callable[[], str]:
    """The App's minter of a token for one write (`merge_token`, `actions_token`); ValueError, saying
    `refused`, for a plain token, which never writes."""
    mint = getattr(token, kind, None)
    if not callable(mint):
        raise ValueError(refused)
    return cast(Callable[[], str], mint)


def _write(method: str, url: str, held: str, body: Mapping[str, Any]) -> Any:
    """One write with a minted token, its JSON answer parsed (None for an empty one). Errors propagate."""
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={**_headers(held), "Content-Type": "application/json"},
        method=method,
    )
    with urllib.request.urlopen(request, timeout=SWEEP_TIMEOUT) as response:
        answered = response.read()
    return json.loads(answered) if answered.strip() else None


def _actions_jobs(base: str, sha: str, name: str, token: Token) -> list[int]:
    """The GitHub Actions jobs behind the check runs on `sha` named `name`, alone or as
    `<workflow> / name`: an Actions check run's id is its job's. ValueError for a sha that is not one,
    or no such check run."""
    if not re.fullmatch(r"[0-9a-f]{40}", sha):
        raise ValueError("a full commit sha is needed")
    runs = _pages(f"{base}/commits/{sha}/check-runs?per_page={PAGE}", "check_runs", token)
    jobs = [
        int(run["id"])
        for run in runs
        if isinstance(run.get("id"), int)
        and payload_get(run, "app", "slug") == "github-actions"
        and str(run.get("name", "")).rpartition(" / ")[2] == name
    ]
    if not jobs:
        raise ValueError(f"no {name} check run on {sha}")
    return jobs


def _files(pull: str, count: int, token: Token) -> tuple[int, tuple[str, ...]]:
    """(the PR's changed lines, a file with none counting one; the files it shows no diff for) over
    every page of its files."""
    lines, unread = 0, []
    for page in range(1, min(-(-count // PAGE), FILE_PAGES) + 1):
        for entry in _items(_get(f"{pull}/files?per_page={PAGE}&page={page}", token, SWEEP_TIMEOUT)):
            changes, name = entry.get("changes"), str(entry.get("filename"))
            if not isinstance(changes, int):
                raise ValueError("a file has no size")
            lines += max(changes, 1)
            empty = changes == 0 and (entry.get("status") in NO_LINES or entry.get("sha") == EMPTY_BLOB)
            if "patch" not in entry and not empty:
                unread.append(name)
    return max(lines, count), tuple(sorted(unread))


def _changes_requested(pull: str, token: Token) -> frozenset[str]:
    """Each reviewer whose latest standing review (STANDING, in the order submitted) requests changes."""
    latest: dict[str, str] = {}
    page = 1
    while True:
        reviews = _items(_get(f"{pull}/reviews?per_page={PAGE}&page={page}", token, SWEEP_TIMEOUT))
        for review in reviews:
            who, state = payload_get(review, "user", "login"), review.get("state")
            if isinstance(who, str) and state in STANDING:
                latest[who] = state
        if len(reviews) < PAGE:
            return frozenset(who for who, state in latest.items() if state == "CHANGES_REQUESTED")
        page += 1


FORGE = GitHub()
