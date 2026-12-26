"""Which deployed components a release changes (docs/platform/runbooks/platform-release.md section 1.1, ADR-618 §4).

A release touches a component only when the files that make up that component differ between the commit the component
runs (its base) and the release commit. Standard library only: the device's release script runs it from the release
commit as the runner account (`runner_update.py plan`), and the operator's release command runs it on the workstation
against a bare clone. Every rule names what the component is built or loaded from:

- `hub` (base: the hub's `RELEASE_COMMIT`): `src/agent_hub/`, `src/agent_core/` (the hub image copies only these),
  `web/` without its tests, lint, format and dev-server files (`WEB_SKIP`) and the files outside `web/` its build
  reads (`WEB_INPUTS`, the agent guide), the `hub` extra and the build metadata of `pyproject.toml`, the model
  catalog. tests/platform/release/test_components.py
  resolves every path the web build names outside `web/` and finds it in this rule.
- `web`, `model_catalog`, `hub_migrations` (base as `hub`): the parts of `hub` named on their own - `web/` without its
  tests, `contracts/model-catalog.example.json` (copied to the hub's `model-catalog.json`),
  `src/agent_hub/db/migrations/` (the hub's migration plan counts what is pending).
- `runner` (base: the device's `current`): every module the daemon can import - all of `agent_runner` and,
  transitively, the first-party modules it imports (`agent_cli`, `agent_guest`, ...) - every file of the
  `agent_runner` packages it loads and the data the other packages it loads declare (`[tool.setuptools.package-data]`:
  what an installed package can read; the guest's `contract_changes/`, not its journal's `schema.sql`), the files of
  its tree it reads while it runs (`RUNNER_TREE_FILES`: the work VM template and the work image sources its source
  tag is made of, with the pins of `RUNNER_PINS`), and
  what `pyproject.toml` installs for it (base dependencies, the device's extras, scripts, package data).
- `runner_migrations` (base as `runner`): the migration files (`.sql`) below `src/agent_runner/store/migrations/` the
  release commit has and its base does not have the same - the new daemon applies them when it starts, and an older
  daemon refuses a store that knows a version it does not (`store/migrate.py`), so the device's way back cannot start
  the previous release on that store. One the release lacks (a release back to an older commit) migrates nothing.
- `golden` (base: the commit the device's ready golden was built from): the golden bundle
  (`agent_runner/vm/golden.py` `_bundle_members`) - the part of `images/` it is made of (`GOLDEN_IMAGES`: its
  template and what its provisioning reads), `src/agent_guest/`, the JSON contracts the guest validates (not below
  `tools/`, `changes/`, `node_modules`, `fixtures`, `vectors`) and of the trees the golden copies for the orchestrator
  tool (`TOOL_PARTS`) what the tool or the guest loads (`GOLDEN_PROGRAMS`: their import closures), plus `TOOL_FILES`,
  and its builder (`GOLDEN_BUILDER`) with every first-party module it imports, and what builds both images
  (`IMAGE_BUILD`); a runner change elsewhere in `src/agent_runner/` builds no golden.
- `workvm` (base: the commit the device's ready work image was built from): the part of its bundle
  (`agent_runner/workvm/image.py`) it is made of (`WORKVM_IMAGES`: `images/workvm.yaml`, `images/workvm/`, the
  pins), and its builder (`WORKVM_BUILDER`) with every first-party module the builder imports, transitively (the
  bundle filter of the golden, the Lima calls, the shell of the build VM), and what builds both images
  (`IMAGE_BUILD`: all of `src/agent_runner/vm/`, `src/agent_runner/workvm/` and `src/agent_runner/config.py`). A
  change of one image's files builds only that image. When in doubt, rebuild: a rule may count a file that does not
  change an image (an unneeded build is safe), never leave out one that does (a stale image would stay in service).
- `workvm_host` (base: the commit the device's work VM installation last ran with): `WORKVM_HOST_FILE` and the modules
  `agent-runner workvm install` uses with what they import (`WORKVM_HOST_MODULES`); the device runs the installation
  again only when they changed.
- `operator_cli` (base as `hub`; reported, not delivered: each operator updates their install): the operator's
  `agent-platform` - every module it can import (all of `agent_platform` and, transitively, what it imports), their
  packages' data, and the base dependencies.
- `own_device` (base as `hub`; reported, published by its own pipeline): the own-device package
  (`agent_runner/install/build.py` `GOLDEN_PARTS`, `scripts/macos-package/`).

Hidden files and caches are not part of a bundle and change nothing. An unknown base (none recorded, or a commit the
repository does not have) changes the component. Everything else (documentation, tests, CI, other tools) changes no
component: a release of such a commit touches nothing.

    python components.py --repo <git dir> --to <sha> --base runner=<sha> --base golden=<sha> ... [--extras a,b]

prints one line per component, `component <name> <change|keep> base=<sha12|unknown> paths=<n> [first=<path>]`, and with
`--json` one JSON object `{name: {"change": bool, "base": sha|null, "paths": [...]}}` instead.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import subprocess
import sys
import tomllib
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

SHA = re.compile(r"^[0-9a-f]{40}$")
COMPONENTS = (
    "hub",
    "web",
    "model_catalog",
    "hub_migrations",
    "runner",
    "runner_migrations",
    "golden",
    "workvm",
    "workvm_host",
    "operator_cli",
    "own_device",
)
HUB_BASED = ("hub", "web", "model_catalog", "hub_migrations", "operator_cli", "own_device")
"""Components whose base is the hub's commit when no base of their own is named (`--base hub=<sha>`)."""
FOLLOWS = {**{name: "hub" for name in HUB_BASED if name != "hub"}, "runner_migrations": "runner"}
"""The component whose base a component takes when no base of its own is named."""

# -- the bundles (pinned to their builders by tests/platform/release/test_components.py) ---------------------------
GOLDEN_TOPS = ("src/agent_guest",)
GOLDEN_IMAGES = (
    "images/golden.yaml",
    "images/provision",
    "images/files",
    "images/harness",
    "images/orchestrator",
    "images/mcp.json",
    "images/mcp-orchestrator.json",
    "images/versions.json",
    "images/no-auto-updates-check.sh",
    "images/atk-gate.json",
)
"""The part of the bundle's `images/` the golden is made of: its template, what its provisioning reads
(`images/provision/install.sh`: `$IMAGES/...`; the test pins every path the script names into this list), the
check its builder runs in the built image (`vm/golden.py` `NO_AUTO_UPDATES_CHECK`) and the attack-suite gate record
its builder writes into `build.json` (`vm/golden.py` `ATK_GATE_FILE`, ADR-021: a passed gate is a new golden). The
bundle carries all of `images/`, but the work image's files, the Mac files and the README change no golden."""
WORKVM_IMAGES = ("images/workvm.yaml", "images/workvm", "images/versions.json", "images/no-auto-updates-check.sh")
"""The part of `images/` the work image is made of: its template and what its provisioning reads
(`images/workvm/provision.sh`; pinned by the test the same way)."""
SHARED_IMAGES = ("images/versions.json", "images/no-auto-updates-check.sh")
"""The files of `images/` both images are made of: the pins and the check that no automatic update is left on."""
TOOL_PARTS = ("src/agent_platform", "src/agent_runner")
TOOL_FILES = ("src/agent_cli/__init__.py", "src/agent_cli/keys.py")
GOLDEN_BUILDER = "agent_runner.vm.golden"
"""The golden's builder module: it and the modules it imports (`runner_closure` from it) - the provisioning call, the
inspection and self-test it runs in the build VM, the seal, the Lima calls - make the golden as much as its bundle does
(as `WORKVM_BUILDER` for the work image)."""
IMAGE_BUILD = ("src/agent_runner/vm", "src/agent_runner/workvm", "src/agent_runner/config.py")
"""What builds the images, counted for both of them on top of their builders' import closures: every file below the
VM and work VM packages (the builders, the `image build` and `workvm image build` commands with the sizes and paths they
pass) and the runner's settings with their defaults. When in doubt, rebuild: building an image that did not need it is
safe, keeping an image that should have been built is not."""
GOLDEN_PROGRAMS = ("agent_platform", "agent_guest")
"""What the golden runs of the trees it copies (`TOOL_PARTS`): the orchestrator tool (`images/orchestrator/
agent-platform` runs `agent_platform`) and the guest. A file below `TOOL_PARTS` changes the golden only when one of
them loads it (`_loads` of their import closures); the rest of the copy is never loaded."""
WORKVM_HOST_FILE = "src/agent_runner/workvm/cli.py"
WORKVM_HOST_MODULES = (
    "agent_runner.config",
    "agent_runner.errors",
    "agent_runner.identity",
    "agent_runner.vm.capacity",
    "agent_runner.workvm.accounts",
    "agent_runner.workvm.firewall",
    "agent_runner.workvm.unquota",
    "agent_runner.workvm.volume",
)
"""The work VM installation of a device (`agent-runner workvm install`, run by the release as root): the command's
module and the modules it uses with what they import - not the image builder, the service or the VM CLI, which only its
other subcommands use (the test pins this list to the imports of `WORKVM_HOST_FILE`)."""
CONTRACT_SKIP = frozenset({"node_modules", "fixtures", "vectors"})
CONTRACT_TOP_SKIP = frozenset({"tools", "changes"})
WORKVM_BUILDER = "agent_runner.workvm.image"
"""The work image's builder module: it and the modules it imports (`runner_closure` from it) - its provision, seal and
cleanup steps, the bundle filter, the Lima calls - make the image as much as `images/` does (the golden's own builder:
`GOLDEN_BUILDER`)."""
OWN_DEVICE_PARTS = ("images", "src/agent_guest", "contracts", "src/agent_platform", "src/agent_runner", "src/agent_cli")
HUB_PACKAGES = ("src/agent_hub", "src/agent_core")
WEB_SKIP = (
    "web/tests",
    "web/e2e",
    "web/node_modules",
    "web/local",
    "web/eslint",
    "web/eslint.config.js",
    "web/vitest.config.ts",
    "web/playwright.config.ts",
    "web/.prettierrc",
    "web/.prettierignore",
)
"""Tests, lint, format and the local dev server: the hub image's web build (`npm ci`, `npm run build`, `build:check`)
reads none of them (the test pins that the build's sources name none)."""
WEB_INPUTS = ("src/agent_platform/guide.md",)
"""Files outside `web/` the web build reads (`web/build/guide.ts`: the guide served as `/agents.md`); the test resolves
every path the build names outside `web/` and finds it here."""
MODEL_CATALOG = "contracts/model-catalog.example.json"
HUB_MIGRATIONS = "src/agent_hub/db/migrations"
RUNNER_MIGRATIONS = "src/agent_runner/store/migrations"
RUNNER_PACKAGE = "agent_runner"
CLOSURES = {"runner": RUNNER_PACKAGE, "operator_cli": "agent_platform"}
"""Components that are a program: what it can import decides (the runner daemon, the operator's `agent-platform`)."""
RUNNER_TREE_FILES = ("images/workvm.yaml", "images/workvm", "images/no-auto-updates-check.sh")
"""Files of its own tree the daemon reads while it runs, all through its work VM service: the template its slots
clone from (`workvm/service.py` `default_template`) and the work image sources it computes its own source tag from
(`workvm/image.py` `own_tag`: `SOURCE_FILES`, `SOURCE_DIR`), which it compares with the ready image
(`workvm_image_outdated`). A daemon kept on the old tree beside a work image built from the new one would call that
image outdated, so a change of these files switches the runner (on a device with work VMs: `runner_update.py`
`plan`)."""
RUNNER_PINS_FILE = "images/versions.json"
RUNNER_PINS = (
    "node",
    "node_tarball_url",
    "node_tarball_sha256",
    "node24",
    "node24_tarball_url",
    "node24_tarball_sha256",
    "postgresql",
    "rust",
    "rustup_init_url",
    "rustup_init_sha256",
)
"""The pins the daemon's source tag takes in (`workvm/image.py` `SOURCE_PINS`): only a change of one of them counts
for the runner. The other pins are read by the `doctor` and `image build` commands alone, never by the daemon: such a
pin change restarts no runner (a Claude Code pin moves `login/setup_token.py` `CHECKED_VERSION` with it, which is a
runner change)."""
BUNDLE_SKIP = frozenset({"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"})
PYPROJECT = "pyproject.toml"


def under(path: str, top: str) -> bool:
    return path == top or path.startswith(top + "/")


def hidden(path: str) -> bool:
    """A hidden file or directory, or a cache: never part of a bundle (`golden.BUNDLE_SKIP`, names with a `.` first)."""
    parts = PurePosixPath(path).parts
    return any(part.startswith(".") or part in BUNDLE_SKIP for part in parts) or path.endswith(".pyc")


def in_golden(path: str) -> bool:
    if hidden(path):
        return False
    if any(under(path, top) for top in (*GOLDEN_TOPS, *GOLDEN_IMAGES, *TOOL_PARTS)) or path in TOOL_FILES:
        return True
    if not under(path, "contracts") or not path.endswith(".json"):
        return False
    parts = PurePosixPath(path).parts[1:]
    return not (len(parts) > 1 and parts[0] in CONTRACT_TOP_SKIP) and not CONTRACT_SKIP.intersection(parts[:-1])


def in_workvm(path: str) -> bool:
    """The work image's part of its bundle (`WORKVM_IMAGES`); its builder's modules are decided by `classify`
    (`WORKVM_BUILDER`)."""
    return any(under(path, top) for top in WORKVM_IMAGES) and not hidden(path)


def in_web(path: str) -> bool:
    return (under(path, "web") and not any(under(path, skip) for skip in WEB_SKIP)) or path in WEB_INPUTS


def in_hub(path: str) -> bool:
    return any(under(path, top) for top in HUB_PACKAGES) or in_web(path) or path == MODEL_CATALOG


def in_own_device(path: str) -> bool:
    return not hidden(path) and (
        any(under(path, top) for top in OWN_DEVICE_PARTS) or under(path, "scripts/macos-package")
    )


# -- pyproject.toml: only the parts a component installs ------------------------------------------------------------


def _parts_changed(repo: Repo, name: str, base: str, to: str, extras: Sequence[str]) -> list[str]:
    """The files a component counts only in part, where that part changed: `pyproject.toml` (what it installs for the
    component) and, for the runner, the pins (`RUNNER_PINS`)."""
    hits = []
    if _pyproject_changed(repo, name, base, to, extras):
        hits.append(PYPROJECT)
    if name == "runner" and _runner_pins(repo, base) != _runner_pins(repo, to):
        hits.append(RUNNER_PINS_FILE)
    return hits


def _runner_pins(repo: Repo, sha: str) -> object:
    """The pins of `sha` the daemon reads (`RUNNER_PINS`); an unreadable file is compared as text: any change counts."""
    text = repo.text(sha, RUNNER_PINS_FILE)
    try:
        found = json.loads(text or "")
        return {key: found.get(key) for key in RUNNER_PINS}
    except (ValueError, AttributeError):
        return ("unreadable", text)


def _pyproject_part(text: str | None, keys: Callable[[dict[str, Any]], object]) -> object:
    if text is None:
        return None
    try:
        return keys(tomllib.loads(text))
    except (tomllib.TOMLDecodeError, KeyError, TypeError):
        return ("unreadable", text)  # compared as text: any change counts


def _project(data: dict[str, Any]) -> dict[str, Any]:
    project = data.get("project", {})
    return project if isinstance(project, dict) else {}


def _common(data: dict[str, Any]) -> tuple[object, ...]:
    """What every installation of the distribution reads: the build, the packages and their data, the scripts."""
    project = _project(data)
    return (
        data.get("build-system"),
        data.get("tool", {}).get("setuptools"),
        project.get("requires-python"),
        project.get("scripts"),
    )


def runner_dependencies(extras: Sequence[str]) -> Callable[[dict[str, Any]], object]:
    def keys(data: dict[str, Any]) -> object:
        project = _project(data)
        optional = project.get("optional-dependencies", {})
        return (_common(data), project.get("dependencies"), [optional.get(extra) for extra in extras])

    return keys


def hub_dependencies(data: dict[str, Any]) -> object:
    """The hub image installs the `hub` extra and the distribution without its base dependencies (its Dockerfile)."""
    return (_common(data), _project(data).get("optional-dependencies", {}).get("hub"))


def base_dependencies(data: dict[str, Any]) -> object:
    return (_common(data), _project(data).get("dependencies"))


# -- the runner's import closure ------------------------------------------------------------------------------------


def module_of(path: str) -> str | None:
    """`src/agent_runner/vm/golden.py` -> `agent_runner.vm.golden`; a package's `__init__.py` -> the package."""
    if not path.startswith("src/") or not path.endswith(".py"):
        return None
    parts = list(PurePosixPath(path[len("src/") : -len(".py")]).parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts) if parts and all(part.isidentifier() for part in parts) else None


def _imports(tree: ast.AST, module: str, package: bool) -> Iterable[str]:
    """Every module name an import statement of `module` may load (a `from x import y` may load `x.y`)."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                anchor = module.split(".") if package else module.split(".")[:-1]
                anchor = anchor[: len(anchor) - node.level + 1] if node.level > 1 else anchor
                base = ".".join([*anchor, *([node.module] if node.module else [])])
            else:
                base = node.module or ""
            if base:
                yield base
            yield from (f"{base}.{alias.name}" if base else alias.name for alias in node.names)


def runner_closure(sources: dict[str, str], package: str = RUNNER_PACKAGE) -> set[str]:
    """The paths of every first-party module a program can import: all of its `package`, then, transitively, what
    those modules import (with each module's parent packages). `sources` maps the `.py` paths below `src/` to their
    text; a module that does not parse is kept but not followed."""
    modules = {name: path for path in sources if (name := module_of(path)) is not None}
    todo = [name for name in modules if name == package or name.startswith(package + ".")]
    seen: set[str] = set()

    def reach(name: str) -> None:
        parts = name.split(".")
        for end in range(1, len(parts) + 1):
            candidate = ".".join(parts[:end])
            if candidate in modules and candidate not in seen:
                todo.append(candidate)

    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        reach(name)
        path = modules[name]
        try:
            tree = ast.parse(sources[path], filename=path)
        except (SyntaxError, ValueError):
            continue
        for imported in _imports(tree, name, path.endswith("/__init__.py")):
            reach(imported)
    return {modules[name] for name in seen}


def package_dir(path: str, packages: set[str]) -> str | None:
    """The nearest directory above `path` that is a Python package (has an `__init__.py` in the release tree)."""
    for parent in PurePosixPath(path).parents:
        if str(parent) in packages:
            return str(parent)
    return None


# -- git ------------------------------------------------------------------------------------------------------------


def run_git(argv: Sequence[str], data: bytes | None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(list(argv), input=data, capture_output=True, check=False)


@dataclass
class Repo:
    """A git repository read with `git -C <path>` (bare or not); `run` is replaceable."""

    path: str
    run: Callable[[Sequence[str], bytes | None], subprocess.CompletedProcess[bytes]] = run_git

    def git(self, *args: str, data: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
        found = self.run(["git", "-C", self.path, *args], data)
        if found.returncode != 0 and args[:2] != ("cat-file", "-e"):
            raise RuntimeError(f"git {' '.join(args[:2])}: {found.stderr.decode(errors='replace').strip()}")
        return found

    def has(self, sha: str) -> bool:
        return self.git("cat-file", "-e", f"{sha}^{{commit}}").returncode == 0

    def names(self, *args: str) -> list[str]:
        """Paths NUL-separated (`-z`): git quotes an unusual name otherwise, and a quoted name matches no rule."""
        return [name for name in self.git(*args).stdout.decode("utf-8", "surrogateescape").split("\0") if name]

    def changed(self, base: str, to: str) -> list[str]:
        return self.names("diff", "--name-only", "-z", "--no-renames", base, to)

    def files(self, sha: str, top: str) -> list[str]:
        return self.names("ls-tree", "-r", "-z", "--name-only", sha, "--", top)

    def read(self, sha: str, paths: Sequence[str]) -> dict[str, str]:
        """The texts of `paths` at `sha` (one `git cat-file --batch`); a missing path is left out."""
        if not paths:
            return {}
        request = "".join(f"{sha}:{path}\n" for path in paths).encode("utf-8", "surrogateescape")
        out = self.git("cat-file", "--batch", data=request).stdout
        texts: dict[str, str] = {}
        at = 0
        for path in paths:
            end = out.index(b"\n", at)
            header = out[at:end].decode()
            at = end + 1
            if header.endswith(" missing"):
                continue
            size = int(header.split()[2])
            texts[path] = out[at : at + size].decode("utf-8", "replace")
            at += size + 1  # the content and its newline
        return texts

    def text(self, sha: str, path: str) -> str | None:
        return self.read(sha, [path]).get(path)


# -- the decision ---------------------------------------------------------------------------------------------------


@dataclass
class Decision:
    change: bool
    base: str | None
    paths: list[str]


def classify(repo: Repo, to: str, bases: dict[str, str | None], extras: Sequence[str]) -> dict[str, Decision]:
    """The decision for every component that has a base (or follows one that has, `FOLLOWS`)."""
    wanted: dict[str, str | None] = {}
    for name in COMPONENTS:
        if name in bases:
            wanted[name] = bases[name]
        elif FOLLOWS.get(name, "") in bases:
            wanted[name] = bases[FOLLOWS[name]]
    known = {sha for sha in wanted.values() if sha is not None and SHA.fullmatch(sha) and repo.has(sha)}
    changed = {sha: repo.changed(sha, to) for sha in known}
    closures: dict[str, Closure] = {}
    for name, package in CLOSURES.items():
        if name in wanted and wanted[name] in known:
            closures[name] = _closure_files(repo, to, package)
    golden: list[Closure] = []
    golden_builder: set[str] = set()
    if "golden" in wanted and wanted["golden"] in known:
        golden = [_closure_files(repo, to, program) for program in GOLDEN_PROGRAMS]
        python = [path for path in repo.files(to, "src") if path.endswith(".py")]
        golden_builder = runner_closure(repo.read(to, python), GOLDEN_BUILDER)
    builder: set[str] = set()
    if "workvm" in wanted and wanted["workvm"] in known:
        python = [path for path in repo.files(to, "src") if path.endswith(".py")]
        builder = runner_closure(repo.read(to, python), WORKVM_BUILDER)
    host: set[str] = set()
    if "workvm_host" in wanted and wanted["workvm_host"] in known:
        python = [path for path in repo.files(to, "src") if path.endswith(".py")]
        sources = repo.read(to, python)
        host = {WORKVM_HOST_FILE}.union(*(runner_closure(sources, module) for module in WORKVM_HOST_MODULES))
    migrations: set[str] = set()  # the runner migrations of the release commit (one it lacks migrates nothing)
    if "runner_migrations" in wanted and wanted["runner_migrations"] in known:
        migrations = {path for path in repo.files(to, RUNNER_MIGRATIONS) if path.endswith(".sql")}
    decisions: dict[str, Decision] = {}
    for name, base in wanted.items():
        if base not in known:
            decisions[name] = Decision(True, base if base and SHA.fullmatch(base) else None, [])
            continue
        assert base is not None
        paths = changed[base]
        hits = [
            path
            for path in paths
            if path != PYPROJECT
            and (
                _belongs(name, path, closures.get(name), golden)
                or (name == "workvm" and path in builder)
                or (name == "golden" and path in golden_builder)
                or (name == "workvm_host" and path in host)
                or (name == "runner_migrations" and path in migrations)
            )
        ]
        hits += _parts_changed(repo, name, base, to, extras)
        decisions[name] = Decision(bool(hits), base, hits)
    return decisions


Closure = tuple[str, set[str], set[str], set[str], dict[str, list[str]]]
"""A program's top package, the modules it can load, the package directories they live in, every package of `src/`,
and the data each top package declares (`[tool.setuptools.package-data]` of `pyproject.toml`)."""


def _closure_files(repo: Repo, to: str, package: str) -> Closure:
    python = [path for path in repo.files(to, "src") if path.endswith(".py")]
    reached = runner_closure(repo.read(to, python), package)
    packages = {str(PurePosixPath(path).parent) for path in python if path.endswith("/__init__.py")}
    reached_dirs = {str(PurePosixPath(path).parent) for path in reached}
    return package, reached, reached_dirs & packages, packages, package_data(repo.text(to, PYPROJECT))


def package_data(text: str | None) -> dict[str, list[str]]:
    """`[tool.setuptools.package-data]`: per top package the globs of its data files (what an installed package can
    read); an unreadable `pyproject.toml` declares none."""
    try:
        found = tomllib.loads(text or "").get("tool", {}).get("setuptools", {}).get("package-data", {})
    except tomllib.TOMLDecodeError:
        return {}
    if not isinstance(found, dict):
        return {}
    return {str(name): [str(glob) for glob in globs] for name, globs in found.items() if isinstance(globs, list)}


def glob_pattern(glob: str) -> re.Pattern[str]:
    """A setuptools data glob as a pattern of the path below its package: `**` any depth, `*` and `?` within a name."""
    out = ""
    at = 0
    while at < len(glob):
        if glob.startswith("**/", at):
            out, at = out + "(?:.*/)?", at + 3
        elif glob.startswith("**", at):
            out, at = out + ".*", at + 2
        elif glob[at] == "*":
            out, at = out + "[^/]*", at + 1
        elif glob[at] == "?":
            out, at = out + "[^/]", at + 1
        else:
            out, at = out + re.escape(glob[at]), at + 1
    return re.compile(out)


def _loads(path: str, closure: Closure) -> bool:
    """Whether the program of `closure` loads `path`: one of its modules (or one of its own package, also a deleted
    one), any file of a package of its own it loads, or a data file another package it loads declares
    (`contract_changes/` of the guest; not `schema.sql` of the guest's journal, which the runner never loads)."""
    top, modules, reached_packages, packages, data = closure
    if path.endswith(".py"):
        return path in modules or under(path, "src/" + top)
    if hidden(path) or package_dir(path, packages) not in reached_packages:
        return False
    if under(path, "src/" + top):
        return True
    name = PurePosixPath(path).parts[1]
    below = path[len(f"src/{name}/") :]
    return any(glob_pattern(glob).fullmatch(below) for glob in data.get(name, []))


def in_image_build(path: str) -> bool:
    """What builds the images (`IMAGE_BUILD`): it changes the golden and the work image."""
    return any(under(path, top) for top in IMAGE_BUILD) and not hidden(path)


def _belongs(name: str, path: str, closure: Closure | None, golden: Sequence[Closure] = ()) -> bool:
    if name in ("golden", "workvm") and in_image_build(path):
        return True
    if closure is not None:  # the runner daemon and the operator CLI: what the program loads
        tree = name == "runner" and not hidden(path) and any(under(path, top) for top in RUNNER_TREE_FILES)
        return tree or _loads(path, closure)
    if name == "golden" and any(under(path, top) for top in TOOL_PARTS):
        return not hidden(path) and any(_loads(path, program) for program in golden)  # `GOLDEN_PROGRAMS`
    rules: dict[str, Callable[[str], bool]] = {
        "hub": in_hub,
        "web": in_web,
        "model_catalog": lambda path: path == MODEL_CATALOG,
        "hub_migrations": lambda path: under(path, HUB_MIGRATIONS),
        "runner_migrations": lambda _path: False,  # decided by `classify` (the migrations of the release commit)
        "golden": in_golden,
        "workvm": in_workvm,
        "workvm_host": lambda _path: False,  # decided by `classify` (the modules of the installation)
        "own_device": in_own_device,
    }
    return rules[name](path)


def _pyproject_changed(repo: Repo, name: str, base: str, to: str, extras: Sequence[str]) -> bool:
    keys: Callable[[dict[str, Any]], object] | None = {
        "runner": runner_dependencies(extras),
        "hub": hub_dependencies,
        "operator_cli": base_dependencies,
        "own_device": runner_dependencies(extras),
    }.get(name)
    if keys is None:
        return False
    before, after = repo.text(base, PYPROJECT), repo.text(to, PYPROJECT)
    return _pyproject_part(before, keys) != _pyproject_part(after, keys)


# -- command line ---------------------------------------------------------------------------------------------------


def lines(decisions: dict[str, Decision]) -> list[str]:
    found = []
    for name in COMPONENTS:
        if name not in decisions:
            continue
        decision = decisions[name]
        text = f"component {name} {'change' if decision.change else 'keep'}"
        text += f" base={decision.base[:12] if decision.base else 'unknown'} paths={len(decision.paths)}"
        if decision.paths:
            text += f" first={decision.paths[0]}"
        found.append(text)
    return found


def parse(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="components.py", description="which components a release changes")
    parser.add_argument("--repo", required=True, help="a git repository that has the commits")
    parser.add_argument("--to", required=True, help="the release commit")
    parser.add_argument("--base", action="append", default=[], help="<component>=<sha|unknown>, repeatable")
    parser.add_argument("--extras", default="platform,login", help="the runner's extras (pyproject.toml)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    if not SHA.fullmatch(args.to):
        parser.error("--to is 40 lower-case hex digits")
    bases: dict[str, str | None] = {}
    for item in args.base:
        name, sep, sha = item.partition("=")
        if not sep or name not in COMPONENTS:
            parser.error(f"--base <component>=<sha>, component one of {', '.join(COMPONENTS)}")
        bases[name] = sha if SHA.fullmatch(sha) else None
    args.bases = bases
    return args


def main(argv: Sequence[str]) -> int:
    try:
        args = parse(argv)
    except SystemExit as stop:
        return 64 if stop.code else 0
    extras = [extra for extra in args.extras.split(",") if extra]
    try:
        decisions = classify(Repo(args.repo), args.to, args.bases, extras)
    except RuntimeError as failed:
        print(f"components failed: {failed}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({name: vars(decision) for name, decision in decisions.items()}, sort_keys=True))
    else:
        print("\n".join(lines(decisions)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
