"""Cloudflare Access on /ui: on the public Host, or with a token sent anyway, only a token the team
signed, for our audience and in date, gets past the front header; the WireGuard Host is untouched."""

import json
import sqlite3
import time
from collections.abc import Iterator
from http import HTTPStatus
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from ashigaru.desk.api import create_app
from ashigaru.desk.ui import access

FRONT = "front-secret-for-the-wg-vhost"
TEAM = "example-team.cloudflareaccess.com"
AUD = "0" * 64
PUBLIC = "desk.example.com"
WIREGUARD = "desk-wg.example.com"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)
SHARED_SECRET = jwt.encode({"aud": AUD, "iss": f"https://{TEAM}", "exp": 2**33, "nbf": 0}, "k" * 32, "HS256")
"""A token signed with a shared secret instead of the team's key: only RS256 is accepted."""


def jwk(key: rsa.RSAPrivateKey, kid: str) -> dict[str, Any]:
    return {**json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key())), "kid": kid, "alg": "RS256"}


def token(key: rsa.RSAPrivateKey = KEY, kid: str = "k1", **claims: Any) -> str:
    now = int(time.time())
    body = {"aud": [AUD], "iss": f"https://{TEAM}", "exp": now + 300, "nbf": now - 5, "iat": now - 5}
    body.update(claims)
    return jwt.encode({k: v for k, v in body.items() if v is not None}, key, "RS256", headers={"kid": kid})


class Keys(jwt.PyJWKClient):
    """The team's JWKS endpoint, stubbed: what it serves, and how often it was fetched."""

    def __init__(self) -> None:
        super().__init__(f"https://{TEAM}/cdn-cgi/access/certs", lifespan=access.KEYS_FOR)
        self.served = [jwk(KEY, "k1")]
        self.fetched = 0
        self.down = False

    def fetch_data(self) -> dict[str, Any]:
        self.fetched += 1
        if self.down:
            raise jwt.PyJWKClientConnectionError("down")
        return {"keys": self.served}


@pytest.fixture
def keys() -> Keys:
    return Keys()


@pytest.fixture
def checks(keys: Keys) -> access.Access:
    made = access.Access(TEAM, AUD, PUBLIC)
    made.keys = keys
    return made


@pytest.fixture
def ui(db: Path, conn: sqlite3.Connection, checks: access.Access) -> Iterator[TestClient]:
    app = create_app(db)
    app.state.ui_front = FRONT
    app.state.ui_access = checks
    with TestClient(app, base_url=f"https://{PUBLIC}") as client:
        client.headers["X-Ashigaru-Front"] = FRONT
        yield client


def get(ui: TestClient, host: str = PUBLIC, sent: str | None = None, path: str = "/ui") -> int:
    headers = {"Host": host} | ({access.HEADER: sent} if sent is not None else {})
    return ui.get(path, headers=headers).status_code


def test_a_valid_token_on_the_public_host_is_served(ui: TestClient) -> None:
    assert get(ui, sent=token()) == HTTPStatus.OK
    assert get(ui, host=f"{PUBLIC.upper()}:443", sent=token()) == HTTPStatus.OK
    assert get(ui, sent=token(), path="/ui/static/desk.css") == HTTPStatus.OK


@pytest.mark.parametrize(
    "sent",
    [
        pytest.param(None, id="missing"),
        pytest.param("", id="empty"),
        pytest.param("not-a-jwt", id="garbage"),
        pytest.param(token(exp=int(time.time()) - 120), id="expired"),
        pytest.param(token(nbf=int(time.time()) + 600), id="not-yet-valid"),
        pytest.param(token(aud=["someone-elses-app"]), id="wrong-aud"),
        pytest.param(token(iss="https://other-team.cloudflareaccess.com"), id="wrong-iss"),
        pytest.param(token(key=OTHER), id="badly-signed"),
        pytest.param(token(key=OTHER, kid="k9"), id="unknown-kid"),
        pytest.param(token(exp=None), id="no-exp"),
        pytest.param(token(nbf=None), id="no-nbf"),
        pytest.param(SHARED_SECRET, id="hs256"),
    ],
)  # fmt: skip
def test_a_bad_token_on_the_public_host_is_403(ui: TestClient, sent: str | None) -> None:
    for path in ("/ui", "/ui/seats", "/ui/static/desk.js", "/ui/signin"):
        assert get(ui, sent=sent, path=path) == HTTPStatus.FORBIDDEN, path
    assert ui.post("/ui/signin", headers={"Host": PUBLIC, "Origin": f"https://{PUBLIC}"}).status_code == (
        HTTPStatus.FORBIDDEN
    )


def test_the_token_is_checked_before_the_front_header(ui: TestClient) -> None:
    del ui.headers["X-Ashigaru-Front"]
    assert get(ui) == HTTPStatus.FORBIDDEN
    assert get(ui, sent=token()) == HTTPStatus.NOT_FOUND, "a valid token still needs the front secret"


def test_the_wireguard_host_needs_no_token(ui: TestClient, keys: Keys) -> None:
    assert get(ui, host=WIREGUARD) == HTTPStatus.OK
    assert get(ui, host=WIREGUARD, path="/ui/seats") == HTTPStatus.OK
    assert keys.fetched == 0, "no token, no key fetch"


def test_a_token_sent_to_any_host_must_be_valid(ui: TestClient) -> None:
    assert get(ui, host=WIREGUARD, sent=token()) == HTTPStatus.OK
    assert get(ui, host=WIREGUARD, sent=token(key=OTHER)) == HTTPStatus.FORBIDDEN


def test_keys_are_cached_and_refetched_for_an_unknown_kid(ui: TestClient, keys: Keys) -> None:
    assert get(ui, sent=token()) == get(ui, sent=token()) == HTTPStatus.OK
    once = keys.fetched
    assert once == 1
    keys.served = [jwk(KEY, "k1"), jwk(OTHER, "k2")]
    assert get(ui, sent=token(key=OTHER, kid="k2")) == HTTPStatus.OK, "a rotated key is picked up"
    assert keys.fetched == once + 1


def test_unknown_kids_refetch_the_keys_at_most_once_a_minute(
    ui: TestClient, keys: Keys, checks: access.Access
) -> None:
    assert get(ui, sent=token(key=OTHER, kid="made-up-1")) == HTTPStatus.FORBIDDEN
    fetched = keys.fetched
    for kid in ("made-up-2", "made-up-3", "made-up-4"):
        assert get(ui, sent=token(key=OTHER, kid=kid)) == HTTPStatus.FORBIDDEN
    assert keys.fetched == fetched, "no refetch inside the window"
    checks.refetched -= access.REFETCH
    keys.served = [jwk(KEY, "k1"), jwk(OTHER, "k2")]
    assert get(ui, sent=token(key=OTHER, kid="k2")) == HTTPStatus.OK
    assert keys.fetched == fetched + 1


def test_a_failed_refetch_refuses_waits_and_keeps_the_cached_keys(ui: TestClient, keys: Keys) -> None:
    assert get(ui, sent=token()) == HTTPStatus.OK
    fetched, keys.down = keys.fetched, True
    assert get(ui, sent=token(key=OTHER, kid="k2")) == HTTPStatus.FORBIDDEN
    assert keys.fetched == fetched + 1
    for kid in ("k3", "k4"):
        assert get(ui, sent=token(key=OTHER, kid=kid)) == HTTPStatus.FORBIDDEN
    assert keys.fetched == fetched + 1, "the failed refetch still starts the window"
    assert get(ui, sent=token()) == HTTPStatus.OK, "the cached keys outlive the outage"


def test_an_unreachable_jwks_refuses(ui: TestClient, keys: Keys) -> None:
    keys.down = True
    assert get(ui, sent=token()) == HTTPStatus.FORBIDDEN


def test_without_team_or_audience_there_is_no_check(db: Path, conn: sqlite3.Connection) -> None:
    assert access.configured("", " ", "") is None
    app = create_app(db)
    app.state.ui_front = FRONT
    with TestClient(app) as client:
        assert (
            client.get("/ui", headers={"Host": PUBLIC, "X-Ashigaru-Front": FRONT}).status_code
            == HTTPStatus.OK
        )


@pytest.mark.parametrize(("team", "aud", "host"), [("", AUD, PUBLIC), (TEAM, " ", PUBLIC), (TEAM, AUD, "")])
def test_a_partial_setting_refuses_to_start(team: str, aud: str, host: str) -> None:
    """A check that silently skipped the public name would be worse than none."""
    with pytest.raises(ValueError, match="together"):
        access.configured(team, aud, host)


def test_the_team_domain_is_normalised() -> None:
    checks = access.configured(f"https://{TEAM}/", AUD, f" {PUBLIC.upper()} ")
    assert checks is not None
    assert checks.issuer == f"https://{TEAM}"
    assert checks.keys.uri == f"https://{TEAM}/cdn-cgi/access/certs"
    assert checks.host == PUBLIC
