"""What the release cut reads and does on GitHub (GitHub.released_at, tree, dispatch, merged_commit),
against a fake API."""

import base64
import email.message
import io
import json
import urllib.error
import urllib.request
from typing import Any

import pytest

from ashigaru.desk.forges import Cutting, github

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
