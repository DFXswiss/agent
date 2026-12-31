"""`scripts/release/components.py`: which deployed components a release changes.

Each case is a real git repository with a base commit shaped like this repository and one change on top; the decision
for every component is compared in full. The rules are pinned to the builders they describe (the golden and work image
bundles, the own-device package) and the runner's import closure is checked on this tree.

| Change | Changes |
|---|---|
| documentation, tests, CI | nothing |
| `src/agent_hub/` | hub |
| `src/agent_hub/db/migrations/` | hub, hub migrations |
| `web/src/` (`web/tests/` nothing) | hub, web |
| `src/agent_runner/` | runner, own-device package; golden only for what the orchestrator tool or the guest loads |
| `src/agent_runner/workvm/cli.py` and what the installation uses | runner, work VM installation, own-device |
| `src/agent_runner/vm/`, `workvm/`, `config.py` (what builds the images) | golden and work image as well |
| `src/agent_guest/` module the runner does not import | golden, own-device package |
| `src/agent_guest/` module the runner imports, or data its package declares | runner as well |
| web lint, format, test and dev-server files | nothing |
| `src/agent_cli/` module the runner does not import (the legacy CLI) | own-device package |
| `src/agent_cli/` module the runner imports (also relatively) | runner, golden (`TOOL_FILES`) as well |
| `src/agent_platform/` (the operator's `agent-platform`) | operator CLI, golden (orchestrator tool), own-device |
| JSON contract the guest validates (not `tools/`, `changes/`, fixtures) | golden, own-device package |
| model catalog | hub, model catalog, golden (a JSON contract), own-device package |
| `images/workvm/`, `images/workvm.yaml`, the update check | work image, runner (its source tag), own-device |
| `images/provision/`, `images/golden.yaml` and the rest the golden's provisioning reads | golden, own-device |
| `images/versions.json` (the pins) | golden, work image, own-device; the runner only for the work image's pins |
| `images/README.md`, `images/mac/` | own-device package |
| hidden files and caches | nothing |
| `pyproject.toml` `hub` extra | hub |
| `pyproject.toml` `platform` or `login` extra | runner, own-device package |
| `pyproject.toml` base dependencies | runner, operator CLI, own-device package |
| `pyproject.toml` `tool.ruff` | nothing |
| unknown base | the component, base unknown |
"""

from __future__ import annotations

import ast
import importlib.util
import inspect
import json
import re
import runpy
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "scripts" / "release" / "components.py"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("release_components", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["release_components"] = module
    spec.loader.exec_module(module)
    return module


comp = load()

PYPROJECT = """\
[build-system]
requires = ["setuptools"]

[project]
name = "dfx-agent"
requires-python = ">=3.11"
dependencies = ["httpx"]

[project.optional-dependencies]
platform = ["psycopg"]
login = ["playwright"]
hub = ["fastapi"]

[tool.setuptools.package-data]
agent_guest = ["contract_changes/*.json"]

[tool.ruff]
line-length = 120
"""

BASE_FILES = {
    "README.md": "readme\n",
    "pyproject.toml": PYPROJECT,
    "docs/platform/x.md": "doc\n",
    "tests/platform/test_x.py": "def test_x():\n    pass\n",
    "web/src/app.ts": "export const app = 1;\n",
    "web/tests/app.test.ts": "test\n",
    "web/.nvmrc": "24\n",
    "src/agent_hub/__init__.py": "",
    "src/agent_hub/server.py": "import agent_core.config\n",
    "src/agent_hub/db/__init__.py": "",
    "src/agent_hub/db/migrations/0001_hub.sql": "create table x();\n",
    "src/agent_core/__init__.py": "",
    "src/agent_core/config.py": "X = 1\n",
    "src/agent_runner/__init__.py": "",
    "src/agent_runner/cli.py": "from agent_guest import attach\nfrom agent_cli.keys import load\nfrom . import vm\n",
    "src/agent_runner/vm/__init__.py": "from .golden import build\n",
    "src/agent_runner/vm/golden.py": "from agent_guest.contract_version import version\ndef build(): pass\n",
    "src/agent_runner/store/migrations/0001_runner.sql": "create table y();\n",
    "src/agent_guest/__init__.py": "",
    "src/agent_guest/attach.py": "from .sandbox import run\n",
    "src/agent_guest/sandbox.py": "def run(): pass\n",
    "src/agent_guest/contract_version.py": "def version(): pass\n",
    "src/agent_guest/contract_changes/A.json": "{}\n",
    "src/agent_guest/control.py": "import json\n",
    "src/agent_guest/control_routes/__init__.py": "",
    "src/agent_guest/control_routes/notes.txt": "routes\n",
    "src/agent_cli/__init__.py": "",
    "src/agent_cli/keys.py": "def load(): pass\n",
    "src/agent_cli/runner_cmd.py": "import os\n",
    "src/agent_platform/__init__.py": "",
    "src/agent_platform/relay.py": "from agent_runner import tool\n",  # the orchestrator tool loads one runner module
    "src/agent_runner/tool.py": "X = 1\n",
    "contracts/api/objects.json": "{}\n",
    "contracts/api/README.md": "api\n",
    "contracts/tools/schema.json": "{}\n",
    "contracts/vectors/v.json": "{}\n",
    "contracts/model-catalog.example.json": "{}\n",
    "images/golden.yaml": "golden\n",
    "images/workvm.yaml": "workvm\n",
    "images/workvm/provision.sh": "echo\n",
    "images/versions.json": '{"node": "22.1.0", "claude_code": "2.1.0"}\n',
    "scripts/macos-package/build.sh": "echo\n",
}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo: Path, files: Mapping[str, str | None]) -> str:
    for name, text in files.items():
        path = repo / name
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@invalid", "commit", "-q", "--allow-empty", "-m", "c")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q")
    return path, commit(path, BASE_FILES)


ALL = dict.fromkeys(comp.COMPONENTS, False)


def decide(repo: tuple[Path, str], change: dict[str, str | None]) -> dict[str, bool]:
    path, base = repo
    to = commit(path, change)
    bases: dict[str, str | None] = dict.fromkeys(("hub", "runner", "golden", "workvm", "workvm_host"), base)
    found = comp.classify(comp.Repo(str(path)), to, bases, ["platform", "login"])
    assert set(found) == set(comp.COMPONENTS)
    assert all(decision.base == base for decision in found.values())
    return {name: decision.change for name, decision in found.items()}


def expect(*names: str) -> dict[str, bool]:
    return {**ALL, **dict.fromkeys(names, True)}


def with_pyproject(old: str, new: str) -> dict[str, str | None]:
    assert old in PYPROJECT
    return {"pyproject.toml": PYPROJECT.replace(old, new)}


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ({"docs/platform/x.md": "new\n", "README.md": "new\n", "tests/platform/test_x.py": "x\n"}, expect()),
        ({".github/workflows/ci.yml": "on: push\n"}, expect()),
        ({"src/agent_hub/server.py": "import agent_core.config\nY = 2\n"}, expect("hub")),
        ({"src/agent_core/config.py": "X = 2\n"}, expect("hub")),
        ({"src/agent_hub/db/migrations/0002_hub.sql": "alter;\n"}, expect("hub", "hub_migrations")),
        ({"web/src/app.ts": "export const app = 2;\n"}, expect("hub", "web")),
        ({"web/.nvmrc": "25\n"}, expect("hub", "web")),
        ({"web/tests/app.test.ts": "other\n"}, expect()),
        (
            {"src/agent_platform/guide.md": "the guide\n"},
            expect("hub", "web", "golden", "operator_cli", "own_device"),
        ),
        # a runner module the golden's orchestrator tool does not load: the runner only, no golden
        (
            {"src/agent_runner/cli.py": BASE_FILES["src/agent_runner/cli.py"] + "Z = 1\n"},
            expect("runner", "own_device"),
        ),
        # one the tool loads: the golden as well (and the operator's agent-platform)
        ({"src/agent_runner/tool.py": "X = 2\n"}, expect("runner", "golden", "operator_cli", "own_device")),
        (
            {"src/agent_runner/store/migrations/0002_runner.sql": "x;\n"},
            expect("runner", "runner_migrations", "own_device"),
        ),
        # a release back to an older commit lacks a migration: the new daemon migrates nothing
        ({"src/agent_runner/store/migrations/0001_runner.sql": None}, expect("runner", "own_device")),
        ({"src/agent_runner/store/migrations/released.txt": "0001\n"}, expect("runner", "own_device")),
        # what builds the images (the golden's builder, all of vm/ and workvm/, the settings): both images are
        # built again - when in doubt, rebuild (the runner switches too)
        (
            {"src/agent_runner/vm/golden.py": BASE_FILES["src/agent_runner/vm/golden.py"] + "SEAL = 1\n"},
            expect("runner", "golden", "workvm", "own_device"),
        ),
        ({"src/agent_runner/vm/cli.py": "SIZE = 2\n"}, expect("runner", "golden", "workvm", "own_device")),
        (
            {"src/agent_runner/config.py": "VM_DISK_GIB = 30\n"},
            expect("runner", "golden", "workvm", "workvm_host", "own_device"),  # the installation reads it too
        ),
        (
            {"src/agent_guest/contract_version.py": "def version(): return 2\n"},
            expect("runner", "golden", "own_device"),
        ),
        # the work VM installation's own code: it runs again (and the runner switches)
        (
            {"src/agent_runner/workvm/cli.py": "X = 1\n"},
            expect("runner", "golden", "workvm", "workvm_host", "own_device"),
        ),
        ({"src/agent_guest/control.py": "import os\n"}, expect("golden", "own_device")),
        ({"src/agent_guest/control_routes/notes.txt": "other\n"}, expect("golden", "own_device")),
        ({"src/agent_guest/sandbox.py": "def run(): return 1\n"}, expect("runner", "golden", "own_device")),
        ({"src/agent_guest/contract_changes/B.json": "{}\n"}, expect("runner", "golden", "own_device")),
        ({"src/agent_cli/runner_cmd.py": "import sys\n"}, expect("own_device")),  # the legacy CLI: no deployed part
        ({"src/agent_cli/keys.py": "def load(): return 1\n"}, expect("runner", "golden", "own_device")),
        # the operator's agent-platform (and the orchestrator tool in the golden)
        ({"src/agent_platform/cli.py": "import os\n"}, expect("golden", "operator_cli", "own_device")),
        ({"contracts/api/objects.json": "[]\n"}, expect("golden", "own_device")),
        ({"contracts/api/README.md": "new\n"}, expect("own_device")),
        ({"contracts/tools/schema.json": "[]\n", "contracts/vectors/v.json": "[]\n"}, expect("own_device")),
        (
            {"contracts/model-catalog.example.json": "[]\n"},
            expect("hub", "model_catalog", "golden", "own_device"),
        ),
        # the work image sources: the daemon's work VM service computes its source tag from them - no golden
        ({"images/workvm/provision.sh": "echo 2\n"}, expect("runner", "workvm", "own_device")),
        ({"images/workvm/.cache": "x\n"}, expect()),  # hidden: no part of the bundle or the tag
        ({"images/provision/install.sh": "echo 2\n"}, expect("golden", "own_device")),  # no work image
        ({"images/README.md": "doc\n", "images/mac/files/x": "x\n"}, expect("own_device")),
        # the daemon reads this of its own tree while it runs: the slot template
        ({"images/workvm.yaml": "workvm 2\n"}, expect("runner", "workvm", "own_device")),
        # the pins: the images (and the doctor command) read them; the daemon only the work image's own
        # (`RUNNER_PINS`) - another pin restarts no runner, an unreadable file counts
        (
            {"images/versions.json": '{"node": "22.1.0", "claude_code": "2"}\n'},
            expect("golden", "workvm", "own_device"),
        ),
        ({"images/versions.json": '{"node": "22.2.0"}\n'}, expect("runner", "golden", "workvm", "own_device")),
        # every pin of the work image's source tag counts for the runner, also one the golden does not read
        *(
            (
                {"images/versions.json": f'{{"node": "22.1.0", "claude_code": "2.1.0", "{pin}": "changed"}}\n'},
                expect("runner", "golden", "workvm", "own_device"),
            )
            for pin in (
                "node24",
                "node24_tarball_url",
                "node24_tarball_sha256",
                "postgresql",
                "rust",
                "rustup_init_url",
                "rustup_init_sha256",
            )
        ),
        ({"images/versions.json": "[]\n"}, expect("runner", "golden", "workvm", "own_device")),
        ({"images/no-auto-updates-check.sh": "exit 0\n"}, expect("runner", "golden", "workvm", "own_device")),
        # the work image's builder makes the image as much as images/ does
        ({"src/agent_runner/workvm/image.py": "SEAL = 1\n"}, expect("runner", "golden", "workvm", "own_device")),
        ({"web/src/ä b.ts": "x\n"}, expect("hub", "web")),  # a name git would quote without -z
        # data of a package the runner loads but does not declare (the guest's own files, e.g. its journal schema):
        # the golden only; not a skipped cache either
        ({"src/agent_guest/prompt_cache/a.txt": "x\n"}, expect("golden", "own_device")),
        ({"src/agent_guest/schema.sql": "create table z();\n"}, expect("golden", "own_device")),
        # any file of a runner package the daemon loads
        ({"src/agent_runner/vm/notes.txt": "x\n"}, expect("runner", "golden", "workvm", "own_device")),
        ({"src/agent_runner/vm/.notes.txt": "x\n"}, expect()),  # hidden: no part of anything
        # lint, format, test and dev-server files of the web: no build reads them
        ({"web/eslint.config.js": "x\n", "web/vitest.config.ts": "x\n", "web/local/start.ts": "x\n"}, expect()),
        ({"web/.prettierrc": "{}\n", "web/playwright.config.ts": "x\n", "web/eslint/i18n.js": "x\n"}, expect()),
        ({"images/golden.yaml": "golden 2\n"}, expect("golden", "own_device")),
        ({"images/.DS_Store": "x", "src/agent_runner/__pycache__/cli.cpython-312.pyc": "x"}, expect()),
        ({"scripts/macos-package/build.sh": "echo 2\n"}, expect("own_device")),
        (with_pyproject('hub = ["fastapi"]', 'hub = ["fastapi>=1"]'), expect("hub")),
        (with_pyproject('platform = ["psycopg"]', 'platform = ["psycopg>=3"]'), expect("runner", "own_device")),
        (with_pyproject('login = ["playwright"]', 'login = ["playwright>=1"]'), expect("runner", "own_device")),
        (
            with_pyproject('dependencies = ["httpx"]', 'dependencies = ["httpx>=1"]'),
            expect("runner", "operator_cli", "own_device"),
        ),
        (
            with_pyproject('requires = ["setuptools"]', 'requires = ["setuptools>=70"]'),
            expect("hub", "runner", "operator_cli", "own_device"),
        ),
        (with_pyproject("line-length = 120", "line-length = 100"), expect()),
        ({"pyproject.toml": "not [toml"}, expect("hub", "runner", "operator_cli", "own_device")),
        ({"pyproject.toml": None}, expect("hub", "runner", "operator_cli", "own_device")),
    ],
)
def test_a_release_changes_exactly_the_components_its_files_make_up(
    repo: tuple[Path, str], change: dict[str, str | None], expected: dict[str, bool]
) -> None:
    assert decide(repo, change) == expected


def test_the_package_data_and_its_globs() -> None:
    declared = '[tool.setuptools.package-data]\nagent_cli = ["skills/**"]\nother = "not a list"\n'
    assert comp.package_data(declared) == {"agent_cli": ["skills/**"]}
    assert comp.package_data("not [toml") == {}
    assert comp.package_data("[tool.setuptools]\npackage-data = 1\n") == {}
    assert comp.package_data(None) == {}
    for glob, path, hit in (
        ("skills/**", "skills/review/SKILL.md", True),
        ("**/*.sql", "store/0001.sql", True),
        ("**/*.sql", "0001.sql", True),
        ("*.json", "changes/a.json", False),
        ("model/model-catalog.json", "model/model-catalog.json", True),
        ("a?.txt", "ab.txt", True),
        ("a?.txt", "a/.txt", False),
    ):
        assert bool(comp.glob_pattern(glob).fullmatch(path)) is hit, (glob, path)


def test_the_web_build_reads_none_of_the_files_the_rule_skips() -> None:
    """The hub image runs `npm ci`, `npm run build` (`web/scripts/build.mjs`, Vite) and `npm run build:check`: their
    sources name no lint, format, test or dev-server file (`WEB_SKIP`)."""
    web = ROOT / "web"
    sources = [web / "vite.config.ts", web / "index.html", *web.glob("scripts/*.mjs"), *web.glob("build/*.ts")]
    assert len(sources) > 3
    for path in sources:
        text = path.read_text(encoding="utf-8")
        for name in ("eslint", "vitest", "playwright", "prettier", "local/"):
            assert name not in text, (path, name)


def test_the_hidden_files_are_left_out_but_the_web_keeps_its_own() -> None:
    # `.nvmrc` is read by the web build; a hidden file of a bundle is not
    assert comp.in_web("web/.nvmrc")
    assert not comp.in_golden("images/.DS_Store")
    assert not comp.in_golden("src/agent_guest/.pytest_cache/x")
    assert not comp.in_workvm("images/a/.git/x")
    assert comp.in_golden("contracts/x.json")
    assert not comp.in_golden("contracts/tools/x.json")
    assert comp.in_golden("contracts/tools.json")  # a file named like a skipped directory is no directory


def test_the_work_image_follows_the_modules_its_builder_imports(repo: tuple[Path, str]) -> None:
    path, _ = repo
    builder = "from agent_runner.vm import golden\n"
    base = commit(path, {"src/agent_runner/workvm/__init__.py": "", "src/agent_runner/workvm/image.py": builder})
    golden = {"src/agent_runner/vm/golden.py": BASE_FILES["src/agent_runner/vm/golden.py"] + "Z = 1\n"}
    cli = {"src/agent_runner/cli.py": BASE_FILES["src/agent_runner/cli.py"] + "Z = 1\n"}
    for change, expected in ((golden, True), (cli, False)):
        to = commit(path, change)
        found = comp.classify(comp.Repo(str(path)), to, {"workvm": base}, [])
        assert (found["workvm"].change, found["workvm"].paths) == (expected, [*change] if expected else [])
        base = to


def test_an_unknown_base_changes_the_component(repo: tuple[Path, str]) -> None:
    path, base = repo
    to = commit(path, {"docs/platform/x.md": "new\n"})
    found = comp.classify(comp.Repo(str(path)), to, {"runner": None, "golden": "f" * 40, "workvm": base}, [])
    assert {name: (d.change, d.base) for name, d in found.items()} == {
        "runner": (True, None),
        "runner_migrations": (True, None),  # it follows the runner's base
        "golden": (True, "f" * 40),  # a commit the repository does not have
        "workvm": (False, base),
    }


def test_the_command_line(repo: tuple[Path, str], capsys: pytest.CaptureFixture[str]) -> None:
    path, base = repo
    to = commit(path, {"src/agent_guest/control.py": "import os\n"})
    args = ["--repo", str(path), "--to", to, "--base", f"runner={base}", "--base", "golden=unknown"]
    assert comp.main(args) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"component runner keep base={base[:12]} paths=0",
        f"component runner_migrations keep base={base[:12]} paths=0",
        "component golden change base=unknown paths=0",
    ]
    assert comp.main([*args, "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {
        "golden": {"base": None, "change": True, "paths": []},
        "runner": {"base": base, "change": False, "paths": []},
        "runner_migrations": {"base": base, "change": False, "paths": []},
    }
    assert comp.main(["--repo", str(path), "--to", to, "--base", f"hub={base}"]) == 0
    hub = capsys.readouterr().out.splitlines()
    assert hub[0] == f"component hub keep base={base[:12]} paths=0"
    assert hub[-1].startswith("component own_device change")
    assert hub[-1].endswith("first=src/agent_guest/control.py")
    for bad in (["--repo", str(path), "--to", "HEAD"], ["--repo", str(path), "--to", to, "--base", "nope=x"]):
        assert comp.main(bad) == 64
    assert comp.main(["--repo", str(path / "missing"), "--to", to, "--base", f"runner={base}"]) == 0  # unknown base
    assert comp.main(["--help"]) == 0
    capsys.readouterr()
    assert comp.main(["--repo", str(path), "--to", "e" * 40, "--base", f"hub={base}"]) == 1  # git diff fails
    assert "components failed: git diff" in capsys.readouterr().err


def test_it_runs_as_a_program(
    repo: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path, base = repo
    to = commit(path, {"web/src/app.ts": "export const app = 3;\n"})
    argv = [str(SCRIPT), "--repo", str(path), "--to", to, "--base", f"hub={base}", "--json"]
    found = subprocess.run([sys.executable, "-I", *argv], check=True, capture_output=True, text=True)
    assert json.loads(found.stdout)["web"]["paths"] == ["web/src/app.ts"]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as ended:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    assert ended.value.code == 0
    assert json.loads(capsys.readouterr().out)["hub"]["change"] is True
    assert comp.Repo(str(path)).read(to, []) == {}


def test_imports_resolve_relative_and_from_names() -> None:
    sources = {
        "src/agent_runner/__init__.py": "",
        "src/agent_runner/a/__init__.py": "from .. import b\nfrom ..c import d\n",
        "src/agent_runner/b.py": "import agent_x.y as z\n",
        "src/agent_runner/c/__init__.py": "",
        "src/agent_runner/c/d.py": "from agent_w import *\nfrom . import e\n",
        "src/agent_runner/c/e.py": "def (\n",  # does not parse: kept, not followed
        "src/agent_runner/f.py": "from ... import agent_v\n",  # above the top package: the names themselves
        "src/agent_x/__init__.py": "",
        "src/agent_x/y.py": "",
        "src/agent_x/unused.py": "",
        "src/agent_w/__init__.py": "",
        "src/agent_v/__init__.py": "",
        "src/other.txt": "",
    }
    assert comp.runner_closure(sources) == set(sources) - {"src/agent_x/unused.py", "src/other.txt"}
    assert comp.module_of("src/agent_runner/__init__.py") == "agent_runner"
    assert comp.module_of("src/not-a-module/x.py") is None
    assert comp.module_of("tests/x.py") is None


# -- the rules follow the builders they describe ---------------------------------------------------------------------


def test_the_golden_and_work_image_rules_follow_their_bundles() -> None:
    from agent_runner.install import build  # noqa: PLC0415 - the runner package, for the check
    from agent_runner.vm import golden, lima  # noqa: PLC0415
    from agent_runner.workvm import image  # noqa: PLC0415

    assert (comp.TOOL_PARTS, comp.TOOL_FILES) == (golden.TOOL_PARTS, golden.TOOL_FILES)
    assert (comp.CONTRACT_SKIP, comp.CONTRACT_TOP_SKIP) == (golden.CONTRACT_SKIP, golden.CONTRACT_TOP_SKIP)
    assert comp.BUNDLE_SKIP == golden.BUNDLE_SKIP
    assert comp.OWN_DEVICE_PARTS == build.GOLDEN_PARTS
    assert comp.WORKVM_BUILDER == image.__name__ == image.Builder.__module__ == image.bundle_members.__module__
    assert comp.GOLDEN_BUILDER == golden.__name__ == golden.Builder.__module__ == golden._bundle_members.__module__
    sources = {
        path.relative_to(ROOT).as_posix(): path.read_text(encoding="utf-8") for path in (ROOT / "src").rglob("*.py")
    }
    builder = comp.runner_closure(sources, comp.WORKVM_BUILDER)
    # the bundle filter and the Lima calls the build goes through are part of the work image's rule
    for module in (golden, image, lima):
        assert Path(inspect.getfile(module)).resolve().relative_to(ROOT).as_posix() in builder
    members = [name for name, _ in image.bundle_members(ROOT / "images")]
    workvm = {name if name.startswith("images/") else f"images/{name}" for name in members}
    images = git(ROOT, "ls-files", "images").splitlines()
    assert {name for name in images if comp.in_workvm(name)} <= workvm
    source = golden.load_source(root=ROOT)
    members = [name for name, _ in golden._bundle_members(source)]
    assert members
    assert all(comp.in_golden(name) for name in members if not name.startswith("images/"))
    tracked = git(ROOT, "ls-files", "images", "src/agent_guest", "contracts", *golden.TOOL_PARTS).splitlines()
    assert {name for name in tracked if comp.in_golden(name)} <= {*members, *golden.TOOL_FILES}


@pytest.mark.parametrize(
    ("script", "template", "rule", "other"),
    [
        ("images/provision/install.sh", "images/golden.yaml", "in_golden", "in_workvm"),
        ("images/workvm/provision.sh", "images/workvm.yaml", "in_workvm", "in_golden"),
    ],
)
def test_each_image_is_made_of_what_its_provisioning_reads(script: str, template: str, rule: str, other: str) -> None:
    """Every part of `images/` the provisioning script names (`$IMAGES/<part>`), the script and the template are in the
    image's rule; the other image's own files are not (a work image change builds no golden, and the other way)."""
    images = git(ROOT, "ls-files", "images").splitlines()
    parts = set(re.findall(r"\$IMAGES/([A-Za-z0-9_.-]+)", (ROOT / script).read_text(encoding="utf-8")))
    assert parts
    named = [name for name in images if any(name == f"images/{p}" or name.startswith(f"images/{p}/") for p in parts)]
    for name in [*named, script, template]:
        assert getattr(comp, rule)(name), name
    assert all(comp.in_golden(name) and comp.in_workvm(name) for name in comp.SHARED_IMAGES)
    own = [name for name in images if getattr(comp, rule)(name) and name not in comp.SHARED_IMAGES]
    assert not [name for name in own if getattr(comp, other)(name)]


def test_the_installation_and_the_orchestrator_tool_rules_follow_their_code() -> None:
    """`WORKVM_HOST_MODULES` are the imports of the installation's command module except those only its other
    subcommands use; `GOLDEN_PROGRAMS` names the package the golden's orchestrator tool runs."""
    modules = {
        path[len("src/") : -len(".py")].replace("/", ".")
        for path in git(ROOT, "ls-files", "src/agent_runner").splitlines()
        if path.endswith(".py")
    }
    imported = set()
    for node in ast.walk(ast.parse((ROOT / comp.WORKVM_HOST_FILE).read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("agent_runner"):
            for alias in node.names:
                full = f"{node.module}.{alias.name}"
                imported.add(full if full in modules else node.module)
    # build, status, ...; `doctor.cli` only for `work_vms_enabled` of the image list
    others = {"agent_runner.vm.cli", "agent_runner.workvm.image", "agent_runner.workvm.service"}
    others.add("agent_runner.doctor.cli")
    others.add("agent_runner.vm.building")  # the mark of a running image build, `image build` alone
    others |= {"agent_runner.operations.cli", "agent_runner.workvm.proof"}  # `prove` alone
    assert set(comp.WORKVM_HOST_MODULES) == imported - others
    assert "agent_platform" in (ROOT / "images/orchestrator/agent-platform").read_text(encoding="utf-8")
    assert comp.GOLDEN_PROGRAMS == ("agent_platform", "agent_guest")


def test_every_file_the_web_build_reads_outside_web_is_part_of_the_hub() -> None:
    """The web build is part of the hub image: every path its sources and configuration name outside `web/` (an import
    `../../x`, a `new URL('../../x', import.meta.url)`) must count for the hub, or a release that changes only that file
    would keep the hub on the old build. Today that is the agent guide; `contracts/` is not read (the web code mirrors
    what it needs)."""
    reference = re.compile(r"""['"`]((?:\.\./)+[^'"`\s]+)['"`]""")
    skip = {"tests", "e2e", "node_modules", "static", "dist"}
    sources = [
        path
        for path in (ROOT / "web").rglob("*")
        if path.is_file()
        and path.suffix in (".ts", ".tsx", ".js", ".mjs", ".json")
        and not skip.intersection(path.relative_to(ROOT / "web").parts)
    ]
    outside = set()
    for path in sources:
        for found in reference.findall(path.read_text(encoding="utf-8", errors="replace")):
            target = (path.parent / found.split("?")[0]).resolve()
            relative = target.relative_to(ROOT).as_posix() if target.is_relative_to(ROOT) else str(target)
            if not comp.under(relative, "web"):
                outside.add(relative)
    assert "src/agent_platform/guide.md" in outside
    assert {path for path in outside if not comp.in_hub(path)} == set()


def test_the_tree_files_the_daemon_reads_count_for_the_runner() -> None:
    """A file of its own tree the daemon reads at runtime (`Path(__file__).resolve().parents[3] / ...`) is part of the
    runner: a release that changes it must restart the daemon. Of the pins, the daemon reads only the work image's own
    (`workvm/image.py` `SOURCE_PINS`, through `source_tag`); the others only the doctor and image commands read,
    through `golden.load_source`."""
    reads = re.compile(r"""parents\[3\]((?:\s*/\s*"[^"]+")+)""")
    found = {
        "/".join(re.findall(r'"([^"]+)"', match))
        for path in (ROOT / "src" / "agent_runner").rglob("*.py")
        for match in reads.findall(path.read_text(encoding="utf-8"))
    }
    assert "images/workvm.yaml" in found
    assert found <= set(comp.RUNNER_TREE_FILES)
    # the rest is what its work VM service takes into the source tag it compares with the ready image
    # (`workvm/image.py` `own_tag`): the sources and, of the pins, only the work image's own
    from agent_runner.workvm import image  # noqa: PLC0415

    assert set(comp.RUNNER_TREE_FILES) == {*image.SOURCE_FILES, image.SOURCE_DIR.rstrip("/")}
    assert image.SOURCE_PINS == comp.RUNNER_PINS
    assert all(comp.in_workvm(name) for name in (*comp.RUNNER_TREE_FILES, comp.RUNNER_PINS_FILE))
    # the daemon never loads the other pins: only the commands (`doctor`, `image build`) and the installer go
    # through `golden.load_source`
    loaders = {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / "src" / "agent_runner").rglob("*.py")
        if "load_source(" in path.read_text(encoding="utf-8")
    }
    assert loaders <= {
        "src/agent_runner/vm/golden.py",
        "src/agent_runner/vm/cli.py",
        "src/agent_runner/doctor/checks.py",
        "src/agent_runner/install/root.py",
    }


def test_the_runner_closure_of_this_tree() -> None:
    sources = {
        str(path.relative_to(ROOT)): path.read_text(encoding="utf-8")
        for path in (ROOT / "src").rglob("*.py")
        if "__pycache__" not in path.parts
    }
    closure = comp.runner_closure(sources)
    assert {"src/agent_guest/attach.py", "src/agent_guest/contract_version.py"} <= closure
    assert not {"src/agent_hub/__init__.py", "src/agent_core/__init__.py"} & closure
    assert not {path for path in closure if path.startswith("src/agent_guest/control_routes/")}
