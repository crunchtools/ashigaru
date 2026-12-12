"""Seat reconcile: the Desk's fallback for seat hooks that never arrived.

A seat's hooks are the fast path: `prompt-submit` marks its turn active, `stop`
idle, and `statusline` posts its usage every 30 seconds or so while Claude Code
runs, so any write to the seat row proves it alive. A `stop` hook killed by its
2-second alarm, a crash or a container restart leaves a turn `active` that no
hook will ever end. Every EVERY seconds, and at startup, one run:

1. ends a turn active longer than TURN_MAX whose row has not changed in
   HEARTBEAT: `turn` goes idle and `turn_reconciled_at` says the Desk, not the
   seat, did it (a new turn clears it). Silence counts from no earlier than the
   Desk's own start, since no status line could reach a Desk that was down: a
   restart after an outage leaves live turns alone until they miss a heartbeat;
2. drops the `task` of a seat with no hold of Scott's that has been idle for
   STALE_SEAT, as a /clear would have;
3. flags a busy seat whose row has not been written for SILENT: `silent_since` says
   since when, and any write to the seat clears it. Like (1), it waits until the
   Desk has been up for SILENT. Josui Prime's seat is never flagged: it idles on
   its own session between Scott's messages by design (a2516);
4. ends the session of a seat whose lease ran out STALE_SEAT ago (dispatch.end_session):
   a new epoch fences the old session out, Josui's work it held goes back to the
   queue, and the seat is missing until a new session starts. A lease runs out LEASE
   after the seat's last request, LEASE_ACTIVE mid-turn, and that alone only makes
   the seat missing (never picked), its session and work kept: a seat idle between
   turns is not a dead one. Like (1), the silence counts from no earlier than the
   Desk's own start;
5. queues again an item `next` handed a seat, or the Desk assigned one (6), that the
   seat's next turn has not acknowledged (it would be `working`) within ACK_AFTER: the
   brief never arrived;
6. assigns, in each lane, the oldest ready auto item queued for ASSIGN_AFTER to a seat
   free that long (dispatch.auto_assign), unless the `autoassign` mark is `off`. The
   seat's `next` delivers it. Like (5), it waits until the Desk has been up that long;
7. wipes any seat's last words (`waiting_on`, `said`) WORDS_TTL after its turn ended (else after it
   last said them, else its last write): they are transient, for every seat, Vertex included (a2382).

After each run the timer runs triage's pass (`triage_pass`): the obvious cases (triage.auto_pass) and
the stop rule (triage.stop_rule), which flags an auto item a seat holds past its size's envelope for
Prime and wakes Prime for one past twice; an XL past twice stays with its seat, held for Scott, and one
past three times goes back to triage, its seat's session ended once the turn it is in ends.

It updates the seat rows directly, leaving `updated_at`. It never closes or wraps
an item: a manual hold left behind by a /clear that never fired stays held, and
the board lists it under NEEDS YOU (`stale`) for Scott, since only he knows
whether that work is finished.
"""

import asyncio
import dataclasses
import logging
from datetime import UTC, datetime, timedelta

from starlette.concurrency import run_in_threadpool

from . import dispatch, store, triage
from .model import ACK_AFTER, STALE_SEAT

EVERY = 300.0
"""Seconds between runs."""
TURN_MAX = timedelta(hours=3)
"""How long a turn may stay active before a silent one is ended; ASHIGARU_TURN_MAX, in seconds."""
HEARTBEAT = timedelta(minutes=10)
"""How long a seat with a live turn can go without a write: its statusline posts every 30 seconds."""
SILENT = timedelta(minutes=60)
"""How long a busy seat may go without a write before it is flagged; ASHIGARU_SILENT_AFTER, in seconds."""
WORDS_TTL = timedelta(hours=24)
"""How long a seat's last words are kept after its turn ends."""
ACTOR = "desk"
LOG = logging.getLogger(__name__)

END_TURNS = """
    UPDATE seats SET turn = 'idle', turn_reconciled_at = :now
    WHERE turn = 'active' AND coalesce(turn_started_at, updated_at) < :began AND updated_at < :heard
"""
"""A turn with no start (active before turn_started_at existed) began no later than its last write."""
DROP_TASKS = """
    UPDATE seats SET task = NULL, waiting_on = NULL
    WHERE turn = 'idle' AND owner IS NULL AND task IS NOT NULL AND updated_at < :stale
"""
WIPE_WORDS = """
    UPDATE seats SET waiting_on = NULL, said = NULL
    WHERE (waiting_on IS NOT NULL OR said IS NOT NULL)
      AND coalesce(turn_ended_at, said_at, updated_at) < :expired
"""
FLAG_SILENT = """
    UPDATE seats SET silent_since = :now
    WHERE status = 'busy' AND silent_since IS NULL AND updated_at < :quiet AND name != :prime
"""
"""Leaves `updated_at` alone, like the others: the flag is the Desk's, not a write by the seat. Prime's
seat is quiet between Scott's messages by design, never silent."""
LAPSED = """
    SELECT name FROM seats
    WHERE max(lease_until, :started) < :horizon
"""
"""Seats whose lease ran out STALE_SEAT ago, counting no silence from before the Desk came up."""
UNACKED = """
    SELECT id FROM items i
    WHERE state = 'assigned' AND mode = 'auto' AND seat IS NOT NULL AND assigned_at < :before
      AND (
          SELECT e.source FROM events e
          WHERE e.item_id = i.id AND json_extract(e.patch, '$.state') = 'assigned'
          ORDER BY e.seq DESC LIMIT 1
      ) IN ('next', 'autoassign')
"""
"""Items a seat's `next` claimed, or the Desk assigned, whose turn never acknowledged them; an assign by
Josui is his to chase."""


@dataclasses.dataclass(frozen=True)
class Settings:
    """How reconcile runs: every `every` seconds, ending a silent turn active past `turn_max` and flagging
    a busy seat with no write for `silent`."""

    every: float = EVERY
    turn_max: timedelta = TURN_MAX
    silent: timedelta = SILENT


def _up(started: datetime | None, now: datetime, span: timedelta) -> bool:
    """The Desk has been up for `span`, so a silence that long happened while it could hear."""
    return started is None or started <= now - span


def run(db_path: str, settings: Settings, started: datetime | None = None) -> dict[str, int]:
    """One reconcile on its own connection: how many turns it ended, tasks it dropped, last words it
    wiped, seats it flagged silent, sessions it ended, claims it queued again and items it assigned. A
    silence is measured from no earlier than `started`, when the Desk came up."""
    now = datetime.now(UTC)
    heard = now - HEARTBEAT
    quiet = now - settings.silent
    conn = store.connect(db_path)
    try:
        with store.transaction(conn):
            due = {"horizon": _stamp(now - STALE_SEAT), "started": _stamp(started) if started else ""}
            lapsed = [row[0] for row in conn.execute(LAPSED, due).fetchall()]
            for name in lapsed:
                dispatch.end_session(conn, name, ACTOR, "seat lease lapsed: its session ended")
            unacked = (
                [row[0] for row in conn.execute(UNACKED, {"before": _stamp(now - ACK_AFTER)}).fetchall()]
                if _up(started, now, ACK_AFTER)
                else []
            )
            for item_id in unacked:
                back = {"seat": None, "state": "queued", "note": "its seat never started it: queued again"}
                store.update_item(conn, item_id, back, ACTOR, source="reconcile")
            ended = (
                conn.execute(
                    END_TURNS,
                    {"now": _stamp(now), "began": _stamp(now - settings.turn_max), "heard": _stamp(heard)},
                ).rowcount
                if started is None or started <= heard
                else 0
            )
            dropped = conn.execute(DROP_TASKS, {"stale": _stamp(now - STALE_SEAT)}).rowcount
            wiped = conn.execute(WIPE_WORDS, {"expired": _stamp(now - WORDS_TTL)}).rowcount
            flagged = (
                conn.execute(
                    FLAG_SILENT, {"now": _stamp(now), "quiet": _stamp(quiet), "prime": dispatch.PRIME_SEAT}
                ).rowcount
                if started is None or started <= quiet
                else 0
            )
            assigned = dispatch.auto_assign(conn, now) if _up(started, now, dispatch.ASSIGN_AFTER) else []
    finally:
        conn.close()
    if ended or dropped or wiped or flagged or lapsed or unacked or assigned:
        LOG.info(
            "seat reconcile: %d turns ended, %d tasks dropped, %d last words wiped, %d seats silent,"
            " %d sessions ended, %d claims queued, %d items assigned",
            ended, dropped, wiped, flagged, len(lapsed), len(unacked), len(assigned),
        )  # fmt: skip
    return {
        "turns": ended,
        "tasks": dropped,
        "words": wiped,
        "silent": flagged,
        "lapsed": len(lapsed),
        "unacked": len(unacked),
        "assigned": len(assigned),
    }


def triage_pass(db_path: str) -> dict[str, int]:
    """Triage's part of the timer, on its own connection after each run: the obvious cases
    (triage.auto_pass), then the stop rule (triage.stop_rule). How many it triaged, flagged over their
    envelope, woke Prime for, let finish their turn, sent back to triage, and held as XL."""
    conn = store.connect(db_path)
    try:
        with store.transaction(conn):
            triaged = triage.auto_pass(conn)
            stop = triage.stop_rule(conn)
    finally:
        conn.close()
    done = {"triaged": len(triaged), **{kind: len(found) for kind, found in stop.items()}}
    if any(done.values()):
        LOG.info(
            "triage: %(triaged)d triaged, %(over)d over their envelope, %(woken)d twice over,"
            " %(grace)d finishing their turn,"
            " %(stopped)d stopped, %(held)d XL held",
            done,
        )
    return done


def _stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


class Reconciler:
    """The timer: a run at startup, then every `settings.every` seconds; lives on the event loop."""

    def __init__(self, db_path: str, settings: Settings) -> None:
        self.db_path = db_path
        self.settings = settings
        self.started = datetime.now(UTC)

    async def loop(self) -> None:
        while True:
            try:
                await run_in_threadpool(run, self.db_path, self.settings, self.started)
                await run_in_threadpool(triage_pass, self.db_path)
            except Exception:  # the timer outlives any one run
                LOG.exception("seat reconcile failed")
            await asyncio.sleep(self.settings.every)
