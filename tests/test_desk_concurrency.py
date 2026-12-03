"""Each invariant the Desk keeps, raced: ITERATIONS rounds of threads, each on its own connection,
released together at a barrier, against a fresh copy of a migrated database. The invariants are
plan §2's (one item per subject, deliveries deduped, one open item per seat, version CAS, epoch
fencing with requeue, outcome auto-close, one sweep at a time) and 6.2's (one item per linked
subject, the fold on edit, no work out of triage, DONE only on evidence, cost booked once, a parent
closed only after its children, one release in flight per repo).

Each round arranges its race and returns what it saw; the test asserts on that, round by round."""

import dataclasses
import shutil
import sqlite3
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.client import PRECONDITION_FAILED
from pathlib import Path
from typing import Any

import pytest
from conftest import up_seat
from fastapi import HTTPException

from ashigaru.desk import api, auth, dispatch, intake, outcomes, releases, store, sweep, webhooks
from ashigaru.desk.forges import Delivery, IntakeItem, github
from ashigaru.desk.model import CLOSED, Kind, Role, SessionStart

ITERATIONS = 100
RACERS = 4
"""Threads in a race that has no other natural count."""
SEAT = "Exedore 1 - Max"
LANE = "exedore-max"
REPO = "crunchtools/x"
JOSUI = auth.Caller("Josui Prime", Role.ADMIN, "k")
HEAD = "e" * 40
COSTS = (1.0, 2.0, 3.0, 4.0)
"""A seat's running session cost, as its status line reports it, in some order."""
REFUSALS = (store.Conflict, HTTPException, KeyError)
"""What a racer that loses is told: the store's Conflict, the API's 4xx, an item that is gone."""

Call = Callable[[sqlite3.Connection], Any]


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    path = tmp_path_factory.mktemp("template") / "desk.db"
    conn = store.connect(path)
    store.migrate(conn)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    return path


@pytest.fixture
def rounds(template: Path, tmp_path: Path) -> Iterator[Callable[[], Path]]:
    """A fresh database per round, copied from the migrated template, the last round's removed."""
    made: list[Path] = []

    def fresh() -> Path:
        for old in made:
            for suffix in ("", "-wal", "-shm"):
                Path(f"{old}{suffix}").unlink(missing_ok=True)
        path = tmp_path / f"round-{len(made)}.db"
        shutil.copy(template, path)
        made.append(path)
        return path

    yield fresh


def race(db: Path, *calls: Call) -> list[Any]:
    """Run each call on its own connection, all released at once; each one's result, or the refusal
    it lost with."""
    barrier = threading.Barrier(len(calls))

    def run(call: Call) -> Any:
        conn = store.connect(db)
        try:
            barrier.wait()
            return call(conn)
        except REFUSALS as error:
            return error
        finally:
            conn.close()

    with ThreadPoolExecutor(len(calls)) as pool:
        return list(pool.map(run, calls))


def setup(db: Path, *writes: Call) -> list[Any]:
    conn = store.connect(db)
    try:
        return [write(conn) for write in writes]
    finally:
        conn.close()


def insert(**fields: Any) -> Call:
    def write(conn: sqlite3.Connection) -> str:
        with store.transaction(conn):
            return store.insert_item(conn, {"task": "t", "lane": LANE, **fields}, "Josui Prime")

    return write


def seat(conn: sqlite3.Connection) -> None:
    up_seat(conn, SEAT, lane=LANE)


def subject(number: int, *, title: str = "t", body: str = "", **fields: Any) -> IntakeItem:
    return IntakeItem(
        subject_key=f"{REPO}#{number}",
        title=title,
        ref=f"https://github.com/{REPO}/pull/{number}",
        source="github",
        repo=REPO,
        kind=Kind.STORY,
        author="fatherlinux",
        body=body,
        **fields,
    )


def upsert(item: IntakeItem) -> Call:
    def write(conn: sqlite3.Connection) -> str | None:
        with store.transaction(conn):
            return intake.upsert(conn, item)

    return write


def seeded(item: IntakeItem) -> Call:
    """The item intake made for a writer's PR before such a PR went unlinked: untouched, in triage."""

    def write(conn: sqlite3.Connection) -> str:
        with store.transaction(conn):
            return store.insert_item(
                conn,
                {
                    "kind": item.kind,
                    "state": "triage",
                    "subject_key": item.subject_key,
                    "task": intake.task_for(item),
                    "ref": item.ref,
                    "repo": item.repo,
                    "lane": LANE,
                    "mode": "auto",
                    "extra": {"author": item.author, "trusted": True},
                },
                intake.ACTOR,
                intake.SOURCE,
            )

    return write


def refused(results: list[Any]) -> list[Exception]:
    return [result for result in results if isinstance(result, Exception)]


def read(db: Path, query: Callable[[sqlite3.Connection], Any]) -> Any:
    conn = store.connect(db)
    try:
        return query(conn)
    finally:
        conn.close()


def by_subject(conn: sqlite3.Connection, key: str) -> int:
    return int(conn.execute("SELECT count(*) FROM items WHERE subject_key = ?", (key,)).fetchone()[0])


# Plan §2: the invariants that already existed.


def test_one_item_per_subject(rounds: Callable[[], Path]) -> None:
    for _ in range(ITERATIONS):
        results, items, linked = _one_item_per_subject(rounds())
        assert not refused(results) and len(set(results)) == 1
        assert items == 1 and linked == results[0]


def _one_item_per_subject(db: Path) -> tuple[list[Any], int, str | None]:
    new = subject(1)  # a stranger's PR: still an item, held
    results = race(db, *(upsert(new) for _ in range(RACERS)))
    return results, *read(
        db, lambda conn: (by_subject(conn, new.subject_key), store.linked_item(conn, new.subject_key))
    )


def test_a_delivery_is_applied_once(rounds: Callable[[], Path]) -> None:
    for _ in range(ITERATIONS):
        applied, items = _a_delivery_is_applied_once(rounds())
        assert applied.count(True) == 1 and applied.count(False) == RACERS - 1
        assert items == 1


def _a_delivery_is_applied_once(db: Path) -> tuple[list[Any], int]:
    delivery = Delivery("pull_request", intake=(subject(2),))

    def apply(conn: sqlite3.Connection) -> bool:
        return webhooks._apply(str(db), "github", "same-digest", delivery)[1]

    applied = race(db, *(apply for _ in range(RACERS)))
    return applied, read(db, lambda conn: len(store.list_items(conn)))


def test_one_open_item_per_seat(rounds: Callable[[], Path]) -> None:
    for _ in range(ITERATIONS):
        results, held, row = _one_open_item_per_seat(rounds())
        assert results.count(SEAT) == 1 and len(refused(results)) == len(results) - 1
        assert len(held) == 1 and row == held[0]


def _one_open_item_per_seat(db: Path) -> tuple[list[Any], list[str], str | None]:
    _, *work = setup(db, seat, *(insert(state="queued") for _ in range(RACERS)))
    results = race(
        db, *(lambda conn, w=w: dispatch.assign(conn, w, {"seat": SEAT}, "Josui Prime") for w in work)
    )
    held = read(db, lambda conn: [row["id"] for row in store.list_items(conn, seat=SEAT)])
    return results, held, read(db, lambda conn: (store.get_seat(conn, SEAT) or {})["item"])


def test_a_write_naming_a_version_wins_once(rounds: Callable[[], Path]) -> None:
    for _ in range(ITERATIONS):
        results = _a_write_naming_a_version_wins_once(rounds())
        losers = refused(results)
        assert len(losers) == RACERS - 1
        assert {getattr(loser, "status_code", None) for loser in losers} == {PRECONDITION_FAILED}


def _a_write_naming_a_version_wins_once(db: Path) -> list[Any]:
    (work,) = setup(db, insert())
    version = read(db, lambda conn: (store.get_item(conn, work) or {})["version"])

    def write(note: str) -> Call:
        return lambda conn: api._patch_item(conn, work, {"note": note}, JOSUI, api.Guard(version=version))

    return race(db, *(write(str(n)) for n in range(RACERS)))


def test_a_claim_racing_the_end_of_its_session_leaves_the_item_queued(rounds: Callable[[], Path]) -> None:
    for _ in range(ITERATIONS):
        state, holder, seat_holds = _a_claim_racing_the_end_of_its_session(rounds())
        assert (state, holder, seat_holds) == ("queued", None, None)


def _a_claim_racing_the_end_of_its_session(db: Path) -> tuple[str, str | None, str | None]:
    _, work = setup(db, seat, insert(state="queued", mode="auto"))
    start = SessionStart(session_id="s1", source="startup", rejoin=False)
    setup(db, lambda conn: dispatch.start_session(conn, SEAT, start, SEAT))
    own = dispatch.Own(epoch=1, session="s1", sent=True)

    def end(conn: sqlite3.Connection) -> list[str]:
        with store.transaction(conn):
            return dispatch.end_session(conn, SEAT, "Josui Prime", "lapsed")

    race(db, lambda conn: dispatch.claim(conn, work, SEAT, own), end)
    found = read(db, lambda conn: store.get_item(conn, work) or {})
    return found["state"], found["seat"], read(db, lambda conn: store.seat_holder(conn, SEAT))


def test_a_finished_outcome_closes_once(rounds: Callable[[], Path]) -> None:
    for _ in range(ITERATIONS):
        state, closes = _a_finished_outcome_closes(rounds())
        assert (state, closes) == ("done", 1)


def _a_finished_outcome_closes(db: Path) -> tuple[str, int]:
    outcome, first, second = setup(
        db,
        insert(kind="outcome", mode="auto"),
        insert(state="working"),
        insert(state="working"),
    )
    setup(
        db,
        lambda conn: conn.execute("UPDATE items SET parent = ? WHERE id IN (?, ?)", (outcome, first, second)),
    )

    def close(conn: sqlite3.Connection) -> list[str]:
        with store.transaction(conn):
            store.update_item(conn, first, {"state": "done"}, "Josui Prime")
        return outcomes.close_finished(conn)

    race(db, close, *(outcomes.close_finished for _ in range(RACERS - 1)))
    setup(db, lambda conn: conn.execute("UPDATE items SET state = 'done' WHERE id = ?", (second,)))
    race(db, *(outcomes.close_finished for _ in range(RACERS)))  # every reader finds it due at once
    events = read(db, lambda conn: store.events(conn, outcome))
    closes = sum(event["patch"].get("state") == "done" for event in events)
    return read(db, lambda conn: (store.get_item(conn, outcome) or {})["state"]), closes


def test_one_sweep_holds_the_lease(rounds: Callable[[], Path]) -> None:
    settings = sweep.Settings(github.FORGE, "token", "crunchtools")
    for _ in range(ITERATIONS):
        db = rounds()
        holding = race(
            db,
            *(
                lambda conn: sweep._lease(conn, settings, "timer", datetime.now(UTC))[1]
                for _ in range(RACERS)
            ),
        )
        assert holding.count(True) == 1 and holding.count(False) == RACERS - 1


# 6.2: the invariants Phase 3 adds.


def test_a_linked_subject_belongs_to_one_item(rounds: Callable[[], Path]) -> None:
    for _ in range(ITERATIONS):
        results, owner, named, items = _a_linked_subject(rounds())
        assert not refused(results) and set(results) == {owner} and owner in named
        assert items == 0, "the subject has no item of its own"


def _a_linked_subject(db: Path) -> tuple[list[Any], str | None, set[str], int]:
    first, second = setup(db, insert(state="working"), insert(state="working"))
    names_first = subject(3, body=f"Ashigaru-Item: {first}", author_writes=True)
    names_second = subject(3, body=f"Ashigaru-Item: {second}", author_writes=True)
    results = race(db, upsert(names_first), upsert(names_second), upsert(names_first))
    key = names_first.subject_key
    owner, items = read(db, lambda conn: (store.linked_item(conn, key), by_subject(conn, key)))
    return results, owner, {first, second}, items


def test_an_edit_folds_or_the_touch_keeps_it_never_both(rounds: Callable[[], Path]) -> None:
    for _ in range(ITERATIONS):
        folded, owner, work_pr, ids = _an_edit_racing_a_touch(rounds())
        work, duplicate, key = ids
        assert owner == (work if folded else duplicate)
        assert (work_pr == key) == folded


def _an_edit_racing_a_touch(db: Path) -> tuple[bool, str | None, str | None, tuple[str, str, str]]:
    (work,) = setup(db, insert(state="queued", mode="auto"))
    (duplicate,) = setup(db, seeded(subject(4, author_writes=True)))
    edited = dataclasses.replace(subject(4, title=f"t ({work})"), links=True)

    def touch(conn: sqlite3.Connection) -> None:
        with store.transaction(conn):
            store.update_item(conn, duplicate, {"note": "mine"}, "Josui Prime")

    race(db, upsert(edited), touch)
    folded = read(db, lambda conn: (store.get_item(conn, duplicate) or {})["state"] == "abandoned")
    owner = read(db, lambda conn: intake.by_pr(conn, edited.subject_key))
    work_pr = read(db, lambda conn: (store.get_item(conn, work) or {})["pr"])
    return folded, owner, work_pr, (work, duplicate, edited.subject_key)


def test_nothing_is_assigned_out_of_triage(rounds: Callable[[], Path]) -> None:
    for _ in range(ITERATIONS):
        assigned, states = _an_assign_racing_triage(rounds())
        if assigned == SEAT:
            assert states == ["triage", "queued", "assigned"]
        else:
            assert getattr(assigned, "code", None) == "unready" and states == ["triage", "queued"]


def _an_assign_racing_triage(db: Path) -> tuple[Any, list[str]]:
    _, work = setup(db, seat, insert(state="triage", mode="auto"))

    def ready(conn: sqlite3.Connection) -> None:
        with store.transaction(conn):
            store.update_item(conn, work, {"state": "queued"}, "Josui Prime")

    results = race(db, lambda conn: dispatch.assign(conn, work, {"seat": SEAT}, "Josui Prime"), ready)
    events = read(db, lambda conn: store.events(conn, work))
    return results[0], [event["patch"]["state"] for event in events if "state" in event["patch"]]


def test_done_lands_in_review_only_after_its_push(rounds: Callable[[], Path]) -> None:
    for _ in range(ITERATIONS):
        done, state, pushes = _a_done_racing_its_push(rounds())
        assert pushes == 1
        if state == "review":
            assert not isinstance(done, Exception)
        else:
            assert state == "assigned" and getattr(done, "detail", "").endswith("then report DONE")


def _a_done_racing_its_push(db: Path) -> tuple[Any, str, int]:
    _, work = setup(db, seat, insert(state="queued", mode="auto", pr=f"{REPO}#5"))
    setup(
        db,
        lambda conn: dispatch.assign(conn, work, {"seat": SEAT}, "Josui Prime"),
        lambda conn: conn.execute(
            "INSERT INTO subjects (subject_key, repo, kind, state, head_sha, source, seen_at)"
            " VALUES (?, ?, 'story', 'open', ?, 'webhook', 'x')",
            (f"{REPO}#5", REPO, HEAD),
        ),
    )
    mine = auth.Caller(SEAT, Role.SEAT, "s")

    def done(conn: sqlite3.Connection) -> Any:
        return api._patch_item(conn, work, {"state": "review", "result": "PR"}, mine, api.UNGUARDED)

    def push(conn: sqlite3.Connection) -> Any:
        return dispatch.record_push(conn, work, SEAT, {"sha": HEAD, "result": "pass"})

    results = race(db, done, push)
    state = read(db, lambda conn: (store.get_item(conn, work) or {})["state"])
    return (
        results[0],
        state,
        read(db, lambda conn: conn.execute("SELECT count(*) FROM push_evidence").fetchone()[0]),
    )


def test_cost_is_booked_once_to_the_item_held(rounds: Callable[[], Path]) -> None:
    for _ in range(ITERATIONS):
        results, item_cost, spent = _usage_reports_racing(rounds())
        assert not refused(results)
        assert item_cost == spent == max(COSTS)


def _usage_reports_racing(db: Path) -> tuple[list[Any], float, float]:
    _, work = setup(db, seat, insert(state="queued", mode="auto"))
    setup(db, lambda conn: dispatch.assign(conn, work, {"seat": SEAT}, "Josui Prime"))

    def report(cost: float) -> Call:
        return lambda conn: dispatch.report_usage(conn, SEAT, {"session_id": "s1", "cost_usd": cost})

    results = race(db, *(report(cost) for cost in COSTS))
    item_cost = read(db, lambda conn: (store.get_item(conn, work) or {})["cost_usd"])
    return (
        results,
        item_cost,
        read(db, lambda conn: conn.execute("SELECT sum(cost_usd) FROM spend").fetchone()[0]),
    )


# Phase 5b: the work tree and the release lease.


def test_a_parent_never_closes_while_a_child_or_a_release_is_open(rounds: Callable[[], Path]) -> None:
    for _ in range(ITERATIONS):
        results, state, still_open = _a_parent_racing_its_children(rounds())
        assert not (state in CLOSED and still_open), (state, still_open, results)
        closing = results[0]
        assert closing is None or getattr(closing, "code", None) in ("children-open", "release-in-flight")


def _a_parent_racing_its_children(db: Path) -> tuple[list[Any], str, int]:
    """Josui closes the parent while its last child closes, another split adds a child, a release of it
    is taken, and a reader closes what is finished: whatever the order, the parent is never closed with
    a child open or a release in flight."""
    (parent,) = setup(db, insert(state="queued"))
    ((child,),) = setup(db, split(parent, "c"))

    def close(item_id: str) -> Call:
        def write(conn: sqlite3.Connection) -> None:
            with store.transaction(conn):
                store.update_item(conn, item_id, {"state": "done"}, "Josui Prime")

        return write

    def take(conn: sqlite3.Connection) -> dict[str, Any]:
        return releases.take(conn, {"repo": REPO, "version": "1.0.0", "item": parent}, "Josui Prime")

    results = race(db, close(parent), close(child), split(parent, "d"), outcomes.close_finished, take)
    state = read(db, lambda conn: (store.get_item(conn, parent) or {})["state"])
    flying = "SELECT count(*) FROM releases WHERE ended_at IS NULL"
    still_open = read(
        db, lambda conn: len(store.open_children(conn, parent)) + conn.execute(flying).fetchone()[0]
    )
    return results, state, still_open


def split(parent: str, *tasks: str) -> Call:
    def write(conn: sqlite3.Connection) -> list[str]:
        with store.transaction(conn):
            found = store.get_item(conn, parent) or {}
            return outcomes.split(conn, found, [{"task": task} for task in tasks], "Josui Prime")

    return write


def test_one_release_in_flight_per_repo(rounds: Callable[[], Path]) -> None:
    for _ in range(ITERATIONS):
        results, in_flight = _releases_racing(rounds())
        assert len(refused(results)) == RACERS - 1 and in_flight == 1
        assert {getattr(loser, "code", None) for loser in refused(results)} == {"release-in-flight"}


def _releases_racing(db: Path) -> tuple[list[Any], int]:
    (work,) = setup(db, insert())

    def take(version: str) -> Call:
        return lambda conn: releases.take(
            conn, {"repo": REPO, "version": version, "item": work}, "Josui Prime"
        )

    results = race(db, *(take(f"1.0.{n}") for n in range(RACERS)))
    count = "SELECT count(*) FROM releases WHERE ended_at IS NULL"
    return results, read(db, lambda conn: conn.execute(count).fetchone()[0])


def test_a_release_and_a_split_of_its_item_never_both_land(rounds: Callable[[], Path]) -> None:
    for _ in range(ITERATIONS):
        results, leased, children = _a_release_racing_a_split(rounds())
        assert len(refused(results)) == 1 and leased + bool(children) == 1, results


def _a_release_racing_a_split(db: Path) -> tuple[list[Any], int, int]:
    """A release ships the parent with all its children, so a split cannot slip children under a
    lease, nor a lease over children still open."""
    (work,) = setup(db, insert(state="queued"))

    def take(conn: sqlite3.Connection) -> dict[str, Any]:
        return releases.take(conn, {"repo": REPO, "version": "1.0.0", "item": work}, "Josui Prime")

    results = race(db, take, split(work, "c"))
    leased = read(db, lambda conn: conn.execute("SELECT count(*) FROM releases").fetchone()[0])
    return results, leased, read(db, lambda conn: len(store.open_children(conn, work)))
