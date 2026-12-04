"""Seat ssh access (a2070, #292; a2171).

Which servers a seat may ssh to is enforced by the gateway's ssh grants (with
host-key pins) and the keys seat-ssh (crunchtools/josui) writes, not by the
seat fence, which lets a seat reach only its gateway. seat-ssh is also the only
writer of a desktop's authorized_keys, so the seat role never names one.
Pure functions over inventory values, so tests import them without Ansible.
"""

from __future__ import annotations

from typing import Any


def seat_boundary_violations(desktops: dict[str, list[str]], targets: list[dict[str, Any]]) -> list[str]:
    """What breaks the boundary; empty when it holds.

    No host's seat_access_targets names a desktop: seat-ssh writes the keys there.
    """
    return [
        f"seat_access_targets names desktop {t['host']}: seat-ssh alone writes its keys"
        for t in targets
        if t.get("host") in desktops
    ]


def seat_key_logins(
    targets: list[dict[str, Any]],
    kind: str,
    host: str,
    ssh_from: dict[str, str],
    desktops: dict[str, list[str]],
) -> list[dict[str, str]]:
    """Where a seat of `kind` on `host` is a login: {host, user, pin}, never on a desktop.

    `kinds` get `users` on the target; `own_kinds` get `own_users` only on the
    host the seat runs on.
    """
    out: list[dict[str, str]] = []
    for t in targets:
        if t["host"] in desktops:
            continue
        if kind in t.get("kinds", []):
            users = t.get("users", [])
        elif kind in t.get("own_kinds", []) and t["host"] == host:
            users = t.get("own_users", [])
        else:
            users = []
        out += [{"host": t["host"], "user": u, "pin": ssh_from[t["host"]]} for u in users]
    return out


def seat_key_owners(targets: list[dict[str, Any]], desktops: dict[str, list[str]]) -> list[list[str]]:
    """Every [host, user] whose authorized_keys a seat's key may be in, never on a desktop."""
    users = [
        "root",
        *sorted({u for t in targets for u in [*t.get("users", []), *t.get("own_users", [])]} - {"root"}),
    ]
    hosts = [t["host"] for t in targets if t["host"] not in desktops]
    return [[h, u] for h in dict.fromkeys(hosts) for u in users]


class FilterModule:
    def filters(self) -> dict[str, Any]:
        return {
            "seat_boundary_violations": seat_boundary_violations,
            "seat_key_logins": seat_key_logins,
            "seat_key_owners": seat_key_owners,
        }
