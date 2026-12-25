"""SQLite storage for the Desk: the schema, its migrations, and every read and write.

One connection per request. Writes that read-then-write (new ids, a parent's
open children) run under BEGIN IMMEDIATE so two callers cannot interleave. Every change
to an item also lands in `events`, so the ledger's history survives the import
and the API keeps adding to it.
"""

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .model import CLOSED, BlockedOn, Mode, State, Wrap

MIGRATIONS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL);
    CREATE TABLE items (
        id TEXT PRIMARY KEY,
        kind TEXT NOT NULL DEFAULT 'story',
        parent TEXT,
        subject_key TEXT,
        task TEXT NOT NULL DEFAULT '',
        done_when TEXT,
        ref TEXT,
        repo TEXT,
        lane TEXT,
        seat TEXT,
        mode TEXT NOT NULL DEFAULT 'auto',
        state TEXT NOT NULL,
        after TEXT NOT NULL DEFAULT '[]',
        check_after TEXT,
        result TEXT,
        next TEXT,
        learned TEXT,
        note TEXT,
        blocked_reason TEXT,
        memorized INTEGER NOT NULL DEFAULT 0,
        verified_by TEXT,
        priority INTEGER NOT NULL DEFAULT 0,
        wrap TEXT,
        filed_by TEXT,
        filed_under TEXT,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        assigned_at TEXT,
        queued_at TEXT,
        closed_at TEXT,
        cleared_at TEXT,
        expires_at TEXT,
        extra TEXT NOT NULL DEFAULT '{}'
    );
    CREATE UNIQUE INDEX items_subject_key ON items(subject_key) WHERE subject_key IS NOT NULL;
    CREATE INDEX items_state ON items(state, expires_at);
    CREATE INDEX items_seat ON items(seat);
    CREATE INDEX items_filed_under ON items(filed_under);
    CREATE INDEX items_number ON items(CAST(substr(id, 2) AS INTEGER))
        WHERE id GLOB 'a[0-9]*' AND id NOT GLOB 'a*[^0-9]*';

    CREATE TABLE events (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id TEXT NOT NULL,
        at TEXT NOT NULL,
        actor TEXT NOT NULL,
        source TEXT NOT NULL,
        patch TEXT NOT NULL
    );
    CREATE INDEX events_item ON events(item_id, seq);

    CREATE TABLE ledger_lines (
        line_no INTEGER NOT NULL,
        line_hash TEXT NOT NULL,
        PRIMARY KEY (line_no, line_hash)
    );

    CREATE TABLE seats (
        name TEXT PRIMARY KEY,
        lane TEXT,
        status TEXT NOT NULL DEFAULT 'free',
        owner TEXT,
        turn TEXT NOT NULL DEFAULT 'idle',
        task TEXT,
        item TEXT,
        since TEXT,
        updated_at TEXT NOT NULL
    );

    CREATE TABLE identities (
        name TEXT PRIMARY KEY,
        role TEXT NOT NULL,
        created_at TEXT NOT NULL,
        disabled_at TEXT
    );

    CREATE TABLE api_keys (
        key_id TEXT PRIMARY KEY,
        identity TEXT NOT NULL REFERENCES identities(name),
        secret_sha256 TEXT NOT NULL,
        label TEXT,
        created_at TEXT NOT NULL,
        revoked_at TEXT,
        last_used_at TEXT
    );
    """,
    """
    ALTER TABLE seats ADD COLUMN model TEXT;
    ALTER TABLE seats ADD COLUMN billing TEXT;
    ALTER TABLE seats ADD COLUMN context_used INTEGER;
    ALTER TABLE seats ADD COLUMN context_window INTEGER;
    ALTER TABLE seats ADD COLUMN session_id TEXT;
    ALTER TABLE seats ADD COLUMN session_tokens INTEGER;
    ALTER TABLE seats ADD COLUMN session_cost_usd REAL NOT NULL DEFAULT 0;
    ALTER TABLE seats ADD COLUMN turn_started_at TEXT;
    CREATE INDEX seats_pick ON seats(lane, status, since);
    CREATE INDEX items_parent ON items(parent);

    CREATE TABLE spend (
        billing TEXT NOT NULL,
        day TEXT NOT NULL,
        cost_usd REAL NOT NULL DEFAULT 0,
        PRIMARY KEY (billing, day)
    );

    CREATE TABLE billing_limits (
        billing TEXT PRIMARY KEY,
        daily_usd REAL,
        monthly_usd REAL,
        updated_at TEXT NOT NULL
    );
    """,
    """
    CREATE TABLE mcp_codes (
        code_id TEXT PRIMARY KEY,
        identity TEXT NOT NULL REFERENCES identities(name),
        secret_sha256 TEXT NOT NULL,
        label TEXT,
        created_at TEXT NOT NULL,
        revoked_at TEXT,
        last_used_at TEXT
    );
    CREATE INDEX mcp_codes_identity ON mcp_codes(identity);
    """,
    """
    CREATE TABLE ci_checks (
        repo TEXT NOT NULL,
        sha TEXT NOT NULL,
        key TEXT NOT NULL,
        name TEXT NOT NULL,
        verdict TEXT NOT NULL,
        run TEXT NOT NULL,
        url TEXT,
        source TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        received_at TEXT NOT NULL,
        PRIMARY KEY (repo, sha, key)
    );
    CREATE INDEX ci_checks_received ON ci_checks(received_at);

    CREATE TABLE deliveries (
        source TEXT NOT NULL,
        digest TEXT NOT NULL,
        event TEXT NOT NULL,
        received_at TEXT NOT NULL,
        PRIMARY KEY (source, digest)
    );
    CREATE INDEX deliveries_received ON deliveries(received_at);
    """,
    """
    CREATE TABLE marks (
        name TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        updated_at TEXT NOT NULL,
        updated_by TEXT NOT NULL
    );
    """,
    # How much of the session's running cost is already in spend: a row with billing booked all of
    # it, a row without booked none, and that backlog is booked once billing is known.
    """
    ALTER TABLE seats ADD COLUMN session_booked_usd REAL NOT NULL DEFAULT 0;
    UPDATE seats SET session_booked_usd = session_cost_usd WHERE billing IS NOT NULL;
    """,
    # What a seat last said before it went idle, for NEEDS YOU; a new turn or a /clear drops it.
    """
    ALTER TABLE seats ADD COLUMN waiting_on TEXT;
    """,
    # The forge's own state of each subject, and the PR that carries a story's work.
    """
    CREATE TABLE subjects (
        subject_key TEXT PRIMARY KEY,
        repo TEXT,
        kind TEXT NOT NULL,
        state TEXT NOT NULL,
        head_sha TEXT,
        draft INTEGER,
        review TEXT,
        title TEXT,
        author TEXT,
        labels TEXT NOT NULL DEFAULT '[]',
        source TEXT NOT NULL,
        source_updated_at TEXT,
        seen_at TEXT NOT NULL
    );
    ALTER TABLE items ADD COLUMN pr TEXT;
    ALTER TABLE items ADD COLUMN landed_at TEXT;
    CREATE INDEX items_pr ON items(pr) WHERE pr IS NOT NULL;
    """,
    # Each run of the sweep, the timer that reads the forge back in case a webhook was missed.
    """
    CREATE TABLE sweeps (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        trigger TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        subjects INTEGER NOT NULL DEFAULT 0,
        new INTEGER NOT NULL DEFAULT 0,
        closed INTEGER NOT NULL DEFAULT 0,
        error TEXT,
        outsiders TEXT NOT NULL DEFAULT '[]',
        skipped TEXT
    );
    CREATE INDEX sweeps_finished ON sweeps(finished_at);
    """,
    # When seat reconcile, not the seat's own hook, last ended its turn.
    """
    ALTER TABLE seats ADD COLUMN turn_reconciled_at TEXT;
    """,
    # When seat reconcile first found a busy seat silent; any write to the seat clears it.
    """
    ALTER TABLE seats ADD COLUMN silent_since TEXT;
    """,
    # 5.0.0. A seat session's epoch, which every write a seat makes must match, and its lease, until
    # when the seat counts as up; the epoch of the session that took an item; a subject intake did not
    # queue because a seat may be working it. Then the data the 4.x races left: a queued or proposed
    # item holds no seat; a seat holds one open item (the one its row names, else its newest), and each
    # other one leaves it, back to the queue if it was Josui's and under way, else blocked saying why,
    # so NEEDS YOU shows it; and the seat row's status, item and owner are what its items say. Each
    # moved item gets an event.
    """
    ALTER TABLE seats ADD COLUMN epoch INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE seats ADD COLUMN lease_until TEXT;
    ALTER TABLE items ADD COLUMN epoch INTEGER;
    ALTER TABLE subjects ADD COLUMN unlinked_at TEXT;
    UPDATE seats SET lease_until = strftime(
        '%Y-%m-%dT%H:%M:%SZ', updated_at, CASE turn WHEN 'active' THEN '+60 minutes' ELSE '+10 minutes' END
    );
    CREATE TEMP TABLE keepers AS
        SELECT s.name AS seat, coalesce(
            (SELECT k.id FROM items k
             WHERE k.id = s.item AND k.seat = s.name AND coalesce(k.wrap, '') != 'cleared'
               AND k.state NOT IN ('done', 'wontdo', 'abandoned', 'queued', 'proposed')),
            (SELECT k.id FROM items k
             WHERE k.seat = s.name AND coalesce(k.wrap, '') != 'cleared'
               AND k.state NOT IN ('done', 'wontdo', 'abandoned', 'queued', 'proposed')
             ORDER BY k.updated_at DESC, k.id DESC LIMIT 1)
        ) AS id
        FROM (SELECT DISTINCT i.seat AS name, (SELECT item FROM seats WHERE name = i.seat) AS item
              FROM items i WHERE i.seat IS NOT NULL) s;
    CREATE TEMP TABLE unseated AS
        SELECT i.id, i.seat,
               CASE WHEN i.state IN ('queued', 'proposed') THEN i.state
                    WHEN i.mode = 'auto' AND i.state IN ('assigned', 'working') THEN 'queued'
                    ELSE 'blocked' END AS state,
               CASE WHEN i.state IN ('queued', 'proposed')
                    THEN 'a waiting item holds no seat (was ' || i.seat || ')'
                    ELSE 'seat ' || i.seat || ' holds ' || k.id || ', so 5.0.0 took this one off it'
                    END AS why
        FROM items i JOIN keepers k ON k.seat = i.seat
        WHERE coalesce(i.wrap, '') != 'cleared' AND i.state NOT IN ('done', 'wontdo', 'abandoned')
          AND (i.state IN ('queued', 'proposed') OR i.id != k.id);
    INSERT INTO events (item_id, at, actor, source, patch)
        SELECT id, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'desk', 'migration',
               json_object(
                   'seat', NULL, 'state', state,
                   CASE state WHEN 'blocked' THEN 'blocked_reason' ELSE 'note' END, why
               )
        FROM unseated;
    UPDATE items SET
        seat = NULL,
        state = (SELECT state FROM unseated u WHERE u.id = items.id),
        note = CASE WHEN (SELECT state FROM unseated u WHERE u.id = items.id) = 'blocked' THEN note
               ELSE (SELECT why FROM unseated u WHERE u.id = items.id) END,
        blocked_reason = CASE WHEN (SELECT state FROM unseated u WHERE u.id = items.id) = 'blocked'
                         THEN (SELECT why FROM unseated u WHERE u.id = items.id) ELSE blocked_reason END,
        updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    WHERE id IN (SELECT id FROM unseated);
    DROP TABLE unseated;
    DROP TABLE keepers;
    CREATE UNIQUE INDEX items_one_per_seat ON items(seat)
        WHERE seat IS NOT NULL AND coalesce(wrap, '') != 'cleared'
          AND state NOT IN ('done', 'wontdo', 'abandoned');
    UPDATE seats SET
        item = (
            SELECT id FROM items WHERE seat = seats.name AND coalesce(wrap, '') != 'cleared'
              AND state NOT IN ('done', 'wontdo', 'abandoned')
        ),
        since = CASE
            WHEN (status = 'busy') != EXISTS (
                SELECT 1 FROM items WHERE seat = seats.name AND coalesce(wrap, '') != 'cleared'
                  AND state NOT IN ('done', 'wontdo', 'abandoned')
            ) THEN strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
            ELSE since END;
    UPDATE seats SET
        status = CASE WHEN item IS NULL THEN 'free' ELSE 'busy' END,
        owner = (SELECT CASE mode WHEN 'manual' THEN 'Scott' END FROM items WHERE id = seats.item);
    """,
    # 5.1.0. A session the Desk ended has no id on its seat, so it cannot pass the fence by naming it:
    # a 5.0 Desk ended one by moving the epoch and clearing the lease, and left the id.
    """
    UPDATE seats SET session_id = NULL WHERE epoch > 0 AND lease_until IS NULL;
    """,
    # Every session a seat registered, so a `next` rejoining one the seat has had since (a1709) is
    # refused rather than taking the seat back. The seats' current sessions are its first rows.
    """
    CREATE TABLE seat_sessions (
        seat TEXT NOT NULL,
        session_id TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        started_at TEXT NOT NULL,
        PRIMARY KEY (seat, session_id)
    );
    INSERT INTO seat_sessions (seat, session_id, epoch, started_at)
        SELECT name, session_id, epoch, updated_at FROM seats WHERE session_id IS NOT NULL AND epoch > 0;
    """,
    # 6.2.0, additive only, so a 6.1 Desk still runs on it. Every subject an item owns, one item per
    # subject: backfilled from `pr` first (the story a PR carried; the oldest item when two name one),
    # then each item's own subject_key. An item's size in points (set at triage) and the seat cost
    # booked to it. Each push a seat reports for the item it holds: the evidence a DONE needs.
    """
    CREATE TABLE item_subjects (
        subject_key TEXT PRIMARY KEY,
        item_id TEXT NOT NULL,
        linked_at TEXT NOT NULL,
        linked_by TEXT NOT NULL
    );
    CREATE INDEX item_subjects_item ON item_subjects(item_id);
    INSERT OR IGNORE INTO item_subjects (subject_key, item_id, linked_at, linked_by)
        SELECT pr, id, updated_at, 'migration' FROM items WHERE pr IS NOT NULL ORDER BY created_at, id;
    INSERT OR IGNORE INTO item_subjects (subject_key, item_id, linked_at, linked_by)
        SELECT subject_key, id, created_at, 'migration' FROM items WHERE subject_key IS NOT NULL
        ORDER BY created_at, id;
    ALTER TABLE items ADD COLUMN size INTEGER;
    ALTER TABLE items ADD COLUMN cost_usd REAL;
    CREATE TABLE push_evidence (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id TEXT NOT NULL,
        seat TEXT NOT NULL,
        epoch INTEGER NOT NULL,
        sha TEXT NOT NULL,
        result TEXT NOT NULL,
        at TEXT NOT NULL
    );
    CREATE INDEX push_evidence_item ON push_evidence(item_id, sha);
    """,
    # Still 6.2.0, a step of its own because the hot-patched Desk already applied the one above; additive
    # only, so that Desk still runs on it. When a parent's subject closed at the source while a child was
    # open (it stays open), and the release leases: one in flight per repo, until its PR merges or closes,
    # each with the children it ships.
    """
    ALTER TABLE items ADD COLUMN source_closed_at TEXT;
    CREATE TABLE releases (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        repo TEXT NOT NULL,
        version TEXT NOT NULL,
        item TEXT NOT NULL,
        started_at TEXT NOT NULL,
        started_by TEXT NOT NULL,
        ended_at TEXT,
        ended_by TEXT,
        ended_why TEXT,
        pr TEXT,
        children TEXT NOT NULL DEFAULT '[]'
    );
    CREATE UNIQUE INDEX releases_in_flight ON releases(repo) WHERE ended_at IS NULL;
    """,
    # Still 6.2.0, additive only, so the hot-patched Desk still runs on it: the shipped item an item fixes,
    # set at triage (Phase 6), whose cost the catalogue counts against the one it fixes.
    """
    ALTER TABLE items ADD COLUMN fixes TEXT;
    CREATE INDEX items_fixes ON items(fixes) WHERE fixes IS NOT NULL;
    """,
    # Additive: the web UI's sign-ins, one per device. Each holds the digest of a random id the browser's
    # cookie carries, never the key, and the key it signed in with, so revoking the key ends them.
    """
    CREATE TABLE ui_sessions (
        id_sha256 TEXT PRIMARY KEY,
        key_id TEXT NOT NULL REFERENCES api_keys(key_id),
        created_at TEXT NOT NULL,
        expires_at TEXT NOT NULL
    );
    CREATE INDEX ui_sessions_expiry ON ui_sessions(expires_at);
    """,
    # Additive: what a seat last said (its stop hook's lead sentence) and when, kept across turns for the
    # board's Now line, and when its turn last went idle, which the health light reads.
    """
    ALTER TABLE seats ADD COLUMN said TEXT;
    ALTER TABLE seats ADD COLUMN said_at TEXT;
    ALTER TABLE seats ADD COLUMN turn_ended_at TEXT;
    """,
    # Additive: who a blocked item waits on (scott, prime or seat), which routes its row to NEEDS YOU or
    # PRIME IS HANDLING. A block already recorded names nobody, which is Prime's.
    """
    ALTER TABLE items ADD COLUMN blocked_on TEXT;
    """,
    # Additive: the item's plain-language summary, two or three sentences on what the work achieves and why,
    # written at triage or from the seat's first WORKING report.
    """
    ALTER TABLE items ADD COLUMN summary TEXT;
    """,
    # Additive: an open question for Scott, who asked it and when. Its own field, so a report's note
    # never overwrites it; it stays under NEEDS YOU until Scott answers it or Prime withdraws it.
    """
    ALTER TABLE items ADD COLUMN question TEXT;
    ALTER TABLE items ADD COLUMN question_by TEXT;
    ALTER TABLE items ADD COLUMN question_at TEXT;
    """,
    # Additive: Scott's phone approvals of a rule change (rules.py), one per PR head. Only his answer on
    # the phone moves one past pending; a newer head supersedes an unanswered one.
    """
    CREATE TABLE rule_approvals (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        repo TEXT NOT NULL,
        pr INTEGER NOT NULL,
        sha TEXT NOT NULL,
        summary TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending',
        asked_at TEXT NOT NULL,
        asked_by TEXT NOT NULL,
        sent_at TEXT,
        sent_event TEXT,
        answered_at TEXT,
        answered_by TEXT,
        rerun_at TEXT,
        rerun_error TEXT,
        UNIQUE (repo, pr, sha)
    );
    CREATE INDEX rule_approvals_pending ON rule_approvals(state) WHERE state = 'pending';
    """,
    # Additive: a release the Desk cut itself (cuts.py): how it last judged the release PR's head, the
    # commit the PR merged as, and the deploy ticket it filed for that commit.
    """
    ALTER TABLE releases ADD COLUMN judged TEXT;
    ALTER TABLE releases ADD COLUMN merged_commit TEXT;
    ALTER TABLE releases ADD COLUMN deploy TEXT;
    """,
    # A stray PR Prime dropped from the stranded list (`ashigaru dismiss`): kept apart from `subjects`,
    # which a sweep or webhook rewrites, so the dismissal outlives every re-read.
    """
    CREATE TABLE dismissed (
        subject_key TEXT PRIMARY KEY,
        reason TEXT NOT NULL,
        by TEXT NOT NULL,
        at TEXT NOT NULL
    );
    """,
    # Scott's /cc and /clear for a seat's pane, which the seat's `ashigaru pane` takes and types
    # (panes.py), and how long the seat's page keeps its pane watched. The pane's text is never stored.
    """
    CREATE TABLE pane_actions (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        seat TEXT NOT NULL,
        line TEXT NOT NULL,
        item TEXT,
        by TEXT NOT NULL,
        asked_at TEXT NOT NULL,
        taken_at TEXT,
        done_at TEXT,
        error TEXT
    );
    CREATE INDEX pane_actions_seat ON pane_actions(seat, id);
    CREATE TABLE panes (
        seat TEXT PRIMARY KEY,
        watched_until TEXT NOT NULL
    );
    """,
    # An item reopened over a cleared wrap kept the wrap, so every OPEN query read it closed (a2405):
    # one whose state moved after its clear opens again, as update_item's `_reopened` now does.
    """
    CREATE TEMP TABLE reopened AS
        SELECT i.id FROM items i
        WHERE i.wrap = 'cleared' AND i.state NOT IN ('done', 'wontdo', 'abandoned')
          AND (SELECT max(e.at) FROM events e
               WHERE e.item_id = i.id AND json_type(e.patch, '$.state') IS NOT NULL) > i.cleared_at;
    INSERT INTO events (item_id, at, actor, source, patch)
        SELECT id, strftime('%Y-%m-%dT%H:%M:%SZ', 'now'), 'desk', 'migration',
               json_object('wrap', NULL, 'seat', NULL)
        FROM reopened;
    UPDATE items SET wrap = NULL, seat = NULL, updated_at = strftime('%Y-%m-%dT%H:%M:%SZ', 'now')
    WHERE id IN (SELECT id FROM reopened);
    DROP TABLE reopened;
    """,
)

ITEM_DEFAULTS: dict[str, Any] = {
    "kind": "story", "parent": None, "subject_key": None, "task": "", "done_when": None, "ref": None,
    "repo": None, "lane": None, "seat": None, "mode": "auto", "after": [], "check_after": None,
    "result": None, "next": None, "learned": None, "note": None, "blocked_reason": None,
    "blocked_on": None, "memorized": False, "verified_by": None, "priority": 0, "wrap": None,
    "filed_by": None, "filed_under": None,
    "assigned_at": None, "queued_at": None, "closed_at": None, "cleared_at": None, "expires_at": None,
    "extra": {}, "pr": None, "landed_at": None, "epoch": None, "size": None, "cost_usd": None,
    "source_closed_at": None, "fixes": None, "summary": None, "question": None, "question_by": None,
    "question_at": None,
}  # fmt: skip
"""Every column but the four insert_item always sets: id, state, created_at, updated_at."""

INSERT_ITEM = """
    INSERT INTO items (
        id, kind, parent, subject_key, task, done_when, ref, repo, lane, seat, mode, state, after,
        check_after, result, next, learned, note, blocked_reason, memorized, verified_by, priority, wrap,
        filed_by, filed_under, created_at, updated_at, assigned_at, queued_at, closed_at, cleared_at,
        expires_at, extra, pr, landed_at, epoch, size, cost_usd, source_closed_at, fixes, blocked_on, summary,
        question, question_by, question_at
    ) VALUES (
        :id, :kind, :parent, :subject_key, :task, :done_when, :ref, :repo, :lane, :seat, :mode, :state,
        :after, :check_after, :result, :next, :learned, :note, :blocked_reason, :memorized, :verified_by,
        :priority, :wrap, :filed_by, :filed_under, :created_at, :updated_at, :assigned_at, :queued_at,
        :closed_at, :cleared_at, :expires_at, :extra, :pr, :landed_at, :epoch, :size, :cost_usd,
        :source_closed_at, :fixes, :blocked_on, :summary, :question, :question_by, :question_at
    )
"""

UPDATE_ITEM = """
    UPDATE items SET
        kind = :kind, parent = :parent, subject_key = :subject_key, task = :task, done_when = :done_when,
        ref = :ref, repo = :repo, lane = :lane, seat = :seat, mode = :mode, state = :state, after = :after,
        check_after = :check_after, result = :result, next = :next, learned = :learned, note = :note,
        blocked_reason = :blocked_reason, memorized = :memorized, verified_by = :verified_by,
        priority = :priority, wrap = :wrap, filed_by = :filed_by, filed_under = :filed_under,
        created_at = :created_at, updated_at = :updated_at, assigned_at = :assigned_at,
        queued_at = :queued_at, closed_at = :closed_at, cleared_at = :cleared_at,
        expires_at = :expires_at, extra = :extra, pr = :pr, landed_at = :landed_at, epoch = :epoch,
        size = :size, cost_usd = :cost_usd, source_closed_at = :source_closed_at, fixes = :fixes,
        blocked_on = :blocked_on, summary = :summary, question = :question,
        question_by = :question_by, question_at = :question_at
    WHERE id = :id
"""

LINK = """
    INSERT INTO item_subjects (subject_key, item_id, linked_at, linked_by) VALUES (:key, :item, :at, :by)
    ON CONFLICT (subject_key) DO UPDATE SET
        item_id = excluded.item_id, linked_at = excluded.linked_at, linked_by = excluded.linked_by
    WHERE :move AND item_subjects.item_id != excluded.item_id
"""
"""Link a subject to an item. An item's own subject_key never takes a subject another item owns; a
`pr` someone sets, or a link intake makes, moves it."""

VERSION = "(SELECT coalesce(max(seq), 0) FROM events WHERE item_id = items.id) AS version"
"""An item's version: its newest event's seq, which moves with every write to the row."""

LIST_ITEMS = f"""
    SELECT *, {VERSION} FROM items
    WHERE (:state IS NULL OR state IN (SELECT value FROM json_each(:state)))
      AND (:seat IS NULL OR seat = :seat)
      AND (:lane IS NULL OR lane = :lane) AND (:kind IS NULL OR kind = :kind)
      AND (:mode IS NULL OR mode = :mode) AND (:parent IS NULL OR parent = :parent)
      AND (:subject_key IS NULL OR subject_key = :subject_key) AND (:ref IS NULL OR ref = :ref)
      AND (:learned IS NULL OR (lower(trim(coalesce(learned, ''))) NOT IN ('', 'none')) = :learned)
      AND (:memorized IS NULL OR memorized = :memorized)
    ORDER BY updated_at DESC, id DESC
    LIMIT :limit OFFSET :offset
"""

OPEN = "coalesce(wrap, '') != 'cleared' AND state NOT IN ('done', 'wontdo', 'abandoned')"
SETTLED = "SELECT id FROM items WHERE state = 'done'"
"""The items an `after` waits on no longer: done. One merely landed is still open (its wrap pending,
or blocked after its PR merged), so what comes after it still waits."""
OPEN_CHILDREN = f"SELECT id FROM items WHERE parent = ? AND {OPEN} ORDER BY id"
"""A parent's open children: while there is one, nobody closes it (`update_item`)."""
LATEST_RELEASES = """
    SELECT r.repo || ' ' || r.version AS lease, r.ended_at IS NULL AS flying, r.ended_why FROM releases r
    WHERE r.item = ? AND r.id = (SELECT max(q.id) FROM releases q WHERE q.item = r.item AND q.repo = r.repo)
    ORDER BY r.repo
"""
"""The last release the item opened in each repo: in flight, or ended (merged, or not)."""


def shipped_in(alias: str) -> str:
    """SQL for the repo an item's work shipped in: its PR's, else its own, lower case."""
    return (
        f"lower(CASE WHEN instr({alias}.pr, '#') > 1 THEN substr({alias}.pr, 1, instr({alias}.pr, '#') - 1)"
        f" ELSE {alias}.repo END)"
    )


def _unreleased(item: str) -> str:
    """SQL for the repos the item `item` (an SQL expression) still owes a merged release in: each whose
    last release it opened has not merged (in flight, or ended otherwise), and, for a parent a split
    made, each a done child's PR shipped code in with no merged release by the parent."""
    merged = f"""SELECT 1 FROM releases m WHERE m.item = {item} AND m.repo = {shipped_in("c")}
        AND m.ended_why = 'merged'
        AND m.id = (SELECT max(q.id) FROM releases q WHERE q.item = {item} AND q.repo = m.repo)"""
    return f"""
        SELECT r.repo FROM releases r WHERE r.item = {item} AND coalesce(r.ended_why, '') != 'merged'
          AND r.id = (SELECT max(q.id) FROM releases q WHERE q.item = {item} AND q.repo = r.repo)
        UNION
        SELECT {shipped_in("c")} FROM items c
        WHERE c.parent = {item} AND c.state = 'done' AND c.pr IS NOT NULL AND NOT EXISTS ({merged})
          AND EXISTS (
              SELECT 1 FROM events e WHERE e.item_id = {item} AND e.source = 'split'
                AND json_extract(e.patch, '$.kind') = 'outcome'
          )
    """


UNRELEASED = f"SELECT DISTINCT repo FROM ({_unreleased(':id')}) ORDER BY repo"


def release_pending(alias: str) -> str:
    """SQL true when the item `alias` names may not close done yet for its releases (`_unreleased`)."""
    return f"EXISTS ({_unreleased(f'{alias}.id')})"


SHIPPED = """
    SELECT r.repo, r.version FROM releases r
    WHERE r.ended_why = 'merged' AND (r.item = :id OR :id IN (SELECT value FROM json_each(r.children)))
    ORDER BY r.id DESC LIMIT 1
"""
"""The last merged release that shipped the item, as the parent it carries or a child it lists."""


def sealed(alias: str) -> str:
    """SQL true when the item `alias` names shipped in a merged release (SHIPPED): it stays as it closed."""
    return (
        "EXISTS (SELECT 1 FROM releases r WHERE r.ended_why = 'merged'"
        f" AND (r.item = {alias}.id OR {alias}.id IN (SELECT value FROM json_each(r.children))))"
    )


def release_of(conn: sqlite3.Connection, item_id: str) -> str | None:
    """`repo version` of the last merged release that shipped the item, or None: such an item is sealed."""
    row = conn.execute(SHIPPED, {"id": item_id}).fetchone()
    return f"{row['repo']} {row['version']}" if row else None


CHECK_ORDER = "ORDER BY state = 'blocked' DESC, updated_at DESC, id DESC LIMIT :limit"
STATE_SINCE = """(
    SELECT max(e.at) FROM events e WHERE e.item_id = items.id AND json_type(e.patch, '$.state') IS NOT NULL
) AS since"""
"""When the item entered its state: the last event that set one."""
WORK = (
    "(kind != 'outcome' OR seat IS NOT NULL"
    " OR NOT EXISTS (SELECT 1 FROM items child WHERE child.parent = items.id))"
)
"""Work: never an outcome a split made a parent, which `outcomes` shows through its children; an
outcome a seat holds whole, or one nobody split, is work all the same, held or not (a2565, a2568,
a2716)."""
CHECK_ACTIVE = f"SELECT *, {STATE_SINCE} FROM items WHERE {WORK} AND {OPEN} {CHECK_ORDER}"
CHECK_ALL = f"SELECT *, {STATE_SINCE} FROM items WHERE {WORK} {CHECK_ORDER}"
"""The check table: work."""
COUNT_OPEN = f"SELECT count(*) FROM items WHERE {WORK} AND {OPEN}"
"""Open work: what the check table shows without `show_all`."""

UPSERT_SEAT = """
    INSERT INTO seats (
        name, lane, status, owner, turn, task, item, since, updated_at, model, billing, context_used,
        context_window, session_id, session_tokens, session_cost_usd, session_booked_usd, turn_started_at,
        waiting_on, turn_reconciled_at, silent_since, epoch, lease_until, said, said_at, turn_ended_at
    ) VALUES (
        :name, :lane, :status, :owner, :turn, :task, :item, :since, :updated_at, :model, :billing,
        :context_used, :context_window, :session_id, :session_tokens, :session_cost_usd, :session_booked_usd,
        :turn_started_at, :waiting_on, :turn_reconciled_at, :silent_since, :epoch, :lease_until, :said,
        :said_at, :turn_ended_at
    )
    ON CONFLICT (name) DO UPDATE SET
        lane = excluded.lane, status = excluded.status, owner = excluded.owner, turn = excluded.turn,
        task = excluded.task, item = excluded.item, since = excluded.since, updated_at = excluded.updated_at,
        model = excluded.model, billing = excluded.billing, context_used = excluded.context_used,
        context_window = excluded.context_window, session_id = excluded.session_id,
        session_tokens = excluded.session_tokens, session_cost_usd = excluded.session_cost_usd,
        session_booked_usd = excluded.session_booked_usd, turn_started_at = excluded.turn_started_at,
        waiting_on = excluded.waiting_on, turn_reconciled_at = excluded.turn_reconciled_at,
        silent_since = excluded.silent_since, epoch = excluded.epoch, lease_until = excluded.lease_until,
        said = excluded.said, said_at = excluded.said_at, turn_ended_at = excluded.turn_ended_at
"""

SEAT_DEFAULTS: dict[str, Any] = {
    "lane": None, "status": "free", "owner": None, "turn": "idle", "task": None, "item": None,
    "model": None, "billing": None, "context_used": None, "context_window": None, "session_id": None,
    "session_tokens": None, "session_cost_usd": 0.0, "session_booked_usd": 0.0, "turn_started_at": None,
    "waiting_on": None, "turn_reconciled_at": None, "silent_since": None, "epoch": 0, "lease_until": None,
    "said": None, "said_at": None, "turn_ended_at": None,
}  # fmt: skip

# Scott's hold follows the mode of the item a seat holds: `manual` hands it to him, `auto` to Josui.
MANUAL_OWNER = "Scott"
OCCUPY_SEAT = """
    UPDATE seats SET
        status = CASE WHEN :item IS NULL THEN 'free' ELSE 'busy' END,
        since = CASE WHEN (status = 'busy') != (:item IS NOT NULL) THEN :at ELSE since END,
        item = :item,
        owner = :owner
    WHERE name = :seat
"""
"""A seat row's status, item and owner, as its open item says. Not a write by the seat: `updated_at`
and `silent_since` stay as the seat left them."""
OCCUPANCY_FIELDS = frozenset({"seat", "state", "wrap", "mode"})
"""The item fields a seat row's occupancy follows: a write to any of them occupies its seats anew."""
SEATLESS = frozenset({State.QUEUED, State.PROPOSED, State.TRIAGE})
"""States an item waits in for a seat, so it holds none."""

WRITE_CHECK = """
    INSERT INTO ci_checks (repo, sha, key, name, verdict, run, url, source, updated_at, received_at)
    VALUES (:repo, :sha, :key, :name, :verdict, :run, :url, :source, :updated_at, :received_at)
    ON CONFLICT (repo, sha, key) DO UPDATE SET
        name = excluded.name, verdict = excluded.verdict, run = excluded.run, url = excluded.url,
        source = excluded.source, updated_at = excluded.updated_at, received_at = excluded.received_at
    WHERE excluded.run > ci_checks.run
       OR (excluded.run = ci_checks.run AND (
           excluded.updated_at > ci_checks.updated_at
           OR (excluded.updated_at = ci_checks.updated_at AND ci_checks.verdict = 'pending')))
"""
"""A newer run (or re-run) always wins and an older one never does. Within one run the newest forge
time wins, so a late `in_progress` never undoes a `completed`; at the same second a verdict beats
pending."""

DELIVERY_TTL = timedelta(days=7)
"""How long a delivery id is remembered. Processing is idempotent, so an older redelivery is harmless."""
CI_TTL = timedelta(days=30)
"""How long a commit's checks are kept after their last delivery. Nobody waits on a month-old commit."""

ITEM_FILTERS = (
    "state", "seat", "lane", "kind", "mode", "parent", "subject_key", "ref", "learned", "memorized"
)  # fmt: skip
ITEM_JSON = ("after", "extra")
ITEM_BOOL = ("memorized",)
TIMESTAMP_FOR_STATE = {State.ASSIGNED: "assigned_at", State.QUEUED: "queued_at"}
REOPENING = frozenset({State.QUEUED, State.ASSIGNED, State.WORKING, State.BLOCKED})
"""The open-work states a move to clears a landed item's landed_at (`_unlanded`)."""


class Conflict(Exception):
    """A write that would break a uniqueness rule (id, subject_key, one item per seat, one release in
    flight per repo), a parent closed while a child is open, or an item or seat not in a state for
    it. `code` says which, where a client acts on it; a stale-session one names the seat's current
    `session`, None once the Desk ended it."""

    def __init__(self, message: str, code: str | None = None, session: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.session = session


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 5000")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


def schema_version(conn: sqlite3.Connection) -> int:
    exists = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'schema_version'")
    if exists.fetchone() is None:
        return 0
    return int(conn.execute("SELECT coalesce(max(version), 0) FROM schema_version").fetchone()[0])


def migrate(conn: sqlite3.Connection) -> int:
    """Apply every migration past the recorded version, each in its own transaction."""
    version = schema_version(conn)
    for number, script in enumerate(MIGRATIONS[version:], start=version + 1):
        with transaction(conn):
            for statement in filter(str.strip, script.split(";")):
                conn.execute(statement)
            conn.execute("INSERT INTO schema_version (version, applied_at) VALUES (?, ?)", (number, now()))
    return len(MIGRATIONS)


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


# Items


def decode(row: sqlite3.Row) -> dict[str, Any]:
    """An items row as the API's Item: JSON columns parsed, flags as bool."""
    item = dict(row)
    for key in ITEM_JSON:
        item[key] = json.loads(item[key])
    for key in ITEM_BOOL:
        item[key] = bool(item[key])
    return item


def _encode(item: dict[str, Any]) -> dict[str, Any]:
    out = dict(item)
    for key in ITEM_JSON:
        out[key] = json.dumps(out[key] if out[key] is not None else ITEM_DEFAULTS[key])
    for key in ITEM_BOOL:
        out[key] = int(bool(out[key]))
    return out


def _unknown(fields: dict[str, Any]) -> None:
    unknown = set(fields) - set(ITEM_DEFAULTS) - {"id", "state", "created_at", "updated_at"}
    if unknown:
        raise ValueError(f"not item columns: {', '.join(sorted(unknown))}")


def get_item(conn: sqlite3.Connection, item_id: str) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT *, {VERSION} FROM items WHERE id = ?", (item_id,)).fetchone()
    return decode(row) if row else None


CLEARING = """
    SELECT id FROM items WHERE seat = ? AND wrap = 'clear-requested' ORDER BY updated_at DESC, id DESC LIMIT 1
"""
"""The item whose CC-DONE asked the seat's own /clear, open or closed since: until the new session
clears it, the seat still remembers that work and takes no other."""


def clearing(conn: sqlite3.Connection, seat: str) -> str | None:
    """The item on the seat waiting for the seat's own /clear (CLEARING), or None."""
    row = conn.execute(CLEARING, (seat,)).fetchone()
    return str(row[0]) if row else None


def seat_holder(conn: sqlite3.Connection, seat: str, other_than: str | None = None) -> str | None:
    """The open item the seat holds, other than `other_than`; a seat holds at most one."""
    row = conn.execute(
        f"SELECT id FROM items WHERE seat = ? AND id IS NOT ? AND {OPEN}", (seat, other_than)
    ).fetchone()
    return str(row[0]) if row else None


def list_items(
    conn: sqlite3.Connection, limit: int = -1, offset: int = 0, **filters: Any
) -> list[dict[str, Any]]:
    """Items matching every filter given (ITEM_FILTERS); newest first. `state` is one state or a list
    of them, any of which matches; `learned` true means a Learned line is recorded. A limit of -1 is
    SQLite's no limit."""
    params = {key: filters.get(key) for key in ITEM_FILTERS}
    state = params["state"]
    if state is not None:
        params["state"] = json.dumps([state] if isinstance(state, str) else list(state))
    rows = conn.execute(LIST_ITEMS, {**params, "limit": limit, "offset": offset})
    return [decode(row) for row in rows]


def next_id(conn: sqlite3.Connection) -> str:
    """a<N+1> over the highest a<N> whose N is all digits (a12x is not a12), from the items_number index."""
    highest = conn.execute(
        "SELECT max(CAST(substr(id, 2) AS INTEGER)) FROM items INDEXED BY items_number"
        " WHERE id GLOB 'a[0-9]*' AND id NOT GLOB 'a*[^0-9]*'"
    ).fetchone()[0]
    return f"a{(highest or 0) + 1}"


def _stamp(fields: dict[str, Any], at: str) -> dict[str, Any]:
    """The timestamps a state or wrap change implies, unless the caller set them."""
    stamped = {"updated_at": at}
    state = fields.get("state")
    if state in TIMESTAMP_FOR_STATE:
        stamped[TIMESTAMP_FOR_STATE[state]] = at
    if state in CLOSED:
        stamped["closed_at"] = at
    if fields.get("wrap") == Wrap.CLEARED:
        stamped["cleared_at"] = at
    return {**stamped, **fields}


def record_event(
    conn: sqlite3.Connection, item_id: str, actor: str, source: str, patch: dict[str, Any]
) -> None:
    """One event in the item's history; the caller holds the transaction. It moves the item's version."""
    conn.execute(
        "INSERT INTO events (item_id, at, actor, source, patch) VALUES (?, ?, ?, ?, ?)",
        (item_id, patch.get("updated_at") or now(), actor, source, json.dumps(patch, default=str)),
    )


def link_subject(conn: sqlite3.Connection, key: str, item_id: str, actor: str, move: bool = True) -> bool:
    """The subject belongs to the item (LINK); the caller holds the transaction. True when the link is
    new to the item."""
    return (
        conn.execute(LINK, {"key": key, "item": item_id, "at": now(), "by": actor, "move": move}).rowcount > 0
    )


def record_link(conn: sqlite3.Connection, item_id: str, key: str, actor: str, source: str) -> None:
    """A new link in the item's history, the event `{"linked": key}`: what a write's own event, naming
    its subject_key or `pr`, says for the links it makes."""
    record_event(conn, item_id, actor, source, {"linked": key})


def linked_item(conn: sqlite3.Connection, key: str) -> str | None:
    """The id of the item that owns the subject, by the link table."""
    row = conn.execute("SELECT item_id FROM item_subjects WHERE subject_key = ?", (key,)).fetchone()
    return str(row[0]) if row else None


def subjects_of(conn: sqlite3.Connection, item_id: str) -> list[str]:
    """Every subject the item owns, in the order they were linked."""
    rows = conn.execute(
        "SELECT subject_key FROM item_subjects WHERE item_id = ? ORDER BY linked_at, subject_key", (item_id,)
    )
    return [str(row[0]) for row in rows]


def _link(conn: sqlite3.Connection, item_id: str, fields: dict[str, Any], actor: str) -> None:
    """Keep the link table with the columns a write sets: its own subject_key, unless another item
    owns it, and the `pr` it names, which moves to it."""
    if fields.get("subject_key"):
        link_subject(conn, fields["subject_key"], item_id, actor, move=False)
    if fields.get("pr"):
        link_subject(conn, fields["pr"], item_id, actor)


def _taken(conn: sqlite3.Connection, fields: dict[str, Any]) -> str | None:
    """Which item already holds the new item's id or subject_key, said so a client can find it."""
    if get_item(conn, fields["id"]) is not None:
        return f"id {fields['id']} is taken"
    key = fields.get("subject_key")
    row = conn.execute("SELECT id FROM items WHERE subject_key = ?", (key,)).fetchone() if key else None
    return f"subject_key {key} is taken by {row[0]}" if row else None


def is_open(item: dict[str, Any]) -> bool:
    """Neither closed nor cleared: what OPEN selects."""
    return item["state"] not in CLOSED and item["wrap"] != Wrap.CLEARED


def open_children(conn: sqlite3.Connection, item_id: str) -> list[str]:
    """The ids of the item's open children, oldest id first."""
    return [str(row[0]) for row in conn.execute(OPEN_CHILDREN, (item_id,))]


def unshipped(conn: sqlite3.Connection, item: dict[str, Any]) -> Conflict | None:
    """Why the item may not close as it would, or None: a child is open (children-open); a release it
    opened is in flight (release-in-flight); or, closing it done, a repo still owes a merged release
    (unreleased): the last release it opened there did not merge, or, for a parent a split made, a done
    child's PR shipped there and no release of the parent has merged there. A parent whose work spans
    repos has one release per repo, and closes done only once every one has merged."""
    if children := open_children(conn, item["id"]):
        return Conflict(
            f"{item['id']} has open children ({', '.join(children)}): it closes when they do", "children-open"
        )
    latest = conn.execute(LATEST_RELEASES, (item["id"],)).fetchall()
    if flying := [row["lease"] for row in latest if row["flying"]]:
        why = f"{item['id']} has a release in flight ({', '.join(flying)}): it closes once that merges"
        return Conflict(why, "release-in-flight")
    owed = (
        [row[0] for row in conn.execute(UNRELEASED, {"id": item["id"]})]
        if item["state"] == State.DONE
        else []
    )
    if owed:
        why = f"{item['id']} is not released in {', '.join(owed)}: it closes done once a release there merges"
        return Conflict(f"{why} (or close it wontdo)", "unreleased")
    return None


def _parentage(conn: sqlite3.Connection, current: dict[str, Any], after: dict[str, Any], actor: str) -> None:
    """A parent closes only when its children and its releases have: a write that would close (or
    clear) an item `unshipped` refuses raises that Conflict, whoever makes it. A child that opens again
    under a closed parent opens the parent, as new work under a done outcome does (outcomes.resolve)."""
    if is_open(current) and not is_open(after) and (refused := unshipped(conn, after)):
        raise refused
    parent = get_item(conn, after["parent"]) if after["parent"] and is_open(after) else None
    if parent and not is_open(current) and not is_open(parent):
        update_item(
            conn, parent["id"], {"state": State.WORKING, "wrap": None, "result": None}, actor, "child"
        )


def _seal(conn: sqlite3.Connection, current: dict[str, Any], patch: dict[str, Any]) -> None:
    """An item shipped in a merged release stays as it closed: any change of state out of a closed one
    is Conflict (sealed), whoever makes it, admins included. Follow-up work is a new issue that links
    to it; an item closed with no merged release (wontdo, done with no PR) opens again as before."""
    state = patch.get("state", current["state"])
    if (
        current["state"] in CLOSED
        and state != current["state"]
        and (shipped := release_of(conn, current["id"]))
    ):
        raise Conflict(f"shipped in {shipped}; file a new issue that links to it", "sealed")


def _seated(current: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    """The patch, with the rule that a waiting item holds no seat: a move to a SEATLESS state drops the
    seat, and giving a waiting item a seat assigns it."""
    state, seat = fields.get("state", current["state"]), fields.get("seat", current["seat"])
    if seat is None or state not in SEATLESS:
        return fields
    if "state" in fields:
        return {**fields, "seat": None}
    return {**fields, "state": State.ASSIGNED}


def _busy(conn: sqlite3.Connection, item: dict[str, Any]) -> None:
    """Raise Conflict (busy) when the item would be a second open item on its seat."""
    if not item["seat"] or item["state"] in CLOSED or item["wrap"] == Wrap.CLEARED:
        return
    holder = seat_holder(conn, item["seat"], item["id"])
    if holder is not None:
        raise Conflict(f"seat {item['seat']!r} is busy with {holder}", "busy")


def occupy(conn: sqlite3.Connection, seat: str | None, at: str | None = None) -> None:
    """Set the seat row's status, item and owner from the open item it holds (OCCUPY_SEAT); the caller
    holds the transaction. Every item write that can move a seat calls it, so the row never disagrees."""
    if seat is None:
        return
    row = conn.execute(f"SELECT id, mode FROM items WHERE seat = ? AND {OPEN}", (seat,)).fetchone()
    owner = MANUAL_OWNER if row and row["mode"] == "manual" else None
    held = row["id"] if row else None
    conn.execute(OCCUPY_SEAT, {"seat": seat, "item": held, "owner": owner, "at": at or now()})


def insert_item(conn: sqlite3.Connection, fields: dict[str, Any], actor: str, source: str = "api") -> str:
    """Insert one item; the caller holds the transaction. Raises Conflict on a taken id or subject_key,
    or a seat that already holds an open item."""
    fields = dict(fields)
    at = fields.pop("at", None) or now()
    _unknown(fields)
    fields.setdefault("id", next_id(conn))
    fields.setdefault("state", State.QUEUED)
    fields.setdefault("created_at", at)
    if fields["state"] == State.BLOCKED and fields.get("blocked_on") is None:
        fields["blocked_on"] = _waits_on(fields.get("mode"))
    fields = _stamp(_seated({**ITEM_DEFAULTS, **fields}, _asked(fields, actor, at)), at)
    _busy(conn, {**ITEM_DEFAULTS, **fields})
    try:
        conn.execute(INSERT_ITEM, _encode({**ITEM_DEFAULTS, **fields}))
    except sqlite3.IntegrityError as error:
        raise Conflict(_taken(conn, fields) or str(error)) from error
    record_event(conn, fields["id"], actor, source, fields)
    _link(conn, fields["id"], fields, actor)
    occupy(conn, fields.get("seat"), at)
    return str(fields["id"])


def update_item(
    conn: sqlite3.Connection, item_id: str, fields: dict[str, Any], actor: str, source: str = "api"
) -> None:
    """Apply a patch to the stored row; the caller holds the transaction. KeyError if no such item.
    Conflict (busy) when it would give a seat a second open item, (children-open, release-in-flight,
    unreleased) when it would close an item before its children and its releases (`_parentage`),
    (sealed) when it would move a shipped item out of its closed state (`_seal`). The
    seats it leaves and takes are occupied anew (`occupy`)."""
    found = get_item(conn, item_id)
    if found is None:
        raise KeyError(item_id)
    current = {key: value for key, value in found.items() if key != "version"}
    at, patch = fields.get("at") or now(), {key: value for key, value in fields.items() if key != "at"}
    _unknown(patch)
    patch = _stamp(
        _blocking(
            current, _seated(current, _unlanded(current, _reopened(current, _asked(patch, actor, at))))
        ),
        at,
    )
    after = {**current, **patch, "id": item_id}
    _busy(conn, after)
    _seal(conn, current, patch)
    _parentage(conn, current, after, actor)
    try:
        conn.execute(UPDATE_ITEM, _encode(after))
    except sqlite3.IntegrityError as error:
        raise Conflict(str(error)) from error
    record_event(conn, item_id, actor, source, patch)
    _link(conn, item_id, patch, actor)
    for seat in dict.fromkeys((current["seat"], after["seat"]) if set(patch) & OCCUPANCY_FIELDS else ()):
        occupy(conn, seat, at)


def _asked(patch: dict[str, Any], actor: str, at: str) -> dict[str, Any]:
    """A question set names who asked it and when; one cleared (null or blank) takes both with it."""
    if "question" not in patch:
        return patch
    question = (patch["question"] or "").strip() or None
    return {**patch, "question": question, "question_by": question and actor, "question_at": question and at}


def _reopened(current: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """A cleared item a patch moves to an open state opens again: the cleared wrap goes, or every OPEN
    query (NEEDS YOU, the stranded PRs, the waits) would still read it closed (a2405). Its seat goes
    too unless the patch names one: the /clear that cleared it left the seat remembering nothing."""
    state = patch.get("state")
    if current["wrap"] != Wrap.CLEARED or state is None or state in CLOSED or "wrap" in patch:
        return patch
    return {"seat": None, **patch, "wrap": None}


def _unlanded(current: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """A landed or closed item a patch moves back to open work (queued, assigned, working or blocked)
    is no longer landed: its stale landed_at goes, or the board would still ask for a wrap of a seat
    that is working it (a2466). A block clears it even on an item already blocked (a2577); any other
    patch that leaves the state where it was, or that sets landed_at itself, keeps it."""
    state = patch.get("state")
    if (
        not current["landed_at"]
        or state not in REOPENING
        or (state == current["state"] and state != State.BLOCKED)
        or "landed_at" in patch
    ):
        return patch
    return {**patch, "landed_at": None}


def _waits_on(mode: str | None) -> BlockedOn:
    """Who a block that names nobody waits on: Scott for his manual work, as dispatch.who_acts reads
    it, else Prime."""
    return BlockedOn.SCOTT if mode == Mode.MANUAL else BlockedOn.PRIME


def _blocking(current: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    """Who the item waits on moves with its block: a move to blocked that names nobody, or a blocked
    item handed to Scott that names nobody, waits on `_waits_on` its mode, and a move out of blocked
    waits on no one. Conflict (not-blocked) for a `blocked_on` on an item that stays out of blocked."""
    state = patch.get("state", current["state"])
    if state != State.BLOCKED:
        if patch.get("blocked_on") is not None:
            raise Conflict(f"{current['id']} is {state}: only a blocked item waits on someone", "not-blocked")
        return {**patch, "blocked_on": None} if current.get("blocked_on") is not None else patch
    handed = patch.get("mode") == Mode.MANUAL and current.get("mode") != Mode.MANUAL
    if (patch.get("state") == State.BLOCKED or handed) and "blocked_on" not in patch:
        return {**patch, "blocked_on": _waits_on(patch.get("mode", current.get("mode")))}
    return patch


def expire_proposed(conn: sqlite3.Connection) -> list[str]:
    """Abandon proposed children past expires_at that Josui never promoted.

    Reads call this, so it writes only when something is due: the check is one
    lookup on the items_state index, outside any transaction.
    """
    at = now()
    due = "SELECT 1 FROM items WHERE state = 'proposed' AND expires_at < ? LIMIT 1"
    if conn.execute(due, (at,)).fetchone() is None:
        return []
    with transaction(conn):
        rows = conn.execute(
            "SELECT id FROM items WHERE state = ? AND expires_at IS NOT NULL AND expires_at < ?",
            (State.PROPOSED, at),
        ).fetchall()
        for row in rows:
            update_item(conn, row[0], {"state": State.ABANDONED, "note": "expired unpromoted"}, "desk")
    return [row[0] for row in rows]


STEERED_BY_OTHER = """
SELECT 1 FROM events WHERE item_id = ? AND actor != ?
AND (json_type(patch, '$.lane') IS NOT NULL OR json_type(patch, '$.mode') IS NOT NULL) LIMIT 1
"""


def last_event(conn: sqlite3.Connection, item_id: str) -> int:
    """The item's newest event seq: a version that moves with every write to the row."""
    row = conn.execute("SELECT MAX(seq) FROM events WHERE item_id = ?", (item_id,)).fetchone()
    return int(row[0] or 0)


def events(conn: sqlite3.Connection, item_id: str, after: int = 0, limit: int = 200) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM events WHERE item_id = ? AND seq > ? ORDER BY seq LIMIT ?", (item_id, after, limit)
    )
    return [{**dict(row), "patch": json.loads(row["patch"])} for row in rows]


def latest_events(conn: sqlite3.Connection, item_id: str, limit: int) -> list[dict[str, Any]]:
    """The item's newest `limit` events, newest first."""
    rows = conn.execute("SELECT * FROM events WHERE item_id = ? ORDER BY seq DESC LIMIT ?", (item_id, limit))
    return [{**dict(row), "patch": json.loads(row["patch"])} for row in rows]


def steered_by_other(conn: sqlite3.Connection, item_id: str, actor: str) -> bool:
    """Whether anyone but `actor` ever set the item's lane or mode, null included."""
    row = conn.execute(STEERED_BY_OTHER, (item_id, actor)).fetchone()
    return row is not None


def count_open(conn: sqlite3.Connection) -> int:
    """How many items the check table shows without `show_all`."""
    return int(conn.execute(COUNT_OPEN).fetchone()[0])


def check(conn: sqlite3.Connection, show_all: bool = False, limit: int = -1) -> list[dict[str, Any]]:
    """The check table's items, whole, with `since` (when each entered its state) and
    `result_or_blocker`: blocked first, then newest, at most `limit` rows (-1: all). Only open items
    unless `show_all`: a closed item, or a cleared one, is history."""
    query = CHECK_ALL if show_all else CHECK_ACTIVE
    return [
        {
            **item,
            "result_or_blocker": item["blocked_reason"] if item["state"] == State.BLOCKED else item["result"],
        }
        for item in (decode(row) for row in conn.execute(query, {"limit": limit}))
    ]


# Seats


def list_seats(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute("SELECT * FROM seats ORDER BY name")]


def get_seat(conn: sqlite3.Connection, name: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM seats WHERE name = ?", (name,)).fetchone()
    return dict(row) if row else None


def record_session(conn: sqlite3.Connection, seat: str, session_id: str, epoch: int) -> None:
    """Record that the seat registered the session; the caller holds the transaction."""
    conn.execute(
        "INSERT OR IGNORE INTO seat_sessions (seat, session_id, epoch, started_at) VALUES (?, ?, ?, ?)",
        (seat, session_id, epoch, now()),
    )


def had_session(conn: sqlite3.Connection, seat: str, session_id: str) -> bool:
    """The seat registered the session at some time."""
    found = conn.execute("SELECT 1 FROM seat_sessions WHERE seat = ? AND session_id = ?", (seat, session_id))
    return found.fetchone() is not None


def write_seat(conn: sqlite3.Connection, name: str, fields: dict[str, Any]) -> dict[str, Any]:
    """Create or patch a seat row; the caller holds the transaction.

    `since` moves when `status` does, `turn_started_at` when the turn goes active, `turn_ended_at` when it
    goes idle, `said_at` when `said` is sent; callers set none of them. A new turn or a /clear (task back
    to null) drops `waiting_on`, unless the same write sets it; only a /clear drops `said`.
    Any write clears `silent_since`, unless the same write sets it: a write proves the seat alive.
    """
    at = now()
    current = get_seat(conn, name) or {**SEAT_DEFAULTS, "status": None, "since": at}
    seat = {
        **SEAT_DEFAULTS, **current, **_seat_drops(fields), "silent_since": None, **fields,
        **_seat_stamps(current, fields, at), "name": name, "updated_at": at,
    }  # fmt: skip
    seat["status"] = seat["status"] or SEAT_DEFAULTS["status"]
    conn.execute(UPSERT_SEAT, seat)
    return seat


def _seat_drops(fields: dict[str, Any]) -> dict[str, Any]:
    """What a seat write forgets: a new turn, `waiting_on` and the reconcile mark; a /clear (task back
    to null), `waiting_on` and `said`."""
    active = fields.get("turn") == "active"
    cleared = "task" in fields and fields["task"] is None
    return {
        **({"waiting_on": None} if active or cleared else {}),
        **({"said": None, "said_at": None} if cleared else {}),
        **({"turn_reconciled_at": None} if active else {}),
    }


def _seat_stamps(current: dict[str, Any], fields: dict[str, Any], at: str) -> dict[str, Any]:
    """The times a seat write moves: `since` with status, the turn's start and end, `said_at`."""
    turn = fields.get("turn")
    moved = (
        ("since", "status" in fields and fields["status"] != current["status"]),
        ("turn_started_at", turn == "active" and current["turn"] != "active"),
        ("turn_ended_at", turn == "idle" and current["turn"] == "active"),
        ("said_at", bool(fields.get("said"))),
    )
    return {key: at for key, applies in moved if applies}


# Identities and keys


def get_identity(conn: sqlite3.Connection, name: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM identities WHERE name = ?", (name,)).fetchone()
    return dict(row) if row else None


def list_identities(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    return [dict(row) for row in conn.execute("SELECT * FROM identities ORDER BY name")]


def set_role(conn: sqlite3.Connection, name: str, role: str) -> None:
    conn.execute("UPDATE identities SET role = ? WHERE name = ?", (role, name))


def create_identity(conn: sqlite3.Connection, name: str, role: str) -> dict[str, Any]:
    """A new identity, or a retired one brought back under its name: enabled again, with this role
    and none of its old keys (they stay revoked)."""
    identity = {"name": name, "role": role, "created_at": now(), "disabled_at": None}
    try:
        conn.execute(
            "INSERT INTO identities (name, role, created_at) VALUES (:name, :role, :created_at)", identity
        )
    except sqlite3.IntegrityError as error:
        revived = conn.execute(
            "UPDATE identities SET role = :role, disabled_at = NULL"
            " WHERE name = :name AND disabled_at IS NOT NULL",
            identity,
        )
        if not revived.rowcount:
            raise Conflict(f"identity {name!r} exists") from error
        return dict(conn.execute("SELECT * FROM identities WHERE name = ?", (name,)).fetchone())
    return identity


def retire_identity(conn: sqlite3.Connection, name: str) -> dict[str, Any] | None:
    """Retire an identity: disabled, every key and MCP code revoked, and its seat off the board, so a
    seat its host removed stops showing as missing. Its items and events keep its name. None when
    there is no such identity; Conflict when its seat still holds open work. Idempotent."""
    identity = get_identity(conn, name)
    if identity is None:
        return None
    held = conn.execute(f"SELECT id FROM items WHERE seat = ? AND {OPEN} ORDER BY id", (name,)).fetchall()
    if held:
        raise Conflict(f"{name} holds {', '.join(row[0] for row in held)}: close or move it first", "busy")
    stamp = now()
    conn.execute("UPDATE identities SET disabled_at = coalesce(disabled_at, ?) WHERE name = ?", (stamp, name))
    for table in ("api_keys", "mcp_codes"):
        revoke = f"UPDATE {table} SET revoked_at = ? WHERE identity = ? AND revoked_at IS NULL"
        conn.execute(revoke, (stamp, name))
    conn.execute("DELETE FROM seats WHERE name = ?", (name,))
    return get_identity(conn, name)


def insert_key(conn: sqlite3.Connection, key_id: str, identity: str, digest: str, label: str | None) -> None:
    conn.execute(
        "INSERT INTO api_keys (key_id, identity, secret_sha256, label, created_at) VALUES (?, ?, ?, ?, ?)",
        (key_id, identity, digest, label, now()),
    )


def get_key(conn: sqlite3.Connection, key_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT key_id, identity, label, created_at, revoked_at, last_used_at FROM api_keys WHERE key_id = ?",
        (key_id,),
    ).fetchone()
    return dict(row) if row else None


def list_keys(conn: sqlite3.Connection, identity: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT key_id, identity, label, created_at, revoked_at, last_used_at FROM api_keys"
        " WHERE identity = ? ORDER BY created_at",
        (identity,),
    )
    return [dict(row) for row in rows]


def revoke_key(conn: sqlite3.Connection, key_id: str) -> None:
    conn.execute(
        "UPDATE api_keys SET revoked_at = ? WHERE key_id = ? AND revoked_at IS NULL", (now(), key_id)
    )


def key_owner(conn: sqlite3.Connection, key_id: str) -> sqlite3.Row | None:
    """The live key's digest and its identity, or None for an unknown, revoked or disabled one."""
    return conn.execute(
        "SELECT k.secret_sha256, k.last_used_at, i.name, i.role"
        " FROM api_keys k JOIN identities i ON i.name = k.identity"
        " WHERE k.key_id = ? AND k.revoked_at IS NULL AND i.disabled_at IS NULL",
        (key_id,),
    ).fetchone()


def touch_key(conn: sqlite3.Connection, key_id: str) -> None:
    conn.execute("UPDATE api_keys SET last_used_at = ? WHERE key_id = ?", (now(), key_id))


# Web UI sign-ins


def insert_ui_session(conn: sqlite3.Connection, digest: str, key_id: str, expires_at: str) -> None:
    """Store a sign-in by its id's digest, and drop the ones that have run out."""
    at = now()
    conn.execute("DELETE FROM ui_sessions WHERE expires_at <= ?", (at,))
    conn.execute(
        "INSERT INTO ui_sessions (id_sha256, key_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
        (digest, key_id, at, expires_at),
    )


def ui_session_owner(conn: sqlite3.Connection, digest: str) -> sqlite3.Row | None:
    """The identity a live sign-in belongs to, or None for an unknown or expired one, or one whose key
    was revoked or whose identity was disabled since."""
    return conn.execute(
        "SELECT i.name, i.role, k.key_id FROM ui_sessions s"
        " JOIN api_keys k ON k.key_id = s.key_id JOIN identities i ON i.name = k.identity"
        " WHERE s.id_sha256 = ? AND s.expires_at > ? AND k.revoked_at IS NULL AND i.disabled_at IS NULL",
        (digest, now()),
    ).fetchone()


def delete_ui_session(conn: sqlite3.Connection, digest: str) -> None:
    """End the web UI session whose id hashes to `digest` (sign-out); no row, no change."""
    conn.execute("DELETE FROM ui_sessions WHERE id_sha256 = ?", (digest,))


# Webhooks and CI


def record_delivery(conn: sqlite3.Connection, source: str, digest: str, event: str) -> bool:
    """Remember a delivery; the caller holds the transaction. False when it was already processed."""
    at = now()
    forget = (datetime.now(UTC) - DELIVERY_TTL).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute("DELETE FROM deliveries WHERE received_at < ?", (forget,))
    cursor = conn.execute(
        "INSERT OR IGNORE INTO deliveries (source, digest, event, received_at) VALUES (?, ?, ?, ?)",
        (source, digest, event, at),
    )
    return cursor.rowcount == 1


def delivery_seen(conn: sqlite3.Connection, source: str, digest: str) -> bool:
    """Whether this signed delivery was already processed, read before any write to skip the forge's
    API for a replay; record_delivery stays the transactional guard."""
    found = conn.execute("SELECT 1 FROM deliveries WHERE source = ? AND digest = ?", (source, digest))
    return found.fetchone() is not None


def write_check(conn: sqlite3.Connection, check: dict[str, Any]) -> None:
    """Store one check and forget checks past CI_TTL; the caller holds the transaction."""
    forget = (datetime.now(UTC) - CI_TTL).strftime("%Y-%m-%dT%H:%M:%SZ")
    conn.execute("DELETE FROM ci_checks WHERE received_at < ?", (forget,))
    conn.execute(WRITE_CHECK, {**check, "received_at": now()})


def ci_checks(conn: sqlite3.Connection, repo: str, sha: str) -> list[dict[str, Any]]:
    """The commit's checks within CI_TTL; an expired one reads as gone before a write deletes it."""
    since = (datetime.now(UTC) - CI_TTL).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute(
        "SELECT name, verdict, url, updated_at FROM ci_checks"
        " WHERE repo = ? AND sha = ? AND received_at >= ? ORDER BY name, key",
        (repo, sha, since),
    )
    return [dict(row) for row in rows]


def item_by_subject(conn: sqlite3.Connection, subject_key: str) -> dict[str, Any] | None:
    row = conn.execute(f"SELECT *, {VERSION} FROM items WHERE subject_key = ?", (subject_key,)).fetchone()
    return decode(row) if row else None


# Marks


def get_mark(conn: sqlite3.Connection, name: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM marks WHERE name = ?", (name,)).fetchone()
    return dict(row) if row else None


def json_mark(conn: sqlite3.Connection, name: str) -> dict[str, Any]:
    """The mark's value read as a JSON object; {} when it is unset, not JSON, or not an object."""
    mark = get_mark(conn, name)
    try:
        found = json.loads(mark["value"]) if mark else {}
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def set_mark(conn: sqlite3.Connection, name: str, value: str, actor: str) -> None:
    conn.execute(
        "INSERT INTO marks (name, value, updated_at, updated_by) VALUES (?, ?, ?, ?)"
        " ON CONFLICT (name) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at,"
        " updated_by = excluded.updated_by",
        (name, value, now(), actor),
    )


def advance_mark(conn: sqlite3.Connection, name: str, seq: int, actor: str) -> bool:
    """Set the mark to an event seq unless it already holds a later one, in one statement, so two
    rounds racing can never move it back. A mark that is a time is replaced. True when it moved."""
    moved = conn.execute(
        "INSERT INTO marks (name, value, updated_at, updated_by) VALUES (?, ?, ?, ?)"
        " ON CONFLICT (name) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at,"
        " updated_by = excluded.updated_by"
        " WHERE marks.value GLOB '*[^0-9]*' OR marks.value = '' OR CAST(marks.value AS INTEGER) < ?",
        (name, str(seq), now(), actor, seq),
    )
    return moved.rowcount > 0


# Rule approvals


Head = tuple[str, int, str]
"""A PR's head: its repo (`owner/name`, lowercase), its number and its commit."""


def rule_approval(conn: sqlite3.Connection, head: Head) -> dict[str, Any] | None:
    """The approval asked for a PR's head, if one was."""
    row = conn.execute("SELECT * FROM rule_approvals WHERE repo = ? AND pr = ? AND sha = ?", head).fetchone()
    return dict(row) if row else None


def ask_rule_approval(conn: sqlite3.Connection, head: Head, summary: str, actor: str) -> dict[str, Any]:
    """Record the ask for a PR's head, once: a second ask for the same head changes nothing, and an
    unanswered ask for an older head is superseded, so Scott's answer to it approves nothing. The caller
    holds the transaction."""
    found = rule_approval(conn, head)
    repo, pr, sha = head
    if found is not None:
        return found
    conn.execute(
        "UPDATE rule_approvals SET state = 'superseded' WHERE repo = ? AND pr = ? AND state = 'pending'",
        (repo, pr),
    )
    made = conn.execute(
        "INSERT INTO rule_approvals (repo, pr, sha, summary, asked_at, asked_by) VALUES (?, ?, ?, ?, ?, ?)"
        " RETURNING *",
        (repo, pr, sha, summary, now(), actor),
    ).fetchone()
    return dict(made)


def rule_asks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every rule approval waiting on Scott's answer, sent or not, oldest first."""
    rows = conn.execute("SELECT * FROM rule_approvals WHERE state = 'pending' ORDER BY id").fetchall()
    return [dict(row) for row in rows]


def rule_sent(conn: sqlite3.Connection, approval: int, event: str) -> None:
    """Record the ask sent to his phone, while it still waits."""
    conn.execute(
        "UPDATE rule_approvals SET sent_at = ?, sent_event = ? WHERE id = ? AND state = 'pending'",
        (now(), event, approval),
    )


def rule_answered(conn: sqlite3.Connection, approval: int, approved: bool, by: str) -> bool:
    """Scott's answer, from his phone alone (phone.answer): whether it was still waiting."""
    state = "approved" if approved else "declined"
    moved = conn.execute(
        "UPDATE rule_approvals SET state = ?, answered_at = ?, answered_by = ?"
        " WHERE id = ? AND state = 'pending'",
        (state, now(), by, approval),
    )
    return moved.rowcount == 1


def rule_reruns(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every answered approval whose check has not been rerun yet."""
    rows = conn.execute(
        "SELECT * FROM rule_approvals"
        " WHERE state IN ('approved', 'declined') AND rerun_at IS NULL ORDER BY id"
    ).fetchall()
    return [dict(row) for row in rows]


def rule_rerun(conn: sqlite3.Connection, approval: int, error: str | None) -> None:
    conn.execute(
        "UPDATE rule_approvals SET rerun_at = ?, rerun_error = ? WHERE id = ?", (now(), error, approval)
    )
