"""Machine watch: a release with no PR, and a check pending too long, flagged in NEXT and atop `work`."""

import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from html import unescape
from http.client import CREATED, OK
from pathlib import Path
from typing import Any

import pytest
from conftest import Keys, record
from fastapi.testclient import TestClient

from ashigaru.desk import machines, outcomes, store, subjects
from ashigaru.desk.api import create_app
from ashigaru.desk.forges import IntakeItem
from ashigaru.desk.model import Kind, Verdict

JOSUI, SEAT = "Josui Prime", "Exedore 1 - Max"
FRONT = "front-secret-for-the-wg-vhost"
NOW = datetime(2026, 12, 2, 16, 0, tzinfo=UTC)
REPO = "crunchtools/x"


def create(client: TestClient, **body: Any) -> dict[str, Any]:
    made = record(client, {"task": "t"} | body)
    assert made.status_code == CREATED, made.text
    result: dict[str, Any] = made.json()
    return result


def ago(minutes: int, now: datetime = NOW) -> str:
    return (now - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def lease(
    conn: sqlite3.Connection, item: str, minutes: int, pr: str | None = None, ended: bool = False
) -> None:
    with store.transaction(conn):
        conn.execute(
            "INSERT INTO releases (repo, version, item, started_at, started_by, pr, ended_at)"
            " VALUES (?, '1.2.3', ?, ?, 'Josui Prime', ?, ?)",
            (f"{REPO}-{item}", item, ago(minutes), pr, ago(1) if ended else None),
        )


def check(conn: sqlite3.Connection, number: int, verdict: str, minutes: int, **at: Any) -> None:
    """PR #number open (or `state`) at the source, its head's check `name` (sdlc ci) `verdict`, unchanged
    `minutes` before `now` (the clock's), stored at `received` (now)."""
    state, name, now = at.get("state", "open"), at.get("name", "sdlc ci"), at.get("now")
    sha = f"{number}" * 40
    with store.transaction(conn):
        subjects.record(
            conn,
            IntakeItem(
                subject_key=f"{REPO}#{number}",
                title="t",
                ref=f"https://github.com/{REPO}/pull/{number}",
                source="github",
                repo=REPO,
                kind=Kind.STORY,
                head=sha,
            ),
            "webhook",
        )
        conn.execute("UPDATE subjects SET state = ? WHERE subject_key = ?", (state, f"{REPO}#{number}"))
        store.write_check(
            conn,
            {
                "repo": REPO,
                "sha": sha,
                "key": name,
                "name": name,
                "verdict": verdict,
                "run": "1",
                "url": None,
                "source": "github",
                "updated_at": ago(minutes, now or datetime.now(UTC)),
                "received_at": store.now(),
            },
        )
        if received := at.get("received"):
            conn.execute("UPDATE ci_checks SET received_at = ? WHERE sha = ?", (received, sha))


def forge(answers: dict[str, Verdict]) -> Callable[[str, str, str | None], tuple[str, dict[str, Verdict]]]:
    """A required-check lookup that says `answers` for every commit: the required checks, by name."""

    def required(repo: str, sha: str, branch: str | None) -> tuple[str, dict[str, Verdict]]:
        return "main", answers

    return required


def unreadable(repo: str, sha: str, branch: str | None) -> tuple[str, dict[str, Verdict]]:
    raise OSError("the forge is down")


HUNG = forge({"sdlc ci": Verdict.PENDING})


def use(
    client: TestClient, required: Callable[[str, str, str | None], tuple[str, dict[str, Verdict]]]
) -> None:
    """The app's forge lookup, which the round asks of a hung check, replaced by `required`."""
    app: Any = client.app
    app.state.waiters.required = required


def test_a_lease_with_no_pr_past_the_grace_is_flagged(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    stuck, young, claimed, ended = (create(client)["id"] for _ in range(4))
    lease(conn, stuck, 31)
    lease(conn, young, 29)
    lease(conn, claimed, 60, pr=f"{REPO}#9")
    lease(conn, ended, 60, ended=True)
    found = machines.flags(conn, [stuck, young, claimed, ended], NOW)
    assert found == {stuck: f"machine: release {REPO}-{stuck} 1.2.3 has no PR since 15:29"}
    yesterday = NOW + timedelta(days=1)
    assert machines.flags(conn, [stuck], yesterday)[stuck].endswith("since 12-02 15:29"), (
        "dated when not today"
    )


def test_an_open_release_pr_a_seat_opened_by_hand_answers_the_lease(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """In a repo with no release workflow the seat opens chore/release-1.2.3 itself: intake never
    claims it, but its title carries the version and (aN), as LEASE_ENDS would take it."""
    by_hand, wrong_version = (create(client)["id"] for _ in range(2))
    for item, number, title in (
        (by_hand, 11, "chore: release 1.2.3"),
        (wrong_version, 12, "chore: release 1.2.4"),
    ):
        lease(conn, item, 60)
        with store.transaction(conn):
            subjects.record(
                conn,
                IntakeItem(
                    subject_key=f"{REPO}-{item}#{number}",
                    title=f"{title} ({item})",
                    ref=f"https://github.com/{REPO}-{item}/pull/{number}",
                    source="github",
                    repo=f"{REPO}-{item}",
                    kind=Kind.STORY,
                ),
                "webhook",
            )
            conn.execute(
                "INSERT INTO item_subjects (subject_key, item_id, linked_at, linked_by)"
                " VALUES (?, ?, ?, 'test')",
                (f"{REPO}-{item}#{number}", item, store.now()),
            )
    assert list(machines.flags(conn, [by_hand, wrong_version], NOW)) == [wrong_version]


def test_a_trusted_authors_unlinked_release_pr_answers_the_lease(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """An open PR carrying the version and (aN) answers the lease when a trusted author's item holds it,
    though nothing links it to the leased item; an untrusted one's does not."""
    trusted, untrusted = (create(client)["id"] for _ in range(2))
    for item, number, vetted in ((trusted, 13, 1), (untrusted, 14, 0)):
        lease(conn, item, 60)
        key = f"{REPO}-{item}#{number}"
        with store.transaction(conn):
            subjects.record(
                conn,
                IntakeItem(
                    subject_key=key,
                    title=f"chore: release 1.2.3 ({item})",
                    ref=f"https://github.com/{REPO}-{item}/pull/{number}",
                    source="github",
                    repo=f"{REPO}-{item}",
                    kind=Kind.STORY,
                ),
                "webhook",
            )
        holder = create(client)["id"]
        with store.transaction(conn):
            conn.execute(
                "UPDATE items SET subject_key = ?, extra = json_set(extra, '$.trusted', json(?))"
                " WHERE id = ?",
                (key, "true" if vetted else "false", holder),
            )
    assert list(machines.flags(conn, [trusted, untrusted], NOW)) == [untrusted]


def test_only_a_required_check_the_forge_says_is_pending_is_flagged(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    hung = create(client, pr=f"{REPO}#5")["id"]
    young = create(client, pr=f"{REPO}#6")["id"]
    done = create(client, pr=f"{REPO}#7")["id"]
    merged = create(client, pr=f"{REPO}#8")["id"]
    check(conn, 5, "pending", 46)
    check(conn, 6, "pending", 44)
    check(conn, 7, "success", 90)
    check(conn, 8, "pending", 90, state="merged")
    found = machines.flags(conn, [hung, young, done, merged], required=HUNG)
    assert list(found) == [hung]
    assert found[hung].startswith(f"machine: {REPO}#5 check sdlc ci pending since ")
    assert machines.flags(conn, [hung]) == {}, "without the forge's word, a check is never flagged"


def test_an_optional_workflow_or_a_lost_completed_is_not_flagged(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    optional = create(client, pr=f"{REPO}#5")["id"]
    check(conn, 5, "pending", 120, name="multi-arch build")
    assert machines.flags(conn, [optional], required=HUNG) == {}, "not required"
    lost = create(client, pr=f"{REPO}#6")["id"]
    check(conn, 6, "pending", 120)
    assert machines.flags(conn, [lost], required=forge({"sdlc ci": Verdict.SUCCESS})) == {}, "it finished"


def test_when_the_forge_cannot_say_a_check_past_the_ceiling_is_a_missed_result(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    recent = create(client, pr=f"{REPO}#5")["id"]
    old = create(client, pr=f"{REPO}#6")["id"]
    check(conn, 5, "pending", 50, now=NOW)
    check(conn, 6, "pending", 60 * 24 * 2, now=NOW)
    found = machines.flags(conn, [recent, old], NOW, required=unreadable)
    assert found[recent] == f"machine: {REPO}#5 check sdlc ci pending since 15:10"
    assert found[old] == f"machine: {REPO}#6 check sdlc ci result missed since 11-30 16:00"


def test_a_red_pr_outranks_a_hung_check_and_the_flag_leads_otherwise() -> None:
    now = "2026-12-02T16:00:00Z"
    row = {"state": "working", "check_after": "2026-12-02T15:00:00Z", "next": "go", "machine": "machine: x"}
    assert outcomes.step(row, now) == "machine: x", "before overdue"
    assert outcomes.step(row | {"pr": "o/r#1"}, now, frozenset({"o/r#1"})) == "o/r#1 CI red"
    assert outcomes.step(row | {"landed_at": now}, now) == "landed: Prime to close"
    assert outcomes.step(row | {"landed_at": now, "seat": "Max 1"}, now) == "landed: wrap it"
    assert outcomes.step(row | {"state": "blocked"}, now) == "blocked"


def test_a_pr_with_one_failed_and_one_hung_check_reads_red(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    both = create(client, pr=f"{REPO}#5", next="go")["id"]
    check(conn, 5, "pending", 50)
    check(conn, 5, "failure", 50, name="lint")
    use(client, HUNG)
    round_ = client.get("/v1/work", headers=keys[JOSUI]).json()
    (row,) = (row for row in round_["items"] if row["id"] == both)
    assert row["step"] == f"{REPO}#5 CI red" and row["machine"]


def test_work_lists_what_waits_on_a_machine_on_top_and_in_next(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    hung = create(client, pr=f"{REPO}#5", next="go")["id"]
    fine = create(client, next="go")["id"]
    check(conn, 5, "pending", 50)
    use(client, HUNG)
    got = client.get("/v1/work", headers=keys[JOSUI])
    assert got.status_code == OK, got.text
    round_ = got.json()
    assert [row["id"] for row in round_["machine"]] == [hung]
    steps = {row["id"]: row["step"] for row in round_["items"]}
    assert steps[hung].startswith(f"machine: {REPO}#5 check sdlc ci pending")
    assert steps[fine] == "go"


def test_changes_and_the_item_page_say_a_stuck_release_too(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: Path
) -> None:
    stuck = create(client, next="go")["id"]
    lease(conn, stuck, 60 * 25)
    got = client.get("/v1/changes", headers=keys[SEAT])
    assert got.status_code == OK, got.text
    (row,) = (row for row in got.json()["items"] if row["id"] == stuck)
    assert row["step"].startswith(f"machine: release {REPO}-{stuck} 1.2.3 has no PR since ")
    app = create_app(db)
    app.state.ui_front = FRONT
    with TestClient(app, headers={"X-Ashigaru-Front": FRONT}) as ui:
        page = ui.get(f"/ui/items/{stuck}")
    assert page.status_code == OK, page.text
    assert f"machine: release {REPO}-{stuck} 1.2.3 has no PR since " in unescape(page.text)


def test_a_pending_check_stored_before_the_ci_ttl_is_never_flagged(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    stale = create(client, pr=f"{REPO}#5")["id"]
    fresh = create(client, pr=f"{REPO}#6")["id"]
    now = datetime.now(UTC)
    gone = (now - store.CI_TTL - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    kept = (now - store.CI_TTL + timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    check(conn, 6, "pending", 60 * 24 * 2, received=kept)
    check(conn, 5, "pending", 60 * 24 * 2, received=gone)  # last: a later write would prune it
    asked: list[str] = []

    def required(repo: str, sha: str, branch: str | None) -> tuple[str, dict[str, Verdict]]:
        asked.append(sha)
        return unreadable(repo, sha, branch)

    assert list(machines.flags(conn, [stale, fresh], now, required=required)) == [fresh], "unreadable"
    assert asked == ["6" * 40], "the stale record is not even asked about"
    assert list(machines.flags(conn, [stale, fresh], now, required=HUNG)) == [fresh], "the forge says pending"


def test_the_forge_is_read_once_per_commit_and_at_most_lookups_commits(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(machines, "LOOKUPS", 2)
    items = [create(client, pr=f"{REPO}#{number}")["id"] for number in (5, 6, 7)]
    review = create(client, pr=f"{REPO}#5")["id"]
    for number, minutes in ((5, 90), (6, 80), (7, 70)):
        check(conn, number, "pending", minutes)
    asked: list[str] = []

    def required(repo: str, sha: str, branch: str | None) -> tuple[str, dict[str, Verdict]]:
        asked.append(sha)
        return HUNG(repo, sha, branch)

    found = machines.flags(conn, [*items, review], required=required)
    assert sorted(asked) == ["5" * 40, "6" * 40], "the two oldest, #5 once for both its items"
    assert set(found) == {items[0], items[1], review}


def test_the_board_lists_a_stuck_release_under_the_machine(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    stuck = create(client, next="go")["id"]
    lease(conn, stuck, 60)
    board = client.get("/v1/status", headers=keys[JOSUI]).json()["waiting"]
    machine = next(group["items"] for group in board if group["owner"] == "machine")
    assert [row["id"] for row in machine] == [stuck]
    assert machine[0]["waiting_why"] == f"release {REPO}-{stuck} 1.2.3 in flight"


def test_a_flagged_item_waits_on_the_machine_in_work(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    stuck = create(client, next="go")["id"]
    lease(conn, stuck, 60)
    hung = create(client, pr=f"{REPO}#5", next="go")["id"]
    check(conn, 5, "pending", 50)
    use(client, HUNG)
    rows = {row["id"]: row for row in client.get("/v1/work", headers=keys[JOSUI]).json()["items"]}
    assert rows[stuck]["waiting_on"] == "machine" and rows[stuck]["machine"], "waits names its lease"
    assert rows[hung]["waiting_on"] == "machine" and rows[hung]["waiting_why"] == rows[hung]["machine"]
