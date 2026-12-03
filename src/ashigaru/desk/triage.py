"""Triage: the one door from intake to the queue, the catalogue it sizes against, and the stop rule.

Every new item is born in `triage` (intake, a split, a sweep's dependency PR). It leaves only through a
verdict (`ruling`), Prime's through `ashigaru triage`, or the Desk's own for the obvious case
(`auto_pass`):

1. A duplicate closes `wontdo`, naming the item it duplicates.
2. Its task is written in the Desk's words: intake's placeholder ("Triage <key> (from <forge>; read it
   at the ref)") never reaches a seat, since a source's own text is not a brief.
3. Its size is points on Cohn's scale (XS=1, S=2-3, M=5, L=8, XL=13+), with a floor of M under
   anything that touches releases, CI, seat images, the Desk or a production host: by what Prime says
   it touches, or by its repo (FLOOR_REPOS). XL is refused (409 `too-big`): split it.
4. A hold (the security verdict) keeps it in triage for Scott, manual. An M is Prime's to approve: its
   verdict queues it, while the Desk's own (`auto_pass`) waits for Prime's. An L waits for Scott (his
   review is the second estimate): the verdict carries the text Prime sends his phone (`phone_ask`),
   and his one-word answer, relayed as `reply`, queues it or closes it (`_replied`). XS and S go
   straight to the queue.
5. Triage prescribes the review tier: Gatehouse below M, Gatehouse and sdlc's ai job from M, and for a
   dependency bot's PR, whatever its size.

What sizes mean is the catalogue (catalogue.py). The stop rule (`stop_rule`) reads its envelopes on
every reconcile:
an auto item a seat holds past 100% of its size's envelope, in the hours its seat held it (never while it
waits on Scott's answer, on Prime's review, or on its PR's checks: catalogue.held_hours), is flagged for
Prime (`over-envelope`); past 200% it stays with its seat and wakes Prime, who decides whether it runs
on, is resized or comes back (`woken`). An XL has no envelope of its own: its points at the catalogue's
rate are its envelope. Past 200% it is flagged for Scott (`checkpoint`) and keeps running; past 300% it
goes back to triage, held for Scott, so it cannot burn again, and its seat's session ends, unless Scott
approved a new envelope (a larger size) first. A seat mid-turn finishes that turn first (`grace`), so it
can push its branch and report where the work is: the item goes back when the turn ends (dispatch.halt,
from the Stop hook, or the next pass that finds the seat idle), and at the latest GRACE after the grace
began or GRACE_BURN points past its mark, whatever the turn is doing. Nothing goes back while its PR
head has checks running (health.checking): the wait is CI's, and the stop rule records it
(catalogue.CI_WAIT) so the seat's clock does not run through it.
"""

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from . import catalogue, dispatch, health, store, waits
from .model import (
    BOTS,
    CLOSED,
    CIStatus,
    Envelope,
    Lane,
    Mode,
    ReviewTier,
    State,
    Touch,
    TriageRequest,
    Turn,
    Verdict,
    size_label,
)

ACTOR = "desk"
SCALE = (1, 2, 3, 5, 8)
"""The points an item may be queued at: XS, S, S, M, L."""
FLOOR = 5
"""M: the least an item that touches releases, CI, seat images, the Desk or a host may be."""
APPROVAL = 5
"""From M, a verdict approves the plan before the item is queued: Prime's own approves an M."""
PHONE = waits.PHONE
"""From L, Scott approves it, asked on his phone and answering yes or no."""
SCOTT = catalogue.SCOTT
REPLIES = {"yes": True, "y": True, "no": False, "n": False}
"""Scott's one-word answers to the phone ask, and whether each approves."""
TOO_BIG = 13
"""XL: never queued, only split."""
FLOOR_REPOS = {
    "crunchtools/ashigaru": Touch.DESK,
    "crunchtools/sdlc": Touch.CI,
    "crunchtools/gha-runner": Touch.CI,
    "crunchtools/claude": Touch.IMAGE,
    "crunchtools/claude-supervisor": Touch.IMAGE,
    "crunchtools/rhel10-bootc-server": Touch.HOST,
}
"""Repos whose every change touches the machinery itself, and what it touches."""
FLAGGED, STOPPED = 100, 200
"""The stop rule's two marks, in percent of the envelope: flag the item; wake Prime (for an XL, its
checkpoint for Scott)."""
XL_STOPPED = STOPPED + FLAGGED
"""Where an XL goes back to triage: one more envelope past its checkpoint. Nothing else goes back."""
GRACE = timedelta(minutes=30)
"""The longest a seat past its stop mark may go on with the turn it is in."""
GRACE_BURN = 50
"""Percent of its envelope past its stop mark at which a grace turn ends, however long it has run."""
ENVELOPE_FLOOR = 0.5
"""Hours: no envelope is shorter, since a seat's start and one CI run take that much on their own."""
REAPPROVED = "reapproved"
"""Where a ruling that queues an item the stop rule marked records what it had spent (`usd`) and how
much of its envelope it had burned (`burn`): a fresh envelope from there. Its seat's hours restart
with the next hold anyway (catalogue.held_hours), but its cost is the item's whole life's, so the
stop rule measures cost from that spend, or the re-approved item would be past its mark at once."""
PLACEHOLDER = "read it at the ref)"
"""How intake's task ends (intake.task_for): a stand-in until triage writes the real one."""


class Unfit(ValueError):
    """A verdict the Desk cannot apply as asked (422): no task, a size off the scale, no lane."""


# The verdict


def _target(conn: sqlite3.Connection, item_id: str, other: str | None, what: str) -> dict[str, Any] | None:
    if other is None:
        return None
    if other == item_id:
        raise Unfit(f"{item_id} cannot be its own {what}")
    found = store.get_item(conn, other)
    if found is None:
        raise Unfit(f"no item {other} to be its {what}")
    return found


def floor_of(repo: str | None, touches: list[Touch]) -> Touch | None:
    """What floors the item at M, if anything: what Prime says it touches, else its repo."""
    return touches[0] if touches else FLOOR_REPOS.get(repo or "")


def _size(item: dict[str, Any], asked: TriageRequest) -> tuple[int, Touch | None]:
    """The points the item is queued at, and what floored them at M, if anything. store.Conflict for an
    XL (`too-big`); Unfit for no size, or one off the scale."""
    points = asked.size if asked.size is not None else item["size"]
    if points is None:
        raise Unfit(f"{item['id']} needs a size in points (XS=1, S=2-3, M=5, L=8, XL=13+)")
    if points >= TOO_BIG:
        raise store.Conflict(f"{item['id']} is XL ({points} points): split it", "too-big")
    if points not in SCALE:
        raise Unfit(f"{points} is not on the scale: 1, 2, 3, 5 or 8")
    floored = floor_of(item["repo"], list(asked.touches or ()))
    return (max(points, FLOOR) if floored else points), floored


def phone_ask(item: dict[str, Any], asked: TriageRequest, size: int) -> str:
    """The text Prime sends Scott's phone for an L: what it is in plain words, and how to answer."""
    said = asked.summary or item.get("summary") or asked.task or item["task"]
    where = f" in {item['repo']}" if item["repo"] else ""
    return (
        f"Approve a large job ({size_label(size)}, {size} points){where}? {said} Reply yes or no."
        f" ({item['id']})"
    )


def _routed(
    item: dict[str, Any], asked: TriageRequest, size: int, who: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Where the verdict sends the item: held for Scott, waiting for an approval, or queued; the
    fields that says and what the verdict record adds. An L waits for Scott, with the text that asks
    him (`phone`); an M waits only on a verdict that is not Prime's."""
    lane = asked.lane or item["lane"]
    if asked.hold:
        return {"mode": Mode.MANUAL}, {"awaiting": "held", "reason": asked.hold}
    if size >= APPROVAL and not asked.approve and (size >= PHONE or who != dispatch.PRIME_SEAT):
        phone = {"phone": phone_ask(item, asked, size)} if size >= PHONE else {}
        return {}, {"awaiting": "approval", **phone}
    if lane is None:
        raise Unfit(f"{item['id']} has no lane to be queued in: name one")
    approved = {"approved_by": who} if asked.approve or size >= APPROVAL else {}
    return {"state": State.QUEUED, "mode": Mode.AUTO}, approved


def _replied(
    conn: sqlite3.Connection, item: dict[str, Any], asked: TriageRequest, who: str
) -> dict[str, Any]:
    """Scott's answer to the phone ask, relayed by `who`: yes queues the item approved by him, no closes
    it wontdo. store.Conflict for an item not waiting on an approval (`not-awaiting`); Unfit for any
    other word."""
    if item["extra"].get("triage", {}).get("awaiting") != "approval":
        raise store.Conflict(f"{item['id']} is not waiting for an approval", "not-awaiting")
    word = asked.reply.strip().strip(".!").lower() if asked.reply else ""
    if word not in REPLIES:
        raise Unfit(f"{asked.reply!r} is not an answer: reply yes or no")
    relayed = {"reply": word, "relayed_by": who}
    if REPLIES[word]:
        fields = ruling(conn, item, asked.model_copy(update={"reply": None, "approve": True}), SCOTT)
        fields["extra"]["triage"] |= relayed
        return fields
    record = {**item["extra"]["triage"], "awaiting": None, "rejected_by": SCOTT, **relayed}
    extra = {**item["extra"], "triage": {key: value for key, value in record.items() if value is not None}}
    return {"state": State.WONTDO, "result": f"{SCOTT} said no", "seat": None, "extra": extra}


def _premises(conn: sqlite3.Connection, item: dict[str, Any], asked: TriageRequest) -> dict[str, Any]:
    """The task and the shipped item it fixes, checked: Unfit for intake's task left in place, or a
    fix of something not an item or not closed."""
    fixed = _target(conn, item["id"], asked.fixes, "fix")
    if fixed is not None and fixed["state"] not in CLOSED:
        raise Unfit(f"{fixed['id']} is {fixed['state']}: an item fixes only shipped, closed work")
    task = asked.task or item["task"]
    if task.endswith(PLACEHOLDER):
        raise Unfit(f"{item['id']} still has intake's task: write its own, in the Desk's words")
    return {"task": task, **({"fixes": fixed["id"]} if fixed is not None else {})}


def _review(item: dict[str, Any], asked: TriageRequest, size: int) -> ReviewTier:
    """The review tier: as asked, else Gatehouse and the ai job from M or for a dependency bot's PR."""
    if asked.review:
        return asked.review
    big = size >= APPROVAL or item["extra"].get("author") in BOTS
    return ReviewTier.GATEHOUSE_AI if big else ReviewTier.GATEHOUSE


def ruling(conn: sqlite3.Connection, item: dict[str, Any], asked: TriageRequest, who: str) -> dict[str, Any]:
    """The patch Prime's verdict makes to an item in triage; the caller holds the transaction and writes
    it. store.Conflict for an item not in triage (`not-triage`) or an XL (`too-big`); Unfit for what
    the request lacks."""
    if item["state"] != State.TRIAGE:
        raise store.Conflict(f"{item['id']} is {item['state']}, not in triage", "not-triage")
    if asked.reply is not None:
        return _replied(conn, item, asked, who)
    duplicate = _target(conn, item["id"], asked.duplicate_of, "duplicate")
    if duplicate is not None:
        return {"state": State.WONTDO, "result": f"duplicate of {duplicate['id']}", "seat": None}
    premises = _premises(conn, item, asked)
    size, floored = _size(item, asked)
    routed, said = _routed(item, asked, size, who)
    record = {"asked": asked.size or item["size"], "size": size, "floor": floored}
    record |= {"review": _review(item, asked, size), "by": who, "at": store.now(), **said}
    done_when = {"done_when": asked.done_when} if asked.done_when else {}
    summary = {"summary": asked.summary} if asked.summary else {}
    lane = asked.lane or item["lane"]
    extra = {**item["extra"], "triage": record}
    if routed.get("state") == State.QUEUED and item["extra"].get("stop"):
        extra[REAPPROVED] = {**_spent(conn, item), "at": record["at"], "by": who}
    return {**premises, "size": size, "lane": lane, **done_when, **summary, **routed, "extra": extra}


# The automatic pass

UNTRIAGED_BOTS = """
    SELECT * FROM items
    WHERE state = 'triage' AND kind = 'story' AND json_extract(extra, '$.triage') IS NULL
      AND json_extract(extra, '$.author') IN (SELECT value FROM json_each(:bots))
    ORDER BY created_at, id
"""
"""A dependency bot's PR the sweep queued to land or close, not yet triaged: the obvious case."""


def auto_pass(conn: sqlite3.Connection) -> list[str]:
    """Triage the obvious cases on the Desk's own: a dependency bot's PR is XS, reviewed by Gatehouse and
    the ai job, in the lane the sweep gave it; in a floor repo it is M and waits for Prime's approval.
    The caller holds the transaction. Returns the items it triaged."""
    done = []
    for row in conn.execute(UNTRIAGED_BOTS, {"bots": json.dumps(sorted(BOTS))}).fetchall():
        item = store.get_item(conn, row["id"])
        if item is None or item["lane"] is None:
            continue
        asked = TriageRequest.model_validate(
            {"size": 1, "lane": Lane(item["lane"]), "review": ReviewTier.GATEHOUSE_AI}
        )
        store.update_item(conn, item["id"], ruling(conn, item, asked, ACTOR), ACTOR, source="triage")
        done.append(item["id"])
    return done


# The stop rule

HELD = """
    SELECT i.*, s.turn, (SELECT max(e.at) FROM events e
                 WHERE e.item_id = i.id AND json_extract(e.patch, '$.state') = 'assigned') AS started
    FROM items i LEFT JOIN seats s ON s.name = i.seat
    WHERE i.state IN ('assigned', 'working') AND i.mode = 'auto' AND i.seat IS NOT NULL
      AND i.size IS NOT NULL AND i.kind = 'story'
"""
"""Josui's sized work a seat holds, when its seat took it, and whether that seat is mid-turn."""


def _envelope(
    size: int, sizes: dict[str, Envelope], rates: tuple[float | None, float | None]
) -> tuple[float | None, float | None]:
    """The hours and cost a size may take: its bucket's, or for an XL, which has none, its points at
    the catalogue's rate per point."""
    bound = sizes.get(size_label(size))
    if bound is not None:
        return bound.hours, bound.usd
    per_hour, per_usd = rates
    return (size * per_hour if per_hour else None), (size * per_usd if per_usd else None)


def _burn(
    row: dict[str, Any],
    sizes: dict[str, Envelope],
    rates: tuple[float | None, float | None],
    hours: float | None,
) -> tuple[float, dict[str, Any]]:
    """How much of its envelope the item has burned, as a fraction, and what that is measured on:
    `hours`, the hours its seat held it (catalogue.held_hours), and its cost since a re-approval
    (REAPPROVED) gave it a fresh envelope."""
    hours_bound, usd_bound = _envelope(row["size"], sizes, rates)
    if hours_bound is None or not row["started"] or hours is None:
        return 0.0, {}
    limit = max(hours_bound, ENVELOPE_FLOOR)
    burned = hours / limit
    before = (json.loads(row["extra"]).get(REAPPROVED) or {}).get("usd") or 0.0
    usd = row["cost_usd"] - before if row["cost_usd"] is not None else None
    if usd_bound and usd:
        burned = max(burned, usd / usd_bound)
    return burned, {"hours": round(hours, 2), "envelope_hours": round(limit, 2), "usd": usd}


def _spent(conn: sqlite3.Connection, item: dict[str, Any]) -> dict[str, Any]:
    """What an item in triage has spent, and how much of its envelope the stop rule saw it burn, for
    REAPPROVED."""
    row = {**item, "extra": json.dumps(item["extra"]), "started": item["assigned_at"]}
    hours = catalogue.held_hours(conn, [row], datetime.now(UTC)).get(item["id"])
    burned, _ = _burn(row, catalogue.envelopes(conn), catalogue.rate(conn), hours)
    return {"usd": item["cost_usd"] or 0.0, "burn": round(burned, 2)}


def _level(burned: float, xl: bool) -> int | None:
    percent, stop = burned * 100, XL_STOPPED if xl else STOPPED
    return next((mark for mark in (stop, STOPPED, FLAGGED) if percent >= mark), None)


def _ci_wait(conn: sqlite3.Connection, row: dict[str, Any], extra: dict[str, Any], now: datetime) -> bool:
    """Record in `extra` (catalogue.CI_WAIT) a CI spell starting or ending on the item's PR head, from
    the checks' own times where it has them, and say whether one is running. Spells before its seat
    took it are dropped. The caller writes `extra` back."""
    found = health.head_result(conn, row)
    checks = found.checks if found is not None else []
    running = found is not None and bool(checks) and found.status == CIStatus.PENDING
    spells = [
        spell for spell in extra.get(catalogue.CI_WAIT) or [] if (spell[1] or "~") >= row["assigned_at"]
    ]
    is_open = bool(spells) and spells[-1][1] is None
    at = dispatch.stamp(now)
    if running and not is_open:
        began = min((check.updated_at for check in checks if check.verdict == Verdict.PENDING), default=at)
        spells.append([max(began, spells[-1][1] if spells else "", row["assigned_at"]), None])
    elif not running and is_open:
        ended = max((check.updated_at for check in checks), default=at)
        spells[-1][1] = min(max(ended, spells[-1][0]), at)
    if spells or catalogue.CI_WAIT in extra:
        extra[catalogue.CI_WAIT] = spells
    return running


def _overdue(marked: dict[str, Any], mid_turn: bool, burned: float, now: datetime) -> bool:
    """A grace turn is over: the seat is idle, or GRACE has run, or it burned GRACE_BURN more."""
    began = marked.get("grace_at")
    late = began is not None and now >= catalogue.parse(began) + GRACE
    return not mid_turn or late or burned * 100 >= marked["level"] + GRACE_BURN


def _checkpoint(size: int, level: int) -> bool:
    """An XL past twice its envelope: flagged for Scott, still running."""
    return level == STOPPED and size_label(size) == "XL"


def _record_ci(conn: sqlite3.Connection, rows: list[dict[str, Any]], now: datetime) -> set[str]:
    """Write back each row's CI spells (`_ci_wait`) where they changed, rows included, and return the
    items whose checks are running."""
    running = set()
    for row in rows:
        extra = json.loads(row["extra"])
        before = json.dumps(extra.get(catalogue.CI_WAIT))
        if _ci_wait(conn, row, extra, now):
            running.add(row["id"])
        if json.dumps(extra.get(catalogue.CI_WAIT)) != before:
            store.update_item(conn, row["id"], {"extra": extra}, ACTOR, "stop")
            row["extra"] = json.dumps(extra)
    return running


def _mark(row: dict[str, Any], level: int, graced: bool, now: datetime) -> tuple[dict[str, Any], str, str]:
    """The stop mark an item newly at `level` gets, its note, and which of stop_rule's lists it joins.
    `graced`: its seat is mid-turn and short of GRACE_BURN past the mark, so it may finish the turn."""
    label = size_label(row["size"])
    mark: dict[str, Any] = {"level": level}
    if level == FLAGGED:
        return mark, "past its envelope: report BLOCKED, or return it to triage", "over"
    if level == STOPPED and label != "XL":
        note = f"past {level}% of its {label} envelope: Prime decides whether it runs on"
        return {**mark, "woken": True}, note, "woken"
    if _checkpoint(row["size"], level):
        note = (
            "past 200% of its XL envelope: flagged for Scott; at 300% it goes back to triage unless"
            " he raises its size"
        )
        return {**mark, "checkpoint": True}, note, "held"
    mark["reason"] = f"past {level}% of its {label} envelope: back to triage, held for Scott"
    mark["grace"] = graced
    if not mark["grace"]:
        return mark, mark["reason"], "stopped"
    mark["grace_at"] = dispatch.stamp(now)
    note = (
        f"{mark['reason']} when this turn ends, within {GRACE.seconds // 60} minutes: push the branch"
        " and report where the work is"
    )
    return mark, note, "grace"


def stop_rule(conn: sqlite3.Connection, now: datetime | None = None) -> dict[str, list[str]]:
    """Flag each auto item a seat holds past its envelope (`over`), wake Prime for one past twice it
    (`woken`), and flag an XL past twice it for Scott, still running (`held`). Past three times an XL
    goes back to triage held for Scott, ending its seat's session (`stopped`): once the turn it is in
    ends (`grace`), or GRACE or GRACE_BURN later, whichever comes first, and never while its PR head
    has checks running. A mark whose item fell back under its envelope (Scott raised its size) is
    cleared. First it records each CI spell (`_ci_wait`), which the burn leaves out. The caller holds
    the transaction."""
    now = now or datetime.now(UTC)
    sizes, rates = catalogue.envelopes(conn), catalogue.rate(conn)
    done: dict[str, list[str]] = {"over": [], "woken": [], "grace": [], "stopped": [], "held": []}
    rows = [dict(found) for found in conn.execute(HELD).fetchall()]
    running = _record_ci(conn, rows, now)
    worked = catalogue.held_hours(conn, rows, now)
    for row in rows:
        burned, measured = _burn(row, sizes, rates, worked.get(row["id"]))
        label = size_label(row["size"])
        level, extra = _level(burned, label == "XL"), json.loads(row["extra"])
        marked = extra.get("stop") or {}
        if level is None:
            if marked:
                kept = {key: value for key, value in extra.items() if key != "stop"}
                store.update_item(conn, row["id"], {"extra": kept}, ACTOR, "stop")
            continue
        mid_turn = row["turn"] == Turn.ACTIVE
        checkpoint = _checkpoint(row["size"], level)
        unchanged = (marked.get("since"), marked.get("level")) == (row["started"], level)
        if unchanged and bool(marked.get("checkpoint")) == checkpoint:  # a resize across XL is news
            overdue = marked.get("grace") and _overdue(marked, mid_turn, burned, now)
            if overdue and dispatch.halt(conn, row["id"], ACTOR):
                done["stopped"].append(row["id"])
            continue
        graced = mid_turn and burned * 100 < level + GRACE_BURN
        mark, note, kind = _mark(row, level, graced, now)
        mark.update({"since": row["started"], **measured})
        store.update_item(conn, row["id"], {"extra": {**extra, "stop": mark}, "note": note}, ACTOR, "stop")
        if kind == "stopped" and row["id"] in running:
            kind = "grace"  # CI's wait: it goes back once the checks end, by the overdue path
            mark.update({"grace": True, "grace_at": dispatch.stamp(now)})
            store.update_item(conn, row["id"], {"extra": {**extra, "stop": mark}}, ACTOR, "stop")
        elif kind == "stopped":
            dispatch.halt(conn, row["id"], ACTOR)
        done[kind].append(row["id"])
    return done
