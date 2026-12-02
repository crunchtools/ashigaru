"""The Worker keeps a host's josui-skills checkout current (a2191): seats only
read it, so a host without a Prime has each seat start the sync, rendered here."""

import re
import unittest
from pathlib import Path

WORKER = Path(__file__).resolve().parent.parent / "worker"
ROLE = WORKER / "roles" / "seat_host"


class SkillsSyncTest(unittest.TestCase):
    def render(self) -> str:
        import jinja2

        env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(ROLE / "templates"),
            autoescape=jinja2.select_autoescape(),
        )
        return env.get_template("ashigaru-skills-sync.service.j2").render(
            ansible_managed="managed",
            seat_skills_dir="/s/k",
            seat_skills_url="https://github.com/crunchtools/josui-skills",
            seat_image="quay.io/crunchtools/claude:latest",
        )

    def exec_start(self) -> str:
        out = self.render()
        line = re.search(r"^ExecStart=(.*?)(?<!\\)$", out, re.M | re.S)
        assert line
        return line.group(1).replace("\\\n", " ")

    def test_it_runs_the_seat_images_sync_on_the_mounted_checkout(self) -> None:
        cmd = self.exec_start()
        self.assertIn("-v /s/k:/skills ", cmd)
        self.assertIn("quay.io/crunchtools/claude:latest", cmd)
        self.assertIn("exec claude-skills-sync /skills'", cmd)
        self.assertIn("-e JOSUI_SKILLS_URL=https://github.com/crunchtools/josui-skills", cmd)

    def test_it_writes_as_the_seat_user_and_never_pulls(self) -> None:
        cmd = self.exec_start()
        self.assertIn("--user 0", cmd)
        self.assertIn("--pull=never", cmd)

    def test_it_is_not_a_seat_so_the_fence_never_meets_it(self) -> None:
        self.assertNotIn("io.crunchtools.seat-fence", self.render())

    def test_systemd_gets_a_literal_dollar(self) -> None:
        self.assertIn('"$${JOSUI_SKILLS_URL}"', self.exec_start())

    def test_its_container_is_limited(self) -> None:
        cmd = self.exec_start()
        for limit in ("--memory=512m", "--memory-swap=512m", "--cpus=1", "--pids-limit=256"):
            self.assertIn(limit, cmd)
        self.assertIn("TimeoutStartSec=120", self.render())

    def test_no_host_timer_schedules_it(self) -> None:
        # O5: a host's private timer is not a fleet scheduler; seats start it.
        self.assertFalse(list(ROLE.rglob("ashigaru-skills-sync.timer*")))
        self.assertNotIn("ashigaru-skills-sync.timer", (ROLE / "tasks" / "main.yml").read_text())

    def seat_unit(self, sync: bool) -> str:
        import jinja2

        env = jinja2.Environment(
            loader=jinja2.FileSystemLoader(WORKER / "roles" / "seat" / "templates"),
            autoescape=jinja2.select_autoescape(),
        )
        return env.get_template("seat.container.j2").render(
            ansible_managed="managed",
            seat={
                "desk": "D 1",
                "kind": "vertex",
                "class": "vertex",
                "name": "vertex1",
                "address": "198.51.100.40",
                "slot": 5,
            },
            seat_kinds={"vertex": {}},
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
            seat_skills_sync=sync,
        )

    def test_a_seat_starts_it_first_and_never_fails_on_it(self) -> None:
        line = "ExecStartPre=-/usr/bin/systemctl --user start ashigaru-skills-sync.service"
        self.assertIn(line, self.seat_unit(True))
        self.assertNotIn("ashigaru-skills-sync", self.seat_unit(False))

    def test_the_host_tasks_install_it_only_when_asked(self) -> None:
        tasks = (ROLE / "tasks" / "main.yml").read_text()
        blocks = [
            b
            for b in re.split(r"\n(?=- name:)", tasks)
            if "skills sync" in b.lower() or "ashigaru-skills-sync" in b
        ]
        self.assertEqual(len(blocks), 2)
        for b in blocks:
            self.assertIn("when: seat_skills_sync | bool", b)
        defaults = (ROLE / "defaults" / "main.yml").read_text()
        self.assertIn("seat_skills_sync: false", defaults)


if __name__ == "__main__":
    unittest.main()
