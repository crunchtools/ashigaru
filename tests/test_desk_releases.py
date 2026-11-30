"""The sweep's release invariant: every version a CHANGELOG heads has a tag, else NEEDS YOU."""

import base64
import dataclasses
import email.message
import io
import json
import sqlite3
import urllib.error
import urllib.request
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from test_desk_sweep import FakeForge, sweeping

from ashigaru.desk import dispatch, releases, store, sweep
from ashigaru.desk.forges import Releases, Token, github

REPO = "crunchtools/x"
CHANGELOG = """# Changelog

## [Unreleased]

## [1.2.0] - 2026-11-20

## [v1.1.0] - 2026-11-10

## [1.0.0-rc.1] - 2026-11-01

## [1.0.0] - 2026-10-01
"""


@dataclasses.dataclass
class ReleasingForge(FakeForge):
    """A FakeForge that also reads each repo's CHANGELOG and tags."""

    shelves: dict[str, Releases | Exception] = dataclasses.field(default_factory=dict)
    read: list[str] = dataclasses.field(default_factory=list)

    def releases(self, repo: str, token: Token) -> Releases:
        assert token == "token"
        self.read.append(repo)
        found = self.shelves[repo]
        if isinstance(found, Exception):
            raise found
        return found


def seen(conn: sqlite3.Connection, repo: str = REPO, at: str | None = None) -> None:
    """A subject the Desk saw in the repo, which makes the repo active."""
    conn.execute(
        "INSERT INTO subjects (subject_key, repo, kind, state, source, seen_at)"
        " VALUES (?, ?, 'story', 'open', 'webhook', ?)",
        (f"{repo}#1", repo, at or store.now()),
    )


def untagged_rows(conn: sqlite3.Connection, hours: float = 2) -> list[dict[str, Any]]:
    later = datetime.now(UTC) + timedelta(hours=hours)
    return releases.needs(conn, later)


def board(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [row for row in dispatch.status(conn)["needs_you"] if row["why"] == "untagged"]


def test_a_version_is_tagged_by_v_or_bare_and_unreleased_is_no_version() -> None:
    assert releases.untagged(CHANGELOG, {"v1.1.0", "1.0.0"}) == ["1.2.0"]
    assert releases.untagged(CHANGELOG, {"1.0.0"}) == ["1.2.0", "1.1.0", "1.0.0-rc.1"]
    assert releases.untagged(CHANGELOG, {"v1.2.0", "1.0.0"}) == [], "a gap below a tagged release is history"
    assert releases.untagged(None, set()) == []
    assert releases.untagged("## [1.0.0]\n## [1.0.0]\n", set()) == ["1.0.0"]


def test_an_untagged_version_needs_you_only_after_the_grace(conn: sqlite3.Connection, db: Path) -> None:
    seen(conn)
    forge = ReleasingForge(shelves={REPO: Releases(CHANGELOG, frozenset({"v1.1.0", "v1.0.0"}))})
    sweeping(db, forge)
    assert forge.read == [REPO]
    assert board(conn) == [], "the release job may be about to tag it"
    (row,) = untagged_rows(conn)
    assert row["text"].startswith(f"{REPO}: CHANGELOG heads 1.2.0 but no tag v1.2.0")
    assert (row["work"], row["mode"], row["state"]) == (None, None, None)


def test_it_checks_once_an_hour_and_keeps_when_it_first_saw_a_version(
    conn: sqlite3.Connection, db: Path
) -> None:
    seen(conn)
    forge = ReleasingForge(shelves={REPO: Releases("## [2.0.0]\n", frozenset())})
    sweeping(db, forge)
    first = json.loads((store.get_mark(conn, releases.UNTAGGED) or {})["value"])
    sweeping(db, forge)
    assert forge.read == [REPO], "not due again within the hour"
    store.set_mark(conn, releases.CHECKED, "2000-01-01T00:00:00Z", "test")
    sweeping(db, forge)
    assert forge.read == [REPO, REPO]
    assert json.loads((store.get_mark(conn, releases.UNTAGGED) or {})["value"]) == first


def test_a_tag_that_lands_clears_it(conn: sqlite3.Connection, db: Path) -> None:
    seen(conn)
    forge = ReleasingForge(shelves={REPO: Releases("## [2.0.0]\n", frozenset())})
    sweeping(db, forge)
    assert untagged_rows(conn)
    forge.shelves[REPO] = Releases("## [2.0.0]\n", frozenset({"v2.0.0"}))
    store.set_mark(conn, releases.CHECKED, "2000-01-01T00:00:00Z", "test")
    sweeping(db, forge)
    assert untagged_rows(conn) == []


def test_a_repo_it_cannot_read_keeps_what_it_had_and_is_the_runs_error(
    conn: sqlite3.Connection, db: Path
) -> None:
    seen(conn)
    forge = ReleasingForge(shelves={REPO: Releases("## [2.0.0]\n", frozenset())})
    sweeping(db, forge)
    forge.shelves[REPO] = OSError("down")
    store.set_mark(conn, releases.CHECKED, "2000-01-01T00:00:00Z", "test")
    run = sweeping(db, forge)
    assert "releases of crunchtools/x: OSError" in (run["error"] or "")
    assert len(untagged_rows(conn)) == 1


def test_only_repos_active_lately_are_read_and_one_gone_quiet_is_dropped(
    conn: sqlite3.Connection, db: Path
) -> None:
    seen(conn)
    seen(conn, "crunchtools/old", "2000-01-01T00:00:00Z")
    forge = ReleasingForge(shelves={REPO: Releases("## [2.0.0]\n", frozenset())})
    store.set_mark(conn, releases.UNTAGGED, json.dumps({"crunchtools/gone": {"1.0.0": "x"}}), "test")
    sweeping(db, forge)
    assert forge.read == [REPO]
    assert set(json.loads((store.get_mark(conn, releases.UNTAGGED) or {})["value"])) == {REPO}


def test_a_forge_that_reads_no_releases_checks_nothing(conn: sqlite3.Connection, db: Path) -> None:
    seen(conn)
    sweeping(db, FakeForge())
    assert store.get_mark(conn, releases.CHECKED) is None
    assert sweep.Settings(FakeForge(), "t", "o").releases_every == releases.CHECK_EVERY


def test_a_garbled_mark_reads_as_nothing(conn: sqlite3.Connection) -> None:
    store.set_mark(conn, releases.UNTAGGED, "not json", "test")
    assert untagged_rows(conn) == []


# The GitHub adapter


def fake_api(monkeypatch: pytest.MonkeyPatch, answers: dict[str, Any]) -> list[str]:
    asked: list[str] = []

    def fake(request: urllib.request.Request, timeout: float) -> io.BytesIO:
        assert request.get_method() == "GET" and request.get_header("Authorization") == "Bearer token"
        asked.append(request.full_url)
        answer = answers[request.full_url.removeprefix(f"{github.API}/repos/{REPO}")]
        if isinstance(answer, int):
            raise urllib.error.HTTPError(request.full_url, answer, "nope", email.message.Message(), None)
        return io.BytesIO(json.dumps(answer).encode())

    monkeypatch.setattr(github.urllib.request, "urlopen", fake)
    return asked


def test_github_reads_the_changelog_and_every_page_of_tags(monkeypatch: pytest.MonkeyPatch) -> None:
    content = base64.b64encode(b"## [1.0.0]\n").decode()
    full = [{"name": f"v0.{n}.0"} for n in range(github.PAGE)]
    fake_api(
        monkeypatch,
        {
            "/contents/CHANGELOG.md": {"encoding": "base64", "content": content},
            f"/tags?per_page={github.PAGE}&page=1": full,
            f"/tags?per_page={github.PAGE}&page=2": [{"name": "v1.0.0"}],
        },
    )
    found = github.FORGE.releases(REPO, "token")
    assert found.changelog == "## [1.0.0]\n"
    assert len(found.tags) == github.PAGE + 1 and "v1.0.0" in found.tags


def test_github_with_no_changelog_reads_none_and_another_error_raises(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    answers: dict[str, Any] = {"/contents/CHANGELOG.md": 404, f"/tags?per_page={github.PAGE}&page=1": []}
    fake_api(monkeypatch, answers)
    assert github.FORGE.releases(REPO, "token") == Releases(None, frozenset())
    answers["/contents/CHANGELOG.md"] = 500
    with pytest.raises(urllib.error.HTTPError):
        github.FORGE.releases(REPO, "token")
    answers["/contents/CHANGELOG.md"] = {"encoding": "none", "content": ""}
    with pytest.raises(ValueError, match="base64"):
        github.FORGE.releases(REPO, "token")


def test_the_board_shows_it_under_needs_you(
    conn: sqlite3.Connection, client: Any, keys: dict[str, dict[str, str]]
) -> None:
    stamp = "2026-01-01T00:00:00Z"
    store.set_mark(conn, releases.UNTAGGED, json.dumps({REPO: {"2.0.0": stamp}}), "test")
    row = client.get("/v1/status", headers=keys["Josui Prime"]).json()["needs_you"][-1]
    assert (row["why"], row["since"], row["work"]) == ("untagged", stamp, None)
    assert row["text"].startswith(f"{REPO}: CHANGELOG heads 2.0.0 but no tag v2.0.0")
