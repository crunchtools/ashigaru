"""The Worker's seat ssh boundary (a2070, #292): access follows the server a
seat runs on, not its billing, and seat-ssh alone writes a desktop's keys.
The filters are pure Python; the roles are read as text to prove they use them."""

import importlib.util
import re
import unittest
from pathlib import Path

WORKER = Path(__file__).resolve().parent.parent / "worker"
_spec = importlib.util.spec_from_file_location("seat_access", WORKER / "filter_plugins" / "seat_access.py")
assert _spec and _spec.loader
seat_access = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(seat_access)

DESKTOPS = {"dolza": ["192.0.2.20"], "breetai": ["192.0.2.30"]}
GLOVAL = "192.0.2.1 . 22"
BOTH_DESKTOPS = [GLOVAL, "192.0.2.20 . 22", "192.0.2.30 . 22"]
SERVERS = [{"host": "gloval", "users": ["root"], "kinds": ["max", "vertex", "prime"]}]


def violations(host: str, fence: dict, targets: list | None = None) -> list[str]:
    return seat_access.seat_boundary_violations(
        host, fence, DESKTOPS, SERVERS if targets is None else targets
    )


class BoundaryTest(unittest.TestCase):
    def test_an_exedore_inventory_that_names_dolza_is_rejected(self) -> None:
        found = violations("exedore", {"max": [GLOVAL, "192.0.2.20 . 22"], "vertex": [GLOVAL]})
        self.assertEqual(found, ["exedore is not a desktop: seat_fence_ssh.max must not reach dolza"])

    def test_exedore_reaching_only_servers_holds(self) -> None:
        self.assertEqual(violations("exedore", {"max": [GLOVAL], "vertex": [GLOVAL]}), [])

    def test_a_desktop_reaches_both_desktops_whatever_the_billing(self) -> None:
        self.assertEqual(violations("dolza", {"max": BOTH_DESKTOPS, "vertex": BOTH_DESKTOPS}), [])

    def test_a_desktops_max_list_missing_its_own_desktop_is_rejected(self) -> None:
        # a1769's mistake: billing, not the server, locked Dolza's Max seats out of Dolza.
        found = violations("dolza", {"max": [GLOVAL, "192.0.2.30 . 22"], "vertex": BOTH_DESKTOPS})
        self.assertEqual(found, ["dolza is a desktop: seat_fence_ssh.max must reach dolza (192.0.2.20)"])

    def test_seat_access_targets_naming_a_desktop_is_rejected(self) -> None:
        targets = [*SERVERS, {"host": "dolza", "users": ["root"], "kinds": ["vertex"]}]
        found = violations("exedore", {"max": [GLOVAL], "vertex": [GLOVAL]}, targets)
        self.assertEqual(found, ["seat_access_targets names desktop dolza: seat-ssh alone writes its keys"])

    def test_the_example_inventory_holds(self) -> None:
        text = (WORKER / "inventory.example" / "host_vars" / "desk1.yml").read_text()
        fence = {
            k: re.findall(r'"([^"]+)"', v) for k, v in re.findall(r"^  (max|vertex): (\[.*\])$", text, re.M)
        }
        self.assertEqual(set(fence), {"max", "vertex"})
        found = seat_access.seat_boundary_violations(
            "desk1", fence, {"desk1": ["192.0.2.20"]}, [{"host": "server1"}]
        )
        self.assertEqual(found, [])


class DesktopKeysTest(unittest.TestCase):
    TARGETS = [
        *SERVERS,
        {
            "host": "dolza",
            "users": ["root", "scott"],
            "kinds": ["vertex", "prime"],
            "own_kinds": ["max"],
            "own_users": ["root"],
        },
    ]

    def test_a_seat_is_never_a_login_on_a_desktop(self) -> None:
        for kind in ("max", "vertex", "prime"):
            logins = seat_access.seat_key_logins(
                self.TARGETS, kind, "dolza", {"gloval": "10.0.0.1", "dolza": "10.0.0.2"}, DESKTOPS
            )
            self.assertEqual(logins, [{"host": "gloval", "user": "root", "pin": "10.0.0.1"}], kind)

    def test_a_removed_seat_never_touches_a_desktops_keys(self) -> None:
        owners = seat_access.seat_key_owners(self.TARGETS, DESKTOPS)
        self.assertEqual(owners, [["gloval", "root"], ["gloval", "scott"]])

    def test_own_kinds_still_log_in_on_their_own_server(self) -> None:
        targets = [{"host": "exedore", "users": [], "kinds": [], "own_kinds": ["max"], "own_users": ["root"]}]
        logins = seat_access.seat_key_logins(targets, "max", "exedore", {"exedore": "10.0.0.3"}, DESKTOPS)
        self.assertEqual(logins, [{"host": "exedore", "user": "root", "pin": "10.0.0.3"}])

    def test_the_seat_role_writes_and_removes_keys_only_through_the_filters(self) -> None:
        tasks = WORKER / "roles" / "seat" / "tasks"
        present, absent = (tasks / "present.yml").read_text(), (tasks / "absent.yml").read_text()
        self.assertIn("seat_key_logins(seat_kind, inventory_hostname, seat_ssh_from, seat_desktops)", present)
        self.assertIn("seat_key_owners(seat_desktops)", absent)
        for path in tasks.glob("*.yml"):
            for block in re.split(r"\n(?=- name:)", path.read_text()):
                if "authorized_keys" in block and "delegate_to" in block:
                    self.assertRegex(
                        block, r"loop: \"\{\{ (seat_logins|seat_access_targets \| seat_key_owners)", path.name
                    )


if __name__ == "__main__":
    unittest.main()
