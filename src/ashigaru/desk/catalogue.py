"""The catalogue: what a size means, in hours and cost, and how much of its size an item has burned.

Josui's references (catalogue.toml) are past items he sized by hand on Cohn's scale, with the hours each
took from assigned to review. Every sized item done since through a PR joins them (one that reached
review with no PR, a question answered or a host checked, says nothing about what a change takes),
the hours and seat cost of the items that fixed it (`fixes`) added to its own, so a defect that
escaped counts against the work that shipped it. Read live, so it recalibrates as actuals accrue:

- an envelope per size: the median hours, and once USD_SAMPLES sized actuals have a cost, the median
  cost. Triage sizes against them, and the stop rule enforces them (triage.stop_rule);
- the rate per point: the median hours per point, and cost per point once USD_SAMPLES actuals have one.
  An item's burn is the points its hours and its cost come to at that rate, the larger of the two;
- the escaped defects: each item a later one fixed, counted by size, repo, seat and Scott's review.
"""

import json
import sqlite3
import statistics
import tomllib
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from typing import Any

from .model import Catalogue, Envelope, Escaped, Reference, size_label

SCOTT = "Scott"
"""Who approves an item at triage when Scott does (triage._replied); Prime's approval of an M is not his."""

BUCKETS = (("XS", (1,)), ("S", (2, 3)), ("M", (5,)), ("L", (8,)))
HELD = frozenset({"assigned", "working"})
"""The states a seat is still working an item in."""
USD_SAMPLES = 5
"""Sized actuals with a cost a size (or the rate) needs before it has a cost too."""
CI_WAIT = "ci_wait"
"""The item's `extra` key for the spells its PR head had checks running: [start, end or null] pairs,
which the stop rule records (triage.stop_rule) and its seat's clock does not run through."""


ACTUALS = """
    SELECT i.id, i.size, i.repo, i.fixes, i.pr, coalesce(i.cost_usd, 0) AS usd, i.extra,
        (SELECT max(e.at) FROM events e
         WHERE e.item_id = i.id AND json_extract(e.patch, '$.state') = 'assigned') AS assigned,
        (SELECT min(e.at) FROM events e
         WHERE e.item_id = i.id AND json_extract(e.patch, '$.state') = 'review') AS reviewed,
        (SELECT json_extract(e.patch, '$.seat') FROM events e
         WHERE e.item_id = i.id AND json_extract(e.patch, '$.seat') IS NOT NULL
         ORDER BY e.seq DESC LIMIT 1) AS seat
    FROM items i
    WHERE i.state = 'done' AND (i.size IS NOT NULL OR i.fixes IS NOT NULL)
"""
"""Every item done that was sized, or that fixed another: what it took, and the seat that last held it."""


def references() -> list[Reference]:
    """Josui's reference items: past work he sized by hand, with what it took."""
    text = files("ashigaru.desk").joinpath("catalogue.toml").read_text(encoding="utf-8")
    return [Reference.model_validate(row) for row in tomllib.loads(text)["reference"]]


def _median(values: list[float]) -> float | None:
    return round(statistics.median(values), 2) if values else None


def catalogue(conn: sqlite3.Connection) -> Catalogue:
    """The envelopes, their references, and the defects that escaped: each sized actual carries the
    hours and cost of the items that fixed it, and each fix counts once against the item it fixed."""
    rows = [dict(row) for row in conn.execute(ACTUALS).fetchall()]
    took = {row["id"]: (hours_between(row["assigned"], row["reviewed"]) or 0.0, row["usd"]) for row in rows}
    burden: dict[str, tuple[float, float]] = {}
    for row in rows:
        if row["fixes"]:
            hours, usd = burden.get(row["fixes"], (0.0, 0.0))
            burden[row["fixes"]] = (hours + took[row["id"]][0], usd + took[row["id"]][1])
    refs = references()
    envelopes = []
    for label, points in BUCKETS:
        sized = [
            row for row in rows if row["size"] in points and row["pr"] and row["assigned"] and row["reviewed"]
        ]
        spans = [ref.hours for ref in refs if ref.points in points]
        spans += [took[row["id"]][0] + burden.get(row["id"], (0.0, 0.0))[0] for row in sized]
        costs = [row["usd"] + burden.get(row["id"], (0.0, 0.0))[1] for row in sized if row["usd"] > 0]
        envelopes.append(
            Envelope(
                size=label,
                points=list(points),
                hours=_median(spans),
                usd=_median(costs) if len(costs) >= USD_SAMPLES else None,
                references=sum(ref.points in points for ref in refs),
                actuals=len(sized),
            )
        )
    return Catalogue(envelopes=envelopes, references=refs, escaped=_escaped(rows, burden))


def _escaped(rows: list[dict[str, Any]], burden: dict[str, tuple[float, float]]) -> list[Escaped]:
    """Each item a later one fixed, counted by its size, its repo, its seat, and whether Scott approved
    it at triage: Prime's approval, of an M or of anything else, counts as triage's."""
    counts: dict[tuple[str, str], int] = {}
    for row in rows:
        if row["id"] not in burden or row["size"] is None:
            continue
        approved = json.loads(row["extra"]).get("triage", {}).get("approved_by")
        reviewed = "scott" if approved == SCOTT else "triage"
        for by, key in (
            ("size", size_label(row["size"])),
            ("repo", row["repo"] or "-"),
            ("seat", row["seat"] or "-"),
            ("reviewed", reviewed),
        ):
            counts[by, key] = counts.get((by, key), 0) + 1
    return [
        Escaped.model_validate({"by": by, "key": key, "count": n}) for (by, key), n in sorted(counts.items())
    ]


def envelopes(conn: sqlite3.Connection) -> dict[str, Envelope]:
    """The envelope of each size, by its label."""
    return {found.size: found for found in catalogue(conn).envelopes}


def parse(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def hours_between(start: str | None, end: str | None) -> float | None:
    if not start or not end or end <= start:
        return None
    return (parse(end) - parse(start)).total_seconds() / 3600


# Burn

RATE_ACTUALS = """
    SELECT i.size, coalesce(i.cost_usd, 0) AS usd,
        (SELECT max(e.at) FROM events e
         WHERE e.item_id = i.id AND json_extract(e.patch, '$.state') = 'assigned') AS assigned,
        (SELECT min(e.at) FROM events e
         WHERE e.item_id = i.id AND json_extract(e.patch, '$.state') = 'review') AS reviewed
    FROM items i
    WHERE i.state = 'done' AND i.size > 0 AND i.pr IS NOT NULL
"""


def rate(conn: sqlite3.Connection) -> tuple[float | None, float | None]:
    """Hours per point and cost per point: the medians over the references and the sized actuals (the
    cost once USD_SAMPLES have one). None for one with nothing to calibrate it."""
    per_hour = [ref.hours / ref.points for ref in references()]
    per_usd = []
    for row in conn.execute(RATE_ACTUALS).fetchall():
        spent = hours_between(row["assigned"], row["reviewed"])
        if spent is not None:
            per_hour.append(spent / row["size"])
        if row["usd"] > 0:
            per_usd.append(row["usd"] / row["size"])
    hours = statistics.median(per_hour) if per_hour else None
    usd = statistics.median(per_usd) if len(per_usd) >= USD_SAMPLES else None
    return (hours or None), (usd or None)


HELD_SPELLS = """
    SELECT e.item_id, e.at, json_extract(e.patch, '$.state') AS state,
        json_extract(e.patch, '$.blocked_on') AS blocked_on,
        json_type(e.patch, '$.blocked_on') IS NOT NULL AS names_blocked_on,
        json_extract(e.patch, '$.seat') IS NOT NULL AS seated,
        json_type(e.patch, '$.seat') IS NOT NULL AS names_seat
    FROM events e JOIN json_each(:taken) t ON e.item_id = t.key AND e.at >= t.value
    WHERE json_extract(e.patch, '$.state') IS NOT NULL OR json_type(e.patch, '$.blocked_on') IS NOT NULL
        OR json_type(e.patch, '$.seat') IS NOT NULL
    ORDER BY e.item_id, e.seq
"""
"""Each state change of the items since a seat took them, who each block waits on, and each time a
seat took or let go of them, in order."""


def _burning(state: str | None, blocked_on: str | None, seated: bool) -> bool:
    """A seat's clock runs on an item a seat holds: in hand, or blocked on anyone but Scott."""
    return seated and (state in HELD or (state == "blocked" and blocked_on != "scott"))


def held_hours(conn: sqlite3.Connection, items: list[dict[str, Any]], now: datetime) -> dict[str, float]:
    """The hours a seat has held each item since it took it: its spells in `assigned` or `working`, or
    blocked on anyone but Scott, summed, less the time its PR head had checks running (`ci_spells`).
    A spell ends when the item moves on (to review, closed, or blocked on Scott) or no seat holds it,
    and one still open runs to now, so time waiting on Prime's merge or release, on Scott's answer, on
    CI, or on no seat at all is not the seat's, and a fix-up after review is."""
    taken = {item["id"]: item["assigned_at"] for item in items if item.get("id") and item.get("assigned_at")}
    spells: dict[str, list[tuple[datetime, datetime]]] = {item: [] for item in taken}
    since: dict[str, datetime | None] = dict.fromkeys(taken)
    state: dict[str, tuple[str | None, str | None, bool]] = dict.fromkeys(taken, (None, None, True))
    for row in conn.execute(HELD_SPELLS, {"taken": json.dumps(taken)}).fetchall():
        item, at, start = row["item_id"], parse(row["at"]), since[row["item_id"]]
        was, on, seated = state[item]
        state[item] = (
            row["state"] or was,
            row["blocked_on"] if row["names_blocked_on"] else on,
            bool(row["seated"]) if row["names_seat"] else seated,
        )
        if _burning(*state[item]):
            since[item] = start or at
        elif start is not None:
            spells[item].append((start, at))
            since[item] = None
    waits = {item["id"]: ci_spells(item, now) for item in items if item.get("id") in taken}
    return {
        item: sum(
            (
                (end - start) - _overlap(start, end, waits.get(item, []))
                for start, end in found + _open(since[item], now)
            ),
            timedelta(),
        ).total_seconds()
        / 3600
        for item, found in spells.items()
    }


def _open(since: datetime | None, now: datetime) -> list[tuple[datetime, datetime]]:
    """A spell still open, run to now."""
    return [(since, now)] if since is not None else []


def ci_spells(item: dict[str, Any], now: datetime) -> list[tuple[datetime, datetime]]:
    """When the item's PR head had checks running, as the stop rule saw it (`CI_WAIT`); one still open
    runs to now."""
    extra = item.get("extra") or {}
    if isinstance(extra, str):
        extra = json.loads(extra)
    return [(parse(start), parse(end) if end else now) for start, end in extra.get(CI_WAIT) or []]


def _overlap(start: datetime, end: datetime, waits: list[tuple[datetime, datetime]]) -> timedelta:
    return sum((max(min(end, upto) - max(start, began), timedelta()) for began, upto in waits), timedelta())


def burned(
    item: dict[str, Any], rates: tuple[float | None, float | None], hours: float | None
) -> float | None:
    """The points the item has burned: the hours its seat held it (`held_hours`) and its seat cost, each
    at the rate per point, the larger. None before a seat took it, or uncalibrated."""
    per_hour, per_usd = rates
    if not item.get("size") or not item.get("assigned_at") or per_hour is None or hours is None:
        return None
    points = max(hours / per_hour, 0.0)
    if per_usd and item.get("cost_usd"):
        points = max(points, item["cost_usd"] / per_usd)
    return round(points, 1)


def annotate(conn: sqlite3.Connection, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The items, each with its `burn`, at one reading of the rate."""
    rates, held = rate(conn), held_hours(conn, items, datetime.now(UTC))
    for item in items:
        item["burn"] = burned(item, rates, held.get(item.get("id", "")))
    return items
