"""Forge adapters: the only code that knows a forge's headers, signatures and payloads.

A forge adapter verifies its own webhook signature, names the delivery, and maps
its events into the Desk's normalized shapes: a CIUpdate (one check of one
commit) and an IntakeItem (one issue, PR or ticket for the queue). The Desk
picks the adapter whose configured secret verifies a delivery, so one Desk
serves several forges, and nothing outside this package names one.

A forge posts to /webhook/<name>. A new forge is a new module here and a line
in FORGES. A forge whose API can be read as an App, not a person's token, is
also in APPS.
"""

from collections.abc import Callable

from . import github
from .base import AppForge, CIUpdate, Delivery, Forge, Found, IntakeItem, Releases, Search, Token

__all__ = [
    "APPS",
    "AppForge",
    "DEFAULT",
    "FORGES",
    "CIUpdate",
    "Delivery",
    "Forge",
    "Found",
    "IntakeItem",
    "Releases",
    "Search",
    "Token",
    "app_token",
]

FORGES: dict[str, Forge] = {forge.name: forge for forge in (github.FORGE,)}

DEFAULT = github.FORGE.name
"""The forge the bare ASHIGARU_WEBHOOK_SECRET belongs to, the name the first deploy used."""

APPS: dict[str, AppForge] = {forge.name: forge for forge in (github.FORGE,)}
"""The forges whose reads can go as an App: ASHIGARU_FORGE_APP_ID_<FORGE> and its key file."""


def app_token(forge: str, app_id: str, key_pem: str, org: str) -> Callable[[], str]:
    """A source of `forge`'s App installation token for `org`. Raises ValueError for a forge not in
    APPS, an org it cannot name, or a key it cannot sign with, so a bad key stops `serve` instead of
    every read."""
    if forge not in APPS:
        raise ValueError(f"{forge} has no App")
    return APPS[forge].app(app_id, key_pem, org)
