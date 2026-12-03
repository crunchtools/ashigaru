"""The GitHub App's installation token for one org, minted in-process and kept until shortly before
it expires.

The way sdlc mints the same App's tokens (sdlc_jobs/_app_token.py): an RS256 JWT signed with the
App's private key by PyJWT, its issuer the App's Client ID (GitHub also takes the numeric App ID),
backdated a minute for clock drift and living nine; the org's installation
(`GET /orgs/{org}/installation`); then `POST /app/installations/{id}/access_tokens` asking for READ
alone, so the Desk's token can write nothing even though the App can. An installation covers every
repo the org installed it on, new private ones included, which a fine-grained PAT limited to
selected repos does not.

A token lives an hour; one is reused until REFRESH before its `expires_at`, so the Desk mints about
once an hour, and never on a read that has a live one; a renewal that fails while the old token
has not yet expired keeps using it. Threads share one source (the sweep reads
in a pool), so a lock makes sure one mints while the others wait for it. A failure raises OSError
(HTTPError, a network error) or ValueError (an answer it cannot read), which every caller already
turns into "could not read" or a no; the next read tries again. Neither the JWT, the key nor the
token is ever logged or put in an error.
"""

import json
import threading
import time
import urllib.request
from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from .github import ACCOUNT, API

JWT_BACKDATE = 60
JWT_LIFETIME = 540
"""Seconds: GitHub refuses a JWT that lives over ten minutes."""
REFRESH = 300.0
"""Seconds before `expires_at` a token is replaced, so no read goes out with one about to lapse."""
TIMEOUT = 10
READ = {
    "metadata": "read",
    "contents": "read",
    "issues": "read",
    "pull_requests": "read",
    "checks": "read",
    "statuses": "read",
}
"""What the Desk reads with, and all the token holds. Metadata: collaborator permissions, rulesets,
tags; contents: branches, CHANGELOG.md, PRs; issues and pull_requests: subjects and search; checks
and statuses: a commit's required checks. The App must hold each, or GitHub refuses to mint (422), so
nothing only a release cut needs belongs here (RUNS)."""
MERGE = {"contents": "write"}
"""What the merge token holds, and all: PUT .../pulls/{n}/merge needs Contents: write (automerge.py).
Minted apart from READ, afresh for each merge and never kept, so an App without it fails merges
alone."""
DISPATCH = {"actions": "write"}
"""What the dispatch token holds, and all: POST .../actions/workflows/{file}/dispatches needs Actions:
write (cuts.py). Minted apart from READ, afresh for each dispatch and never kept, so an App without it
fails dispatches alone."""
RUNS = {"actions": "read"}
"""What the runs token holds, and all: GET .../actions/workflows/{file}/runs needs Actions: read, to see
whether a dispatch that seemed to fail went through (cuts.py). Minted apart from READ, per read and
never kept, so an App without Actions fails that cut alone and every other read still works."""
ACTIONS = {"actions": "write"}
"""What the rerun token holds, and all: POST .../actions/jobs/{id}/rerun needs Actions: write, to rerun
the scott-rules check once Scott answers (rules.py). Minted like MERGE, per rerun, so an App without it
fails reruns alone."""


def _call(method: str, url: str, bearer: str, body: Mapping[str, Any] | None = None) -> Any:
    payload = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(
        url,
        data=payload,
        method=method,
        headers={
            "Authorization": f"Bearer {bearer}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ashigaru-desk",
            **({"Content-Type": "application/json"} if payload is not None else {}),
        },
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        return json.load(response)


class InstallationToken:
    """Called, the org installation's current token: a source the adapter asks before each request."""

    def __init__(self, app_id: str, key_pem: str, org: str, *, clock: Callable[[], float] = time.time):
        if not app_id.strip():
            raise ValueError("an App ID or Client ID is needed")
        if not ACCOUNT.match(org):
            raise ValueError("an org login is needed")
        key = serialization.load_pem_private_key(key_pem.encode(), password=None)
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError("the App key is not an RSA private key")
        self._app_id = app_id.strip()
        self._key = key
        self._org = org
        self._clock = clock
        self._lock = threading.Lock()
        self._token = ""
        self._expires = 0.0

    def merge_token(self) -> str:
        """A token minted now for MERGE alone, for one merge: never kept, so each merge mints its own."""
        token, _ = self._mint(MERGE)
        return token

    def dispatch_token(self) -> str:
        """A token minted now for DISPATCH alone, for one dispatch: never kept, so each mints its own."""
        token, _ = self._mint(DISPATCH)
        return token

    def runs_token(self) -> str:
        """A token minted now for RUNS alone, for one read of a workflow's runs: never kept."""
        token, _ = self._mint(RUNS)
        return token

    def actions_token(self) -> str:
        """A token minted now for ACTIONS alone, for one rerun: never kept."""
        token, _ = self._mint(ACTIONS)
        return token

    def __repr__(self) -> str:
        return f"InstallationToken(org={self._org!r})"

    def __call__(self) -> str:
        with self._lock:
            now = self._clock()
            if self._token and now < self._expires - REFRESH:
                return self._token
            try:
                self._token, self._expires = self._mint(READ)
            except (OSError, ValueError):
                # Renewal failed with the old token still good: use it, and try again next read.
                if self._token and now < self._expires:
                    return self._token
                raise
            return self._token

    def _mint(self, permissions: Mapping[str, str]) -> tuple[str, float]:
        """(a new installation token holding `permissions` alone, when it expires)."""
        issued = int(self._clock())
        claims = {"iat": issued - JWT_BACKDATE, "exp": issued + JWT_LIFETIME, "iss": self._app_id}
        app = jwt.encode(claims, self._key, algorithm="RS256")
        found = _call("GET", f"{API}/orgs/{self._org}/installation", app)
        installation = found.get("id") if isinstance(found, Mapping) else None
        if not isinstance(installation, int) or isinstance(installation, bool):
            raise ValueError("the org's installation has no id")
        url = f"{API}/app/installations/{installation}/access_tokens"
        minted = _call("POST", url, app, {"permissions": permissions})
        token = minted.get("token") if isinstance(minted, Mapping) else None
        expires = minted.get("expires_at") if isinstance(minted, Mapping) else None
        if not (isinstance(token, str) and token and isinstance(expires, str)):
            raise ValueError("the installation returned no token or no expiry")
        return token, datetime.fromisoformat(expires).timestamp()


ISSUER = "https://token.actions.githubusercontent.com"
JWKS = f"{ISSUER}/.well-known/jwks"


class WorkflowToken:
    """Called with a GitHub Actions OIDC token, the repository it was issued to (`owner/name`,
    lowercase), or None for one GitHub did not sign, not for `audience`, expired, or from a repo outside
    `org`. `keys` finds the key that signed a token; by default GitHub's JWKS, fetched and cached. A JWKS
    that cannot be fetched is an OSError, not a bad token: GitHub being unreachable refuses nobody's token
    as forged."""

    def __init__(self, org: str, audience: str, keys: Callable[[str], Any] | None = None) -> None:
        if not ACCOUNT.match(org):
            raise ValueError("an org login is needed")
        self._org, self._audience = org.lower(), audience
        self._jwks = jwt.PyJWKClient(JWKS, cache_keys=True, lifespan=3600, timeout=TIMEOUT)
        self._keys = keys or self._signer

    def _signer(self, token: str) -> Any:
        return self._jwks.get_signing_key_from_jwt(token).key

    def __repr__(self) -> str:
        return f"WorkflowToken(org={self._org!r})"

    def __call__(self, token: str) -> str | None:
        try:
            key = self._keys(token)
        except jwt.PyJWKClientConnectionError as failed:
            raise OSError(f"GitHub's JWKS could not be read: {failed}") from failed
        except (jwt.PyJWTError, ValueError):
            return None
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256"],
                audience=self._audience,
                issuer=ISSUER,
                options={"require": ["exp", "iat", "iss", "aud", "repository", "repository_owner"]},
            )
        except (jwt.PyJWTError, ValueError):
            return None
        repo, owner = str(claims["repository"]).lower(), str(claims["repository_owner"]).lower()
        if owner != self._org or repo.partition("/")[0] != owner:
            return None
        return repo
