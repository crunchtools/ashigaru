"""Scott's approval of a change to his rules, asked on his phone and bound to one PR head.

sdlc's `scott-rules` check, run in the PR's repo, asks the Desk with the job's OIDC token (audience
AUDIENCE): GET /api/rule-approvals/{owner}/{repo}/{pr}?sha= reads whether that head is
approved, and POST to the same path with {"sha", "summary"} asks Scott once per head. The forge must
have signed the token (its adapter's `workflow_token`), and it must name this very repo, in the org the
Desk serves (the default forge's ASHIGARU_FORGE_ORG_<FORGE>); a Desk API key reads, but never asks.

Nothing here approves. The ask goes to Scott's phone with the Desk's other asks (phone.py), and only his
own answer there, "yes" or "no" with the ask's id, moves it (store.rule_answered); then the Desk reruns
the check (phone.rerun), so it reads the answer. A new head is a new ask: an approval never carries over.
"""

import dataclasses
import re
import sqlite3
from collections.abc import Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi import Path as PathParam
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field

from . import auth, store

AUDIENCE = "ashigaru"
CHECK = "scott-rules"
"""The check run the Desk reruns once Scott answers: sdlc's job, alone or under its workflow's name."""
SHA = re.compile(r"^[0-9a-f]{40}$")
OWNER = r"[A-Za-z0-9][A-Za-z0-9-]{0,38}"
NAME = r"[A-Za-z0-9._-]{1,100}"
SUMMARY = 4000
"""The longest summary an ask takes."""
SAID = 300
"""The most of the PR's summary his phone shows: a text, not the PR."""
ID = "r"
"""An approval's id on his phone is this and its number, apart from an item's `a`."""

bearer = HTTPBearer(auto_error=False, description="A CI job's OIDC token, or a Desk key to read.")


Workflow = Callable[[str], str | None]
"""The forge's check of a CI job's OIDC token: the repo it names, or None (AppForge.workflow_token)."""


class Asked(BaseModel):
    model_config = ConfigDict(extra="forbid")
    sha: str = Field(pattern=SHA.pattern, description="The PR's head commit: the approval is bound to it.")
    summary: str = Field(min_length=1, max_length=SUMMARY, description="What the change does, for his phone.")


class Approval(BaseModel):
    approved: bool = Field(description="Scott said yes on his phone to this very head.")
    asked: bool = Field(description="He has been asked about this head.")
    declined: bool = Field(description="He said no to this head.")


def shown(row: dict[str, Any] | None) -> Approval:
    state = row["state"] if row else None
    return Approval(approved=state == "approved", asked=row is not None, declined=state == "declined")


def ask_text(row: dict[str, Any]) -> str:
    """The text his phone gets: the repo, the PR and what it changes, and how to answer."""
    said = " ".join(row["summary"].split())
    said = said if len(said) <= SAID else said[: SAID - 1] + "…"
    return (
        f"Approve a change to your rules in {row['repo']} PR #{row['pr']} ({row['sha'][:7]})? {said}"
        f" Reply yes or no. ({ID}{row['id']})"
    )


def connection(request: Request) -> Any:
    conn = store.connect(request.app.state.db_path)
    try:
        yield conn
    finally:
        conn.close()


Conn = Annotated[sqlite3.Connection, Depends(connection)]


@dataclasses.dataclass(frozen=True)
class Caller:
    repo: str
    """The repo in the path, `owner/name`, lowercase."""
    oidc: bool
    """An OIDC token issued to that repo, which asks; else a Desk key, which only reads."""


def caller(
    request: Request,
    conn: Conn,
    owner: Annotated[str, PathParam(pattern=f"^{OWNER}$")],
    repo: Annotated[str, PathParam(pattern=f"^{NAME}$")],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
) -> Caller:
    """A Desk key (any identity) or the repo's own job's OIDC token; 401 for anything else, 403 for a
    token from another repo, 503 when the forge's signing keys cannot be read to tell."""
    token = credentials.credentials if credentials else ""
    if token.startswith(f"{auth.PREFIX}_"):
        if auth.authenticate(conn, token) is None:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing, unknown or revoked API key")
        return Caller(repo=f"{owner}/{repo}".lower(), oidc=False)
    oidc: Workflow | None = request.app.state.rule_oidc
    if oidc is None:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "the Desk serves no org's OIDC tokens")
    try:
        issued = oidc(token) if token else None
    except OSError as failed:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, f"could not check the token: {failed}"
        ) from failed
    if issued is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "not a CI job's OIDC token for the Desk")
    if issued != f"{owner}/{repo}".lower():
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"the token is {issued}'s, not {owner}/{repo}'s")
    return Caller(repo=issued, oidc=True)


Who = Annotated[Caller, Depends(caller)]
Pr = Annotated[int, PathParam(ge=1)]
router = APIRouter(tags=["rule approvals"])


@router.get("/api/rule-approvals/{owner}/{repo}/{pr}", responses={401: {}, 403: {}, 503: {}})
def read(conn: Conn, who: Who, pr: Pr, sha: Annotated[str, Query(pattern=SHA.pattern)]) -> Approval:
    """Whether Scott approved this PR's head on his phone. A Desk key or the repo's own OIDC token."""
    return shown(store.rule_approval(conn, (who.repo, pr, sha)))


@router.post("/api/rule-approvals/{owner}/{repo}/{pr}", responses={401: {}, 403: {}, 503: {}})
def ask(conn: Conn, who: Who, pr: Pr, body: Asked) -> Approval:
    """Ask Scott about this PR's head, once per head; his phone gets it on the next phone pass. The
    repo's own OIDC token only: a Desk key reads, and nobody approves here."""
    if not who.oidc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only the repo's own job asks Scott")
    with store.transaction(conn):
        row = store.ask_rule_approval(conn, (who.repo, pr, body.sha), body.summary, f"oidc:{who.repo}")
    return shown(row)
