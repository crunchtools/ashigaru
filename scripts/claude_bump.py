#!/usr/bin/env python3
"""Open the crunchtools/claude pull request that moves the seat image to an ashigaru release.

rpm.yml attaches each release's RPMs and their SHA256SUMS. The seat image
(crunchtools/claude) installs the fc45 RPM, pinned three ways: ASHIGARU_VERSION
and ASHIGARU_SHA256 in its Containerfile, and the two version pins in its boot
gate, tests/image/boot-check.sh. This moves all of them in one commit on
chore/ashigaru-X.Y.Z, with a changelog fragment, and opens the pull request;
claude's own CI then builds the image, checks the hash and boots it.

It runs as the Ashigaru App, with a token for crunchtools/claude alone holding
contents and pull-requests write, revoked when it is done. It runs no model.
It does nothing when claude already pins this version or a newer one, and a
second run for the same release moves the branch rather than opening a second
pull request.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from common import api, gh

CLAUDE = "crunchtools/claude"
CONTAINERFILE = "Containerfile"
BOOT_CHECK = "tests/image/boot-check.sh"
GITHUB_API = "https://api.github.com"
TAG = re.compile(r"v\d+\.\d+\.\d+")
VERSION_ARG = re.compile(r"^ARG ASHIGARU_VERSION=(?P<value>\S+)$", re.M)
SHA_ARG = re.compile(r"^ARG ASHIGARU_SHA256=(?P<value>\S+)$", re.M)
# The boot gate's two pins: the RPM's version and the package's own __version__.
# Every pin's pattern names what it pins `value`; a boot pin names what precedes it `lead`.
BOOT_PINS = (
    re.compile(r"""^(?P<lead>test "\$\(rpm -q --qf '%\{VERSION\}' ashigaru\)" = )(?P<value>\S+)$""", re.M),
    re.compile(
        r"""^(?P<lead>test "\$\(python3 -c 'import ashigaru; print\(ashigaru\.__version__\)'\)" = )"""
        r"(?P<value>\S+)$",
        re.M,
    ),
)
PERMISSIONS = {"contents": "write", "pull_requests": "write"}
# A JWT may live ten minutes: backdated a minute for clock drift, expiring a minute early.
JWT_BACKDATE_SECONDS = 60
JWT_LIFETIME_SECONDS = 540
HTTP_TIMEOUT_SECONDS = 30


def version_of(tag: str) -> str:
    """`v7.8.8` as `7.8.8`; anything else is refused, since it reaches a branch name and a commit."""
    if not TAG.fullmatch(tag):
        raise ValueError(f"{tag!r} is not a release tag (vX.Y.Z)")
    return tag[1:]


def parts(version: str) -> tuple[int, int, int]:
    """`7.8.8` as (7, 8, 8), so versions compare in release order."""
    major, minor, patch = version.split(".")
    return (int(major), int(minor), int(patch))


def fc45_sha(sums: str, version: str) -> str:
    """The fc45 RPM's hash from a SHA256SUMS file, the one RPM the seat image installs."""
    rpm = f"ashigaru-{version}-1.fc45.noarch.rpm"
    for line in sums.splitlines():
        digest, _, name = line.partition(" ")
        if name.lstrip(" *") == rpm and re.fullmatch(r"[0-9a-f]{64}", digest):
            return digest
    raise ValueError(f"SHA256SUMS lists no {rpm}")


def _one(pattern: re.Pattern[str], text: str, where: str) -> str:
    """The `value` the pattern pins in `text`, which it must match exactly once."""
    found = [match["value"] for match in pattern.finditer(text)]
    if len(found) != 1:
        raise ValueError(f"{where}: expected one match of {pattern.pattern!r}, found {len(found)}")
    return found[0]


def bump(containerfile: str, boot_check: str, version: str, sha: str) -> tuple[str, str, str]:
    """(the new Containerfile, the new boot gate, the version they pinned before).

    Every pin must be found exactly once and the boot gate must agree with the
    Containerfile: a layout this does not recognise is refused, not half-edited.
    """
    old = _one(VERSION_ARG, containerfile, CONTAINERFILE)
    _one(SHA_ARG, containerfile, CONTAINERFILE)
    for pin in BOOT_PINS:
        pinned = _one(pin, boot_check, BOOT_CHECK)
        if pinned != old:
            raise ValueError(f"{BOOT_CHECK} pins {pinned}, {CONTAINERFILE} pins {old}")
    containerfile = VERSION_ARG.sub(f"ARG ASHIGARU_VERSION={version}", containerfile)
    containerfile = SHA_ARG.sub(f"ARG ASHIGARU_SHA256={sha}", containerfile)
    for pin in BOOT_PINS:
        boot_check = pin.sub(lambda match: match["lead"] + version, boot_check)
    return containerfile, boot_check, old


def fragment(version: str, old: str) -> str:
    """claude's changelog.d entry: its release compiles it."""
    return (
        "Changed\n"
        f"Seats carry the Ashigaru CLI {version}, up from {old}, so they run the commands "
        "the Desk released.\n"
    )


def openssl_sign(key_pem: str, signing_input: bytes) -> bytes:
    """An RS256 signature by openssl, so the job installs nothing.

    The key reaches openssl through a pipe, never a file: a PEM key is far
    smaller than a pipe's buffer, so writing it all before openssl starts never
    blocks.
    """
    read_end, write_end = os.pipe()
    with os.fdopen(write_end, "w") as pipe:
        pipe.write(key_pem)
    try:
        return subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", f"/dev/fd/{read_end}"],
            input=signing_input,
            capture_output=True,
            check=True,
            pass_fds=(read_end,),
        ).stdout
    finally:
        os.close(read_end)


def app_jwt(
    client_id: str, key_pem: str, now: float, sign: Callable[[str, bytes], bytes] = openssl_sign
) -> str:
    """The App's RS256 JWT."""

    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    issued = int(now)
    header = b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    claims = {"iat": issued - JWT_BACKDATE_SECONDS, "exp": issued + JWT_LIFETIME_SECONDS, "iss": client_id}
    signing_input = f"{header}.{b64(json.dumps(claims).encode())}"
    return f"{signing_input}.{b64(sign(key_pem, signing_input.encode()))}"


@contextmanager
def app_token(client_id: str, key_pem: str, repo: str) -> Iterator[str]:
    """An installation token for `repo` alone, holding PERMISSIONS alone, revoked on exit."""

    def call(method: str, path: str, auth: str, body: dict[str, Any] | None = None) -> Any:
        request = urllib.request.Request(
            f"{GITHUB_API}/{path}",
            data=json.dumps(body).encode() if body is not None else None,
            method=method,
            headers={
                "Accept": "application/vnd.github+json",
                "Authorization": auth,
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT_SECONDS) as response:
            answer = response.read()
        return json.loads(answer) if answer else None

    if not client_id or not key_pem:
        raise SystemExit("::error::ASHIGARU_CLIENT_ID and ASHIGARU_APP_KEY must both be set")
    bearer = f"Bearer {app_jwt(client_id, key_pem, time.time())}"
    installation = call("GET", f"repos/{repo}/installation", bearer)["id"]
    body = {"repositories": [repo.split("/", 1)[1]], "permissions": PERMISSIONS}
    token = call("POST", f"app/installations/{installation}/access_tokens", bearer, body)["token"]
    print(f"::add-mask::{token}")
    try:
        yield token
    finally:
        call("DELETE", "installation/token", f"token {token}")


def _post(path: str, body: dict[str, Any], method: str = "POST") -> Any:
    return json.loads(gh("api", "-X", method, path, "--input", "-", stdin=json.dumps(body)))


def _read(repo: str, path: str, ref: str) -> str:
    return base64.b64decode(api(f"repos/{repo}/contents/{path}?ref={ref}")["content"]).decode()


def _mode(repo: str, tree: str, path: str) -> str:
    """The mode `path` has in `tree`, read one directory at a time; 100644 for a new file."""
    *directories, name = path.split("/")
    for directory in directories:
        entries = api(f"repos/{repo}/git/trees/{tree}")["tree"]
        tree = next((e["sha"] for e in entries if e["path"] == directory), "")
        if not tree:
            return "100644"
    entries = api(f"repos/{repo}/git/trees/{tree}")["tree"]
    return next((e["mode"] for e in entries if e["path"] == name), "100644")


def _commit(repo: str, base: str, files: dict[str, str], message: str) -> str:
    """One commit on `base` writing `files`, each keeping the mode it had."""
    root = api(f"repos/{repo}/git/commits/{base}")["tree"]["sha"]
    entries = [
        {"path": path, "mode": _mode(repo, root, path), "type": "blob", "content": text}
        for path, text in files.items()
    ]
    tree = _post(f"repos/{repo}/git/trees", {"base_tree": root, "tree": entries})
    commit = {"message": message, "tree": tree["sha"], "parents": [base]}
    return str(_post(f"repos/{repo}/git/commits", commit)["sha"])


def _point(repo: str, branch: str, sha: str) -> None:
    """Create the branch at `sha`, or move it there: a rerun replaces its own earlier commit."""
    exists = any(
        r["ref"] == f"refs/heads/{branch}" for r in api(f"repos/{repo}/git/matching-refs/heads/{branch}")
    )
    if exists:
        _post(f"repos/{repo}/git/refs/heads/{branch}", {"sha": sha, "force": True}, method="PATCH")
    else:
        _post(f"repos/{repo}/git/refs", {"ref": f"refs/heads/{branch}", "sha": sha})


def open_bump(repo: str, version: str, sha: str) -> str:
    """Open (or refresh) the bump pull request in `repo`; say what was done."""
    default = api(f"repos/{repo}")["default_branch"]
    base = api(f"repos/{repo}/git/ref/heads/{default}")["object"]["sha"]
    containerfile, boot_check, old = bump(
        _read(repo, CONTAINERFILE, base), _read(repo, BOOT_CHECK, base), version, sha
    )
    if parts(old) >= parts(version):
        return f"{repo} already pins ashigaru {old}; {version} changes nothing"
    branch = f"chore/ashigaru-{version}"
    title = f"chore: ashigaru {version}"
    files = {
        CONTAINERFILE: containerfile,
        BOOT_CHECK: boot_check,
        f"changelog.d/ashigaru-{version}.md": fragment(version, old),
    }
    _point(repo, branch, _commit(repo, base, files, title))
    owner = repo.split("/", 1)[0]
    found = api(f"repos/{repo}/pulls?state=open&head={owner}:{branch}")
    if found:
        return f"refreshed {found[0]['html_url']}"
    body = (
        f"Moves the seat image from ashigaru {old} to {version}: `ASHIGARU_VERSION`, "
        f"`ASHIGARU_SHA256` (the v{version} release's fc45 RPM, from its SHA256SUMS) and "
        f"the two version pins in `{BOOT_CHECK}`. The image build checks the RPM against the "
        "hash and the boot gate checks the installed version.\n\n"
        "Opened by crunchtools/ashigaru's claude-bump workflow when the release's RPMs were published."
    )
    pull = _post(f"repos/{repo}/pulls", {"title": title, "head": branch, "base": default, "body": body})
    return f"opened {pull['html_url']}"


def main() -> int:
    """Open the bump for the release named on the command line and report it on stdout."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", required=True, help="the ashigaru release, as vX.Y.Z")
    parser.add_argument("--sums", required=True, type=Path, help="that release's SHA256SUMS")
    parser.add_argument("--repo", default=CLAUDE)
    args = parser.parse_args()
    version = version_of(args.tag)
    sha = fc45_sha(args.sums.read_text(), version)
    # Read once and dropped from the environment, so nothing `gh` runs inherits the key.
    client_id, key = os.environ.pop("ASHIGARU_CLIENT_ID", ""), os.environ.pop("ASHIGARU_APP_KEY", "")
    with app_token(client_id, key, args.repo) as token:
        os.environ["GH_TOKEN"] = token
        print(open_bump(args.repo, version, sha))
    return 0


if __name__ == "__main__":
    sys.exit(main())
