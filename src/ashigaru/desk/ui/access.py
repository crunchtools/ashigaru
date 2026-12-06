"""Cloudflare Access in front of /ui on the public name: the Desk checks the token itself.

Apache on the public vhost passes a /ui request on only when it came from a Cloudflare edge carrying
Cf-Access-Jwt-Assertion, then sets the front header. Anyone can front our origin through their own
Cloudflare zone and send any header, so the front header alone is not enough there: the token must be
an RS256 JWT signed by one of the team's keys (its JWKS at https://<team>/cdn-cgi/access/certs), for
our Access app (aud), issued by the team (iss), and in date (exp, nbf).

The check runs on a request to the public Host, and on any request that carries the token, before the
front header is looked at; a request that fails it is 403. The WireGuard vhost sends neither, so it is
untouched. With the team or the audience unset (serve reads ASHIGARU_ACCESS_TEAM, ASHIGARU_ACCESS_AUD
and ASHIGARU_ACCESS_HOST) there is no check, so the Desk can ship before the vhost is configured.
"""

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


@dataclass
class Access:
    team: str
    """The team domain, such as morning-snowflake-6130.cloudflareaccess.com."""
    aud: str
    """The Access application's audience tag."""
    host: str = ""
    """The public host name whose /ui requests must carry a token; empty, only those that do."""
    keys: jwt.PyJWKClient = field(init=False)

    def __post_init__(self) -> None:
        self.team = self.team.strip().removeprefix("https://").rstrip("/")
        self.host = self.host.strip().lower()
        self.keys = jwt.PyJWKClient(
            f"https://{self.team}/cdn-cgi/access/certs", lifespan=KEYS_FOR, timeout=FETCH_TIMEOUT
        )

    @property
    def issuer(self) -> str:
        return f"https://{self.team}"

    def applies(self, request: Request) -> bool:
        """The request came in on the public name, or carries a token anyway."""
        try:
            host = urlsplit("//" + request.headers.get("host", "")).hostname or ""
        except ValueError:
            host = ""
        return bool(self.host and host == self.host) or HEADER in request.headers

    def valid(self, token: str) -> bool:
        """The token is the team's, for our app, and in date."""
        try:
            key = self.keys.get_signing_key_from_jwt(token)
            jwt.decode(
                token,
                key.key,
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
    """The check serve installs, or None when the team or the audience is unset."""
    return Access(team, aud, host) if team.strip() and aud.strip() else None
