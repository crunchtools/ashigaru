"""Plan §1's work tree, one level deep, and §4's "one release in flight per repo": the split, the close
guard every caller meets (settling included), and the release lease, which a release PR's merge or close
ends."""

import dataclasses
import sqlite3
from http.client import (
    CONFLICT,
    CREATED,
    FORBIDDEN,
    NOT_FOUND,
    OK,
    PRECONDITION_FAILED,
    UNPROCESSABLE_ENTITY,
)
from pathlib import Path
from typing import Any

import pytest
from conftest import Keys, record, up_seat
from fastapi.testclient import TestClient

from ashigaru.desk import intake, outcomes, releases, store, subjects
from ashigaru.desk.forges import IntakeItem
from ashigaru.desk.model import Kind

JOSUI, MINE = "Josui Prime", "Exedore 1 - Max"
REPO = "crunchtools/trentina"
OTHER_REPO = "crunchtools/rotv"
POINTS = (3, 5)
SIX_TWO = 15
"""Schema 15, the last the Desk running before this migration knows."""


def made(client: TestClient, **fields: Any) -> dict[str, Any]:
    response = record(client, {"task": "t", "repo": REPO, "lane": "exedore-max", **fields})
    assert response.status_code == CREATED, response.text
    return response.json()


def split(client: TestClient, keys: Keys, item_id: str, *tasks: str, **headers: str) -> Any:
    body = {"children": [{"task": task, "size": size} for task, size in zip(tasks, POINTS, strict=False)]}
    return client.post(f"/v1/items/{item_id}/split", headers={**keys[JOSUI], **headers}, json=body)


def subject(number: int, *, state: str = "closed", title: str = "t", kind: Kind = Kind.OUTCOME) -> IntakeItem:
    path = "issues" if kind == Kind.OUTCOME else "pull"
    return IntakeItem(
        subject_key=f"{REPO}#{number}",
        title=title,
        ref=f"https://github.com/{REPO}/{path}/{number}",
        source="github",
        repo=REPO,
        kind=kind,
        closed=state != "open",
        merged=state == "merged",
        updated_at="2099-01-01T00:00:00Z",
    )


def settle(conn: sqlite3.Connection, item: IntakeItem) -> list[str]:
    with store.transaction(conn):
        subjects.record(conn, item, "webhook")
        return subjects.settle(conn, item.subject_key)


# The split


def test_a_split_makes_the_item_an_outcome_with_children_in_triage(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    big = made(client, subject_key=f"{REPO}#7", state="triage", size=13)
    response = split(client, keys, big["id"], "parse the header", "parse the body")
    assert response.status_code == CREATED, response.text
    outcome, children = response.json()["outcome"], response.json()["children"]
    assert (outcome["id"], outcome["kind"], outcome["state"], outcome["subject_key"]) == (
        big["id"], "outcome", "working", f"{REPO}#7",
    )  # fmt: skip
    assert [(c["task"], c["size"], c["state"], c["parent"]) for c in children] == [
        ("parse the header", POINTS[0], "triage", big["id"]),
        ("parse the body", POINTS[1], "triage", big["id"]),
    ]
    assert {(c["repo"], c["lane"], c["kind"]) for c in children} == {(REPO, "exedore-max", "story")}
    assert len({c["id"] for c in children} | {big["id"]}) == len(children) + 1, "each its own id"
    row = next(o for o in client.get("/v1/outcomes", headers=keys[JOSUI]).json() if o["id"] == big["id"])
    assert (row["total"], row["open"]) == (len(children), len(children))


def test_a_split_is_refused_for_a_seat_and_for_an_item_closed_held_or_a_child(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    up_seat(conn, MINE, lane="exedore-max")
    queued = made(client, state="queued")
    seat_try = client.post(
        f"/v1/items/{queued['id']}/split", headers=keys[MINE], json={"children": [{"task": "c"}]}
    )
    assert seat_try.status_code == FORBIDDEN
    closed = made(client, state="done")
    held = made(client, seat=MINE, state="working")
    child = split(client, keys, queued["id"], "c").json()["children"][0]
    for refused in (closed, held, child):
        response = split(client, keys, refused["id"], "grandchild")
        assert response.status_code == CONFLICT and response.json()["code"] == "unsplittable", refused
    assert (
        client.post(f"/v1/items/{queued['id']}/split", headers=keys[JOSUI], json={"children": []}).status_code
        == UNPROCESSABLE_ENTITY
    )
    assert split(client, keys, "a999", "c").status_code == NOT_FOUND


def test_a_split_names_the_version_it_read(client: TestClient, keys: Keys, conn: sqlite3.Connection) -> None:
    item = made(client, state="queued")
    read = (store.get_item(conn, item["id"]) or {})["version"]
    client.patch(f"/v1/items/{item['id']}", headers=keys[JOSUI], json={"note": "moved"})
    late = split(client, keys, item["id"], "c", **{"If-Match": str(read)})
    assert late.status_code == PRECONDITION_FAILED
    assert conn.execute("SELECT count(*) FROM items WHERE parent = ?", (item["id"],)).fetchone()[0] == 0


# The close guard


def test_no_caller_closes_a_parent_while_a_child_is_open_and_the_last_child_closes_it(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    parent = made(client, state="queued")
    first, second = (c["id"] for c in split(client, keys, parent["id"], "a", "b").json()["children"])
    client.patch(f"/v1/items/{parent['id']}", headers=keys[JOSUI], json={"state": "review"})
    for attempt in (
        client.patch(f"/v1/items/{parent['id']}", headers=keys[JOSUI], json={"state": "done"}),
        client.post(f"/v1/items/{parent['id']}/wrap", headers=keys[JOSUI], json={"force": True}),
    ):
        assert attempt.status_code == CONFLICT and attempt.json()["code"] == "children-open", attempt.text
        assert first in attempt.json()["detail"]
    client.patch(f"/v1/items/{first}", headers=keys[JOSUI], json={"state": "done"})
    assert outcomes.close_finished(conn) == []
    client.patch(f"/v1/items/{second}", headers=keys[JOSUI], json={"state": "wontdo"})
    assert client.get("/v1/status", headers=keys[JOSUI]).status_code == OK  # a read closes what is due
    assert (store.get_item(conn, parent["id"]) or {})["state"] == "done"


def test_a_child_that_opens_again_opens_its_closed_parent(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    parent = made(client, state="queued")
    (child,) = (c["id"] for c in split(client, keys, parent["id"], "a").json()["children"])
    client.patch(f"/v1/items/{child}", headers=keys[JOSUI], json={"state": "done"})
    assert outcomes.close_finished(conn) == [parent["id"]]
    client.patch(f"/v1/items/{child}", headers=keys[JOSUI], json={"state": "queued", "size": 2})
    assert (store.get_item(conn, parent["id"]) or {})["state"] == "working"


def test_settling_keeps_a_parent_with_an_open_child_open_and_shows_it_to_prime(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    key = f"{REPO}#7"
    parent = made(client, subject_key=key, state="triage")
    (child,) = (c["id"] for c in split(client, keys, parent["id"], "a").json()["children"])
    assert settle(conn, subject(7)) == [parent["id"]]
    held = store.get_item(conn, parent["id"]) or {}
    assert held["state"] == "working" and held["source_closed_at"]
    board = client.get("/v1/status", headers=keys[JOSUI]).json()
    assert board["needs_you"] == []
    assert [(n["why"], n["work"]) for n in board["prime"]] == [("closed-upstream", parent["id"])]
    version = (store.get_item(conn, parent["id"]) or {})["version"]
    client.get("/v1/work", headers=keys[JOSUI])
    assert (store.get_item(conn, parent["id"]) or {})["version"] == version, "a read writes nothing more"
    client.patch(f"/v1/items/{child}", headers=keys[JOSUI], json={"state": "done"})
    client.get("/v1/status", headers=keys[JOSUI])
    assert (store.get_item(conn, parent["id"]) or {})["state"] == "done"


def upstream(client: TestClient, keys: Keys) -> list[str]:
    """The items PRIME IS HANDLING lists as closed at the source (none of them on NEEDS YOU)."""
    board = client.get("/v1/status", headers=keys[JOSUI]).json()
    assert not [n for n in board["needs_you"] if n["why"] == "closed-upstream"]
    return [n["work"] for n in board["prime"] if n["why"] == "closed-upstream"]


def test_an_open_child_keeps_it_on_primes_list(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    parent = made(client, subject_key=f"{REPO}#7", state="triage")["id"]
    split(client, keys, parent, "a")
    settle(conn, subject(7))
    assert lease(client, keys, parent).json()["code"] == "children-open", "no release flies past a child"
    assert upstream(client, keys) == [parent], "the open child is what it waits on"


def test_a_reopened_subject_clears_the_mark(client: TestClient, keys: Keys, conn: sqlite3.Connection) -> None:
    parent = made(client, subject_key=f"{REPO}#7", state="triage")
    split(client, keys, parent["id"], "a")
    settle(conn, subject(7))
    settle(conn, subject(7, state="open"))
    found = store.get_item(conn, parent["id"]) or {}
    assert (found["state"], found["source_closed_at"]) == ("working", None)


# The release lease


def lease(client: TestClient, keys: Keys, item: str, version: str = "1.2.3", repo: str = REPO) -> Any:
    return client.post(
        "/v1/releases", headers=keys[JOSUI], json={"repo": repo, "version": version, "item": item}
    )


def test_one_release_in_flight_per_repo(client: TestClient, keys: Keys, conn: sqlite3.Connection) -> None:
    item = made(client, state="queued")["id"]
    taken = lease(client, keys, item, "v1.2.3", REPO.upper())
    assert taken.status_code == CREATED, taken.text
    assert (taken.json()["repo"], taken.json()["version"], taken.json()["ended_at"]) == (REPO, "1.2.3", None)
    second = lease(client, keys, item, "1.2.4")
    assert second.status_code == CONFLICT and second.json()["code"] == "release-in-flight"
    assert "1.2.3" in second.json()["detail"]
    assert lease(client, keys, item, repo="crunchtools/rotv").status_code == CREATED, "another repo is free"
    assert [r["repo"] for r in client.get("/v1/releases", headers=keys[MINE]).json()] == [
        "crunchtools/rotv",
        REPO,
    ]
    assert lease(client, keys, "a999").status_code == NOT_FOUND
    seat = client.post(
        "/v1/releases", headers=keys[MINE], json={"repo": REPO, "version": "1.0.0", "item": item}
    )
    assert seat.status_code == FORBIDDEN
    ended = client.delete(f"/v1/releases/{REPO}", headers=keys[JOSUI])
    assert ended.status_code == OK and (ended.json()["ended_why"], ended.json()["ended_by"]) == (
        "ended",
        JOSUI,
    )
    assert client.delete(f"/v1/releases/{REPO}", headers=keys[JOSUI]).status_code == NOT_FOUND
    assert lease(client, keys, item, "1.2.4").status_code == CREATED
    every = client.get("/v1/releases", params={"all": "true"}, headers=keys[JOSUI]).json()
    assert [(r["repo"], r["version"]) for r in every] == [
        (REPO, "1.2.4"), ("crunchtools/rotv", "1.2.3"), (REPO, "1.2.3"),
    ]  # fmt: skip


def test_a_release_waits_for_every_child(client: TestClient, keys: Keys, conn: sqlite3.Connection) -> None:
    parent = made(client, state="queued")["id"]
    (child,) = (c["id"] for c in split(client, keys, parent, "a").json()["children"])
    refused = lease(client, keys, parent)
    assert refused.status_code == CONFLICT and refused.json()["code"] == "children-open"
    client.patch(f"/v1/items/{child}", headers=keys[JOSUI], json={"state": "done"})
    assert lease(client, keys, parent).status_code == CREATED


def shipped(conn: sqlite3.Connection, parent: str, *repos: str) -> list[str]:
    """Split `parent` into one child per repo, each done with a merged PR there; the children's ids."""
    with store.transaction(conn):
        found = store.get_item(conn, parent) or {}
        children = outcomes.split(conn, found, [{"task": repo} for repo in repos], JOSUI)
        for number, (child, repo) in enumerate(zip(children, repos, strict=True), start=100):
            store.update_item(conn, child, {"state": "done", "pr": f"{repo}#{number}"}, JOSUI)
    return children


def test_a_release_records_the_children_it_ships_in_its_repo(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    parent = made(client, state="queued")["id"]
    here, there, also_here = shipped(conn, parent, REPO, OTHER_REPO, REPO.upper())
    taken = lease(client, keys, parent)
    assert taken.json()["children"] == [here, also_here]
    assert taken.json()["includes"] == f"Includes: {here}, {also_here}"
    other = lease(client, keys, parent, repo=OTHER_REPO).json()
    assert (other["children"], other["includes"]) == ([there], f"Includes: {there}")
    bare = made(client, state="queued")["id"]
    alone = lease(client, keys, bare, repo="crunchtools/acquacotta").json()
    assert (alone["children"], alone["includes"]) == ([], None)
    triage = made(client, state="triage")["id"]
    refused = lease(client, keys, triage, repo="crunchtools/memory")
    assert refused.status_code == CONFLICT and refused.json()["code"] == "unready"
    finished = made(client, state="queued")["id"]
    (child,) = (c["id"] for c in split(client, keys, finished, "docs only").json()["children"])
    client.patch(f"/v1/items/{child}", headers=keys[JOSUI], json={"state": "done"})
    assert outcomes.close_finished(conn) == [finished], "no code shipped: nothing to wait for"
    late = lease(client, keys, finished, repo="crunchtools/memory")
    assert late.status_code == CONFLICT and late.json()["code"] == "closed"


def test_a_parent_spanning_repos_closes_once_every_release_has_merged(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    parent = made(client, state="queued")["id"]
    shipped(conn, parent, REPO, OTHER_REPO)
    assert outcomes.close_finished(conn) == [], "its children shipped code: it waits for its releases"
    force = {"state": "done", "force": True, "reason": "close despite the releases owed"}
    done = client.patch(f"/v1/items/{parent}", headers=keys[JOSUI], json=force)
    assert done.status_code == CONFLICT and done.json()["code"] == "unreleased"
    assert REPO in done.json()["detail"] and OTHER_REPO in done.json()["detail"]
    lease(client, keys, parent)
    lease(client, keys, parent, repo=OTHER_REPO)
    flying = client.patch(f"/v1/items/{parent}", headers=keys[JOSUI], json={"state": "wontdo"})
    assert flying.status_code == CONFLICT and flying.json()["code"] == "release-in-flight"
    for number, repo, state in ((40, REPO, "working"), (41, OTHER_REPO, "done")):
        with store.transaction(conn):
            store.link_subject(conn, f"{repo}#{number}", parent, "intake")
        title = f"chore: release 1.2.3 ({parent})"
        release_pr = subject(number, state="merged", title=title, kind=Kind.STORY)
        settle(conn, dataclasses.replace(release_pr, repo=repo, subject_key=f"{repo}#{number}"))
        outcomes.close_finished(conn)
        assert (store.get_item(conn, parent) or {})["state"] == state, repo
    assert [r["ended_why"] for r in releases.leases(conn, include_ended=True)] == ["merged", "merged"]


def test_an_unmerged_release_keeps_the_parent_from_closing_done(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    parent = made(client, state="queued")["id"]
    shipped(conn, parent, REPO)
    lease(client, keys, parent)
    client.delete(f"/v1/releases/{REPO}", headers=keys[JOSUI])
    force = {"state": "done", "force": True, "reason": "close despite the release owed"}
    done = client.patch(f"/v1/items/{parent}", headers=keys[JOSUI], json=force)
    assert done.status_code == CONFLICT and done.json()["code"] == "unreleased"
    wontdo = client.patch(f"/v1/items/{parent}", headers=keys[JOSUI], json={"state": "wontdo"})
    assert wontdo.status_code == OK, "abandoning the release is still an admin's call"


def test_settling_holds_a_parent_with_a_release_owed_for_prime(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    parent = made(client, subject_key=f"{REPO}#7", state="triage")["id"]
    shipped(conn, parent, REPO)
    assert settle(conn, subject(7)) == [parent]
    assert (store.get_item(conn, parent) or {})["source_closed_at"], "held for its release, not closed"
    assert subjects.hygiene(conn) == [], "and not marked again"
    assert upstream(client, keys) == [parent], "a release owed and none in flight is Prime's"
    lease(client, keys, parent)
    assert upstream(client, keys) == [], "Prime's release in flight is not a row"
    link(conn, 40, parent)
    settle(conn, subject(40, state="merged", title=f"release 1.2.3 ({parent})", kind=Kind.STORY))
    found = store.get_item(conn, parent) or {}
    assert found["landed_at"] and found["state"] == "working", "the release PR lands it for Prime to close"
    assert (
        client.patch(f"/v1/items/{parent}", headers=keys[JOSUI], json={"state": "review"}).status_code == OK
    )
    closed = client.patch(f"/v1/items/{parent}", headers=keys[JOSUI], json={"state": "done"})
    assert closed.status_code == OK, closed.text


# Sealed once shipped


def released(client: TestClient, keys: Keys, conn: sqlite3.Connection) -> tuple[str, str]:
    """A parent on issue #7 whose one child shipped in a merged release 1.2.3: (parent, child)."""
    parent = made(client, subject_key=f"{REPO}#7", state="triage")["id"]
    (child,) = shipped(conn, parent, REPO)
    settle(conn, subject(7))
    lease(client, keys, parent)
    link(conn, 40, parent)
    settle(conn, subject(40, state="merged", title=f"release 1.2.3 ({parent})", kind=Kind.STORY))
    assert (store.get_item(conn, parent) or {})["landed_at"], "the merged release only lands it"
    with store.transaction(conn):  # the release merged just now, not in 2099: Prime's close follows it
        conn.execute(
            "UPDATE subjects SET source_updated_at = ? WHERE subject_key = ?", (store.now(), f"{REPO}#40")
        )
    client.patch(f"/v1/items/{parent}", headers=keys[JOSUI], json={"state": "review"})
    closed = client.patch(f"/v1/items/{parent}", headers=keys[JOSUI], json={"state": "done"})
    assert closed.status_code == OK, closed.text
    return parent, child


@pytest.mark.parametrize("state", ["queued", "working", "wontdo"])
def test_an_item_shipped_in_a_merged_release_is_sealed_for_everyone(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, state: str
) -> None:
    for item in released(client, keys, conn):
        force = {"state": state, "force": True, "reason": "try to move the shipped item"}
        moved = client.patch(f"/v1/items/{item}", headers=keys[JOSUI], json=force)
        assert moved.status_code == CONFLICT and moved.json()["code"] == "sealed", item
        assert moved.json()["detail"] == f"shipped in {REPO} 1.2.3; file a new issue that links to it"
        assert (store.get_item(conn, item) or {})["state"] == "done"


def test_an_item_closed_with_no_merged_release_opens_again(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = made(client, state="queued")["id"]
    lease(client, keys, item)
    client.delete(f"/v1/releases/{REPO}", headers=keys[JOSUI])
    client.patch(f"/v1/items/{item}", headers=keys[JOSUI], json={"state": "wontdo"})
    again = client.patch(f"/v1/items/{item}", headers=keys[JOSUI], json={"state": "queued"})
    assert again.status_code == OK, again.text


def test_a_shipped_items_subject_reopening_is_shown_to_prime_not_requeued(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    parent, _ = released(client, keys, conn)
    assert settle(conn, subject(7, state="open")) == []
    found = store.get_item(conn, parent) or {}
    assert found["state"] == "done" and found["extra"]["reopened_shipped"]["release"] == f"{REPO} 1.2.3"
    board = client.get("/v1/status", headers=keys[JOSUI]).json()
    assert board["needs_you"] == []
    assert [(n["why"], n["work"]) for n in board["prime"]] == [("reopened-shipped", parent)]
    assert f"shipped in {REPO} 1.2.3" in board["prime"][0]["text"]
    settle(conn, subject(7))
    board = client.get("/v1/status", headers=keys[JOSUI]).json()
    assert board["needs_you"] == [] and board["prime"] == [], "closed again at the source, it needs nobody"


def link(conn: sqlite3.Connection, number: int, item: str) -> None:
    with store.transaction(conn):
        store.link_subject(conn, f"{REPO}#{number}", item, "intake")


@pytest.mark.parametrize("state", ["merged", "closed"])
def test_the_release_pr_merging_or_closing_ends_the_lease(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, state: str
) -> None:
    item = made(client, state="queued")["id"]
    lease(client, keys, item)
    link(conn, 40, item)
    settle(conn, subject(40, state=state, title=f"chore: release v1.2.3 ({item})", kind=Kind.STORY))
    (ended,) = client.get("/v1/releases", params={"all": "true"}, headers=keys[JOSUI]).json()
    assert (ended["ended_why"], ended["pr"], ended["ended_by"]) == (state, f"{REPO}#40", "desk")


@pytest.mark.parametrize(
    "title", ["chore: release 1.2.30 ({item})", "chore: release 11.2.3 ({item})", "chore: release 1.2.3 (a1)"]
)
def test_a_pr_that_is_not_the_release_leaves_the_lease(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, title: str
) -> None:
    made(client, state="queued")
    item = made(client, state="queued")["id"]
    lease(client, keys, item)
    link(conn, 40, item)
    settle(conn, subject(40, state="merged", title=title.format(item=item), kind=Kind.STORY))
    assert releases.in_flight(conn, REPO) is not None


def test_a_strangers_pr_or_one_from_before_the_lease_leaves_it(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = made(client, state="queued")["id"]
    lease(client, keys, item)
    settle(conn, subject(41, state="merged", title=f"release 1.2.3 ({item})", kind=Kind.STORY))
    assert releases.in_flight(conn, REPO) is not None, "linked to nothing, by nobody trusted"
    link(conn, 42, item)
    old = subject(42, state="closed", title=f"release 1.2.3 ({item})", kind=Kind.STORY)
    with store.transaction(conn):
        subjects.record(conn, old, "webhook")
        conn.execute(
            "UPDATE subjects SET source_updated_at = '2000-01-01T00:00:00Z' WHERE subject_key = ?",
            (old.subject_key,),
        )
    assert subjects.hygiene(conn) == [] and releases.in_flight(conn, REPO) is not None


BOT = "ashigaru-crunchtools-com[bot]"


def release_pr(number: int, state: str = "open", **fields: Any) -> IntakeItem:
    """The bot's release PR for 1.2.3, as a trusted author's delivery; `fields` replace its own."""
    pr = subject(number, state=state, title="chore: release 1.2.3", kind=Kind.STORY)
    mine = {"head_ref": "ashigaru/release-1.2.3", "author": BOT, "author_writes": True}
    return dataclasses.replace(pr, **{**mine, **fields})


def deliver(conn: sqlite3.Connection, item: IntakeItem) -> str | None:
    """One webhook delivery, as webhooks.apply runs it: intake, then the subject recorded and settled."""
    with store.transaction(conn):
        placed = intake.upsert(conn, item)
        if subjects.record(conn, item, "webhook"):
            subjects.settle(conn, item.subject_key)
    return placed


def items(conn: sqlite3.Connection) -> int:
    return int(conn.execute("SELECT count(*) FROM items").fetchone()[0])


@pytest.mark.parametrize(
    "fields",
    [{}, {"title": "chore: cut the next one"}, {"author_writes": False, "links": True}],
    ids=["branch-and-title", "branch", "linked-bot"],
)
def test_the_bots_release_pr_is_the_leases_and_its_merge_lands_the_item_for_prime(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, fields: dict[str, Any]
) -> None:
    item = made(client, state="queued")["id"]
    lease(client, keys, item)
    before = items(conn)
    for _ in range(2):
        assert deliver(conn, release_pr(40, **fields)) == item, "linked to the lease's item, every time"
        assert items(conn) == before and store.item_by_subject(conn, f"{REPO}#40") is None, "no intake item"
        assert (releases.in_flight(conn, REPO) or {})["pr"] == f"{REPO}#40"
        found = store.get_item(conn, item) or {}
        assert (found["state"], found["pr"], store.linked_item(conn, f"{REPO}#40")) == ("queued", None, item)
    deliver(conn, release_pr(40, state="merged", **fields))
    (ended,) = client.get("/v1/releases", params={"all": "true"}, headers=keys[JOSUI]).json()
    assert (ended["ended_why"], ended["pr"], ended["ended_by"]) == ("merged", f"{REPO}#40", "desk")
    found = store.get_item(conn, item) or {}
    assert found["landed_at"] and found["state"] == "queued", "released, the item waits for Prime to close it"
    assert found["verified_by"] is None


def test_the_bots_release_pr_naming_the_leases_item_is_still_the_leases(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = made(client, state="queued")["id"]
    lease(client, keys, item)
    before = items(conn)
    named = {"title": f"chore(release): 1.2.3 ({item})", "body": f"Release.\n\nAshigaru-Item: {item}"}
    for _ in range(2):
        assert deliver(conn, release_pr(40, **named)) == item
        assert (releases.in_flight(conn, REPO) or {})["pr"] == f"{REPO}#40", "the lease claims it"
        found = store.get_item(conn, item) or {}
        assert (found["pr"], store.linked_item(conn, f"{REPO}#40")) == (None, item)
        assert items(conn) == before and store.item_by_subject(conn, f"{REPO}#40") is None
    deliver(conn, release_pr(40, state="merged", **named))
    (ended,) = client.get("/v1/releases", params={"all": "true"}, headers=keys[JOSUI]).json()
    assert (ended["ended_why"], ended["pr"]) == ("merged", f"{REPO}#40")


def test_a_release_pr_first_seen_merged_still_ends_the_lease(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = made(client, state="queued")["id"]
    lease(client, keys, item)
    assert deliver(conn, release_pr(40, state="merged")) == item
    assert releases.in_flight(conn, REPO) is None
    found = store.get_item(conn, item) or {}
    assert found["landed_at"] and found["state"] == "queued"


def test_a_closed_release_pr_ends_the_lease_unreleased(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = made(client, state="queued")["id"]
    lease(client, keys, item)
    deliver(conn, release_pr(40))
    deliver(conn, release_pr(40, state="closed"))
    assert releases.leases(conn, include_ended=True)[0]["ended_why"] == "closed"
    force = {"state": "done", "force": True, "reason": "close despite the release closed unmerged"}
    done = client.patch(f"/v1/items/{item}", headers=keys[JOSUI], json=force)
    assert done.status_code == CONFLICT and done.json()["code"] == "unreleased"


def unlisted(conn: sqlite3.Connection) -> list[str]:
    return [row["subject_key"] for row in intake.unlinked(conn)]


@pytest.mark.parametrize(
    "fields",
    [
        {"head_ref": "ashigaru/release-1.2.4", "title": "chore: release 1.2.4"},
        {"head_ref": "ashigaru/release-1.2.30", "title": "chore: release 1.2.30"},
        {"author": "someone", "author_writes": False},
        {"head_ref": "main", "title": "chore: release 1.2.3"},
    ],
    ids=["another-version", "a-longer-version", "a-stranger", "titled-only"],
)
def test_a_pr_that_is_not_the_leases_release_is_intakes_as_ever(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, fields: dict[str, Any]
) -> None:
    item = made(client, state="queued")["id"]
    lease(client, keys, item)
    placed = deliver(conn, release_pr(40, **fields))
    assert placed not in (None, item) and store.item_by_subject(conn, f"{REPO}#40") is not None
    assert unlisted(conn) == []
    assert (releases.in_flight(conn, REPO) or {})["pr"] is None
    deliver(conn, release_pr(40, state="merged", **fields))
    assert releases.in_flight(conn, REPO) is not None, "its merge leaves the lease"


def test_a_writers_pr_that_is_not_the_leases_release_is_unlinked_and_leaves_the_lease(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = made(client, state="queued")["id"]
    lease(client, keys, item)
    before = items(conn)
    assert deliver(conn, release_pr(40, author="ada-example")) is None, "no item, no second seat to review it"
    assert items(conn) == before and store.item_by_subject(conn, f"{REPO}#40") is None
    assert unlisted(conn) == [f"{REPO}#40"]
    assert (releases.in_flight(conn, REPO) or {})["pr"] is None
    deliver(conn, release_pr(40, state="merged", author="ada-example"))
    assert releases.in_flight(conn, REPO) is not None, "its merge leaves the lease"
    assert unlisted(conn) == [], "merged, it is no longer Josui's to link"


def test_a_seats_pr_titled_with_the_release_is_its_items_and_leaves_the_lease(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = made(client, state="queued")["id"]
    other = made(client, state="queued")["id"]
    lease(client, keys, item)
    title = f"docs: changelog for release 1.2.3 ({other})"
    seats = {"title": title, "head_ref": f"docs/{other}-changelog", "author": "ada-example"}
    assert deliver(conn, release_pr(41, **seats)) == other, "it names its own item first"
    assert (releases.in_flight(conn, REPO) or {})["pr"] is None
    deliver(conn, release_pr(41, state="merged", **seats))
    assert (
        releases.in_flight(conn, REPO) is not None and (store.get_item(conn, item) or {})["state"] == "queued"
    )
    assert deliver(conn, release_pr(42)) == item, "the bot's release PR still claims the lease"
    assert deliver(conn, release_pr(43)) is not None and (releases.in_flight(conn, REPO) or {})["pr"] == (
        f"{REPO}#42"
    ), "a claimed PR is never replaced"
    deliver(conn, release_pr(42, state="merged"))
    found = store.get_item(conn, item) or {}
    assert found["landed_at"] and found["state"] == "queued", "the release merge lands it for Prime"


def test_a_release_pr_with_no_lease_in_flight_is_intakes_as_ever(conn: sqlite3.Connection) -> None:
    placed = deliver(conn, release_pr(40))
    assert placed is not None and store.item_by_subject(conn, f"{REPO}#40") is not None


def test_an_admin_ends_a_lease_as_released_and_its_item_closes_done(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = made(client, state="queued")["id"]
    lease(client, keys, item)
    deliver(conn, release_pr(40))
    seat = client.delete(f"/v1/releases/{REPO}", params={"merged": "true"}, headers=keys[MINE])
    assert seat.status_code == FORBIDDEN
    ended = client.delete(f"/v1/releases/{REPO}", params={"merged": "true"}, headers=keys[JOSUI])
    assert ended.status_code == OK
    assert (ended.json()["ended_why"], ended.json()["pr"]) == ("merged", f"{REPO}#40"), "its PR is kept"
    with store.transaction(conn):
        store.update_item(conn, item, {"state": "review"}, JOSUI)
    done = client.patch(f"/v1/items/{item}", headers=keys[JOSUI], json={"state": "done"})
    assert done.status_code == OK, done.text


def test_a_failed_dispatch_ends_the_lease_it_took(conn: sqlite3.Connection) -> None:
    with store.transaction(conn):
        item = store.insert_item(conn, {"task": "t"}, JOSUI)

    def refuse(taken: dict[str, Any]) -> None:
        raise OSError(f"dispatch {taken['version']}: HTTP 422")

    with pytest.raises(OSError):
        releases.take(conn, {"repo": REPO, "version": "1.2.3", "item": item}, JOSUI, refuse)
    assert releases.in_flight(conn, REPO) is None
    assert releases.leases(conn, include_ended=True)[0]["ended_why"] == "dispatch-failed"
    sent: list[dict[str, Any]] = []
    releases.take(conn, {"repo": REPO, "version": "1.2.3", "item": item}, JOSUI, sent.append)
    assert [lease["version"] for lease in sent] == ["1.2.3"] and releases.in_flight(conn, REPO)


# The migration


def columns(conn: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
    tables = [row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    return {table: [tuple(row) for row in conn.execute(f"PRAGMA table_info({table})")] for table in tables}


def test_the_migration_is_additive_so_the_desk_before_it_still_runs(tmp_path: Path) -> None:
    old = store.connect(tmp_path / "old.db")
    for number, script in enumerate(store.MIGRATIONS[:SIX_TWO], start=1):
        for statement in filter(str.strip, script.split(";")):
            old.execute(statement)
        old.execute("INSERT INTO schema_version (version, applied_at) VALUES (?, 'x')", (number,))
    before = columns(old)
    store.migrate(old)
    after = columns(old)
    for table, cols in before.items():
        assert after[table][: len(cols)] == cols, table
    tables = {"releases", "ui_sessions", "rule_approvals", "dismissed", "pane_actions", "panes"}
    assert set(after) - set(before) == tables, (
        "sign-ins, rule approvals, dismissed PRs and the seats' panes: tables of their own"
    )
    added, fixes, blocked_on, summary, *asked = after["items"][len(before["items"]) :]
    assert (blocked_on[1], blocked_on[3], blocked_on[4]) == ("blocked_on", 0, None), "who a block waits on"
    assert (added[1], added[3], added[4]) == ("source_closed_at", 0, None)  # nullable, no default
    assert (fixes[1], fixes[3], fixes[4]) == ("fixes", 0, None), "Phase 6's link, additive too"
    assert (summary[1], summary[3], summary[4]) == ("summary", 0, None), "the Item page's About"
    assert [(col[1], col[3], col[4]) for col in asked] == [
        ("question", 0, None),
        ("question_by", 0, None),
        ("question_at", 0, None),
    ], "an open question for Scott, with who asked and when"
    old.execute(  # an INSERT naming only the columns the Desk before it knows
        "INSERT INTO items (id, task, state, created_at, updated_at, size, cost_usd) "
        "VALUES ('a9', 't', 'queued', 'x', 'x', NULL, NULL)"
    )
    old.execute("UPDATE items SET state = 'done' WHERE id = 'a9'")
    assert (store.get_item(old, "a9") or {})["source_closed_at"] is None
