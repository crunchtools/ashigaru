"""Seat ssh access, bounded by the server a seat runs on (a2070, #292).

Seats on a desktop (seat_desktops: Dolza, breetai) may ssh into every
desktop; seats anywhere else never may. The per-host fence lists encode that
boundary, and these filters check it. seat-ssh (crunchtools/josui) is the only
writer of a desktop's authorized_keys, so the seat role never names one.
Pure functions over inventory values, so tests import them without Ansible.
"""

from __future__ import annotations

from typing import Any


def fence_address(element: str) -> str:
    """The address of one nft "address . port" fence element."""
    return element.split(" . ", 1)[0].strip()


def seat_boundary_violations(
    host: str, fence_ssh: dict[str, list[str]], desktops: dict[str, list[str]], targets: list[dict[str, Any]]
) -> list[str]:
    """What breaks the boundary on `host`; empty when it holds.

    A desktop's max and vertex lists each reach every desktop. Any other
    host's lists reach none. No host's seat_access_targets names a desktop:
    seat-ssh writes the keys there.
    """
    out: list[str] = []
    desk_of = {addr: name for name, addrs in desktops.items() for addr in addrs}
    for billing in ("max", "vertex"):
        reached = {desk_of[a] for a in map(fence_address, fence_ssh.get(billing, [])) if a in desk_of}
        if host in desktops:
            out += [
                f"{host} is a desktop: seat_fence_ssh.{billing} must reach {name} "
                f"({', '.join(desktops[name])})"
                for name in sorted(set(desktops) - reached)
            ]
        else:
            out += [
                f"{host} is not a desktop: seat_fence_ssh.{billing} must not reach {name}"
                for name in sorted(reached)
            ]
    out += [
        f"seat_access_targets names desktop {t['host']}: seat-ssh alone writes its keys"
        for t in targets
        if t.get("host") in desktops
    ]
    return out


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
