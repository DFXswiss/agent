"""The guide for AI agents has one source (ADR-492): `src/agent_platform/guide.md`.

Before ADR-492 two committed byte copies existed, `docs/platform/agents.md` and `web/public/agents.md`. Files named
`agents.md` are protected names (ADR-045): a platform session can neither check them out nor write nor commit them, so
every guide change of a platform session left them behind and `develop` red. Now:

- the tool ships the source as package data (`agent-platform guide`);
- the web build writes the source's bytes as `agents.md` into its output (`web/build/guide.ts`), after Vite's copy of
  `public/` (the installable web app and, until a person removes it, the former copy), and `npm run build:check`
  compares that file of the real build output with the source byte for byte; the hub serves it as `/agents.md`;
- no file but Markdown prose (code, tests, scripts, configuration of any kind) names a former copy as a path, and no
  Markdown link targets one.

The test reads the readers, never the former copies themselves: it gives the same answer in a platform session's
checkout (where files named `agents.md` are absent) and in CI on the real tree (where they may still exist until a
person removes them with ordinary git). A consumer that still needs a former copy therefore fails here in both,
instead of passing silently where the file happens to be missing.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Iterable, Iterator
from pathlib import Path

from agent_runner.workvm.manager import WORKSPACE as CI_WORKSPACE
from tests.platform.test_agent_ci_check import ci as ci_check
from tests.platform.test_docs import links

REPO_ROOT = Path(__file__).resolve().parents[2]
SOURCE = REPO_ROOT / "src" / "agent_platform" / "guide.md"
# The former committed copies; ADR-492 lists the `git rm` that removes them.
FORMER = ("docs/platform/agents.md", "web/public/agents.md")
# A former copy named as a path, also when built from parts: "docs/platform/agents.md", "docs" / "platform" /
# "agents.md", join(WEB_DIR, 'public', 'agents.md'); case-insensitive like the protected-name rule.
FORMER_PATH_RE = re.compile(
    r"docs[\s/\\'\",]+platform[\s/\\'\",]+agents\.md|public[\s/\\'\",]+agents\.md", re.IGNORECASE
)
# Directories that are not part of the tree a consumer lives in: VCS data, installed packages, caches.
SKIPPED_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", ".mypy_cache", ".ruff_cache"})
# The git-ignored web build output: it holds the emitted agents.md itself, not a reader of a former copy.
BUILD_OUTPUT = ("src", "agent_hub", "static")
WEB_PLUGIN = REPO_ROOT / "web" / "build" / "guide.ts"
VITE_CONFIG = REPO_ROOT / "web" / "vite.config.ts"


FORMER_NAME = r"agents\.md"
"""The literal every alternative of `FORMER_PATH_RE` ends with: a text without it holds no former path, so
`former_path_readers` splits only the texts that hold it into lines (`test_every_former_path_ends_with_the_name`)."""
FORMER_NAME_RE = re.compile(FORMER_NAME, FORMER_PATH_RE.flags)


def tree_files(root: Path) -> Iterator[Path]:
    """Every file below `root` outside `SKIPPED_DIRS` and `BUILD_OUTPUT`, sorted."""
    for path in sorted(root.rglob("*")):
        parts = path.relative_to(root).parts
        if path.is_file() and not SKIPPED_DIRS.intersection(parts[:-1]) and parts[:3] != BUILD_OUTPUT:
            yield path


def former_path_readers(root: Path, own: Path | None = None, files: Iterable[Path] | None = None) -> list[str]:
    """`<file>:<line>` of every file (except `own`) that names a former copy as a path: code, tests, scripts and
    configuration of every kind, that is every file but Markdown (prose may name a former copy as history; its links
    are checked by `former_links`) and binary files (they do not decode as UTF-8). `files`: the `tree_files` of
    `root` when the caller walked the tree already."""
    found = []
    for path in tree_files(root) if files is None else files:
        if path == own or path.suffix == ".md":
            continue
        try:
            text = path.read_text("utf-8")
        except UnicodeDecodeError:
            continue
        if FORMER_NAME_RE.search(text) is None:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            if FORMER_PATH_RE.search(line):
                found.append(f"{path.relative_to(root).as_posix()}:{number}")
    return found


def former_links(root: Path, files: Iterable[Path] | None = None) -> list[str]:
    """`<file>: <target>` of every Markdown link in the tree whose target is a former copy (present or not); `files`
    as for `former_path_readers`."""
    found = []
    former = {(root / name).resolve() for name in FORMER}
    for path in tree_files(root) if files is None else files:
        if path.suffix != ".md":
            continue
        for target in links(path.read_text("utf-8")):
            part = target.partition("#")[0]
            external = re.match(r"^[a-z][a-z0-9+.-]*:", part, re.IGNORECASE)
            if part and not external and (path.parent / part).resolve() in former:
                found.append(f"{path.relative_to(root).as_posix()}: {target}")
    return found


def test_the_source_is_package_data_and_the_tool_reads_it() -> None:
    package_data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text("utf-8"))["tool"]["setuptools"]
    assert package_data["package-data"]["agent_platform"] == ["guide.md", "mission_default.md"]
    assert SOURCE.is_file()
    lookup = (REPO_ROOT / "src" / "agent_platform" / "lookup.py").read_text("utf-8")
    assert 'resources.files("agent_platform").joinpath("guide.md")' in lookup


def test_the_web_build_writes_the_source_over_whatever_public_holds() -> None:
    plugin = WEB_PLUGIN.read_text("utf-8")
    assert "new URL('../../src/agent_platform/guide.md', import.meta.url)" in plugin
    assert (WEB_PLUGIN.parent / "../../src/agent_platform/guide.md").resolve() == SOURCE
    assert "export const GUIDE_FILE = 'agents.md';" in plugin
    # written into the output after Vite's copy of public/ (writeBundle), not emitted beside it
    assert "writeFileSync(join(options.dir!, GUIDE_FILE), readFileSync(source));" in plugin
    assert "writeBundle: {" in plugin
    config = VITE_CONFIG.read_text("utf-8")
    assert re.search(r"plugins: \[\s*agentGuide\(\),", config)
    # and checked on the real output of two builds, byte for byte against the source
    check = (REPO_ROOT / "web" / "scripts" / "build-check.mjs").read_text("utf-8")
    assert "...guideProblems(dir)," in check


def machine_path(root: str) -> re.Pattern[str]:
    """`pathPattern` of `web/scripts/build-check.mjs`: `root` as a whole path, not as a piece of a longer name."""
    return re.compile(rf"(?<![\w.~-]){re.escape(root.rstrip('/'))}(?![\w.~-])", re.ASCII)


def ci_machine_paths() -> tuple[str, str]:
    """The roots `absolutePathProblems` of `build-check.mjs` looks for when the platform CI runs `build:check`: the
    checkout, which the CI VM unpacks into `WORKSPACE` (`agent_runner.ci.area`), and `HOME` of the account that
    `scripts/agent_ci_check.py` runs the web suite as (`as_user`)."""
    return CI_WORKSPACE, f"/home/{ci_check.USER}"


def test_the_guide_names_no_path_of_the_ci_machine() -> None:
    # The build writes the guide's bytes as agents.md, and `build:check` refuses an output file that names a path of
    # the build machine; in the platform CI those are the CI VM's checkout and the account's home (release #826).
    roots = ci_machine_paths()
    assert roots == ("/workspace", "/home/ci")
    text = SOURCE.read_text("utf-8")
    assert [root for root in roots if machine_path(root).search(text)] == []


def test_a_machine_path_is_found_only_as_a_whole_path() -> None:
    workspace = machine_path("/workspace/")
    assert workspace.search("a plain directory below `/workspace` (`dir`)")
    assert workspace.search("in /workspace/web and file:///workspace")
    assert not workspace.search("the scratch file ./workspace.json, /workspaces and ~/workspace")
    assert not workspace.search("the work VM's workspace directory")


def test_nothing_reads_a_former_copy() -> None:
    files = tuple(tree_files(REPO_ROOT))  # one walk of the tree for both scans
    assert former_path_readers(REPO_ROOT, own=Path(__file__).resolve(), files=files) == []
    assert former_links(REPO_ROOT, files=files) == []


def test_every_former_path_ends_with_the_name() -> None:
    """The shortcut of `former_path_readers` hides nothing: each alternative of `FORMER_PATH_RE` ends with the literal
    `FORMER_NAME_RE` looks for, under the same flags, and a text is read line by line as soon as it holds it."""
    assert all(part.endswith(FORMER_NAME) for part in FORMER_PATH_RE.pattern.split("|"))
    assert FORMER_NAME_RE.flags == FORMER_PATH_RE.flags
    samples = ('"docs" / "platform" / "agents.md"', "join(WEB_DIR, 'public', 'AGENTS.MD')", "docs/platform\\Agents.md")
    for sample in samples:
        assert FORMER_PATH_RE.search(sample)
        assert FORMER_NAME_RE.search(sample)
    assert FORMER_NAME_RE.search("agents-md") is None


def test_readers_and_links_are_found_whether_or_not_the_copy_exists(tmp_path: Path) -> None:
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_a.py").write_text('GUIDE = ROOT / "docs" / "platform" / "agents.md"\n', "utf-8")
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "a.test.ts").write_text("ok\nreadFileSync(join(WEB_DIR, 'public', 'agents.md'));\n", "utf-8")
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "ci").write_text("tar -czf x src docs/platform/agents.md\n", "utf-8")
    (tmp_path / "scripts" / "blob.png").write_bytes(b"\x89PNG\xff docs/platform/agents.md")
    (tmp_path / "Makefile").write_text("cp src/agent_platform/guide.md docs/platform/AGENTS.md\n", "utf-8")
    etc = tmp_path / "images" / "etc"
    (etc / "tmpfiles.d").mkdir(parents=True)
    (etc / "a.service").write_text("[Service]\nExecStart=cat /docs/platform/agents.md\n", "utf-8")
    (etc / "tmpfiles.d" / "a.conf").write_text("C /srv/g - - - - /web/public/agents.md\n", "utf-8")
    (tmp_path / "web" / "index.html").write_text('<link href="/public/agents.md">\n', "utf-8")
    (tmp_path / "other").mkdir()
    (tmp_path / "other" / "tool").write_text("docs/platform/agents.md\n", "utf-8")
    (tmp_path / "web" / "node_modules").mkdir()
    (tmp_path / "web" / "node_modules" / "x.js").write_text("docs/platform/agents.md\n", "utf-8")
    (tmp_path / "src" / "agent_hub" / "static" / "assets").mkdir(parents=True)
    (tmp_path / "src" / "agent_hub" / "static" / "assets" / "a.js").write_text("public/agents.md\n", "utf-8")
    (tmp_path / "src" / "agent_hub" / "hub.py").write_text("PATH = 'public/agents.md'\n", "utf-8")
    own = tmp_path / "tests" / "own.py"
    own.write_text("docs/platform/agents.md\n", "utf-8")
    (tmp_path / "docs" / "platform").mkdir(parents=True)
    history = tmp_path / "docs" / "platform" / "old.md"
    history.write_text(
        "Was `docs/platform/agents.md`. See [it](agents.md#top), [web](../../web/public/agents.md), "
        "[source](../../src/agent_platform/guide.md), [here](#a), [url](https://agent.dfx.swiss/agents.md).\n",
        "utf-8",
    )
    readers = [
        "Makefile:1",
        "images/etc/a.service:2",
        "images/etc/tmpfiles.d/a.conf:1",
        "other/tool:1",
        "scripts/ci:1",
        "src/agent_hub/hub.py:1",
        "tests/test_a.py:1",
        "web/a.test.ts:2",
        "web/index.html:1",
    ]
    found_links = ["docs/platform/old.md: agents.md#top", "docs/platform/old.md: ../../web/public/agents.md"]
    # neither former copy exists in tmp_path (a platform session's checkout): the readers are found all the same
    assert former_path_readers(tmp_path, own=own) == readers
    assert former_links(tmp_path) == found_links
    # and the same when they exist, as in CI on the real tree
    (tmp_path / "docs" / "platform" / "agents.md").write_text("old\n", "utf-8")
    (tmp_path / "web" / "public").mkdir()
    (tmp_path / "web" / "public" / "agents.md").write_text("old\n", "utf-8")
    assert former_path_readers(tmp_path, own=own) == readers
    assert former_links(tmp_path) == found_links
