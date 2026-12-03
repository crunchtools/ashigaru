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
and statuses: a commit's required checks. The App must hold each, or GitHub refuses to mint (422)."""
MERGE = {"contents": "write"}
"""What the merge token holds, and all: PUT .../pulls/{n}/merge needs Contents: write (automerge.py).
Minted apart from READ, and only when the Desk merges, so an App without it fails merges alone."""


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

    def __init__(
        self,
        app_id: str,
        key_pem: str,
        org: str,
        *,
        clock: Callable[[], float] = time.time,
        permissions: Mapping[str, str] = READ,
    ):
        """The installation's token source for `org`, as App `app_id` signing with `key_pem`. `clock` is
        the time it mints and renews by; `permissions` is what each token it mints asks for and holds:
        READ by default, MERGE for the merge token (`writer`)."""
        if not app_id.strip():
            raise ValueError("an App ID or Client ID is needed")
        if not ACCOUNT.match(org):
            raise ValueError("an org login is needed")
        key = serialization.load_pem_private_key(key_pem.encode(), password=None)
        if not isinstance(key, rsa.RSAPrivateKey):
            raise ValueError("the App key is not an RSA private key")
        self._app_id = app_id.strip()
        self._key_pem = key_pem
        self._key = key
        self._org = org
        self._clock = clock
        self._lock = threading.Lock()
        self._token = ""
        self._expires = 0.0
        self._permissions = dict(permissions)
        self._writer: InstallationToken | None = None

    def writer(self) -> "InstallationToken":
        """The same installation's merge token (MERGE), a source of its own, made on first use."""
        with self._lock:
            if self._writer is None:
                self._writer = InstallationToken(
                    self._app_id, self._key_pem, self._org, clock=self._clock, permissions=MERGE
                )
            return self._writer

    def __repr__(self) -> str:
        return f"InstallationToken(org={self._org!r})"

    def __call__(self) -> str:
        with self._lock:
            now = self._clock()
            if self._token and now < self._expires - REFRESH:
                return self._token
            issued = int(now)
            claims = {"iat": issued - JWT_BACKDATE, "exp": issued + JWT_LIFETIME, "iss": self._app_id}
            app = jwt.encode(claims, self._key, algorithm="RS256")
            try:
                found = _call("GET", f"{API}/orgs/{self._org}/installation", app)
                installation = found.get("id") if isinstance(found, Mapping) else None
                if not isinstance(installation, int) or isinstance(installation, bool):
                    raise ValueError("the org's installation has no id")
                url = f"{API}/app/installations/{installation}/access_tokens"
                minted = _call("POST", url, app, {"permissions": self._permissions})
                token = minted.get("token") if isinstance(minted, Mapping) else None
                expires = minted.get("expires_at") if isinstance(minted, Mapping) else None
                if not (isinstance(token, str) and token and isinstance(expires, str)):
                    raise ValueError("the installation returned no token or no expiry")
                self._token, self._expires = token, datetime.fromisoformat(expires).timestamp()
            except (OSError, ValueError):
                # Renewal failed with the old token still good: use it, and try again next read.
                if self._token and now < self._expires:
                    return self._token
                raise
            return self._token
