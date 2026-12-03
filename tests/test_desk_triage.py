"""Phase 6, triage live: the verdict that is the one door from intake to the queue, the Desk's own pass
over the obvious case, the catalogue the sizes mean, the stop rule, and the `fixes` link."""

import sqlite3
from datetime import UTC, datetime, timedelta
from http.client import CONFLICT, CREATED, FORBIDDEN, NOT_FOUND, OK, UNPROCESSABLE_ENTITY
from pathlib import Path
from typing import Any

import pytest
from conftest import Keys, record, up_seat
from fastapi.testclient import TestClient

from ashigaru.desk import catalogue, dispatch, reconcile, store, subjects, triage
from ashigaru.desk.forges import IntakeItem
from ashigaru.desk.model import Kind

JOSUI, MINE = "Josui Prime", "Exedore 1 - Max"
REPO = "crunchtools/trentina"
FLOOR_REPO = "crunchtools/ashigaru"
PLACEHOLDER = f"Triage {REPO}#7 (from github; read it at the ref)"
TASK = "Retry PyPI timeouts in pip-audit"
NOTHING: dict[str, list[str]] = {"over": [], "woken": [], "grace": [], "stopped": [], "held": []}


def in_triage(client: TestClient, repo: str = REPO, **fields: Any) -> str:
    made = record(
        client, {"task": PLACEHOLDER, "repo": repo, "lane": "exedore-max", "state": "triage", **fields}
    )
    assert made.status_code == CREATED, made.text
    return str(made.json()["id"])


def triaged(client: TestClient, keys: Keys, item: str, **body: Any) -> Any:
    return client.post(f"/v1/items/{item}/triage", headers=keys[JOSUI], json=body)


def needs(client: TestClient, keys: Keys) -> list[tuple[str, str]]:
    return [(n["why"], n["work"]) for n in client.get("/v1/status", headers=keys[JOSUI]).json()["needs_you"]]


def primes(client: TestClient, keys: Keys) -> list[tuple[str, str]]:
    return [(n["why"], n["work"]) for n in client.get("/v1/status", headers=keys[JOSUI]).json()["prime"]]


# The verdict


def test_an_s_is_queued_with_its_own_task_and_gatehouse_review(client: TestClient, keys: Keys) -> None:
    item = in_triage(client)
    refused = triaged(client, keys, item, size=3)
    assert refused.status_code == UNPROCESSABLE_ENTITY and "intake's task" in refused.json()["detail"]
    queued = triaged(client, keys, item, size=3, task=TASK, done_when="PR open, CI green")
    assert queued.status_code == OK, queued.text
    found = queued.json()
    assert (found["state"], found["size"], found["task"], found["mode"]) == ("queued", 3, TASK, "auto")
    assert found["extra"]["triage"]["review"] == "gatehouse" and found["extra"]["triage"]["by"] == JOSUI
    assert [row["id"] for row in client.get("/v1/triage", headers=keys[JOSUI]).json()] == []


def test_triage_writes_the_summary_with_the_verdict(client: TestClient, keys: Keys) -> None:
    item = in_triage(client)
    queued = triaged(client, keys, item, size=2, task=TASK, summary="Retries stop failing audits.")
    assert queued.json()["summary"] == "Retries stop failing audits."


def test_the_machinery_is_at_least_m_and_primes_verdict_approves_it(client: TestClient, keys: Keys) -> None:
    desk = in_triage(client, repo=FLOOR_REPO)
    queued = triaged(client, keys, desk, size=2, task=TASK).json()
    assert (queued["state"], queued["size"]) == ("queued", 5)
    assert queued["extra"]["triage"] | {"at": None} == {
        "asked": 2, "size": 5, "floor": "desk", "review": "gatehouse+ai", "by": JOSUI, "at": None,
        "approved_by": JOSUI,
    }  # fmt: skip
    ci = in_triage(client)
    assert triaged(client, keys, ci, size=3, task=TASK, touches=["ci"]).json()["state"] == "queued"
    assert needs(client, keys) == [] and primes(client, keys) == []


def test_an_m_the_desk_triaged_waits_for_primes_approval_not_scotts(
    client: TestClient, conn: sqlite3.Connection, keys: Keys
) -> None:
    item = in_triage(client, repo=FLOOR_REPO, task=f"Land or close Dependabot {FLOOR_REPO}#9: make CI green")
    with store.transaction(conn):
        found = store.get_item(conn, item) or {}
        store.update_item(conn, item, {"extra": {**found["extra"], "author": "dependabot[bot]"}}, "desk")
        triage.auto_pass(conn)
    assert (needs(client, keys), primes(client, keys)) == ([], [("triage-approval", item)])
    approved = triaged(client, keys, item, approve=True).json()
    assert approved["state"] == "queued" and approved["extra"]["triage"]["approved_by"] == JOSUI


def test_an_l_waits_for_scott_with_the_text_for_his_phone(client: TestClient, keys: Keys) -> None:
    item = in_triage(client)
    held = triaged(
        client, keys, item, size=8, task=TASK, summary="Audits stop failing on a slow PyPI."
    ).json()
    asked = held["extra"]["triage"]
    assert (held["state"], asked["awaiting"]) == ("triage", "approval") and "approved_by" not in asked
    assert asked["phone"] == (
        f"Approve a large job (L, 8 points) in {REPO}? Audits stop failing on a slow PyPI. Reply yes or no."
        f" ({item})"
    )
    assert (needs(client, keys), primes(client, keys)) == ([("triage-approval", item)], [])


def test_scotts_yes_on_the_phone_queues_the_l_approved_by_him(client: TestClient, keys: Keys) -> None:
    item = in_triage(client)
    triaged(client, keys, item, size=8, task=TASK)
    queued = triaged(client, keys, item, reply=" Yes. ").json()
    asked = queued["extra"]["triage"]
    assert (queued["state"], queued["mode"], queued["size"]) == ("queued", "auto", 8)
    assert (asked["approved_by"], asked["reply"], asked["relayed_by"]) == (triage.SCOTT, "yes", JOSUI)
    assert "awaiting" not in asked and needs(client, keys) == []


def test_scotts_no_on_the_phone_closes_the_l(client: TestClient, keys: Keys) -> None:
    item = in_triage(client)
    triaged(client, keys, item, size=8, task=TASK)
    closed = triaged(client, keys, item, reply="no").json()
    asked = closed["extra"]["triage"]
    assert (closed["state"], closed["result"]) == ("wontdo", "Scott said no")
    assert (asked["rejected_by"], asked["reply"], asked["relayed_by"]) == (triage.SCOTT, "no", JOSUI)
    assert "awaiting" not in asked and "phone" in asked


def test_a_reply_is_one_word_and_only_to_an_ask(client: TestClient, keys: Keys) -> None:
    item = in_triage(client)
    early = triaged(client, keys, item, reply="yes")
    assert early.status_code == CONFLICT and early.json()["code"] == "not-awaiting"
    triaged(client, keys, item, size=8, task=TASK)
    assert triaged(client, keys, item, reply="maybe later").status_code == UNPROCESSABLE_ENTITY
    assert client.get(f"/v1/items/{item}", headers=keys[JOSUI]).json()["state"] == "triage"


@pytest.mark.parametrize(
    ("size", "status", "code"), [(13, CONFLICT, "too-big"), (4, UNPROCESSABLE_ENTITY, None)]
)
def test_an_xl_is_split_and_a_size_off_the_scale_refused(
    client: TestClient, keys: Keys, size: int, status: int, code: str | None
) -> None:
    item = in_triage(client)
    refused = triaged(client, keys, item, size=size, task=TASK)
    assert refused.status_code == status and refused.json().get("code") == code
    assert client.get(f"/v1/items/{item}", headers=keys[JOSUI]).json()["state"] == "triage"


def test_a_hold_is_scotts_and_a_duplicate_closes(client: TestClient, keys: Keys) -> None:
    held = in_triage(client)
    found = triaged(
        client, keys, held, size=2, task=TASK, hold="an outsider's change to the release workflow"
    ).json()
    assert (found["state"], found["mode"], found["extra"]["triage"]["awaiting"]) == (
        "triage",
        "manual",
        "held",
    )
    assert needs(client, keys) == [("triage-held", held)]
    twin = in_triage(client)
    closed = triaged(client, keys, twin, duplicate_of=held).json()
    assert (closed["state"], closed["result"]) == ("wontdo", f"duplicate of {held}")
    again = triaged(client, keys, twin, size=1, task=TASK)
    assert again.status_code == CONFLICT and again.json()["code"] == "not-triage"


def test_a_held_item_whose_pr_merges_stays_held_for_scott(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    held = in_triage(client)
    triaged(client, keys, held, size=2, task=TASK, hold="an outsider's change to the release workflow")
    pr = IntakeItem(f"{REPO}#997", "t", "u", "github", REPO, Kind.STORY, merged=True, head="cd" * 20)
    with store.transaction(conn):
        store.update_item(conn, held, {"pr": pr.subject_key}, JOSUI)
        subjects.record(conn, pr, "webhook")
        subjects.settle(conn)
    found = store.get_item(conn, held) or {}
    assert (found["state"], found["mode"], found["verified_by"]) == ("triage", "manual", None)
    assert found["landed_at"] and found["extra"]["triage"]["awaiting"] == "held"
    assert needs(client, keys) == [("triage-held", held)]


def test_only_an_admin_triages(client: TestClient, keys: Keys) -> None:
    item = in_triage(client)
    refused = client.post(f"/v1/items/{item}/triage", headers=keys[MINE], json={"size": 1, "task": TASK})
    assert refused.status_code == FORBIDDEN


# The automatic pass


@pytest.mark.parametrize(("repo", "state", "size"), [(REPO, "queued", 1), (FLOOR_REPO, "triage", 5)])
def test_a_dependency_bots_pr_is_triaged_by_the_desk(
    client: TestClient, conn: sqlite3.Connection, repo: str, state: str, size: int
) -> None:
    item = in_triage(client, repo=repo, task=f"Land or close Dependabot {repo}#9: make CI green or close it")
    with store.transaction(conn):
        found = store.get_item(conn, item) or {}
        store.update_item(conn, item, {"extra": {**found["extra"], "author": "dependabot[bot]"}}, "desk")
        assert triage.auto_pass(conn) == [item]
        assert triage.auto_pass(conn) == []
    done = store.get_item(conn, item) or {}
    assert (done["state"], done["size"], done["extra"]["triage"]["review"]) == (state, size, "gatehouse+ai")


# The catalogue


def test_the_envelopes_are_the_references_medians(client: TestClient, keys: Keys) -> None:
    found = client.get("/v1/catalogue", headers=keys[JOSUI]).json()
    by = {e["size"]: e for e in found["envelopes"]}
    assert list(by) == ["XS", "S", "M", "L"] and all(e["references"] for e in by.values())
    assert by["M"]["hours"] == pytest.approx(1.52) and by["M"]["usd"] is None and by["M"]["actuals"] == 0
    assert found["escaped"] == []


def closed_sized(conn: sqlite3.Connection, client: TestClient, hours: float, **fields: Any) -> str:
    """A sized item a seat took `hours` before its review, then done."""
    item = in_triage(client, task=TASK, size=5, **{"pr": f"{REPO}#1", **fields})
    start = datetime.now(UTC) - timedelta(hours=hours + 1)
    with store.transaction(conn):
        store.update_item(conn, item, {"state": "queued"}, JOSUI)
        store.update_item(conn, item, {"state": "assigned", "at": _stamp(start)}, JOSUI)
        store.update_item(
            conn, item, {"state": "review", "at": _stamp(start + timedelta(hours=hours))}, JOSUI
        )
        store.update_item(conn, item, {"state": "done"}, JOSUI)
    return item


def _stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_a_fix_counts_against_the_item_it_fixes(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    shipped = closed_sized(conn, client, 1.0)
    fix = in_triage(client, pr=f"{REPO}#2")
    assert (
        triaged(client, keys, fix, size=5, task=TASK, fixes=shipped, approve=True).json()["fixes"] == shipped
    )
    with store.transaction(conn):
        store.update_item(
            conn, fix, {"state": "assigned", "at": _stamp(datetime.now(UTC) - timedelta(hours=3))}, JOSUI
        )
        store.update_item(
            conn, fix, {"state": "review", "at": _stamp(datetime.now(UTC) - timedelta(hours=1))}, JOSUI
        )
        store.update_item(conn, fix, {"state": "done"}, JOSUI)
    found = client.get("/v1/catalogue", headers=keys[JOSUI]).json()
    m = next(e for e in found["envelopes"] if e["size"] == "M")
    assert m["actuals"] == len((shipped, fix))
    assert {(e["by"], e["key"]) for e in found["escaped"]} >= {
        ("size", "M"),
        ("repo", REPO),
        ("reviewed", "triage"),
    }


def test_fixes_names_only_a_closed_item(client: TestClient, keys: Keys) -> None:
    open_one = in_triage(client)
    fix = in_triage(client)
    refused = triaged(client, keys, fix, size=1, task=TASK, fixes=open_one)
    assert refused.status_code == UNPROCESSABLE_ENTITY and "only shipped" in refused.json()["detail"]
    assert triaged(client, keys, fix, size=1, task=TASK, fixes="a999999").status_code == UNPROCESSABLE_ENTITY


def test_a_fix_clears_the_reopened_shipped_flag_and_rides_in_the_brief(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    shipped = closed_sized(conn, client, 1.0, subject_key=f"{REPO}#7")
    with store.transaction(conn):
        found = store.get_item(conn, shipped) or {}
        extra = {**found["extra"], "reopened_shipped": {"at": "x", "release": f"{REPO} 1.2.3"}}
        store.update_item(conn, shipped, {"extra": extra, "learned": "the sweep window is inclusive"}, JOSUI)
        subjects.record(conn, _open_issue(7), "webhook")
    assert ("reopened-shipped", shipped) in primes(client, keys)
    assert ("reopened-shipped", shipped) not in needs(client, keys)
    fix = in_triage(client)
    fixed = triaged(client, keys, fix, size=2, task=TASK, fixes=shipped).json()
    assert ("reopened-shipped", shipped) not in primes(client, keys)
    shown = dispatch.brief(fixed, store.get_item(conn, shipped))
    assert f"Fixes: {shipped}" in shown and "the sweep window is inclusive" in shown


def _open_issue(number: int) -> IntakeItem:
    return IntakeItem(
        subject_key=f"{REPO}#{number}",
        title="t",
        ref=f"https://github.com/{REPO}/issues/{number}",
        source="github",
        repo=REPO,
        kind=Kind.OUTCOME,
        closed=False,
        updated_at="2099-01-01T00:00:00Z",
    )


# The stop rule


def held_for(conn: sqlite3.Connection, client: TestClient, hours: float, size: int = 1, **seat: Any) -> str:
    """An item of `size` (an XS) a seat has held for `hours`; `seat` as the seat row has it (turn)."""
    up_seat(conn, MINE, lane="exedore-max", **seat)
    item = in_triage(client, task=TASK, size=size, state="queued")
    with store.transaction(conn):
        epoch = (store.get_seat(conn, MINE) or {})["epoch"]
        when = _stamp(datetime.now(UTC) - timedelta(hours=hours))
        store.update_item(conn, item, {"seat": MINE, "state": "assigned", "epoch": epoch, "at": when}, JOSUI)
        store.update_item(conn, item, {"state": "working", "at": when}, JOSUI)
    return item


def test_past_the_envelope_is_flagged_for_prime(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = held_for(conn, client, 0.75)
    with store.transaction(conn):
        assert triage.stop_rule(conn) == {**NOTHING, "over": [item]}
        assert triage.stop_rule(conn) == NOTHING, "flagged once per hold"
    assert primes(client, keys) == [("over-envelope", item)]
    assert needs(client, keys) == []
    assert (store.get_item(conn, item) or {})["state"] == "working"


def test_past_twice_the_envelope_stays_with_its_seat_and_wakes_prime(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: Path
) -> None:
    item = held_for(conn, client, 2.0, turn="idle")
    done = reconcile.triage_pass(str(db))
    assert done == {"triaged": 0, "over": 0, "woken": 1, "grace": 0, "stopped": 0, "held": 0}
    found = store.get_item(conn, item) or {}
    assert (found["state"], found["seat"], found["extra"]["stop"]["woken"]) == ("working", MINE, True)
    assert found["extra"]["stop"]["level"] == triage.STOPPED and "triage" not in found["extra"]
    assert (store.get_seat(conn, MINE) or {})["lease_until"] is not None, "its session goes on"
    assert primes(client, keys) == [("over-envelope", item)] and needs(client, keys) == []
    with store.transaction(conn):
        assert triage.stop_rule(conn) == NOTHING, "woken once per hold"


@pytest.mark.parametrize("merged_first", [True, False])
def test_a_landed_item_sent_back_stays_held_for_scott(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, db: Path, merged_first: bool
) -> None:
    item = held_for(conn, client, 3.1 * envelope(conn, 13), size=13)
    pr = IntakeItem(f"{REPO}#998", "t", "u", "github", REPO, Kind.STORY, merged=True, head="ab" * 20)
    with store.transaction(conn):
        store.update_item(conn, item, {"pr": pr.subject_key}, JOSUI)
        subjects.record(conn, pr, "webhook")
        if merged_first:  # it landed while its seat held it, then ran on past its stop mark
            subjects.settle(conn)
    assert reconcile.triage_pass(str(db))["stopped"] == 1
    with store.transaction(conn):
        subjects.settle(conn)
    found = store.get_item(conn, item) or {}
    assert (found["state"], found["seat"], found["verified_by"]) == ("triage", None, None)
    assert found["landed_at"] and found["extra"]["triage"]["awaiting"] == "held"
    assert needs(client, keys) == [("triage-held", item)]


def envelope(conn: sqlite3.Connection, size: int = 1) -> float:
    """The hours the stop rule measures an item of `size` against."""
    hours, _ = triage._envelope(size, catalogue.envelopes(conn), catalogue.rate(conn))
    assert hours is not None
    return max(hours, triage.ENVELOPE_FLOOR)


def graced(conn: sqlite3.Connection, client: TestClient) -> str:
    """An XL past three times its envelope, its seat mid-turn: in its grace turn."""
    item = held_for(conn, client, 3.1 * envelope(conn, 13), size=13, turn="active")
    with store.transaction(conn):
        assert triage.stop_rule(conn) == {**NOTHING, "grace": [item]}
    return item


def test_a_seat_mid_turn_finishes_it_before_its_item_goes_back(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = graced(conn, client)
    with store.transaction(conn):
        store.write_seat(conn, MINE, {"epoch": 1, "session_id": "s1"})
        store.update_item(conn, item, {"epoch": 1}, JOSUI)
        assert triage.stop_rule(conn) == NOTHING, "graced once per hold"
    seat = {**keys[MINE], "X-Ashigaru-Session": "s1"}
    found = store.get_item(conn, item) or {}
    assert (found["state"], found["seat"], found["extra"]["stop"]["grace"]) == ("working", MINE, True)
    assert primes(client, keys) == [("over-envelope", item)]
    pushed = client.post(f"/v1/items/{item}/pushes", headers=seat, json={"sha": "ab" * 20, "result": "pass"})
    assert pushed.status_code == CREATED, pushed.text
    said = client.post(f"/v1/items/{item}/report", headers=seat, json={"verb": "WORKING", "text": "pushed"})
    assert said.status_code == OK, said.text
    assert client.patch(f"/v1/seats/{MINE}", headers=seat, json={"turn": "idle"}).status_code == OK
    found = store.get_item(conn, item) or {}
    assert (found["state"], found["seat"], found["extra"]["triage"]["awaiting"]) == ("triage", None, "held")
    assert "grace" not in found["extra"]["stop"]
    assert (store.get_seat(conn, MINE) or {})["lease_until"] is None, "its session ended with its turn"
    late = client.post(f"/v1/items/{item}/pushes", headers=seat, json={"sha": "cd" * 20, "result": "pass"})
    assert (late.status_code, late.json()["code"]) == (CONFLICT, "stale-session")
    assert needs(client, keys) == [("triage-held", item)]


def test_a_grace_turn_no_hook_ended_goes_back_on_the_next_pass(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    item = graced(conn, client)
    with store.transaction(conn):
        conn.execute("UPDATE seats SET turn = 'idle' WHERE name = ?", (MINE,))  # reconcile's END_TURNS
        assert triage.stop_rule(conn) == {**NOTHING, "stopped": [item]}
    found = store.get_item(conn, item) or {}
    assert (found["state"], found["seat"]) == ("triage", None)


def test_a_grace_turn_ends_after_its_ceiling_in_time(client: TestClient, conn: sqlite3.Connection) -> None:
    item = graced(conn, client)
    with store.transaction(conn):
        found = store.get_item(conn, item) or {}
        began = _stamp(datetime.now(UTC) - triage.GRACE - timedelta(minutes=1))
        extra = {**found["extra"], "stop": {**found["extra"]["stop"], "grace_at": began}}
        store.update_item(conn, item, {"extra": extra}, JOSUI)
        assert triage.stop_rule(conn) == {**NOTHING, "stopped": [item]}
    assert (store.get_seat(conn, MINE) or {})["turn"] == "active", "whatever the turn is doing"
    assert (store.get_item(conn, item) or {})["state"] == "triage"


def test_a_grace_turn_ends_after_its_ceiling_in_burn(
    client: TestClient, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(triage, "GRACE", timedelta(days=1))
    item = graced(conn, client)
    later = datetime.now(UTC) + timedelta(hours=0.45 * envelope(conn, 13))
    with store.transaction(conn):
        assert triage.stop_rule(conn, later) == {**NOTHING, "stopped": [item]}
    assert (store.get_item(conn, item) or {})["state"] == "triage"


def test_a_seat_found_past_the_burn_ceiling_gets_no_grace(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    item = held_for(conn, client, 3.6 * envelope(conn, 13), size=13, turn="active")
    with store.transaction(conn):
        assert triage.stop_rule(conn) == {**NOTHING, "stopped": [item]}


def test_an_xl_past_twice_its_envelope_is_flagged_for_scott_and_runs_on(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = held_for(conn, client, 2.5 * envelope(conn, 13), size=13, turn="active")
    with store.transaction(conn):
        assert triage.stop_rule(conn) == {**NOTHING, "held": [item]}
        assert triage.stop_rule(conn) == NOTHING, "flagged once per hold"
    found = store.get_item(conn, item) or {}
    assert (found["state"], found["seat"], found["extra"]["stop"]["checkpoint"]) == ("working", MINE, True)
    assert (store.get_seat(conn, MINE) or {})["lease_until"] is not None, "its session goes on"
    assert ("checkpoint", item) in needs(client, keys)
    with store.transaction(conn):
        store.update_item(conn, item, {"size": 40}, JOSUI)  # Scott approves a new envelope
        assert triage.stop_rule(conn) == NOTHING
    assert "stop" not in (store.get_item(conn, item) or {})["extra"]
    assert ("checkpoint", item) not in needs(client, keys)


@pytest.mark.parametrize(("turn", "kind"), [("idle", "stopped"), ("active", "grace")])
def test_an_xl_past_three_times_its_envelope_goes_back_like_any_other(
    client: TestClient, conn: sqlite3.Connection, turn: str, kind: str
) -> None:
    item = held_for(conn, client, 3.1 * envelope(conn, 13), size=13, turn=turn)
    with store.transaction(conn):
        assert triage.stop_rule(conn) == {**NOTHING, kind: [item]}
    found = store.get_item(conn, item) or {}
    assert found["extra"]["stop"]["level"] == triage.XL_STOPPED
    assert found["state"] == ("triage" if kind == "stopped" else "working")


def test_an_xl_past_its_envelope_is_prime_s_and_one_resized_below_xl_wakes_prime(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = held_for(conn, client, 1.5 * envelope(conn, 13), size=13)
    with store.transaction(conn):
        assert triage.stop_rule(conn) == {**NOTHING, "over": [item]}
    assert ("over-envelope", item) in primes(client, keys)
    assert ("checkpoint", item) not in needs(client, keys)
    with store.transaction(conn):
        store.update_item(conn, item, {"size": 1}, JOSUI)  # past twice an XS envelope, and not an XL
        assert triage.stop_rule(conn) == {**NOTHING, "woken": [item]}
    assert (store.get_item(conn, item) or {})["state"] == "working"


def test_an_xl_checkpoint_resized_below_xl_wakes_prime(client: TestClient, conn: sqlite3.Connection) -> None:
    item = held_for(conn, client, 2.5 * envelope(conn, 13), size=13)
    with store.transaction(conn):
        assert triage.stop_rule(conn)["held"] == [item]
        store.update_item(conn, item, {"size": 8}, JOSUI)
        assert triage.stop_rule(conn)["woken"] == [item], "past twice an L, and no longer a checkpoint"


# Burn, and the push rows a seat reads back


def test_burn_is_the_points_a_seats_hours_come_to(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = held_for(conn, client, 1.0)
    per_hour, per_usd = catalogue.rate(conn)
    assert per_hour is not None and per_usd is None, "no item has a cost yet"
    burned = client.get(f"/v1/items/{item}", headers=keys[JOSUI]).json()["burn"]
    assert burned == pytest.approx(1.0 / per_hour, abs=0.2)
    listed = client.get("/v1/items", params={"state": "working"}, headers=keys[JOSUI]).json()
    assert [row["burn"] for row in listed] == [burned]
    waiting = in_triage(client)
    assert client.get(f"/v1/items/{waiting}", headers=keys[JOSUI]).json()["burn"] is None


def test_burn_counts_only_the_hours_a_seat_held_it(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = held_for(conn, client, 4.0)
    per_hour, _ = catalogue.rate(conn)
    assert per_hour is not None

    def burn() -> float:
        return float(client.get(f"/v1/items/{item}", headers=keys[JOSUI]).json()["burn"])

    def moved(state: str, hours_ago: float) -> None:
        with store.transaction(conn):
            when = _stamp(datetime.now(UTC) - timedelta(hours=hours_ago))
            store.update_item(conn, item, {"state": state, "at": when}, JOSUI)

    moved("review", 3.0)
    assert burn() == pytest.approx(1.0 / per_hour, abs=0.2), "three hours waiting on Prime are not the seat's"
    moved("working", 2.0)
    moved("review", 1.5)
    assert burn() == pytest.approx(1.5 / per_hour, abs=0.2), "the fix-up after review is the seat's"
    moved("working", 1.0)
    assert burn() == pytest.approx(2.5 / per_hour, abs=0.2), "back in the seat's hands, it runs to now"


def test_a_block_on_scott_stops_the_clock_and_any_other_does_not(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = held_for(conn, client, 6.0)
    per_hour, _ = catalogue.rate(conn)
    assert per_hour is not None

    def moved(hours_ago: float, **patch: Any) -> None:
        with store.transaction(conn):
            when = _stamp(datetime.now(UTC) - timedelta(hours=hours_ago))
            store.update_item(conn, item, {**patch, "at": when}, JOSUI)

    moved(5.0, state="blocked", blocked_on="scott")
    moved(4.0, blocked_on="prime")  # Prime takes the question back: the seat's clock runs again
    moved(3.0, state="working")
    moved(2.0, state="blocked", blocked_on="seat")
    moved(1.5, blocked_on="scott")
    burned = client.get(f"/v1/items/{item}", headers=keys[JOSUI]).json()["burn"]
    assert burned == pytest.approx(3.5 / per_hour, abs=0.2), "hours waiting on Scott are not the seat's"


def test_the_clock_stops_when_no_seat_holds_a_blocked_item(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    """Seat time is a seat's: a block on Prime that no seat holds, and a manual item handed to Scott,
    burn nothing (a2194)."""
    item = held_for(conn, client, 6.0)
    per_hour, _ = catalogue.rate(conn)
    assert per_hour is not None
    with store.transaction(conn):
        when = _stamp(datetime.now(UTC) - timedelta(hours=5))
        store.update_item(conn, item, {"state": "blocked", "blocked_on": "prime", "at": when}, JOSUI)
        when = _stamp(datetime.now(UTC) - timedelta(hours=4))
        store.update_item(conn, item, {"seat": None, "mode": "manual", "at": when}, JOSUI)
    burned = client.get(f"/v1/items/{item}", headers=keys[JOSUI]).json()["burn"]
    assert burned == pytest.approx(2.0 / per_hour, abs=0.2), "four hours with no seat are no seat's"


def test_a_seat_waiting_on_scott_is_not_stopped(client: TestClient, conn: sqlite3.Connection) -> None:
    item = held_for(conn, client, 10 * envelope(conn))
    with store.transaction(conn):
        asked = _stamp(datetime.now(UTC) - timedelta(hours=10 * envelope(conn) - 0.1))
        store.update_item(conn, item, {"state": "blocked", "blocked_on": "scott", "at": asked}, JOSUI)
        answered = _stamp(datetime.now(UTC) - timedelta(minutes=6))
        store.update_item(conn, item, {"state": "working", "at": answered}, JOSUI)
        assert triage.stop_rule(conn) == NOTHING, "ten envelopes held, most of it waiting on Scott"


SHA = "ab" * 20


def on_ci(conn: sqlite3.Connection, item: str, verdict: str, **since: float) -> None:
    """The item's PR head, with its one check `verdict` since `since` ago."""
    with store.transaction(conn):
        store.update_item(conn, item, {"pr": f"{REPO}#5"}, JOSUI)
        subjects.record(
            conn, IntakeItem(f"{REPO}#5", "t", "u", "github", REPO, Kind.STORY, head=SHA), "webhook"
        )
        check = {"repo": REPO, "sha": SHA, "key": "ci", "name": "ci", "verdict": verdict, "run": "1"}
        when = _stamp(datetime.now(UTC) - timedelta(**since))
        store.write_check(conn, {**check, "url": None, "source": "github", "updated_at": when})


def test_a_seat_waiting_on_ci_does_not_burn(client: TestClient, keys: Keys, conn: sqlite3.Connection) -> None:
    item = held_for(conn, client, 3.0 * envelope(conn), turn="idle")
    on_ci(conn, item, "pending", hours=2.5 * envelope(conn))
    with store.transaction(conn):
        assert triage.stop_rule(conn) == NOTHING, "two and a half envelopes of it were CI's"
    spells = (store.get_item(conn, item) or {})["extra"][catalogue.CI_WAIT]
    assert len(spells) == 1 and spells[0][1] is None
    per_hour, _ = catalogue.rate(conn)
    assert per_hour is not None
    burned = client.get(f"/v1/items/{item}", headers=keys[JOSUI]).json()["burn"]
    assert burned == pytest.approx(0.5 * envelope(conn) / per_hour, abs=0.2)
    on_ci(conn, item, "success", seconds=1)
    with store.transaction(conn):
        assert triage.stop_rule(conn) == NOTHING
    spells = (store.get_item(conn, item) or {})["extra"][catalogue.CI_WAIT]
    assert spells[0][1] is not None, "the spell ended when its check did"
    later = datetime.now(UTC) + timedelta(hours=0.6 * envelope(conn))
    with store.transaction(conn):
        assert triage.stop_rule(conn, later) == {**NOTHING, "over": [item]}, "the seat's own hours run on"


def test_a_ci_spell_before_its_seat_took_it_is_not_subtracted(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    item = held_for(conn, client, 1.5 * envelope(conn), turn="idle")
    with store.transaction(conn):
        found = store.get_item(conn, item) or {}
        long_ago = [_stamp(datetime.now(UTC) - timedelta(hours=h)) for h in (9, 8)]
        store.update_item(conn, item, {"extra": {**found["extra"], catalogue.CI_WAIT: [long_ago]}}, JOSUI)
        assert triage.stop_rule(conn) == {**NOTHING, "over": [item]}
    assert (store.get_item(conn, item) or {})["extra"][catalogue.CI_WAIT] == []


def test_an_item_whose_checks_are_running_does_not_go_back(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    item = held_for(conn, client, 3.6 * envelope(conn, 13), size=13, turn="idle")
    on_ci(conn, item, "pending", minutes=1)
    with store.transaction(conn):
        assert triage.stop_rule(conn) == {**NOTHING, "grace": [item]}, "CI's wait, not a stop"
        assert triage.stop_rule(conn) == NOTHING
    assert (store.get_item(conn, item) or {})["state"] == "working"
    on_ci(conn, item, "success", seconds=1)
    with store.transaction(conn):
        assert triage.stop_rule(conn) == {**NOTHING, "stopped": [item]}, "back once its checks end"
    assert (store.get_item(conn, item) or {})["state"] == "triage"


def test_halt_leaves_an_item_whose_checks_are_running_with_its_seat(
    client: TestClient, conn: sqlite3.Connection
) -> None:
    item = held_for(conn, client, 1.0, turn="idle")
    with store.transaction(conn):
        found = store.get_item(conn, item) or {}
        stop = {"stop": {"reason": "past three times its envelope", "level": 300}}
        store.update_item(conn, item, {"extra": {**found["extra"], **stop}}, "desk", "stop")
    on_ci(conn, item, "pending", minutes=1)
    session = (store.get_seat(conn, MINE) or {})["session_id"]
    with store.transaction(conn):
        assert not dispatch.halt(conn, item, "desk"), "its checks are running"
    held = store.get_item(conn, item) or {}
    assert (held["state"], held["seat"]) == ("working", MINE)
    assert (store.get_seat(conn, MINE) or {})["session_id"] == session, "the session is not ended"
    on_ci(conn, item, "success", seconds=1)
    with store.transaction(conn):
        assert dispatch.halt(conn, item, "desk"), "it halts once they end"
    halted = store.get_item(conn, item) or {}
    assert (halted["state"], halted["seat"]) == ("triage", None)


def priced(conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, usd: float = 10.0) -> None:
    """Every size's envelope costs `usd`, as if enough actuals had a cost."""
    found = catalogue.envelopes(conn)
    priced = {size: bound.model_copy(update={"usd": usd}) for size, bound in found.items()}
    monkeypatch.setattr(catalogue, "envelopes", lambda _conn: priced)


def spent(conn: sqlite3.Connection, item: str, usd: float) -> None:
    with store.transaction(conn):
        store.update_item(conn, item, {"cost_usd": usd}, JOSUI)


def pulled(conn: sqlite3.Connection, item: str) -> None:
    """The stop rule sends the item back to triage, held for Scott, as an older Desk did an M or L."""
    with store.transaction(conn):
        found = store.get_item(conn, item) or {}
        why = {"awaiting": "held", "reason": "past 200% of its envelope"}
        extra = {**found["extra"], "triage": {**found["extra"].get("triage", {}), **why}}
        store.update_item(conn, item, {"state": "triage", "seat": None, "extra": extra}, "desk", "stop")


def retaken(conn: sqlite3.Connection, item: str) -> None:
    with store.transaction(conn):
        epoch = (store.get_seat(conn, MINE) or {})["epoch"]
        store.update_item(conn, item, {"seat": MINE, "state": "assigned", "epoch": epoch}, JOSUI)
        store.update_item(conn, item, {"state": "working"}, JOSUI)


def test_a_reapproval_past_the_stop_grants_a_fresh_envelope(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    priced(conn, monkeypatch)
    item = held_for(conn, client, 0.1, size=5)
    spent(conn, item, 27.5)
    with store.transaction(conn):
        assert triage.stop_rule(conn) == {**NOTHING, "woken": [item]}, "275% of an M"
    pulled(conn, item)
    approved = triaged(client, keys, item, size=5, task=TASK, approve=True)
    assert approved.status_code == OK, approved.text
    fresh = approved.json()["extra"][triage.REAPPROVED]
    assert (fresh["usd"], fresh["burn"], fresh["by"]) == (27.5, 2.75, JOSUI)
    retaken(conn, item)
    with store.transaction(conn):
        assert triage.stop_rule(conn) == NOTHING, "not past its mark again at once"
    assert "stop" not in (store.get_item(conn, item) or {})["extra"]
    assert primes(client, keys) == []
    spent(conn, item, 27.5 + 19.0)
    with store.transaction(conn):
        assert triage.stop_rule(conn) == {**NOTHING, "over": [item]}, "190% of the fresh one"
    spent(conn, item, 27.5 + 20.5)
    with store.transaction(conn):
        assert triage.stop_rule(conn) == {**NOTHING, "woken": [item]}, "a further 200% spent"
    found = store.get_item(conn, item) or {}
    assert (found["state"], found["extra"]["stop"]["usd"]) == ("working", pytest.approx(20.5))


def test_scott_s_yes_from_his_phone_grants_an_l_a_fresh_envelope(
    client: TestClient, keys: Keys, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    priced(conn, monkeypatch)
    item = held_for(conn, client, 0.1, size=8)
    spent(conn, item, 27.5)
    with store.transaction(conn):
        assert triage.stop_rule(conn) == {**NOTHING, "woken": [item]}
    pulled(conn, item)
    asked = triaged(client, keys, item, size=8, task=TASK).json()["extra"]
    assert asked["triage"]["awaiting"] == "approval" and triage.REAPPROVED not in asked, "not until he says"
    said = triaged(client, keys, item, reply="yes")
    assert said.status_code == OK, said.text
    assert said.json()["extra"][triage.REAPPROVED]["by"] == triage.SCOTT
    retaken(conn, item)
    with store.transaction(conn):
        assert triage.stop_rule(conn) == NOTHING
    spent(conn, item, 27.5 + 20.5)
    with store.transaction(conn):
        assert triage.stop_rule(conn) == {**NOTHING, "woken": [item]}


def test_the_catalogue_counts_only_work_that_reached_review_through_a_pr(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    closed_sized(conn, client, 9.0)
    closed_sized(conn, client, 0.1, pr=None)
    found = client.get("/v1/catalogue", headers=keys[JOSUI]).json()
    assert {e["size"]: e["actuals"] for e in found["envelopes"]}["M"] == 1


def test_burn_ignores_what_happened_before_the_seat_took_it(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    up_seat(conn, MINE, lane="exedore-max")
    item = in_triage(client, task=TASK, size=1, state="queued")
    earlier = _stamp(datetime.now(UTC) - timedelta(hours=5))
    with store.transaction(conn):
        epoch = (store.get_seat(conn, MINE) or {})["epoch"]
        store.update_item(conn, item, {"state": "working", "at": earlier}, JOSUI)
        store.update_item(conn, item, {"state": "review", "at": earlier}, JOSUI)
        when = _stamp(datetime.now(UTC) - timedelta(hours=1))
        store.update_item(conn, item, {"seat": MINE, "state": "assigned", "epoch": epoch, "at": when}, JOSUI)
    per_hour, _ = catalogue.rate(conn)
    assert per_hour is not None
    burned = client.get(f"/v1/items/{item}", headers=keys[JOSUI]).json()["burn"]
    assert burned == pytest.approx(1.0 / per_hour, abs=0.2), "only since this seat took it"


def test_a_seat_reads_its_own_push_rows_and_an_admin_every_seats(
    client: TestClient, keys: Keys, conn: sqlite3.Connection
) -> None:
    item = in_triage(client)
    for seat, sha in ((MINE, "a" * 40), ("Exedore 2 - Max", "b" * 40)):
        conn.execute(
            "INSERT INTO push_evidence (item_id, seat, epoch, sha, result, at)"
            " VALUES (?, ?, 1, ?, 'pass', 'x')",
            (item, seat, sha),
        )
    conn.commit()
    mine = client.get(f"/v1/items/{item}/pushes", headers=keys[MINE]).json()
    assert [(row["seat"], row["sha"]) for row in mine] == [(MINE, "a" * 40)]
    every = client.get(f"/v1/items/{item}/pushes", headers=keys[JOSUI]).json()
    assert [row["seat"] for row in every] == [MINE, "Exedore 2 - Max"]
    assert client.get("/v1/items/a999999/pushes", headers=keys[JOSUI]).status_code == NOT_FOUND
