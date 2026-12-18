"""claude_bump: the seat image's pins moved to a release, and the workflow that runs it."""

import base64
import json
import re
import shutil
from pathlib import Path
from typing import Any

import jwt
import pytest
import yaml
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

import claude_bump

ROOT = Path(__file__).resolve().parents[1]
OLD_SHA = "691b4200a99a44fe56a7e24f9e05a1e59f9d6c2ece5667f6e615b6d659a9d6fc"
NEW_SHA = "a" * 64
CONTAINERFILE = f"""FROM base
# Only one RPM is installed (noarch, one dist), so one hash covers it.
ARG ASHIGARU_VERSION=7.8.7
ARG ASHIGARU_SHA256={OLD_SHA}
RUN echo "${{ASHIGARU_SHA256}}  $rpm" | sha256sum -c --strict -
"""
BOOT_CHECK = """ashigaru --help > /dev/null
test "$(rpm -q --qf '%{VERSION}' ashigaru)" = 7.8.7
test "$(python3 -c 'import ashigaru; print(ashigaru.__version__)')" = 7.8.7
# The pane poller the entrypoint starts (a2316) runs `ashigaru pane`, which 7.3.1 added (a2318).
"""
SUMS = f"""{"b" * 64}  ashigaru-7.8.8-1.fc43.noarch.rpm
{NEW_SHA}  ashigaru-7.8.8-1.fc45.noarch.rpm
{"c" * 64}  ashigaru-desk-7.8.8-1.fc45.noarch.rpm
"""


def test_a_tag_must_be_a_release() -> None:
    assert claude_bump.version_of("v7.8.8") == "7.8.8"
    for bad in ("7.8.8", "v7.8", "v7.8.8-rc1", "main", "v7.8.8\n"):
        with pytest.raises(ValueError):
            claude_bump.version_of(bad)


def test_the_hash_is_the_fc45_cli_rpm() -> None:
    assert claude_bump.fc45_sha(SUMS, "7.8.8") == NEW_SHA
    assert claude_bump.fc45_sha(f"{NEW_SHA} *ashigaru-7.8.8-1.fc45.noarch.rpm\n", "7.8.8") == NEW_SHA
    with pytest.raises(ValueError, match="no ashigaru-7.8.9"):
        claude_bump.fc45_sha(SUMS, "7.8.9")


def test_bump_moves_every_pin_and_nothing_else() -> None:
    containerfile, boot_check, old = claude_bump.bump(CONTAINERFILE, BOOT_CHECK, "7.8.8", NEW_SHA)
    assert old == "7.8.7"
    assert containerfile == CONTAINERFILE.replace("7.8.7", "7.8.8").replace(OLD_SHA, NEW_SHA)
    assert boot_check == BOOT_CHECK.replace("= 7.8.7", "= 7.8.8")
    assert "which 7.3.1 added" in boot_check


@pytest.mark.parametrize(
    ("containerfile", "boot_check", "why"),
    [
        (CONTAINERFILE.replace("ARG ASHIGARU_VERSION", "ARG OTHER"), BOOT_CHECK, "found 0"),
        (CONTAINERFILE + "ARG ASHIGARU_SHA256=x\n", BOOT_CHECK, "found 2"),
        (CONTAINERFILE, BOOT_CHECK.replace("print(ashigaru", "print(other"), "found 0"),
        (CONTAINERFILE, BOOT_CHECK.replace("' ashigaru)\" = 7.8.7", "' ashigaru)\" = 7.8.6"), "pins 7.8.6"),
    ],
)
def test_a_layout_it_does_not_know_is_refused(containerfile: str, boot_check: str, why: str) -> None:
    with pytest.raises(ValueError, match=why):
        claude_bump.bump(containerfile, boot_check, "7.8.8", NEW_SHA)


def _key() -> tuple[rsa.RSAPrivateKey, str]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    return key, pem


def _claims(token: str, key: rsa.RSAPrivateKey) -> Any:
    options = {"verify_exp": False, "verify_iat": False}
    return jwt.decode(token, key.public_key(), algorithms=["RS256"], options=options)  # type: ignore[arg-type]


def _cryptography_sign(key_pem: str, data: bytes) -> bytes:
    key = serialization.load_pem_private_key(key_pem.encode(), password=None)
    assert isinstance(key, rsa.RSAPrivateKey)
    return key.sign(data, padding.PKCS1v15(), hashes.SHA256())


def test_the_jwt_is_rs256_from_the_client_id() -> None:
    key, pem = _key()
    token = claude_bump.app_jwt("Iv23liExample", pem, 1_800_000_000.0, sign=_cryptography_sign)
    assert _claims(token, key) == {
        "iss": "Iv23liExample",
        "iat": 1_800_000_000 - 60,
        "exp": 1_800_000_000 + 540,
    }


@pytest.mark.skipif(
    shutil.which("openssl") is None, reason="openssl is on the runner, not in every test image"
)
def test_openssl_signs_what_pyjwt_verifies() -> None:
    key, pem = _key()
    assert _claims(claude_bump.app_jwt("Iv23liExample", pem, 1_800_000_000.0), key)["iss"] == "Iv23liExample"


class FakeClaude:
    """The handful of GitHub endpoints open_bump uses, over one repository."""

    def __init__(self, pinned: str = "7.8.7", branch: bool = False, pull: bool = False) -> None:
        self.files = {
            "Containerfile": CONTAINERFILE.replace("7.8.7", pinned),
            "tests/image/boot-check.sh": BOOT_CHECK.replace("7.8.7", pinned),
        }
        self.branch, self.pull = branch, pull
        self.writes: list[tuple[str, str, dict[str, Any]]] = []

    def api(self, path: str, *_: str) -> Any:
        path = path.removeprefix("repos/crunchtools/claude")
        branch = [{"ref": "refs/heads/chore/ashigaru-7.8.8"}] if self.branch else []
        pull = [{"html_url": "https://github.com/crunchtools/claude/pull/9"}] if self.pull else []
        answers = {
            "": {"default_branch": "main"},
            "/git/ref/heads/main": {"object": {"sha": "base"}},
            "/git/trees/basetree": {
                "tree": [
                    {"path": "Containerfile", "mode": "100644", "sha": "cf"},
                    {"path": "tests", "mode": "040000", "sha": "teststree"},
                ]
            },
            "/git/trees/teststree": {"tree": [{"path": "image", "mode": "040000", "sha": "imagetree"}]},
            "/git/trees/imagetree": {"tree": [{"path": "boot-check.sh", "mode": "100755", "sha": "bc"}]},
            "/git/commits/base": {"tree": {"sha": "basetree"}},
            "/git/matching-refs/heads/chore/ashigaru-7.8.8": branch,
            "/pulls?state=open&head=crunchtools:chore/ashigaru-7.8.8": pull,
        }
        if path.startswith("/contents/"):
            name = path.removeprefix("/contents/").removesuffix("?ref=base")
            return {"content": base64.b64encode(self.files[name].encode()).decode()}
        return answers[path]

    def gh(self, *args: str, stdin: str | None = None) -> str:
        assert args[:2] == ("api", "-X") and args[4:] == ("--input", "-") and stdin is not None
        method, path, body = args[2], args[3], json.loads(stdin)
        self.writes.append((method, path, body))
        return json.dumps({"sha": "new", "html_url": "https://github.com/crunchtools/claude/pull/10"})


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> FakeClaude:
    claude = FakeClaude(**getattr(request, "param", {}))
    monkeypatch.setattr(claude_bump, "api", claude.api)
    monkeypatch.setattr(claude_bump, "gh", claude.gh)
    return claude


def test_open_bump_writes_one_commit_on_a_new_branch_and_opens_the_pr(fake: FakeClaude) -> None:
    said = claude_bump.open_bump("crunchtools/claude", "7.8.8", NEW_SHA)
    assert said == "opened https://github.com/crunchtools/claude/pull/10"
    (_, _, tree), (_, _, commit), ref, (_, _, pull) = fake.writes
    assert tree["base_tree"] == "basetree"
    written = {e["path"]: e["content"] for e in tree["tree"]}
    assert set(written) == {"Containerfile", "tests/image/boot-check.sh", "changelog.d/ashigaru-7.8.8.md"}
    modes = {e["path"]: e["mode"] for e in tree["tree"]}
    assert modes == {
        "Containerfile": "100644",
        "tests/image/boot-check.sh": "100755",
        "changelog.d/ashigaru-7.8.8.md": "100644",
    }
    assert f"ARG ASHIGARU_SHA256={NEW_SHA}" in written["Containerfile"]
    assert written["changelog.d/ashigaru-7.8.8.md"].startswith("Changed\n")
    assert "up from 7.8.7" in written["changelog.d/ashigaru-7.8.8.md"]
    assert commit["parents"] == ["base"] and commit["message"] == "chore: ashigaru 7.8.8"
    assert ref == (
        "POST",
        "repos/crunchtools/claude/git/refs",
        {"ref": "refs/heads/chore/ashigaru-7.8.8", "sha": "new"},
    )
    assert pull["head"] == "chore/ashigaru-7.8.8" and pull["base"] == "main"
    assert pull["title"] == "chore: ashigaru 7.8.8"


@pytest.mark.parametrize("fake", [{"branch": True, "pull": True}], indirect=True)
def test_a_rerun_moves_its_branch_and_keeps_the_open_pr(fake: FakeClaude) -> None:
    said = claude_bump.open_bump("crunchtools/claude", "7.8.8", NEW_SHA)
    assert said == "refreshed https://github.com/crunchtools/claude/pull/9"
    methods = [(m, p) for m, p, _ in fake.writes]
    assert ("PATCH", "repos/crunchtools/claude/git/refs/heads/chore/ashigaru-7.8.8") in methods
    assert not any(p.endswith("/pulls") for _, p in methods)


@pytest.mark.parametrize("fake", [{"pinned": "7.8.8"}, {"pinned": "7.9.0"}], indirect=True)
def test_a_release_claude_already_has_or_passed_changes_nothing(fake: FakeClaude) -> None:
    said = claude_bump.open_bump("crunchtools/claude", "7.8.8", NEW_SHA)
    assert "changes nothing" in said
    assert fake.writes == []


RPM = yaml.safe_load((ROOT / ".github" / "workflows" / "rpm.yml").read_text())
BUMP_TEXT = (ROOT / ".github" / "workflows" / "claude-bump.yml").read_text()
BUMP = yaml.safe_load(BUMP_TEXT)


def test_the_release_gets_sha256sums_of_every_rpm() -> None:
    steps = RPM["jobs"]["publish"]["steps"]
    runs = [step.get("run", "") for step in steps]
    assert "sha256sum -- *.rpm > SHA256SUMS" in runs
    assert any("rpms/*.rpm rpms/SHA256SUMS" in run for run in runs)


def test_the_bump_follows_a_release_rpm_run_and_holds_the_key_alone() -> None:
    assert BUMP[True]["workflow_run"] == {"workflows": [RPM["name"]], "types": ["completed"]}
    assert BUMP["permissions"] == {}
    (job,) = BUMP["jobs"].values()
    assert job["permissions"] == {"contents": "read"}
    assert isinstance(job["timeout-minutes"], int)
    assert "github.event.workflow_run.event == 'release'" in job["if"]
    assert "github.event.workflow_run.conclusion == 'success'" in job["if"]
    keyed = [step for step in job["steps"] if "ASHIGARU_APP_KEY" in str(step.get("env", {}))]
    assert len(keyed) == 1 and keyed[0]["run"].startswith("python3 scripts/claude_bump.py")
    assert "claude-code-action" not in BUMP_TEXT and "anthropic" not in BUMP_TEXT.lower()
    (checkout,) = [step for step in job["steps"] if step.get("uses", "").startswith("actions/checkout@")]
    assert checkout["with"]["ref"] == "${{ github.event.repository.default_branch }}"
    for step in job["steps"]:
        if "uses" in step:
            assert re.search(r"@[0-9a-f]{40}$", step["uses"]), step["uses"]
        assert "${{" not in step.get("run", ""), step
