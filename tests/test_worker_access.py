"""The Worker's seat ssh boundary (a2070, #292): access follows the server a
seat runs on, not its billing, and seat-ssh alone writes a desktop's keys.
The filters are pure Python; the roles are read as text to prove they use them."""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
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
                self.TARGETS, kind, "dolza", {"gloval": "203.0.113.1", "dolza": "203.0.113.2"}, DESKTOPS
            )
            self.assertEqual(logins, [{"host": "gloval", "user": "root", "pin": "203.0.113.1"}], kind)

    def test_a_removed_seat_never_touches_a_desktops_keys(self) -> None:
        owners = seat_access.seat_key_owners(self.TARGETS, DESKTOPS)
        self.assertEqual(owners, [["gloval", "root"], ["gloval", "scott"]])

    def test_own_kinds_still_log_in_on_their_own_server(self) -> None:
        targets = [{"host": "exedore", "users": [], "kinds": [], "own_kinds": ["max"], "own_users": ["root"]}]
        logins = seat_access.seat_key_logins(targets, "max", "exedore", {"exedore": "203.0.113.3"}, DESKTOPS)
        self.assertEqual(logins, [{"host": "exedore", "user": "root", "pin": "203.0.113.3"}])

    def test_own_kinds_get_no_login_on_a_server_they_do_not_run_on(self) -> None:
        targets = [{"host": "exedore", "users": [], "kinds": [], "own_kinds": ["max"], "own_users": ["root"]}]
        logins = seat_access.seat_key_logins(targets, "max", "gloval", {"exedore": "203.0.113.3"}, DESKTOPS)
        self.assertEqual(logins, [])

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


# ansible-core is a dev dependency: the project venv carries ansible-playbook.
ANSIBLE_PLAYBOOK = Path(sys.executable).parent / "ansible-playbook"


class BoundaryThroughAnsibleTest(unittest.TestCase):
    """seat_host's boundary.yml, run by Ansible with the Worker's ansible.cfg: the
    filter plugin loads and the assert passes or fails with its message."""

    def play(self, host: str, fence: dict) -> subprocess.CompletedProcess:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        hostvars = {
            "ansible_connection": "local",
            "ansible_python_interpreter": sys.executable,
            "seat_fence_ssh": fence,
            "seat_desktops": DESKTOPS,
            "seat_access_targets": SERVERS,
        }
        (tmp / "inventory.json").write_text(json.dumps({"all": {"hosts": {host: hostvars}}}))
        task = WORKER / "roles" / "seat_host" / "tasks" / "boundary.yml"
        play = [
            {"hosts": "all", "gather_facts": False, "tasks": [{"ansible.builtin.include_tasks": str(task)}]}
        ]
        (tmp / "play.yml").write_text(json.dumps(play))
        env = {
            **os.environ,
            "ANSIBLE_CONFIG": str(WORKER / "ansible.cfg"),
            "ANSIBLE_HOME": str(tmp / "home"),
            "ANSIBLE_LOCAL_TEMP": str(tmp / "tmp"),
            "ANSIBLE_NOCOLOR": "1",
        }
        argv = [str(ANSIBLE_PLAYBOOK), "-i", str(tmp / "inventory.json"), str(tmp / "play.yml")]
        return subprocess.run(argv, env=env, capture_output=True, text=True, timeout=300)

    def test_a_desktop_reaching_both_desktops_passes(self) -> None:
        r = self.play("dolza", {"max": BOTH_DESKTOPS, "vertex": BOTH_DESKTOPS})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_an_exedore_inventory_that_names_dolza_fails_with_the_message(self) -> None:
        r = self.play("exedore", {"max": [GLOVAL, "192.0.2.20 . 22"], "vertex": [GLOVAL]})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(
            "exedore is not a desktop: seat_fence_ssh.max must not reach dolza", r.stdout + r.stderr
        )


if __name__ == "__main__":
    unittest.main()


class SeatHostsTest(unittest.TestCase):
    """A kind's add_hosts become its seats' AddHost lines (a2134): seats have no
    DNS, so a host they ssh to by name is in their /etc/hosts or nowhere."""

    def render(self, kinds: dict) -> str:
        import jinja2

        # A quadlet, not HTML: select_autoescape leaves .j2 unescaped, as Ansible does.
        env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(WORKER / "roles" / "seat" / "templates"),
            autoescape=jinja2.select_autoescape(),
        )
        return env.get_template("seat.container.j2").render(
            ansible_managed="managed",
            seat={
                "desk": "D 1 - Vertex",
                "kind": "vertex",
                "class": "vertex",
                "name": "vertex1",
                "address": "198.51.100.40",
                "slot": 5,
            },
            seat_kinds=kinds,
            seat_image="img",
            seat_network="seats",
            seat_gateway="198.51.100.55",
            seat_gateway_unit="trentina.service",
            seat_services_dir="/s",
            seat_agents_dir="/s/a",
            seat_identity_dir="/s/i",
            seat_skills_dir="/s/k",
            seat_ssh_config_dir="/s/ssh",
            ashigaru_url="http://desk",
        )

    def test_a_kinds_add_hosts_are_its_seats_addhost_lines(self) -> None:
        out = self.render(
            {
                "vertex": {
                    "profile": "p",
                    "add_hosts": ["git.example.com:203.0.113.7", "git.example.com:203.0.113.8"],
                }
            }
        )
        self.assertEqual(
            re.findall(r"^AddHost=.*$", out, re.M),
            ["AddHost=git.example.com:203.0.113.7", "AddHost=git.example.com:203.0.113.8"],
        )

    def test_a_kind_without_add_hosts_gets_none(self) -> None:
        self.assertNotIn("AddHost=", self.render({"vertex": {"profile": "p"}}))

    def test_seat_known_hosts_are_kept_in_the_seats_known_hosts(self) -> None:
        tasks = (WORKER / "roles" / "seat_host" / "tasks" / "main.yml").read_text()
        block = next(b for b in re.split(r"\n(?=- name:)", tasks) if "seat_known_hosts" in b)
        self.assertIn("lineinfile", block)
        self.assertIn('path: "{{ seat_ssh_config_dir }}/known_hosts"', block)
