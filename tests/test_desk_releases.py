"""The sweep's release invariant: every version a CHANGELOG heads has a tag, else Prime gets an item."""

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
    return releases.stranded(conn, later)


def board(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [row for row in dispatch.status(conn)["needs_you"] if row["why"] == "untagged"]


def again(conn: sqlite3.Connection, db: Path, forge: "ReleasingForge", aged: bool = True) -> dict[str, Any]:
    """Another check, due now; `aged` backdates every version it found to before the grace."""
    if aged:
        found = json.loads((store.get_mark(conn, releases.UNTAGGED) or {"value": "{}"})["value"])
        old = {repo: dict.fromkeys(versions, "2000-01-01T00:00:00Z") for repo, versions in found.items()}
        store.set_mark(conn, releases.UNTAGGED, json.dumps(old), "test")
    store.set_mark(conn, releases.CHECKED, "2000-01-01T00:00:00Z", "test")
    return sweeping(db, forge)


def stranded(conn: sqlite3.Connection, version: str = "2.0.0") -> dict[str, Any] | None:
    return store.item_by_subject(conn, releases.key(REPO, version))


def test_a_version_is_tagged_by_v_or_bare_and_unreleased_is_no_version() -> None:
    assert releases.untagged(CHANGELOG, {"v1.1.0", "1.0.0"}) == ["1.2.0"]
    assert releases.untagged(CHANGELOG, {"1.0.0"}) == ["1.2.0", "1.1.0", "1.0.0-rc.1"]
    assert releases.untagged(CHANGELOG, {"v1.2.0", "1.0.0"}) == [], "a gap below a tagged release is history"
    assert releases.untagged(None, set()) == []
    assert releases.untagged("## [1.0.0]\n## [1.0.0]\n", set()) == ["1.0.0"]


def test_an_untagged_version_is_primes_item_only_after_the_grace(conn: sqlite3.Connection, db: Path) -> None:
    seen(conn)
    forge = ReleasingForge(shelves={REPO: Releases(CHANGELOG, frozenset({"v1.1.0", "v1.0.0"}))})
    sweeping(db, forge)
    assert forge.read == [REPO]
    assert stranded(conn, "1.2.0") is None, "the release job may be about to tag it"
    (row,) = untagged_rows(conn)
    assert (row["repo"], row["version"]) == (REPO, "1.2.0")
    again(conn, db, forge)
    item = stranded(conn, "1.2.0")
    assert item is not None
    assert (item["lane"], item["mode"], item["kind"], item["size"], item["state"]) == (
        "prime",
        "auto",
        "story",
        releases.SIZE,
        "queued",
    )
    assert item["subject_key"] == "crunchtools/x@1.2.0" and item["repo"] == REPO
    assert item["task"].startswith(f"Release {REPO} 1.2.0: its CHANGELOG heads it but no tag v1.2.0")
    assert board(conn) == [], "Scott's NEEDS YOU never shows it"


def test_one_item_per_version_however_often_it_checks(conn: sqlite3.Connection, db: Path) -> None:
    seen(conn)
    forge = ReleasingForge(shelves={REPO: Releases("## [2.0.0]\n", frozenset())})
    sweeping(db, forge)
    again(conn, db, forge)
    again(conn, db, forge)
    found = conn.execute("SELECT count(*) FROM items WHERE subject_key LIKE ?", (f"{REPO}@%",)).fetchone()
    assert found[0] == 1


def test_one_closed_by_hand_is_not_opened_again(conn: sqlite3.Connection, db: Path) -> None:
    seen(conn)
    forge = ReleasingForge(shelves={REPO: Releases("## [2.0.0]\n", frozenset())})
    sweeping(db, forge)
    again(conn, db, forge)
    item = stranded(conn) or {}
    with store.transaction(conn):
        store.update_item(conn, item["id"], {"state": "wontdo"}, "Josui Prime")
    again(conn, db, forge)
    assert (stranded(conn) or {})["state"] == "wontdo"


def test_its_task_names_the_release_that_leased_it(conn: sqlite3.Connection, db: Path) -> None:
    seen(conn)
    with store.transaction(conn):
        parent = store.insert_item(conn, {"task": "ship it", "repo": REPO, "state": "done"}, "test")
    lease = releases.take(conn, {"repo": REPO, "version": "2.0.0", "item": parent}, "test")
    with store.transaction(conn):
        releases.end(conn, lease["id"], "test", "closed")
    forge = ReleasingForge(shelves={REPO: Releases("## [2.0.0]\n", frozenset())})
    sweeping(db, forge)
    again(conn, db, forge)
    item = stranded(conn) or {}
    assert f"the release {parent} leased" in item["task"]
    assert item["extra"]["leased_by"] == parent


def leased(conn: sqlite3.Connection, version: str = "2.0.0") -> dict[str, Any]:
    with store.transaction(conn):
        parent = store.insert_item(conn, {"task": "ship it", "repo": REPO, "state": "done"}, "test")
    return releases.take(conn, {"repo": REPO, "version": version, "item": parent}, "test")


def ended(conn: sqlite3.Connection, lease: dict[str, Any], why: str, ago: timedelta = timedelta()) -> None:
    at = (datetime.now(UTC) - ago).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute("UPDATE releases SET ended_at = ?, ended_why = ? WHERE id = ?", (at, why, lease["id"]))


def test_a_release_in_flight_holds_its_version_however_long_it_runs(
    conn: sqlite3.Connection, db: Path
) -> None:
    seen(conn)
    leased(conn)
    forge = ReleasingForge(shelves={REPO: Releases("## [2.0.0]\n", frozenset())})
    sweeping(db, forge)
    again(conn, db, forge)
    assert stranded(conn) is None, "its release PR is open or its run is building"
    assert untagged_rows(conn, hours=24) == [], "nor does the Item page offer to release it"


def test_a_release_just_merged_holds_its_version_while_it_lands(conn: sqlite3.Connection, db: Path) -> None:
    seen(conn)
    ended(conn, leased(conn), "merged", releases.LANDING - timedelta(minutes=5))
    forge = ReleasingForge(shelves={REPO: Releases("## [2.0.0]\n", frozenset())})
    sweeping(db, forge)
    again(conn, db, forge)
    assert stranded(conn) is None, "the landing run tags it"
    conn.execute("UPDATE releases SET ended_at = '2000-01-01T00:00:00Z'")
    again(conn, db, forge)
    assert (stranded(conn) or {})["state"] == "queued", "merged LANDING ago and still untagged: stalled"


@pytest.mark.parametrize("why", ["closed", "dispatch-failed"])
def test_a_release_that_ended_unmerged_holds_nothing(conn: sqlite3.Connection, db: Path, why: str) -> None:
    seen(conn)
    ended(conn, leased(conn), why)
    forge = ReleasingForge(shelves={REPO: Releases("## [2.0.0]\n", frozenset())})
    sweeping(db, forge)
    again(conn, db, forge)
    assert (stranded(conn) or {})["state"] == "queued"


def test_a_lease_holds_only_its_own_version(conn: sqlite3.Connection, db: Path) -> None:
    seen(conn)
    leased(conn, "v2.0.1")
    forge = ReleasingForge(shelves={REPO: Releases("## [2.0.1]\n## [2.0.0]\n", frozenset())})
    sweeping(db, forge)
    again(conn, db, forge)
    assert stranded(conn, "2.0.1") is None, "a lease names its version with or without the v"
    assert (stranded(conn, "2.0.0") or {})["state"] == "queued"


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


def test_a_tag_that_lands_closes_the_item(conn: sqlite3.Connection, db: Path) -> None:
    seen(conn)
    forge = ReleasingForge(shelves={REPO: Releases("## [2.0.0]\n", frozenset())})
    sweeping(db, forge)
    again(conn, db, forge)
    assert (stranded(conn) or {})["state"] == "queued"
    forge.shelves[REPO] = Releases("## [2.0.0]\n", frozenset({"v2.0.0"}))
    again(conn, db, forge, aged=False)
    assert untagged_rows(conn) == []
    item = stranded(conn) or {}
    assert (item["state"], item["result"]) == ("done", "tagged")


def test_a_newer_tagged_release_supersedes_it(conn: sqlite3.Connection, db: Path) -> None:
    seen(conn)
    forge = ReleasingForge(shelves={REPO: Releases("## [2.0.0]\n", frozenset())})
    sweeping(db, forge)
    again(conn, db, forge)
    forge.shelves[REPO] = Releases("## [2.0.1]\n## [2.0.0]\n", frozenset({"v2.0.1"}))
    again(conn, db, forge, aged=False)
    item = stranded(conn) or {}
    assert (item["state"], item["result"]) == ("done", "superseded by a tagged release")


def test_a_repo_it_cannot_read_keeps_what_it_had_and_is_the_runs_error(
    conn: sqlite3.Connection, db: Path
) -> None:
    seen(conn)
    forge = ReleasingForge(shelves={REPO: Releases("## [2.0.0]\n", frozenset())})
    sweeping(db, forge)
    forge.shelves[REPO] = OSError("down")
    store.set_mark(conn, releases.CHECKED, "2000-01-01T00:00:00Z", "test")
    run = again(conn, db, forge)
    assert "releases of crunchtools/x: OSError" in (run["error"] or "")
    assert len(untagged_rows(conn)) == 1
    assert (stranded(conn) or {})["state"] == "queued", "an unread repo neither opens nor closes on a guess"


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


def test_a_repo_the_forge_answers_404_for_has_no_releases_and_is_no_error(
    conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers: dict[str, Any] = {"/contents/CHANGELOG.md": 404, f"/tags?per_page={github.PAGE}&page=1": 404}
    fake_api(monkeypatch, answers)
    assert github.FORGE.releases(REPO, "token") == Releases(None, frozenset())
    seen(conn)
    store.set_mark(conn, releases.UNTAGGED, json.dumps({REPO: {"2.0.0": "2026-01-01T00:00:00Z"}}), "test")
    errors: list[str] = []
    releases.check(conn, lambda repo: github.FORGE.releases(repo, "token"), datetime.now(UTC), errors)
    assert errors == [] and store.json_mark(conn, releases.UNTAGGED) == {}, "gone, so nothing is untagged"
    answers[f"/tags?per_page={github.PAGE}&page=1"] = 500
    releases.check(conn, lambda repo: github.FORGE.releases(repo, "token"), datetime.now(UTC), errors)
    assert errors == [f"releases of {REPO}: HTTPError"], "any other failure is still the run's error"


def test_the_board_never_shows_it_under_needs_you(
    conn: sqlite3.Connection, client: Any, keys: dict[str, dict[str, str]]
) -> None:
    stamp = "2026-01-01T00:00:00Z"
    store.set_mark(conn, releases.UNTAGGED, json.dumps({REPO: {"2.0.0": stamp}}), "test")
    rows = client.get("/v1/status", headers=keys["Josui Prime"]).json()["needs_you"]
    assert all(row["why"] != "untagged" for row in rows)
