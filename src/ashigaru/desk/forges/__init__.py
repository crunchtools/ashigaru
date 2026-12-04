"""Forge adapters: the only code that knows a forge's headers, signatures and payloads.

A forge adapter verifies its own webhook signature, names the delivery, and maps
its events into the Desk's normalized shapes: a CIUpdate (one check of one
commit) and an IntakeItem (one issue, PR or ticket for the queue). The Desk
picks the adapter whose configured secret verifies a delivery, so one Desk
serves several forges, and nothing outside this package names one.

A forge posts to /webhook/<name>. A new forge is a new module here and a line
in FORGES. A forge whose API can be read as an App, not a person's token, is
also in APPS; one that runs at an address of the owner's choosing, bound to one
scope, is in HOSTED. An adapter that is a Writer is written back to (writeback.py).
"""

from collections.abc import Callable, Mapping

from . import github, rt
from .base import (
    AppForge,
    CIUpdate,
    Cutting,
    Delivery,
    Filing,
    Forge,
    Found,
    Gone,
    Hosted,
    IntakeItem,
    Merging,
    Pull,
    Releases,
    Releasing,
    Search,
    Token,
    Tree,
    Writer,
)

__all__ = [
    "APPS",
    "AppForge",
    "DEFAULT",
    "FORGES",
    "HOSTED",
    "CIUpdate",
    "Cutting",
    "Delivery",
    "Filing",
    "Forge",
    "Found",
    "Gone",
    "Hosted",
    "IntakeItem",
    "Merging",
    "Pull",
    "Releases",
    "Releasing",
    "Search",
    "Token",
    "Tree",
    "Writer",
    "account",
    "app_token",
    "bound",
]

FORGES: dict[str, Forge] = {forge.name: forge for forge in (github.FORGE, rt.FORGE)}

DEFAULT = github.FORGE.name
"""The forge the bare ASHIGARU_WEBHOOK_SECRET belongs to, the name the first deploy used."""

APPS: dict[str, AppForge] = {forge.name: forge for forge in (github.FORGE,)}
"""The forges whose reads can go as an App: ASHIGARU_FORGE_APP_ID_<FORGE> and its key file."""

HOSTED: dict[str, Hosted] = {forge.name: forge for forge in (rt.FORGE,)}
"""The forges bound to an address (ASHIGARU_FORGE_URL_<FORGE>) and a scope (ASHIGARU_FORGE_ORG_<FORGE>)."""


def bound(
    urls: Mapping[str, str], scopes: Mapping[str, str], links: Mapping[str, str] | None = None
) -> dict[str, Forge]:
    """Every adapter, each one in HOSTED bound to its URL, scope and link URL (unbound, it takes
    nothing)."""
    links = links or {}
    return {
        name: HOSTED[name].at(urls.get(name, ""), scopes.get(name, ""), links.get(name, ""))
        if name in HOSTED
        else forge
        for name, forge in FORGES.items()
    }


def account(forge: str, name: str) -> str:
    """A trusted author as `forge` compares accounts: a hosted forge's adapter says how (RT's addresses
    are bare and lowercased), any other's is kept as written."""
    return HOSTED[forge].account(name) if forge in HOSTED else name


def app_token(forge: str, app_id: str, key_pem: str, org: str) -> Callable[[], str]:
    """A source of `forge`'s App installation token for `org`. Raises ValueError for a forge not in
    APPS, an org it cannot name, or a key it cannot sign with, so a bad key stops `serve` instead of
    every read."""
    if forge not in APPS:
        raise ValueError(f"{forge} has no App")
    return APPS[forge].app(app_id, key_pem, org)
