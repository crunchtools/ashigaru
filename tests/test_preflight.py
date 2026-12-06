"""The release preflight's rules over a tree on disk (ashigaru.cli.preflight)."""

import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from ashigaru.cli import preflight

LOG = "# Changelog\n\n## [Unreleased]\n\n### Fixed\n\n- a thing\n\n## [1.2.3] - 2026-12-01\n\n- before\n"
PYPROJECT = '[project]\nname = "x"\nversion = "1.2.3"\n\n[tool.sdlc]\nversion-files = {listed}\n'
LABELLED = 'FROM scratch\nLABEL version="1.2.3" \\\n      org.opencontainers.image.version="1.2.3"\n'


def write(root: Path, files: dict[str, str]) -> Path:
    for path, text in files.items():
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text(text)
    return root


def refused(root: Path, version: str = "1.3.0", hand_made: bool = False) -> list[str]:
    inits = sorted({str(p.relative_to(root)) for g in preflight.PACKAGE_INITS for p in root.glob(g)})
    return preflight.refusals(preflight.reader(root), version, inits, hand_made)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return write(tmp_path, {"pyproject.toml": PYPROJECT.format(listed="[]"), "CHANGELOG.md": LOG})


def test_a_tree_the_gates_pass_is_not_refused(repo: Path) -> None:
    listed = '["Containerfile", "server.json", "src/x/__init__.py"]'
    write(repo, {"pyproject.toml": PYPROJECT.format(listed=listed), "Containerfile": LABELLED,
                 "server.json": '{"version": "1.2.3", "packages": [{"version": "1.2.3"}]}',
                 "src/x/__init__.py": '__version__ = "1.2.3"\n'})  # fmt: skip
    assert refused(repo) == []


def test_a_containerfile_missing_from_version_files_is_refused_with_the_fix(repo: Path) -> None:
    write(repo, {"Containerfile": LABELLED})
    [reason] = refused(repo)
    assert reason.startswith("Containerfile carries the version but is not in [tool.sdlc] version-files")
    assert 'add "Containerfile" to version-files' in reason


@pytest.mark.parametrize(
    ("path", "text"),
    [("server.json", '{"version": "1.2.3"}'), ("src/x/__init__.py", '__version__ = "1.2.3"\n'),
     ("x/__init__.py", '__version__: str = "1.2.3"\n')],
)  # fmt: skip
def test_every_unlisted_copy_of_the_version_is_refused(repo: Path, path: str, text: str) -> None:
    write(repo, {path: text})
    assert refused(repo) == [
        f"{path} carries the version but is not in [tool.sdlc] version-files, so the release would leave "
        f'it behind: add "{path}" to version-files'
    ]


def test_a_copy_computed_at_import_or_by_an_arg_states_nothing(repo: Path) -> None:
    write(repo, {"Containerfile": 'ARG VERSION\nLABEL version="${VERSION}"\n',
                 "src/x/__init__.py": "__version__ = metadata.version('x')\n"})  # fmt: skip
    assert refused(repo) == []


def test_a_listed_copy_that_is_stale_or_missing_is_refused(repo: Path) -> None:
    stale = LABELLED.replace('image.version="1.2.3"', 'image.version="1.2.2"')
    listed = '["Containerfile", "server.json"]'
    write(repo, {"pyproject.toml": PYPROJECT.format(listed=listed), "Containerfile": stale})
    assert refused(repo) == [
        "server.json is in [tool.sdlc] version-files but does not exist",
        "Containerfile states 1.2.2, pyproject.toml states 1.2.3",
    ]


@pytest.mark.parametrize(
    ("text", "carries"),
    [("1.2.3\n", True), ("tag v1.2.3\n", True), ("at 1.2.3.\n", True), ("1.2.30\n", False),
     ("1.2.3.1\n", False), ("11.2.3\n", False), ("x1.2.3\n", False), ("dev1.2.3\n", False)],
)  # fmt: skip
def test_a_listed_copy_carries_the_version_only_whole(repo: Path, text: str, carries: bool) -> None:
    write(repo, {"pyproject.toml": PYPROJECT.format(listed='["VERSION"]'), "VERSION": text})
    assert refused(repo) == (
        [] if carries else ["VERSION is in [tool.sdlc] version-files but does not carry 1.2.3"]
    )


def test_an_empty_unreleased_or_a_changelog_out_of_step_is_refused(repo: Path) -> None:
    write(repo, {"CHANGELOG.md": "# Changelog\n\n## [Unreleased]\n\n## [1.2.2] - 2026-11-01\n\n- old\n"})
    assert refused(repo) == [
        "CHANGELOG.md has nothing under `## [Unreleased]`: add what this release ships there",
        "CHANGELOG.md's newest release is 1.2.2 but the tree states 1.2.3: "
        "they move together, in the release commit",
    ]


def test_a_hand_made_release_branch_needs_its_section(repo: Path) -> None:
    assert refused(repo, "1.2.3", hand_made=True) == []
    write(repo, {"pyproject.toml": PYPROJECT.format(listed="[]").replace("1.2.3", "1.4.0")})
    assert refused(repo, "1.4.0", hand_made=True) == ["CHANGELOG.md has no `## [1.4.0]` section to release"]


def test_the_version_the_default_branch_states_is_released_already(repo: Path) -> None:
    assert refused(repo, "1.2.3") == [
        "pyproject.toml states 1.2.3 already: it is released, or name the next version"
    ]


@pytest.mark.parametrize(("hand_made", "reasons"), [
    (True, []), (False, ["pyproject.toml states 1.2.3 already: it is released, or name the next version"]),
])  # fmt: skip
def test_check_judges_the_version_by_the_branch_tree_chose(
    repo: Path, monkeypatch: pytest.MonkeyPatch, hand_made: bool, reasons: list[str]
) -> None:
    @contextmanager
    def chosen(_repo: str, _version: str) -> Iterator[tuple[Path, bool]]:
        yield repo, hand_made

    monkeypatch.setattr(preflight, "tree", chosen)
    assert preflight.check("crunchtools/x", "1.2.3") == reasons


@pytest.mark.parametrize(
    ("version", "reason"),
    [("v1.3.0", "v1.3.0 is not X.Y.Z"), ("1.2.0", "1.2.0 is older than 1.2.3, which pyproject.toml states")],
)
def test_a_version_that_cannot_be_released_is_refused(repo: Path, version: str, reason: str) -> None:
    assert refused(repo, version) == [reason]


def test_the_version_is_read_from_hatch_or_package_json(tmp_path: Path) -> None:
    hatch = '[project]\nname = "x"\ndynamic = ["version"]\n\n[tool.hatch.version]\npath = "VERSION"\n'
    write(tmp_path, {"pyproject.toml": hatch, "VERSION": "1.2.3\n", "CHANGELOG.md": LOG})
    assert preflight.stated(preflight.reader(tmp_path)) == ("VERSION", "1.2.3")
    assert refused(tmp_path) == []
    (tmp_path / "pyproject.toml").unlink()
    write(
        tmp_path,
        {"package.json": '{"version": "1.2.3"}', "sdlc.toml": '[tool.sdlc]\nversion-files = ["VERSION"]\n'},
    )
    assert preflight.stated(preflight.reader(tmp_path)) == ("package.json", "1.2.3")
    assert refused(tmp_path) == []
    (tmp_path / "package.json").unlink()
    assert refused(tmp_path) == [
        "the tree states no version (pyproject.toml [project].version, a hatch file or package.json)"
    ]


def test_a_path_outside_the_tree_reads_as_nothing(tmp_path: Path) -> None:
    write(tmp_path, {"inside/f": "x", "outside": "secret"})
    read = preflight.reader(tmp_path / "inside")
    assert (read("f"), read("../outside"), read("/etc/passwd"), read(".")) == ("x", None, None, None)


def test_the_tree_is_the_hand_made_branch_when_there_is_one(tmp_path: Path) -> None:
    origin = write(
        tmp_path / "origin", {"pyproject.toml": PYPROJECT.format(listed="[]"), "CHANGELOG.md": LOG}
    )
    git = ["git", "-C", str(origin), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run([*git, "init", "-q", "-b", "main"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "main"], check=True)
    subprocess.run([*git, "checkout", "-qb", "chore/release-1.3.0"], check=True)
    write(origin, {"marker": "hand-made"})
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "release"], check=True)
    subprocess.run([*git, "checkout", "-q", "main"], check=True)
    url = origin.as_uri()
    with preflight.tree(url, "1.3.0", url=url) as (root, hand_made):
        assert ((root / "marker").read_text(), hand_made) == ("hand-made", True)
    with preflight.tree(url, "1.4.0", url=url) as (root, hand_made):
        assert (root / "marker").exists() is hand_made is False
    with (
        pytest.raises(preflight.PreflightError, match=r"^git ls-remote: [^[]"),
        preflight.tree(url, "1.3.0", url=url + "-gone"),
    ):
        pass


@pytest.mark.parametrize(
    ("path", "text"), [("pyproject.toml", "[project\n"), ("package.json", "{not json"), ("server.json", "{")]
)
def test_a_file_that_does_not_parse_is_named(tmp_path: Path, path: str, text: str) -> None:
    write(tmp_path, {path: text, "CHANGELOG.md": LOG})
    [reason] = refused(tmp_path)
    assert reason.startswith(f"{path} does not parse (") and reason.endswith("fix it, then release")


EMPTY = "# Changelog\n\n## [Unreleased]\n\n## [1.2.3] - 2026-12-01\n\n- before\n"
FIXED = "Fixed\n\n- a thing\n"


def fragmented(root: Path, version: str = "1.3.0", hand_made: bool = False) -> list[str]:
    inits = sorted({str(p.relative_to(root)) for g in preflight.PACKAGE_INITS for p in root.glob(g)})
    return preflight.refusals(preflight.reader(root), version, inits, hand_made, preflight.listing(root))


def test_fragments_alone_are_something_to_release(repo: Path) -> None:
    write(repo, {"CHANGELOG.md": EMPTY, "changelog.d/a2409.md": FIXED, "changelog.d/README.md": "# How\n"})
    assert fragmented(repo) == []


def test_a_changelog_d_with_no_fragment_says_so(repo: Path) -> None:
    write(repo, {"CHANGELOG.md": EMPTY, "changelog.d/README.md": "# How\n"})
    assert fragmented(repo) == [
        "CHANGELOG.md has nothing under `## [Unreleased]`, nor a changelog.d/*.md fragment: "
        "add what this release ships there"
    ]


def test_a_repo_without_changelog_d_is_judged_as_before(repo: Path) -> None:
    write(repo, {"CHANGELOG.md": EMPTY})
    assert preflight.listing(repo) == (None, [])
    assert fragmented(repo) == [
        "CHANGELOG.md has nothing under `## [Unreleased]`: add what this release ships there"
    ]
    write(repo, {"CHANGELOG.md": LOG})
    assert fragmented(repo) == []


SHAPE = (
    "A fragment's first line is its section (Added, Changed, Deprecated, Removed, Fixed, Security); "
    "the lines after it are the entry"
)


@pytest.mark.parametrize(
    ("files", "reason"),
    [
        ({"changelog.d/x.MD": FIXED},
         "changelog.d/x.MD is not a changelog fragment, so no release would compile it: "
         "name it changelog.d/<item-or-slug>.md"),
        ({"changelog.d/deep/x.md": FIXED},
         "changelog.d/deep/ is not a changelog fragment, so no release would compile it: "
         "name it changelog.d/<item-or-slug>.md"),
        ({"changelog.d/x.md": "Fixed\n\n## [Unreleased]\n\n- a thing\n"},
         f"changelog.d/x.md holds a heading, '## [Unreleased]'; an entry holds none. {SHAPE}"),
        ({"changelog.d/x.md": "Tweaked\n\n- a thing\n"},
         f"changelog.d/x.md's first line is 'Tweaked'; it names the section, one of "
         f"Added, Changed, Deprecated, Removed, Fixed, Security. {SHAPE}"),
        ({"changelog.d/x.md": "### Fixed\n"},
         f"changelog.d/x.md names Fixed and holds no entry under it. {SHAPE}"),
    ],
)  # fmt: skip
def test_a_fragment_sdlc_would_refuse_is_refused_in_its_words(
    repo: Path, files: dict[str, str], reason: str
) -> None:
    write(repo, files)
    assert fragmented(repo) == [reason]


def test_a_symlinked_fragment_is_refused_by_name_and_never_read(repo: Path) -> None:
    write(repo, {"changelog.d/a.md": FIXED})
    (repo / "changelog.d/b.md").symlink_to("/proc/self/environ")
    assert fragmented(repo) == ["a changelog fragment is a file, never a symlink: changelog.d/b.md"]


def test_a_symlinked_changelog_d_is_refused_by_name(
    repo: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    elsewhere = write(tmp_path_factory.mktemp("elsewhere"), {"a.md": FIXED})
    (repo / "changelog.d").symlink_to(elsewhere)
    assert fragmented(repo) == ["a changelog fragment is a file, never a symlink: changelog.d"]


def test_a_hand_made_release_branch_may_not_keep_a_fragment(repo: Path) -> None:
    write(repo, {"changelog.d/a2409.md": FIXED})
    assert fragmented(repo, "1.2.3", hand_made=True) == [
        "this release still holds changelog.d/a2409.md, which would ship again in the next release: "
        "compile them into its section and delete them"
    ]


def test_a_fragment_needs_an_unreleased_heading_to_go_under(repo: Path) -> None:
    write(
        repo,
        {"CHANGELOG.md": "# Changelog\n\n## [1.2.3] - 2026-12-01\n\n- before\n", "changelog.d/a.md": FIXED},
    )
    assert fragmented(repo) == [
        "CHANGELOG.md has no `## [Unreleased]` heading to compile changelog.d into: add one"
    ]


def test_sections_reads_each_fragment_as_the_section_it_compiles_to(repo: Path) -> None:
    write(repo, {"changelog.d/a.md": "added\n\nnew thing\n", "changelog.d/b.md": "Nope\n- x\n"})
    entries, _ = preflight.listing(repo)
    assert preflight.sections(preflight.reader(repo), entries or []) == "### Added\n\nnew thing"
