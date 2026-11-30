"""Writing back to a source: the one exception to "the Desk only reads a forge".

The Desk reads every forge and writes to none, except a forge whose adapter is a forges.Writer:
one whose subjects are the owner's own, where the Desk's id belongs in the subject itself. Two
writes, both the adapter's, both idempotent (the adapter reads the subject first), and both outside
any transaction, so no write lock waits on the network:

- `name_subject`: an open item's own subject, once the item is trusted (its author writes, an approval
  stands, or Josui set it auto), gets "(aN)" at the end of its title. A webhook delivery names the
  subjects it brought as soon as it is applied; each sweep run names any still due.
- `finish_subject`: an item the Desk closed done (its stories all closed, or its PR merged) whose
  subject is still open is closed at the source, once: the item records `finished_at_source`, so a
  subject someone reopens after that is theirs and is not closed again. Each sweep run finishes any
  due.

A write that fails is logged and counted, never raised: it never fails a delivery or a run, and
the next run tries again, since what is due is read from the Desk's own rows each time.
"""

import json
import logging
import sqlite3
import urllib.error
from typing import Any

from . import store, subjects
from .forges import Forge, Token, Writer

LOG = logging.getLogger(__name__)

NAMING = f"""
    SELECT i.id, i.subject_key, s.title FROM items i JOIN subjects s ON s.subject_key = i.subject_key
    WHERE {subjects.OPEN} AND s.state = 'open'
      AND (json_extract(i.extra, '$.trusted') = 1 OR i.mode = 'auto')
      AND (:keys IS NULL OR i.subject_key IN (SELECT value FROM json_each(:keys)))
    ORDER BY i.id
"""
"""Open, trusted items whose own subject is open: those whose title lacks their id are due a name."""
FINISHING = """
    SELECT i.id, i.subject_key FROM items i JOIN subjects s ON s.subject_key = i.subject_key
    WHERE i.state = 'done' AND s.state = 'open' AND json_extract(i.extra, '$.finished_at_source') IS NULL
    ORDER BY i.id
"""
"""Items closed done whose own subject is open and that the Desk has not closed at the source yet."""
ACTOR = "desk"
SOURCE = "writeback"


def _failed(error: Exception) -> str:
    return f"HTTP {error.code}" if isinstance(error, urllib.error.HTTPError) else type(error).__name__


def _mine(forge: Forge, rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows if forge.locate(row["subject_key"]) is not None]


def name(
    conn: sqlite3.Connection, forge: Forge, token: Token, keys: list[str] | None = None
) -> tuple[list[str], list[str]]:
    """Put each due item's id in its subject's title, for `keys` or all of the forge's subjects.
    Returns (the ids written, what failed). Nothing for a forge that is not a Writer."""
    if not isinstance(forge, Writer):
        return [], []
    wanted = None if keys is None else json.dumps(keys)
    due = _mine(forge, conn.execute(NAMING, {"keys": wanted}).fetchall())
    written, errors = [], []
    for row in due:
        if f"({row['id']})".lower() in (row["title"] or "").lower():
            continue
        try:
            if forge.name_subject(row["subject_key"], row["id"], row["title"] or "", token):
                written.append(row["id"])
        except (OSError, ValueError) as error:
            errors.append(f"name {row['subject_key']}: {_failed(error)}")
            LOG.warning("could not name %s %s: %s", row["subject_key"], row["id"], errors[-1])
    return written, errors


def finish(conn: sqlite3.Connection, forge: Forge, token: Token) -> tuple[list[str], list[str]]:
    """Close at the source each due item's subject of this forge. Returns (the ids whose subject it
    closed, what failed). Nothing for a forge that is not a Writer."""
    if not isinstance(forge, Writer):
        return [], []
    written, errors = [], []
    for row in _mine(forge, conn.execute(FINISHING).fetchall()):
        try:
            wrote = forge.finish_subject(row["subject_key"], token)
        except (OSError, ValueError) as error:
            errors.append(f"finish {row['subject_key']}: {_failed(error)}")
            LOG.warning("could not finish %s %s: %s", row["subject_key"], row["id"], errors[-1])
            continue
        _finished(conn, row["id"])
        if wrote:
            written.append(row["id"])
    return written, errors


def _finished(conn: sqlite3.Connection, item_id: str) -> None:
    """Record that the item's subject is closed at the source (by the Desk, or found so), so it is
    never closed again; a closed item changes in no other way."""
    with store.transaction(conn):
        found = store.get_item(conn, item_id)
        if found is not None and "finished_at_source" not in found["extra"]:
            extra = {**found["extra"], "finished_at_source": store.now()}
            store.update_item(conn, item_id, {"extra": extra}, ACTOR, SOURCE)
