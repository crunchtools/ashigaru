"""The release preflight: `ashigaru release REPO VERSION ITEM` reads the repo first and refuses, before the
lease is taken or anything dispatched, a release sdlc's gates would refuse later.

What it reads is the repo's `chore/release-<version>` branch when one exists (a hand-made release commit,
which `write` copies), else its default branch, as a shallow clone (`tree`). What it refuses (`refusals`),
one sentence each naming the fix:

- a version that is not X.Y.Z, or not newer than the one the tree states;
- a tree that states no version (pyproject.toml's `[project].version`, a hatch version file, or
  package.json's);
- a CHANGELOG.md with nothing under `## [Unreleased]` (on a hand-made branch: no `## [<version>]`), or
  whose newest release is not the version the tree states;
- a file `[tool.sdlc] version-files` lists that does not exist or does not carry the stated version;
- a copy of the version `write` would leave behind because it is not listed: the root Containerfile's
  version LABEL, server.json's `version`, a package's literal `__version__` (`src/*/__init__.py`,
  `*/__init__.py`), or one that is listed but already states another version.

sdlc's `check` and `write` stay the authority; this reads the same rules so a refusal costs seconds,
not a lease, a dispatch and a red release job nobody watches.
"""

import json
import os
import re
import subprocess
import tempfile
import tomllib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Any

Read = Callable[[str], str | None]
"""A file's text at the tree read, by repo-relative path, or None when there is none."""

SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
CHANGELOG = "CHANGELOG.md"
UNRELEASED = re.compile(r"^## \[Unreleased\][ \t]*$(?P<body>.*?)(?=^## |\Z)", re.MULTILINE | re.DOTALL)
RELEASED = re.compile(r"^## \[(?P<version>[0-9]+\.[0-9]+\.[0-9]+)\]", re.MULTILINE)
LABEL = re.compile(
    r"^\s*(?:LABEL\s+)?(?:org\.opencontainers\.image\.)?version="
    r'"(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)"',
    re.MULTILINE,
)
"""A Containerfile's version LABEL, plain or OCI, as sdlc's `check` and the constitution's R2 read it."""
DUNDER = re.compile(r"""^__version__\s*(?::\s*str\s*)?=\s*["'](?P<version>[^"']*)["']""", re.MULTILINE)
PACKAGE_INITS = ("src/*/__init__.py", "*/__init__.py")
CONTAINERFILE = "Containerfile"
SERVER_JSON = "server.json"
GIT_TIMEOUT = 120


class PreflightError(Exception):
    """The repo could not be read, so nothing was checked."""


class Unparsable(ValueError):
    """A file the version is read from does not parse; the message names it and why."""


def _toml(read: Read, path: str) -> dict[str, Any]:
    try:
        return tomllib.loads(read(path) or "")
    except tomllib.TOMLDecodeError as error:
        raise Unparsable(f"{path} does not parse ({error}): fix it, then release") from error


def _hatch(doc: dict[str, Any], read: Read) -> tuple[str, str] | None:
    """The hatch version file a dynamic version names, and the X.Y.Z it holds, or None."""
    tool = doc.get("tool")
    hatch = tool.get("hatch") if isinstance(tool, dict) else None
    table = hatch.get("version") if isinstance(hatch, dict) else None
    path = table.get("path") if isinstance(table, dict) else None
    held = (read(path) or "").strip() if isinstance(path, str) else ""
    return (str(path), held) if SEMVER.fullmatch(held) else None


def stated(read: Read) -> tuple[str, str] | None:
    """(where, version): the file the tree states its version in and what it says, or None; Unparsable
    when pyproject.toml or package.json does not parse."""
    doc = _toml(read, "pyproject.toml")
    project = doc.get("project")
    if isinstance(project, dict):
        if isinstance(project.get("version"), str):
            return "pyproject.toml", project["version"]
        dynamic = project.get("dynamic")
        return _hatch(doc, read) if isinstance(dynamic, list) and "version" in dynamic else None
    try:
        found = json.loads(read("package.json") or "null")
    except ValueError as error:
        raise Unparsable(f"package.json does not parse ({error}): fix it, then release") from error
    version = found.get("version") if isinstance(found, dict) else None
    return ("package.json", version) if isinstance(version, str) else None


def version_files(read: Read) -> list[str]:
    """`[tool.sdlc] version-files`, from pyproject.toml, else sdlc.toml."""
    doc = _toml(read, "pyproject.toml") if read("pyproject.toml") is not None else _toml(read, "sdlc.toml")
    tool = doc.get("tool")
    table = tool.get("sdlc") if isinstance(tool, dict) else None
    listed = table.get("version-files", []) if isinstance(table, dict) else []
    return [str(entry) for entry in listed] if isinstance(listed, list) else []


def copies(read: Read, inits: list[str]) -> dict[str, set[str]]:
    """Each file that carries its own copy of the version, with the versions it states: the root
    Containerfile's LABELs, server.json's `version` (and its packages'), a package's `__version__`."""
    found: dict[str, set[str]] = {}
    if labels := {m[1] for m in LABEL.finditer(read(CONTAINERFILE) or "")}:
        found[CONTAINERFILE] = labels
    try:
        server = json.loads(read(SERVER_JSON) or "null")
    except ValueError as error:
        raise Unparsable(f"{SERVER_JSON} does not parse ({error}): fix it, then release") from error
    if isinstance(server, dict) and isinstance(server.get("version"), str):
        listed = server.get("packages")
        packages = listed if isinstance(listed, list) else []
        found[SERVER_JSON] = {server["version"]} | {
            p["version"] for p in packages if isinstance(p, dict) and isinstance(p.get("version"), str)
        }
    for path in inits:
        if dunder := DUNDER.search(read(path) or ""):
            found[path] = {dunder["version"]}
    return found


def _changelog(log: str | None, version: str, now: str) -> list[str]:
    """What the CHANGELOG holds against releasing `version` from a tree at `now`."""
    if log is None:
        return [f"there is no {CHANGELOG}"]
    if version == now:
        heading = re.search(rf"^## \[{re.escape(version)}\]", log, re.MULTILINE)
        return [] if heading else [f"{CHANGELOG} has no `## [{version}]` section to release"]
    found, unreleased = [], UNRELEASED.search(log)
    if unreleased is None or not unreleased["body"].strip():
        found.append(f"{CHANGELOG} has nothing under `## [Unreleased]`: add what this release ships there")
    newest = RELEASED.search(log)
    if newest and newest["version"] != now:
        found.append(
            f"{CHANGELOG}'s newest release is {newest['version']} but the tree states {now}: "
            "they move together, in the release commit"
        )
    return found


def _triple(version: str) -> tuple[int, ...]:
    return tuple(int(part) for part in version.split("."))


def _listed(read: Read, listed: list[str], now: str) -> list[str]:
    """Each version-files entry that is missing or does not carry the stated version."""
    token = re.compile(  # `now` as a whole version, not inside a longer one, as sdlc moves it
        r"(?:(?<![0-9A-Za-z.])|(?<=(?<![0-9A-Za-z])v))" + re.escape(now) + r"(?![0-9A-Za-z]|\.[0-9])"
    )
    found = []
    for path in listed:
        held = read(path)
        if held is None or not token.search(held):
            what = "does not exist" if held is None else f"does not carry {now}"
            found.append(f"{path} is in [tool.sdlc] version-files but {what}")
    return found


def _copies(carried: dict[str, set[str]], listed: list[str], where: str, now: str) -> list[str]:
    """Each copy of the version the release would leave behind, or that disagrees already."""
    found = []
    for path, versions in carried.items():
        if path not in listed:
            found.append(
                f"{path} carries the version but is not in [tool.sdlc] version-files, so the release "
                f'would leave it behind: add "{path}" to version-files'
            )
        found += [f"{path} states {other}, {where} states {now}" for other in sorted(versions - {now})]
    return found


def refusals(read: Read, version: str, inits: list[str], hand_made: bool = False) -> list[str]:
    """Each reason sdlc's gates would refuse releasing `version` from the tree `read` reads, one
    sentence each naming the fix; [] when there is none. `inits` are the tree's PACKAGE_INITS;
    `hand_made`, the tree is `chore/release-<version>`, whose release commit states `version` already."""
    if not SEMVER.fullmatch(version):
        return [f"{version} is not X.Y.Z"]
    try:
        tree, listed, carried = stated(read), version_files(read), copies(read, inits)
    except Unparsable as error:
        return [str(error)]
    if tree is None:
        return ["the tree states no version (pyproject.toml [project].version, a hatch file or package.json)"]
    where, now = tree
    if not SEMVER.fullmatch(now):
        return [f"{where} states {now!r}, not X.Y.Z"]
    if _triple(version) < _triple(now) or version == now and not hand_made:
        older = f"{version} is older than {now}, which {where} states"
        return [
            older
            if version != now
            else f"{where} states {version} already: it is released, or name the next version"
        ]
    return [*_changelog(read(CHANGELOG), version, now), *_listed(read, listed, now),
            *_copies(carried, listed, where, now)]  # fmt: skip


def _git(*args: str, cwd: Path | None = None) -> str:
    try:
        done = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True, text=True, timeout=GIT_TIMEOUT, check=True,
            env=os.environ | {"GIT_TERMINAL_PROMPT": "0"},
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as error:
        lines = (getattr(error, "stderr", None) or "").strip().splitlines()
        raise PreflightError(f"git {args[0]}: {lines[-1] if lines else error}") from error
    return done.stdout


@contextmanager
def tree(repo: str, version: str, url: str | None = None) -> Iterator[tuple[Path, bool]]:
    """(root, hand_made): a shallow clone of the repo's `chore/release-<version>` branch when it has one
    (hand_made), else its default branch, from GitHub unless `url` says where; PreflightError when it
    cannot be read."""
    url = url or f"https://github.com/{repo}"
    branch = f"chore/release-{version}"
    hand_made = bool(_git("ls-remote", "--heads", url, branch).strip())
    with tempfile.TemporaryDirectory(prefix="ashigaru-preflight-") as scratch:
        root = Path(scratch) / "tree"
        _git("clone", "--quiet", "--depth", "1", *(["--branch", branch] if hand_made else []), url, str(root))
        yield root, hand_made


def reader(root: Path) -> Read:
    """`read` over a checkout: a path outside it, or one that is not a file, reads as None."""

    def read(path: str) -> str | None:
        target = (root / PurePosixPath(path)).resolve()
        if not target.is_relative_to(root.resolve()) or not target.is_file():
            return None
        return target.read_text(encoding="utf-8", errors="replace")

    return read


def check(repo: str, version: str) -> list[str]:
    """`refusals` for releasing `version` of `repo`, read from GitHub (`tree`)."""
    with tree(repo, version) as (root, hand_made):
        inits = sorted({str(p.relative_to(root)) for glob in PACKAGE_INITS for p in root.glob(glob)})
        return refusals(reader(root), version, inits, hand_made)
