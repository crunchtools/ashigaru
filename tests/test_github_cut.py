"""What the release cut reads and does on GitHub (GitHub.released_at, tree, dispatch, merged_commit),
against a fake API."""

import base64
import email.message
import io
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import pytest

from ashigaru.desk.forges import Cutting, github, github_app

NEWEST_OWN = 11
REPO, SHA = "example-org/widgets", "ab" * 20
BASE = f"{github.API}/repos/{REPO}"


class Fake:
    """Answers each URL from `routes` (an int is an HTTP error code); records every request."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, routes: dict[str, Any]) -> None:
        self.routes, self.requests = routes, list[urllib.request.Request]()
        monkeypatch.setattr(github.urllib.request, "urlopen", self)

    def __call__(self, request: urllib.request.Request, timeout: float) -> io.BytesIO:
        self.requests.append(request)
        url = request.full_url.removeprefix(BASE)
        body = self.routes[url]
        if isinstance(body, int):
            raise urllib.error.HTTPError(request.full_url, body, "error", email.message.Message(), None)
        return io.BytesIO(b"" if body is None else json.dumps(body).encode())

    def seen(self, url: str) -> list[urllib.request.Request]:
        return [r for r in self.requests if r.full_url.removeprefix(BASE) == url]


def test_github_is_a_forge_that_cuts() -> None:
    assert isinstance(github.FORGE, Cutting)


def test_a_repo_with_no_release_has_no_release_time(monkeypatch: pytest.MonkeyPatch) -> None:
    Fake(monkeypatch, {"/releases/latest": 404})
    assert github.FORGE.released_at(REPO, "t") is None


def test_a_release_time_is_normalised_to_utc_seconds(monkeypatch: pytest.MonkeyPatch) -> None:
    Fake(monkeypatch, {"/releases/latest": {"published_at": "2026-11-29T01:02:03+00:00"}})
    assert github.FORGE.released_at(REPO, "t") == "2026-11-29T01:02:03Z"
    Fake(monkeypatch, {"/releases/latest": {"published_at": "2026-11-29T03:02:03.5+02:00"}})
    assert github.FORGE.released_at(REPO, "t") == "2026-11-29T01:02:03Z"


@pytest.mark.parametrize("found", [{}, {"published_at": 7}, []])
def test_a_release_with_no_time_is_a_value_error(monkeypatch: pytest.MonkeyPatch, found: Any) -> None:
    Fake(monkeypatch, {"/releases/latest": found})
    with pytest.raises(ValueError):
        github.FORGE.released_at(REPO, "t")


def test_another_release_error_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    Fake(monkeypatch, {"/releases/latest": 500})
    with pytest.raises(urllib.error.HTTPError):
        github.FORGE.released_at(REPO, "t")


def listing(**fields: Any) -> dict[str, Any]:
    return {
        "tree": [
            {"path": "CHANGELOG.md", "type": "blob"},
            {"path": "src", "type": "tree"},
            {"path": "src/a b.py", "type": "blob"},
            {"path": "gone.txt", "type": "blob"},
        ],
        "truncated": False,
        **fields,
    }


def content(text: str) -> dict[str, str]:
    return {"encoding": "base64", "content": base64.b64encode(text.encode()).decode()}


def test_the_tree_lists_every_file_and_reads_each_lazily_once(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Fake(
        monkeypatch,
        {
            "": {"default_branch": "main"},
            "/git/trees/main?recursive=1": listing(),
            "/contents/CHANGELOG.md?ref=main": content("# Changelog\n"),
            "/contents/src/a%20b.py?ref=main": content("x = 1\n"),
            "/contents/gone.txt?ref=main": 404,
        },
    )
    read, paths = github.FORGE.tree(REPO, "t")
    assert paths == ("CHANGELOG.md", "gone.txt", "src/a b.py")
    assert not [r for r in fake.requests if "/contents/" in r.full_url]  # nothing read yet
    assert read("CHANGELOG.md") == "# Changelog\n"
    assert read("CHANGELOG.md") == "# Changelog\n"
    assert read("src/a b.py") == "x = 1\n"
    assert read("gone.txt") is None and read("gone.txt") is None
    assert len(fake.seen("/contents/CHANGELOG.md?ref=main")) == 1
    assert len(fake.seen("/contents/gone.txt?ref=main")) == 1
    count = len(fake.requests)
    assert read("not/listed.txt") is None
    assert len(fake.requests) == count  # a path the listing lacks costs no call


def test_a_truncated_tree_is_a_value_error(monkeypatch: pytest.MonkeyPatch) -> None:
    Fake(
        monkeypatch,
        {"": {"default_branch": "main"}, "/git/trees/main?recursive=1": listing(truncated=True)},
    )
    with pytest.raises(ValueError, match="too large"):
        github.FORGE.tree(REPO, "t")


class Minting:
    """A token source with a read token and a dispatch token apart."""

    def __call__(self) -> str:
        return "read-token"

    def dispatch_token(self) -> str:
        return "dispatch-token"


def test_a_dispatch_runs_the_workflow_on_the_default_branch_with_the_dispatch_token(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = Fake(
        monkeypatch,
        {"": {"default_branch": "trunk"}, f"/actions/workflows/{github.WORKFLOW}/dispatches": None},
    )
    token = Minting()
    assert github.FORGE.can_dispatch(token) and not github.FORGE.can_dispatch("plain")
    github.FORGE.dispatch(REPO, {"version": "1.2.3"}, token)
    (post,) = fake.seen(f"/actions/workflows/{github.WORKFLOW}/dispatches")
    assert post.get_method() == "POST"
    assert isinstance(post.data, bytes)
    assert json.loads(post.data) == {"ref": "trunk", "inputs": {"version": "1.2.3"}}
    assert post.get_header("Authorization") == "Bearer dispatch-token"
    (branch,) = fake.seen("")
    assert branch.get_header("Authorization") == "Bearer read-token"


def test_a_refused_dispatch_propagates(monkeypatch: pytest.MonkeyPatch) -> None:
    Fake(
        monkeypatch,
        {"": {"default_branch": "main"}, f"/actions/workflows/{github.WORKFLOW}/dispatches": 422},
    )
    with pytest.raises(urllib.error.HTTPError):
        github.FORGE.dispatch(REPO, {}, Minting())


def test_a_plain_token_never_dispatches(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Fake(monkeypatch, {})
    with pytest.raises(ValueError, match="dispatch token"):
        github.FORGE.dispatch(REPO, {"version": "1.2.3"}, "ghp_plain")
    assert fake.requests == []


@pytest.mark.parametrize(
    ("found", "sha"),
    [
        ({"merged": True, "merge_commit_sha": SHA.upper()}, SHA),
        ({"merged": False, "merge_commit_sha": SHA}, None),  # a test merge commit, not a merge
        ({"merged": True, "merge_commit_sha": None}, None),
        ({"merged": True, "merge_commit_sha": "abc"}, None),
    ],
)
def test_a_merged_pr_names_its_commit_and_an_unmerged_one_none(
    monkeypatch: pytest.MonkeyPatch, found: dict[str, Any], sha: str | None
) -> None:
    Fake(monkeypatch, {"/pulls/7": found})
    assert github.FORGE.merged_commit(REPO, 7, "t") == sha


@pytest.mark.parametrize(
    ("home", "head_repo"),
    [({"full_name": "Example-Org/Fork"}, "example-org/fork"), (None, None), ({}, None)],
    ids=["named", "source-deleted", "unnamed"],
)
def test_a_pull_names_its_head_branch(
    monkeypatch: pytest.MonkeyPatch, home: Any, head_repo: str | None
) -> None:
    pr = {
        "user": {"login": "a-writer"},
        "head": {"sha": SHA, "ref": "ashigaru/release-1.2.3", "repo": home},
        "base": {"ref": "main"},
        "state": "open",
        "additions": 1,
        "deletions": 0,
        "changed_files": 1,
        "labels": [],
    }
    Fake(
        monkeypatch,
        {
            "/pulls/7": pr,
            "/pulls/7/files?per_page=100&page=1": [{"filename": "a", "changes": 1, "patch": "@@"}],
            "/pulls/7/reviews?per_page=100&page=1": [],
            f"/commits/{SHA}/check-runs?per_page=100&filter=latest&page=1": {"check_runs": []},
            f"/commits/{SHA}/status?per_page=100&page=1": {"statuses": []},
        },
    )
    found = github.FORGE.pull(REPO, 7, "t")
    assert (found.head_ref, found.head_repo) == ("ashigaru/release-1.2.3", head_repo)


RUNS = (
    f"/actions/workflows/{github.WORKFLOW}/runs"
    "?event=workflow_dispatch&created=%3E%3D2026-11-29T00%3A00%3A00Z&per_page=1"
)


def _pull(number: int, merged: str | None, updated: str) -> dict[str, Any]:
    return {"number": number, "merged_at": merged, "updated_at": updated}


def _closed(page: int) -> str:
    return f"/pulls?state=closed&sort=updated&direction=desc&per_page={github.PAGE}&page={page}"


def test_merged_since_keeps_the_merges_at_or_after_the_time(monkeypatch: pytest.MonkeyPatch) -> None:
    Fake(
        monkeypatch,
        {
            _closed(1): [
                _pull(5, "2026-11-30T00:00:00Z", "2026-12-01T00:00:00Z"),
                _pull(4, None, "2026-11-29T12:00:00Z"),
                _pull(3, "2026-11-29T00:00:00Z", "2026-11-29T00:00:00Z"),
                _pull(2, "2026-11-28T23:59:59Z", "2026-11-28T23:59:59Z"),
            ]
        },
    )
    found = github.FORGE.merged_since(REPO, "2026-11-29T00:00:00Z", "t")
    assert found == {5: "2026-11-30T00:00:00Z", 3: "2026-11-29T00:00:00Z"}


def test_merged_since_normalises_offsets(monkeypatch: pytest.MonkeyPatch) -> None:
    Fake(monkeypatch, {_closed(1): [_pull(8, "2026-11-29T02:00:00+02:00", "2026-11-29T02:00:00+02:00")]})
    assert github.FORGE.merged_since(REPO, "2026-11-28T23:00:00-01:00", "t") == {8: "2026-11-29T00:00:00Z"}
    assert github.FORGE.merged_since(REPO, "2026-11-29T00:00:01Z", "t") == {}


def test_merged_since_pages_until_a_page_ends_before_the_time(monkeypatch: pytest.MonkeyPatch) -> None:
    new = [_pull(n, "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z") for n in range(github.PAGE)]
    fake = Fake(
        monkeypatch,
        {_closed(1): new, _closed(2): [_pull(900, None, "2026-11-01T00:00:00Z")] * github.PAGE},
    )
    found = github.FORGE.merged_since(REPO, "2026-11-29T00:00:00Z", "t")
    assert len(found) == github.PAGE
    assert fake.seen(_closed(3)) == []


def test_merged_since_stops_on_a_short_page(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = Fake(monkeypatch, {_closed(1): [_pull(1, "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z")]})
    assert github.FORGE.merged_since(REPO, "2026-11-29T00:00:00Z", "t") == {1: "2026-12-01T00:00:00Z"}
    assert len(fake.requests) == 1


def test_merged_since_past_the_page_cap_is_a_value_error(monkeypatch: pytest.MonkeyPatch) -> None:
    full = [_pull(1, "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z")] * github.PAGE
    Fake(monkeypatch, {_closed(page): full for page in range(1, github.SEARCH_PAGES + 1)})
    with pytest.raises(ValueError, match="too many closed pull requests"):
        github.FORGE.merged_since(REPO, "2026-11-29T00:00:00Z", "t")


def test_a_release_pull_is_the_repos_own_open_branch_not_a_forks(monkeypatch: pytest.MonkeyPatch) -> None:
    head = urllib.parse.urlencode(
        {"state": "open", "head": "example-org:ashigaru/release-1.2.3", "per_page": 10}
    )
    fake = Fake(
        monkeypatch,
        {
            f"/pulls?{head}": [
                {"number": 7, "head": {"repo": {"full_name": "fork/widgets"}}},
                {"number": 9, "head": {"repo": None}},
                {"number": NEWEST_OWN, "head": {"repo": {"full_name": "Example-Org/Widgets"}}},
            ]
        },
    )
    assert github.FORGE.release_pull(REPO, "1.2.3", "t") == NEWEST_OWN
    assert fake.requests[0].full_url.endswith("head=example-org%3Aashigaru%2Frelease-1.2.3&per_page=10")
    Fake(monkeypatch, {f"/pulls?{head}": [{"number": 7, "head": {"repo": {"full_name": "fork/widgets"}}}]})
    assert github.FORGE.release_pull(REPO, "1.2.3", "t") is None


@pytest.mark.parametrize(("count", "expected"), [(1, True), (0, False)])
def test_a_dispatch_since_is_the_runs_count(
    monkeypatch: pytest.MonkeyPatch, count: int, expected: bool
) -> None:
    url = RUNS
    fake = Fake(monkeypatch, {url: {"total_count": count, "workflow_runs": []}})
    assert github.FORGE.dispatched_since(REPO, "2026-11-29T00:00:00Z", "t") is expected
    assert len(fake.seen(url)) == 1


@pytest.mark.parametrize("found", [{}, {"total_count": "1"}, [], {"total_count": True}])
def test_a_dispatch_since_with_no_count_is_a_value_error(monkeypatch: pytest.MonkeyPatch, found: Any) -> None:
    url = RUNS
    Fake(monkeypatch, {url: found})
    with pytest.raises(ValueError):
        github.FORGE.dispatched_since(REPO, "2026-11-29T00:00:00Z", "t")


def test_the_read_token_reads_actions() -> None:
    assert github_app.READ["actions"] == "read"
