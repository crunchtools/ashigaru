"""The Worker keeps a host's josui-skills checkout current (a2191): seats only
read it, so a host without a Prime needs the host timer, rendered here."""

import re
import unittest
from pathlib import Path

ROLE = Path(__file__).resolve().parent.parent / "worker" / "roles" / "seat_host"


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

    def test_the_host_tasks_install_it_only_when_asked(self) -> None:
        tasks = (ROLE / "tasks" / "main.yml").read_text()
        blocks = [b for b in re.split(r"\n(?=- name:)", tasks) if "ashigaru-skills-sync" in b]
        self.assertEqual(len(blocks), 3)
        for b in blocks:
            self.assertIn("when: seat_skills_sync | bool", b)
        defaults = (ROLE / "defaults" / "main.yml").read_text()
        self.assertIn("seat_skills_sync: false", defaults)


if __name__ == "__main__":
    unittest.main()
