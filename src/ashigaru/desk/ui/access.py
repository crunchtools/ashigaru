"""Cloudflare Access in front of /ui on the public name: the Desk checks the token itself.

Apache on the public vhost passes a /ui request on only when it came from a Cloudflare edge carrying
Cf-Access-Jwt-Assertion, then sets the front header. Anyone can front our origin through their own
Cloudflare zone and send any header, so the front header alone is not enough there: the token must be
an RS256 JWT signed by one of the team's keys (its JWKS at https://<team>/cdn-cgi/access/certs), for
our Access app (aud), issued by the team (iss), and in date (exp, nbf).

The check runs on a request to the public Host, and on any request that carries the token, before the
front header is looked at; a request that fails it is 403. The WireGuard vhost sends neither, so it is
untouched. With all three settings unset (serve reads ASHIGARU_ACCESS_TEAM, ASHIGARU_ACCESS_AUD and
ASHIGARU_ACCESS_HOST) there is no check, so the Desk can ship before the vhost is configured; with only
some set, serve refuses to start rather than run a check that skips the public name.

The team's keys are cached; a token naming a key id they lack refetches them at most once a REFETCH,
so a stream of made-up key ids cannot turn every request into a fetch.
"""

import time
from dataclasses import dataclass, field
from urllib.parse import urlsplit

import jwt
from fastapi import Request

HEADER = "Cf-Access-Jwt-Assertion"
LEEWAY = 30
"""Seconds of clock skew allowed on exp and nbf."""
KEYS_FOR = 3600
"""Seconds the team's keys are cached; an unknown kid refetches them sooner."""
FETCH_TIMEOUT = 5
REFETCH = 60.0
"""Seconds between refetches of the keys for an unknown kid."""


@dataclass
class Access:
    """The Cloudflare Access check for one Access application: `team` signs the tokens, `aud` names the
    application, and a /ui request to `host` must carry one."""

    team: str
    """The team domain, such as example-team.cloudflareaccess.com."""
    aud: str
    """The Access application's audience tag."""
    host: str
    """The public host name whose /ui requests must carry a token."""
    keys: jwt.PyJWKClient = field(init=False)
    refetched: float = field(init=False, default=float("-inf"))

    def __post_init__(self) -> None:
        self.team = self.team.strip().removeprefix("https://").rstrip("/")
        self.host = self.host.strip().lower()
        self.keys = jwt.PyJWKClient(
            f"https://{self.team}/cdn-cgi/access/certs", lifespan=KEYS_FOR, timeout=FETCH_TIMEOUT
        )

    @property
    def issuer(self) -> str:
        """The `iss` the team's tokens carry: its domain over https."""
        return f"https://{self.team}"

    def applies(self, request: Request) -> bool:
        """The request came in on the public name, or carries a token anyway."""
        try:
            host = urlsplit("//" + request.headers.get("host", "")).hostname or ""
        except ValueError:
            host = ""
        return host == self.host or HEADER in request.headers

    def key(self, token: str) -> jwt.PyJWK:
        """The team's key the token names, refetching the keys for an unknown one once a REFETCH."""
        kid = jwt.get_unverified_header(token).get("kid")
        found = self.keys.match_kid(self.keys.get_signing_keys(), kid) if kid else None
        if found is None and kid and time.monotonic() - self.refetched >= REFETCH:
            self.refetched = time.monotonic()
            found = self.keys.match_kid(self.keys.get_signing_keys(refresh=True), kid)
        if found is None:
            raise jwt.PyJWKClientError(f"no key {kid!r} in the team's keys")
        return found

    def valid(self, token: str) -> bool:
        """The token is the team's, for our app, and in date."""
        try:
            jwt.decode(
                token,
                self.key(token).key,
                algorithms=["RS256"],
                audience=self.aud,
                issuer=self.issuer,
                leeway=LEEWAY,
                options={"require": ["exp", "nbf", "iss", "aud"]},
            )
        except jwt.PyJWTError:
            return False
        return True


def configured(team: str, aud: str, host: str) -> Access | None:
    """The check serve installs: None with all three unset, and ValueError with only some."""
    given = [value.strip() for value in (team, aud, host)]
    if not any(given):
        return None
    if not all(given):
        raise ValueError("set ASHIGARU_ACCESS_TEAM, ASHIGARU_ACCESS_AUD and ASHIGARU_ACCESS_HOST together")
    return Access(team, aud, host)
