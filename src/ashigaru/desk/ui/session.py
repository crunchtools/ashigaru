"""The web UI's sign-in: Scott pastes his own Desk API key once per device, and the browser holds a
session in a cookie. Every write from /ui needs one; reading needs only the front header.

Only a key whose identity is OWNER, an admin, signs in. A seat holds its own key, never his, so a seat
can read the board but cannot press anything. The cookie holds a random id, never the key: the Desk
stores the id's SHA-256 (auth.digest), so a copy of the database opens no session. It is HttpOnly,
Secure and SameSite=Strict under the __Host- prefix, and lasts LASTS. A session ends at sign-out, at
expiry, or when the key it signed in with is revoked or its identity disabled.

A write must also come from the page itself: its Origin names the Host it was sent to (`same_origin`).
"""

import secrets
import sqlite3
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from fastapi import Request, Response

from .. import auth, store
from ..model import Role

COOKIE = "__Host-desk-session"
OWNER = "Scott"
LASTS = timedelta(days=30)


def may_sign_in(caller: auth.Caller | None) -> bool:
    """Scott's own key: his identity, an admin."""
    return caller is not None and caller.name == OWNER and caller.admin


def open_session(conn: sqlite3.Connection, caller: auth.Caller) -> str:
    """Store a new session for the key `caller` signed in with; returns the id the cookie carries."""
    token = secrets.token_urlsafe(32)
    expires = (datetime.now(UTC) + LASTS).strftime("%Y-%m-%dT%H:%M:%SZ")
    with store.transaction(conn):
        store.insert_ui_session(conn, auth.digest(token), caller.key_id, expires)
    return token


def holder(conn: sqlite3.Connection, request: Request) -> auth.Caller | None:
    """Who the request's session belongs to, while it may act: None for no cookie, an unknown or
    expired session, or one whose key or identity has since lost the right to sign in."""
    token = request.cookies.get(COOKIE)
    row = store.ui_session_owner(conn, auth.digest(token)) if token else None
    found = auth.Caller(name=row["name"], role=Role(row["role"]), key_id=row["key_id"]) if row else None
    return found if may_sign_in(found) else None


def close_session(conn: sqlite3.Connection, request: Request) -> None:
    token = request.cookies.get(COOKIE)
    if token:
        with store.transaction(conn):
            store.delete_ui_session(conn, auth.digest(token))


def same_origin(request: Request) -> bool:
    """The request's Origin is https and names the host it was sent to: the form came from the Desk's
    own page. The Desk is served over TLS only, so a page on the same name over http is another
    origin."""
    origin, host = urlsplit(request.headers.get("origin", "")), request.headers.get("host", "")
    return bool(host) and origin.scheme == "https" and origin.netloc == host


def set_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        COOKIE,
        token,
        max_age=int(LASTS.total_seconds()),
        path="/",
        secure=True,
        httponly=True,
        samesite="strict",
    )


def clear_cookie(response: Response) -> None:
    response.delete_cookie(COOKIE, path="/", secure=True, httponly=True, samesite="strict")
