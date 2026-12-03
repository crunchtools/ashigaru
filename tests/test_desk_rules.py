"""Scott approves a change to his rules on his phone, and nothing else does: the scott-rules check asks
with its job's OIDC token, his answer is bound to the PR's head, and a new head asks again."""

import sqlite3
import time
import urllib.error
from collections.abc import Iterator
from email.message import Message
from http.client import FORBIDDEN, NOT_FOUND, OK, SERVICE_UNAVAILABLE, UNAUTHORIZED, UNPROCESSABLE_ENTITY
from pathlib import Path
from typing import Any, cast

import jwt
import pytest
from conftest import Keys
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from test_desk_phone import BRIDGE, ME, SCOTT, FakeRoom

from ashigaru.desk import phone, rules, store
from ashigaru.desk.api import create_app
from ashigaru.desk.forges import github, github_app

JOSUI, SEAT = "Josui Prime", "Exedore 1 - Max"
REPO, OTHER = "crunchtools/constitution", "crunchtools/sdlc"
PATH = f"/api/rule-approvals/{REPO}/12"
HEAD, NEXT = "a" * 40, "b" * 40
TOKENS = {"own": REPO, "other": OTHER}
"""The fake forge's check: a token, and the repo it was issued to."""
SAID = "Lets a seat skip the push hook on docs-only changes."


@pytest.fixture
def client(db: Path, conn: sqlite3.Connection) -> Iterator[TestClient]:
    app = create_app(db)
    app.state.rule_oidc = TOKENS.get
    with TestClient(app) as test_client:
        yield test_client


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def asked(client: TestClient, sha: str = HEAD, token: str = "own") -> Any:
    return client.post(PATH, headers=bearer(token), json={"sha": sha, "summary": SAID})


def state(client: TestClient, sha: str = HEAD, token: str = "own") -> dict[str, bool]:
    read = client.get(PATH, headers=bearer(token), params={"sha": sha})
    assert read.status_code == OK, read.text
    return dict(read.json())


class Reruns(list[tuple[str, str]]):
    def __call__(self, repo: str, sha: str) -> None:
        self.append((repo, sha))


def ran(db: Path, room: FakeRoom, again: phone.Rerun | None = None) -> dict[str, list[str]]:
    return phone.run(str(db), room, SCOTT, again)


@pytest.fixture
def room(db: Path) -> FakeRoom:
    found = FakeRoom()
    ran(db, found)  # the first pass only finds where the room is
    return found


NOTHING = {"approved": False, "asked": False, "declined": False}
WAITING = {"approved": False, "asked": True, "declined": False}
APPROVED = {"approved": True, "asked": True, "declined": False}
DECLINED = {"approved": False, "asked": True, "declined": True}


# Asking


def test_the_repos_own_job_asks_once_per_head(client: TestClient, conn: sqlite3.Connection) -> None:
    assert state(client) == NOTHING
    assert asked(client).json() == WAITING and asked(client).json() == WAITING
    assert len(store.rule_asks(conn)) == 1 and state(client) == WAITING


def test_a_token_from_another_repo_is_refused(client: TestClient, conn: sqlite3.Connection) -> None:
    assert asked(client, token="other").status_code == FORBIDDEN
    assert client.get(PATH, headers=bearer("other"), params={"sha": HEAD}).status_code == FORBIDDEN
    assert store.rule_asks(conn) == []


@pytest.mark.parametrize("headers", [{}, bearer("forged"), bearer("ash_nokey_nosecret")])
def test_no_token_or_a_bad_one_is_refused(client: TestClient, headers: dict[str, str]) -> None:
    sent = {"sha": HEAD, "summary": SAID}
    assert client.post(PATH, headers=headers, json=sent).status_code == UNAUTHORIZED
    assert client.get(PATH, headers=headers, params={"sha": HEAD}).status_code == UNAUTHORIZED


def test_without_an_org_no_oidc_token_is_taken(db: Path, conn: sqlite3.Connection) -> None:
    with TestClient(create_app(db)) as plain:
        assert asked(plain).status_code == SERVICE_UNAVAILABLE


@pytest.mark.parametrize("name", [JOSUI, SEAT, "ci"])
def test_a_desk_key_reads_but_never_asks(client: TestClient, keys: Keys, name: str) -> None:
    asked(client)
    read = client.get(PATH, headers=keys[name], params={"sha": HEAD})
    assert read.status_code == OK and read.json() == WAITING
    refused = client.post(PATH, headers=keys[name], json={"sha": NEXT, "summary": SAID})
    assert refused.status_code == FORBIDDEN and state(client, NEXT) == NOTHING


def test_an_ask_cannot_carry_its_own_approval(client: TestClient) -> None:
    for body in (
        {"sha": HEAD, "summary": SAID, "approved": True},
        {"sha": HEAD.upper(), "summary": SAID},
        {"sha": HEAD, "summary": ""},
    ):
        assert client.post(PATH, headers=bearer("own"), json=body).status_code == UNPROCESSABLE_ENTITY
    assert state(client) == NOTHING


# His answer


def test_scotts_yes_on_his_phone_approves_that_head_and_reruns_its_check(
    client: TestClient, db: Path, room: FakeRoom
) -> None:
    asked(client)
    assert ran(db, room)["sent"] == ["r1"]
    text = room.said()[-1]
    assert all(part in text for part in (REPO, "PR #12", HEAD[:7], SAID, "Reply yes or no", "(r1)"))
    room.say(SCOTT, "yes")
    again = Reruns()
    done = ran(db, room, again)
    assert done["reran"] == ["r1"] and again == [(REPO, HEAD)]
    assert room.said()[-1] == "Got it: r1 approved; its check runs again."
    assert state(client) == APPROVED
    assert ran(db, room, again)["reran"] == [] and len(again) == 1  # once


def test_scotts_no_declines_it_and_reruns_the_check(client: TestClient, db: Path, room: FakeRoom) -> None:
    asked(client)
    ran(db, room)
    room.say(SCOTT, "No r1.")
    again = Reruns()
    ran(db, room, again)
    assert state(client) == DECLINED and again == [(REPO, HEAD)]


@pytest.mark.parametrize("sender", [BRIDGE, ME, "@someone:josui.local"])
def test_only_scotts_own_answer_approves(client: TestClient, db: Path, room: FakeRoom, sender: str) -> None:
    asked(client)
    ran(db, room)
    room.say(sender, "yes r1")
    ran(db, room, Reruns())
    assert state(client) == WAITING


def test_a_new_head_voids_the_approval_and_asks_again(
    client: TestClient, conn: sqlite3.Connection, db: Path, room: FakeRoom
) -> None:
    asked(client)
    ran(db, room)
    room.say(SCOTT, "yes")
    ran(db, room, Reruns())
    assert state(client) == APPROVED
    assert state(client, NEXT) == NOTHING, "an approval never carries to a new head"
    assert asked(client, NEXT).json() == WAITING
    assert ran(db, room)["sent"] == ["r2"]
    assert state(client) == APPROVED and state(client, NEXT) == WAITING


def test_an_unanswered_ask_for_an_old_head_approves_nothing(
    client: TestClient, conn: sqlite3.Connection, db: Path, room: FakeRoom
) -> None:
    asked(client)
    ran(db, room)
    asked(client, NEXT)
    room.say(SCOTT, "yes r1")
    ran(db, room, Reruns())
    assert "r1 is not waiting on you: nothing changed." in room.said()
    assert state(client) == WAITING and state(client, NEXT) == WAITING
    assert [row["sha"] for row in store.rule_asks(conn)] == [NEXT]


def test_with_an_l_and_a_rule_change_out_a_bare_word_asks_which(
    client: TestClient, keys: Keys, db: Path, room: FakeRoom
) -> None:
    from test_desk_phone import asked_l

    item = asked_l(client, keys)
    asked(client)
    ran(db, room)
    room.say(SCOTT, "yes")
    ran(db, room)
    assert room.said()[-1] == f"Which one? Reply yes or no with its number: {item}, r1."
    assert state(client) == WAITING


def test_a_refused_rerun_is_kept_and_not_retried(
    client: TestClient, conn: sqlite3.Connection, db: Path, room: FakeRoom
) -> None:
    def refused(repo: str, sha: str) -> None:
        raise OSError("403 Resource not accessible by integration")

    asked(client)
    ran(db, room)
    room.say(SCOTT, "yes")
    assert ran(db, room, refused)["reran"] == []
    row = store.rule_approval(conn, (REPO, 12, HEAD))
    assert row is not None and row["rerun_error"].startswith("403") and row["rerun_at"]
    assert state(client) == APPROVED and store.rule_reruns(conn) == []


# Nothing else approves


@pytest.mark.parametrize("name", [JOSUI, SEAT])
def test_no_item_route_reaches_an_approval(client: TestClient, keys: Keys, room: FakeRoom, name: str) -> None:
    asked(client)
    headers = keys[name]
    tries = [
        client.post("/v1/items/r1/triage", headers=headers, json={"reply": "yes"}),
        client.patch("/v1/items/r1", headers=headers, json={"state": "done"}),
        client.post("/v1/items/r1/report", headers=headers, json={"verb": "DONE", "text": "yes"}),
        client.put(PATH, headers=headers, json={"approved": True}),
        client.patch(PATH, headers=headers, json={"approved": True}),
    ]
    assert all(answer.status_code in (FORBIDDEN, NOT_FOUND, 405, UNPROCESSABLE_ENTITY) for answer in tries)
    assert state(client) == WAITING


def test_only_the_phone_answers_an_approval() -> None:
    """No API, CLI, MCP or seat route can approve: nothing in the package but the phone's answer moves
    an approval, and nothing but the store writes its table."""
    package = Path(rules.__file__).parents[1]
    callers = {
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if "rule_answered(" in path.read_text() and path.name != "store.py"
    }
    assert callers == {"desk/phone.py"}
    writers = {
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if "rule_approvals" in path.read_text().replace("/api/rule-approvals", "")
    }
    assert writers == {"desk/store.py"}


# The forge's side


KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(key: rsa.RSAPrivateKey = KEY, **claims: Any) -> str:
    now = int(time.time())
    body: dict[str, Any] = {
        "iss": github_app.ISSUER,
        "aud": rules.AUDIENCE,
        "iat": now - 10,
        "exp": now + 300,
        "repository": "CrunchTools/Constitution",
        "repository_owner": "CrunchTools",
    } | claims
    return jwt.encode({k: v for k, v in body.items() if v is not None}, key, "RS256")


def test_githubs_token_names_its_repo() -> None:
    check = github_app.WorkflowToken("crunchtools", rules.AUDIENCE, lambda _: KEY.public_key())
    assert check(token()) == REPO


@pytest.mark.parametrize(
    "claims",
    [
        {"aud": "sigstore"},
        {"iss": "https://token.actions.example"},
        {"exp": int(time.time()) - 60},
        {"repository_owner": "elsewhere", "repository": "elsewhere/constitution"},
        {"repository": "elsewhere/constitution"},
        {"repository": None},
    ],
)
def test_githubs_token_is_refused_when_wrong(claims: dict[str, Any]) -> None:
    check = github_app.WorkflowToken("crunchtools", rules.AUDIENCE, lambda _: KEY.public_key())
    assert check(token(**claims)) is None


def test_a_token_someone_else_signed_is_refused() -> None:
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    check = github_app.WorkflowToken("crunchtools", rules.AUDIENCE, lambda _: KEY.public_key())
    assert check(token(key=other)) is None and check("not a jwt") is None


def test_an_unreadable_jwks_is_an_outage_not_a_bad_token() -> None:
    def unreachable(_: str) -> Any:
        raise jwt.PyJWKClientConnectionError("timed out")

    check = github_app.WorkflowToken("crunchtools", rules.AUDIENCE, unreachable)
    with pytest.raises(OSError, match="JWKS"):
        check(token())


def test_the_ask_answers_503_while_the_keys_cannot_be_read(client: TestClient) -> None:
    def unreachable(_: str) -> str | None:
        raise OSError("GitHub's JWKS could not be read")

    cast(Any, client.app).state.rule_oidc = unreachable
    assert asked(client).status_code == SERVICE_UNAVAILABLE


class Minted:
    """An App's token source, as rerun_check uses it."""

    def __call__(self) -> str:
        return "read"

    def actions_token(self) -> str:
        return "actions"


def test_the_rerun_reruns_the_actions_job_behind_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    runs = [
        {"id": 7, "name": "sdlc / scott-rules", "app": {"slug": "github-actions"}},
        {"id": 8, "name": "scott-rules", "app": {"slug": "some-other-app"}},
        {"id": 9, "name": "sdlc / gate", "app": {"slug": "github-actions"}},
    ]
    posted: list[tuple[str, str]] = []
    monkeypatch.setattr(github, "_pages", lambda url, key, held: runs)

    class Answer:
        def __enter__(self) -> "Answer":
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def read(self) -> bytes:
            return b""

    def opened(request: Any, timeout: int) -> Answer:
        posted.append((request.full_url, request.get_header("Authorization")))
        return Answer()

    monkeypatch.setattr(github.urllib.request, "urlopen", opened)
    assert github.FORGE.rerun_check(REPO, HEAD, rules.CHECK, Minted()) == [7]
    assert posted == [(f"{github.API}/repos/{REPO}/actions/jobs/7/rerun", "Bearer actions")]


def test_the_rerun_needs_an_app_and_the_check(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="App"):
        github.FORGE.rerun_check(REPO, HEAD, rules.CHECK, "a plain token")
    monkeypatch.setattr(github, "_pages", lambda url, key, held: [])
    with pytest.raises(ValueError, match="no scott-rules"):
        github.FORGE.rerun_check(REPO, HEAD, rules.CHECK, Minted())


def test_refused_rerun_names_the_permission_in_the_log(
    client: TestClient, db: Path, room: FakeRoom, caplog: pytest.LogCaptureFixture
) -> None:
    def refused(repo: str, sha: str) -> None:
        raise urllib.error.HTTPError("u", 403, "Resource not accessible", Message(), None)

    asked(client)
    ran(db, room)
    room.say(SCOTT, "yes")
    ran(db, room, refused)
    assert "Actions: write" in caplog.text
