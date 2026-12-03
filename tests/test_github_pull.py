"""What auto-merge reads of a GitHub PR (GitHub.pull), against a fake API: its size with binary files
and renames, where each reviewer stands, and Gatehouse's check pinned to the App that runs it."""

import io
import json
import urllib.request
from typing import Any

import pytest

from ashigaru.desk.forges import github
from ashigaru.desk.model import Verdict

REPO, SHA = "example-org/widgets", "a" * 40
PULL = "/pulls/7"
NAME, ACTIONS = github.GATEHOUSE
OTHER_APP = 812345
MANY = 400
"""Files in a PR, more than one page of them."""


def pr(**fields: Any) -> dict[str, Any]:
    return {"user": {"login": "a-writer"}, "head": {"sha": SHA}, "base": {"ref": "release-2"},
            "state": "open", "additions": 10, "deletions": 2, "changed_files": 1, "labels": [],
            **fields}  # fmt: skip


def run(name: str, app: int, conclusion: str = "success") -> dict[str, Any]:
    return {"name": name, "app": {"id": app}, "status": "completed", "conclusion": conclusion}


def text(name: str, changes: int = 12) -> dict[str, Any]:
    return {"filename": name, "status": "modified", "changes": changes, "patch": "@@"}


def review(who: str, state: str) -> dict[str, Any]:
    return {"user": {"login": who}, "state": state}


def install(
    monkeypatch: pytest.MonkeyPatch,
    files: list[dict[str, Any]] | None = None,
    reviews: list[dict[str, Any]] | None = None,
    runs: list[dict[str, Any]] | None = None,
    statuses: list[dict[str, Any]] | None = None,
    **fields: Any,
) -> None:
    routes = {
        PULL: pr(**fields),
        f"{PULL}/files": [text("a.py")] if files is None else files,
        f"{PULL}/reviews": reviews or [],
        f"/commits/{SHA}/check-runs": {"check_runs": [run(NAME, ACTIONS)] if runs is None else runs},
        f"/commits/{SHA}/status": {"statuses": statuses or []},
    }

    def urlopen(request: urllib.request.Request, timeout: float) -> io.BytesIO:
        path = request.full_url.removeprefix(f"{github.API}/repos/{REPO}").partition("?")[0]
        body = routes[path]
        if isinstance(body, list) and "page=1" not in request.full_url:
            body = []
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(github.urllib.request, "urlopen", urlopen)


def pull() -> Any:
    return github.FORGE.pull(REPO, 7, "token")


def test_a_pr_is_read_with_its_base_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    install(monkeypatch)
    found = pull()
    assert (found.base, found.changed, found.unread, found.gatehouse) == (
        "release-2",
        12,
        (),
        Verdict.SUCCESS,
    )


@pytest.mark.parametrize(
    ("runs", "statuses", "verdict"),
    [
        ([run(NAME, OTHER_APP)], [], None),  # another App's run of that name
        ([], [{"context": NAME, "state": "success"}], None),  # a commit status of that name
        ([run("Gatehouse triage", ACTIONS)], [], None),  # the job's bare name is not the check
        ([run("Gatehouse triage / Gatehouse triage", ACTIONS)], [], None),  # the retired ruleset's check
        ([run("sdlc / gate (pull_request_review_comment)", ACTIONS)], [], None),  # a reply's re-run
        ([run(NAME, ACTIONS, "failure")], [], Verdict.FAILURE),
        ([run(NAME, ACTIONS, "skipped")], [], Verdict.SKIPPED),
        ([run(NAME, ACTIONS), run(NAME, OTHER_APP, "failure")], [], Verdict.SUCCESS),
    ],
)
def test_gatehouse_is_its_own_apps_check_alone(
    monkeypatch: pytest.MonkeyPatch, runs: list[dict[str, Any]], statuses: list[dict[str, Any]], verdict: Any
) -> None:
    install(monkeypatch, runs=runs, statuses=statuses)
    assert pull().gatehouse == verdict


def test_gatehouse_is_the_sdlc_gate_check_github_actions_runs() -> None:
    """The name and App the org's sdlc fleet CI ruleset requires, as a fleet PR's check run reports them."""
    assert github.GATEHOUSE == ("sdlc / gate (pull_request_target)", 15368)


def test_binary_files_and_renames_count(monkeypatch: pytest.MonkeyPatch) -> None:
    files = [
        text("a.py", 10),
        {"filename": "desk.db", "status": "added", "changes": 0, "sha": "b" * 40},  # binary: no patch
        {"filename": "new.py", "status": "renamed", "changes": 0, "previous_filename": "old.py"},
        {"filename": "run.sh", "status": "changed", "changes": 0},  # mode change
        {"filename": "__init__.py", "status": "added", "changes": 0, "sha": github.EMPTY_BLOB},
        {"filename": "big.json", "status": "modified", "changes": 900},  # too large to show
    ]
    install(monkeypatch, files=files, additions=10, deletions=0, changed_files=len(files))
    found = pull()
    assert found.changed == 10 + 1 + 1 + 1 + 1 + 900
    assert found.unread == ("big.json", "desk.db")


def test_many_renames_alone_reach_the_line_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    renamed = [{"filename": f"{n}.py", "status": "renamed", "changes": 0} for n in range(github.PAGE)]
    install(monkeypatch, files=renamed, additions=0, deletions=0, changed_files=MANY)
    assert pull().changed == MANY  # every file counts one, listed or not


def test_each_reviewers_latest_standing_review_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    reviews = [
        review("a", "CHANGES_REQUESTED"),
        review("b", "CHANGES_REQUESTED"),
        review("b", "APPROVED"),  # b changed their mind
        review("c", "CHANGES_REQUESTED"),
        review("c", "DISMISSED"),
        review("a", "COMMENTED"),  # a comment leaves a where it stood
        review("d", "APPROVED"),  # the last review is an approval, from someone else
    ]
    install(monkeypatch, reviews=reviews)
    assert pull().changes_requested == frozenset({"a"})
