"""The Desk reading GitHub as the App: an installation token minted, cached and renewed against a
fake clock and a fake GitHub, and the adapter using it for every read."""

import io
import json
import threading
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa

from ashigaru.desk import __main__ as desk_main
from ashigaru.desk import forges
from ashigaru.desk.forges import github, github_app

ORG = "crunchtools"
APP_ID = "Iv23liExample"
INSTALLATION = 4242
REPO = "crunchtools/ashigaru-sandbox"
START = 1_800_000_000.0
HOUR = 3600.0
TIMEOUT = 10
ADAPTER_TIMEOUT = 5
"""may_write's own timeout; every other call here uses TIMEOUT."""
JWT_MAX = 600
"""Seconds GitHub lets an App JWT live."""
MINT_CALLS = 2
"""A mint: the org's installation, then the token."""
SECOND = 2


def pem(key: rsa.RSAPrivateKey | ec.EllipticCurvePrivateKey) -> str:
    return key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> float:
        return self.now


def stamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeGitHub:
    """The two App endpoints, then any read; records each call's method, URL and bearer."""

    def __init__(self, key: rsa.RSAPrivateKey, clock: Clock) -> None:
        self.key, self.clock = key, clock
        self.calls: list[tuple[str, str, str]] = []
        self.minted = 0
        self.down = False
        self.granted: list[dict[str, str]] = []

    def __call__(self, request: urllib.request.Request, timeout: float) -> io.BytesIO:
        assert timeout == TIMEOUT
        bearer = str(request.get_header("Authorization")).removeprefix("Bearer ")
        url, method = request.full_url, request.get_method()
        self.calls.append((method, url, bearer))
        if self.down:
            raise urllib.error.URLError("unreachable")
        if url.startswith(f"{github.API}/orgs/") or url.startswith(f"{github.API}/app/"):
            claims = jwt.decode(
                bearer,
                self.key.public_key(),
                algorithms=["RS256"],
                options={"verify_exp": False, "verify_iat": False},
            )
            assert claims["iss"] == APP_ID
            assert claims["iat"] == int(self.clock.now) - github_app.JWT_BACKDATE
            assert claims["exp"] - claims["iat"] <= JWT_MAX
        if url == f"{github.API}/orgs/{ORG}/installation":
            assert method == "GET"
            return self.answer({"id": INSTALLATION})
        if url == f"{github.API}/app/installations/{INSTALLATION}/access_tokens":
            assert method == "POST" and request.data is not None
            assert isinstance(request.data, bytes)
            granted = json.loads(request.data)["permissions"]
            assert granted in (github_app.READ, github_app.MERGE, github_app.DISPATCH, github_app.RUNS)
            self.granted.append(granted)
            self.minted += 1
            return self.answer({"token": f"ghs_{self.minted}", "expires_at": stamp(self.clock.now + HOUR)})
        if url.endswith("/merge"):
            assert method == "PUT" and isinstance(request.data, bytes)
            return self.answer({"merged": json.loads(request.data)["merge_method"] == "squash"})
        if url == f"{github.API}/repos/{REPO}":
            return self.answer({"default_branch": "main"})
        if url.endswith("/dispatches"):
            assert method == "POST"
            return io.BytesIO(b"")  # GitHub's 204 has no body
        # A collaborator permission, or a workflow's runs (one since the dispatch).
        return self.answer({"permission": "write", "total_count": 1})

    @staticmethod
    def answer(body: Any) -> io.BytesIO:
        return io.BytesIO(json.dumps(body).encode())


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, key: rsa.RSAPrivateKey, clock: Clock) -> FakeGitHub:
    hub = FakeGitHub(key, clock)

    def urlopen(request: urllib.request.Request, timeout: float) -> io.BytesIO:
        # The adapter's own reads use a 5 s timeout; the App calls use TIMEOUT.
        return hub(request, TIMEOUT if timeout == ADAPTER_TIMEOUT else timeout)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return hub


def source(key: rsa.RSAPrivateKey, clock: Callable[[], float]) -> github_app.InstallationToken:
    return github_app.InstallationToken(APP_ID, pem(key), ORG, clock=clock)


def test_a_token_is_minted_once_and_reused_until_near_expiry(
    fake: FakeGitHub, key: rsa.RSAPrivateKey, clock: Clock
) -> None:
    token = source(key, clock)
    assert fake.calls == []  # nothing is minted until the first read
    assert token() == "ghs_1"
    clock.now += HOUR - github_app.REFRESH - 1
    assert token() == "ghs_1"
    assert fake.minted == 1 and len(fake.calls) == MINT_CALLS
    clock.now += 1
    assert token() == "ghs_2"
    assert fake.minted == SECOND


def test_a_failed_renewal_keeps_the_old_token_until_it_expires(
    fake: FakeGitHub, key: rsa.RSAPrivateKey, clock: Clock
) -> None:
    token = source(key, clock)
    assert token() == "ghs_1"
    fake.down = True
    clock.now += HOUR - 1
    assert token() == "ghs_1"
    clock.now += 1
    with pytest.raises(OSError):
        token()
    fake.down = False
    assert token() == "ghs_2"


def test_no_token_at_all_raises_for_the_caller_to_handle(fake: FakeGitHub, key: rsa.RSAPrivateKey) -> None:
    fake.down = True
    with pytest.raises(OSError):
        source(key, Clock())()


@pytest.mark.parametrize(
    ("installation", "minted"),
    [
        ({}, {"token": "t", "expires_at": "2027-01-01T00:00:00Z"}),
        ({"id": 1}, {"token": "t"}),
        ({"id": 1}, {}),
    ],
)
def test_an_answer_it_cannot_read_is_a_value_error(
    monkeypatch: pytest.MonkeyPatch, key: rsa.RSAPrivateKey, installation: Any, minted: Any
) -> None:
    def urlopen(request: urllib.request.Request, timeout: float) -> io.BytesIO:
        return FakeGitHub.answer(installation if request.get_method() == "GET" else minted)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(ValueError):
        source(key, Clock())()


def test_threads_share_one_mint(fake: FakeGitHub, key: rsa.RSAPrivateKey, clock: Clock) -> None:
    token = source(key, clock)
    seen: list[str] = []
    threads = [threading.Thread(target=lambda: seen.append(token())) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert seen == ["ghs_1"] * 8 and fake.minted == 1


def test_the_adapter_reads_with_the_current_token(
    fake: FakeGitHub, key: rsa.RSAPrivateKey, clock: Clock
) -> None:
    token = source(key, clock)
    assert github.FORGE.may_write(REPO, "alice", token)
    method, url, bearer = fake.calls[-1]
    assert (method, url, bearer) == (
        "GET",
        f"{github.API}/repos/{REPO}/collaborators/alice/permission",
        "ghs_1",
    )
    clock.now += HOUR
    assert github.FORGE.may_write(REPO, "alice", token)
    assert fake.calls[-1][2] == "ghs_2"


def test_a_permission_check_that_cannot_mint_is_a_no(fake: FakeGitHub, key: rsa.RSAPrivateKey) -> None:
    fake.down = True
    assert not github.FORGE.may_write(REPO, "alice", source(key, Clock()))


def test_a_read_that_cannot_mint_raises(fake: FakeGitHub, key: rsa.RSAPrivateKey) -> None:
    fake.down = True
    with pytest.raises(OSError):
        github.FORGE.subject(REPO, 7, source(key, Clock()))


def test_the_token_never_shows_in_its_repr(fake: FakeGitHub, key: rsa.RSAPrivateKey) -> None:
    token = source(key, Clock())
    token()
    assert "ghs_" not in repr(token) and "PRIVATE" not in repr(token)


def test_a_bad_key_or_org_is_refused_up_front(key: rsa.RSAPrivateKey) -> None:
    with pytest.raises(ValueError):
        github_app.InstallationToken(APP_ID, "not a key", ORG)
    with pytest.raises(ValueError):
        github_app.InstallationToken(APP_ID, pem(ec.generate_private_key(ec.SECP256R1())), ORG)
    with pytest.raises(ValueError):
        github_app.InstallationToken(" ", pem(key), ORG)
    with pytest.raises(ValueError):
        github_app.InstallationToken(APP_ID, pem(key), "not/an org")
    with pytest.raises(ValueError):
        forges.app_token("gitlab", APP_ID, pem(key), ORG)


def test_the_app_replaces_the_token_only_when_fully_configured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: rsa.RSAPrivateKey
) -> None:
    held = tmp_path / "app.pem"
    held.write_text(pem(key))
    monkeypatch.setenv("ASHIGARU_FORGE_TOKEN_GITHUB", "pat")
    for name in (
        "ASHIGARU_FORGE_APP_ID_GITHUB",
        "ASHIGARU_FORGE_APP_KEY_GITHUB_FILE",
        "ASHIGARU_FORGE_ORG_GITHUB",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ASHIGARU_FORGE_APP_ID_GITHUB", APP_ID)
    monkeypatch.setenv("ASHIGARU_FORGE_APP_KEY_GITHUB_FILE", str(held))
    assert desk_main.forge_tokens()["github"] == "pat"  # no org: the PAT, exactly as before
    monkeypatch.setenv("ASHIGARU_FORGE_ORG_GITHUB", ORG)
    found = desk_main.forge_tokens()["github"]
    assert isinstance(found, github_app.InstallationToken)
    monkeypatch.delenv("ASHIGARU_FORGE_APP_ID_GITHUB")
    assert desk_main.forge_tokens()["github"] == "pat"
    monkeypatch.setenv("ASHIGARU_FORGE_APP_ID_GITHUB", APP_ID)
    held.write_text("garbage")
    with pytest.raises(ValueError):
        desk_main.forge_tokens()
    assert {"ASHIGARU_FORGE_APP_ID_GITHUB", "ASHIGARU_FORGE_APP_KEY_GITHUB_FILE"} <= set(desk_main.SETTINGS)


def test_the_sweep_shares_serves_app_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: rsa.RSAPrivateKey
) -> None:
    held = tmp_path / "app.pem"
    held.write_text(pem(key))
    monkeypatch.delenv("ASHIGARU_FORGE_TOKEN_GITHUB", raising=False)
    monkeypatch.delenv("ASHIGARU_FORGE_TOKEN_GITHUB_FILE", raising=False)
    monkeypatch.setenv("ASHIGARU_FORGE_APP_ID_GITHUB", APP_ID)
    monkeypatch.setenv("ASHIGARU_FORGE_APP_KEY_GITHUB_FILE", str(held))
    monkeypatch.setenv("ASHIGARU_FORGE_ORG_GITHUB", ORG)
    tokens = desk_main.forge_tokens()
    made = desk_main.sweeper(str(tmp_path / "desk.db"), tokens)
    assert made is not None and made.settings.token is tokens["github"]


def test_each_merge_mints_its_own_token_for_contents_write_alone(
    fake: FakeGitHub, key: rsa.RSAPrivateKey
) -> None:
    token = source(key, fake.clock)
    assert github.FORGE.can_merge(token)
    assert github.FORGE.may_write(REPO, "a-writer", token)
    assert github.FORGE.merge(REPO, 7, "a" * 40, token)
    assert github.FORGE.merge(REPO, 8, "b" * 40, token)
    assert fake.granted == [github_app.READ, github_app.MERGE, github_app.MERGE]
    merges = [call for call in fake.calls if call[1].endswith("/merge")]
    assert [call[:2] for call in merges] == [
        ("PUT", f"{github.API}/repos/{REPO}/pulls/7/merge"),
        ("PUT", f"{github.API}/repos/{REPO}/pulls/8/merge"),
    ]
    assert fake.calls[MINT_CALLS][2] == "ghs_1"
    assert [call[2] for call in merges] == ["ghs_2", "ghs_3"]  # never the read token, never reused
    assert token() == "ghs_1"  # the read token is still the cached read-only one


def test_a_plain_token_never_merges(fake: FakeGitHub) -> None:
    assert not github.FORGE.can_merge("ghp_plain")
    with pytest.raises(ValueError, match="merge token"):
        github.FORGE.merge(REPO, 7, "a" * 40, "ghp_plain")
    assert fake.calls == []


def test_each_dispatch_mints_its_own_token_for_actions_write_alone(
    fake: FakeGitHub, key: rsa.RSAPrivateKey
) -> None:
    token = source(key, fake.clock)
    assert github.FORGE.can_dispatch(token)
    assert not github.FORGE.can_dispatch("ghp_plain")
    github.FORGE.dispatch(REPO, {"version": "1.2.3"}, token)
    github.FORGE.dispatch(REPO, {"version": "1.2.4"}, token)
    assert github_app.DISPATCH == {"actions": "write"}
    assert fake.granted == [github_app.READ, github_app.DISPATCH, github_app.DISPATCH]
    posts = [call for call in fake.calls if call[1].endswith("/dispatches")]
    assert [call[2] for call in posts] == ["ghs_2", "ghs_3"]  # never the read token, never reused


def test_the_read_token_holds_no_actions() -> None:
    # An App without Actions must still mint READ: 7.2.0 asked for it and GitHub answered 422.
    assert "actions" not in github_app.READ
    assert github_app.RUNS == {"actions": "read"}


def test_a_cut_reads_the_release_runs_with_its_own_runs_token(
    fake: FakeGitHub, key: rsa.RSAPrivateKey
) -> None:
    token = source(key, fake.clock)
    assert github.FORGE.dispatched_since(REPO, "2026-11-29T00:00:00Z", token)
    assert github.FORGE.dispatched_since(REPO, "2026-11-29T00:00:00Z", token)
    assert fake.granted == [github_app.RUNS, github_app.RUNS]
    runs = [call for call in fake.calls if "/runs?" in call[1]]
    assert [call[2] for call in runs] == ["ghs_1", "ghs_2"]  # never reused
