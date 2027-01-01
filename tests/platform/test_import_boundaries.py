"""Import boundaries of the united repository (INF-06, ADR-061; 00-overview.md section 5).

One distribution carries the hub, the runner, the guest, the doubles, the agent tool and both legacy packages. What
keeps the parts apart is checked here on the source (every `import`, also inside functions):

- the hub imports nothing of the runner, guest, doubles, agent tool or legacy CLI, and of the legacy hub only the
  modules 00-overview.md section 5 allows;
- the runner and the agent tool import nothing of the hub or the legacy hub; the runner reaches the legacy CLI only
  through the modules section 5 allows;
- guest and doubles use the standard library only (they run inside the VM or as separate processes); the one stated
  exception is the guest's boot key module, which imports pyca `cryptography` (key-model.md KM-37, ADR-538 section 3);
- the Git mirror (ADR-4717) uses the standard library and pyca `cryptography` only, and nothing else imports it;
- the hub image installs `agent_hub` and `agent_core` only, with the `hub` extra: every module the hub reaches lies in
  these two packages and every third-party import it reaches is covered by that extra.
"""

from __future__ import annotations

import ast
import re
import subprocess
import sys
import tomllib
from collections.abc import Iterable, Iterator
from functools import cache
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SRC = REPO_ROOT / "src"
STDLIB = frozenset(sys.stdlib_module_names) | {"__future__"}
PLATFORM = ("agent_hub", "agent_runner", "agent_guest", "agent_doubles", "agent_platform", "agent_gitmirror")
LEGACY = ("agent_cli", "agent_core")

# 00-overview.md section 5: legacy modules the new code may import read-only (with their parent packages).
HUB_LEGACY = frozenset(
    {
        "agent_core.signing",
        "agent_core.passkey.errors",
        "agent_core.passkey.encoding",
        "agent_core.passkey.webauthn",
        "agent_core.passkey.certificate",
        "agent_core.passkey.relying_party",
        "agent_core.record.connection",
        "agent_core.record.checkpoint",
        "agent_core.record.event",
    }
)
# `agent_cli.store.StoreError` is the error the sign-in mail reader of the login automation raises.
# `agent_cli.a38_review` and its errors: the A38 guard's parser behind `github.comment` `a38_review` (FIX-02).
# `agent_cli.local_ci`: the parser of the local CI report block behind the comment gate (ADR-382).
# `agent_cli.a38_guard`, `agent_cli.pr_guard_config` and `agent_cli.readme_only`: the A38 guard's own judgment of a
# pull request, which the approval gate takes over (`agent_runner.github.approval_gate`, ADR-871 section 7).
# `agent_cli.a38_visual`: the visual review's facts behind `review.verdict` `visual` (`agent_runner.operations.
# review_record`, ADR-1525); `agent_cli.local_ci_gate`: writes the hub's local CI records as the report comments the
# guard's own report gate judges (`agent_runner.github.a38_local_ci`, `agent_runner.github.approval_gate`;
# docs/platform/pull-request-records.md).
RUNNER_LEGACY = frozenset(
    {
        "agent_cli.pg",
        "agent_cli.keys",
        "agent_cli.account_login",
        "agent_cli.store",
        "agent_cli.a38_review",
        "agent_cli.a38_errors",
        "agent_cli.local_ci",
        "agent_cli.a38_guard",
        "agent_cli.pr_guard_config",
        "agent_cli.readme_only",
        "agent_cli.a38_visual",
        "agent_cli.local_ci_gate",
    }
)
# Packages of the hub image (copied into it); everything the hub reaches must lie inside.
HUB_IMAGE_PACKAGES = ("agent_hub", "agent_core")
# Native modules built from this repository, by the directory of their distribution: the hub image and the CI install
# them from that directory, never from an index (AUTH-02: the OPAQUE binding of 04-crypto.md section 1).
NATIVE = {"agent_opaque": "native/opaque"}
# Third-party import names that are not the distribution name, and imports that come with another requirement.
DISTRIBUTION_OF = {"yaml": "pyyaml", "psycopg_pool": "psycopg-pool"}
PROVIDED_BY = {"starlette": "fastapi", "pydantic": "fastapi", "anyio": "fastapi"}
REQUIREMENT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*")
# The one module of the guest that imports a third-party library (key-model.md KM-37, ADR-538 section 3, step P3): the
# boot key needs X25519 and HPKE, which the standard library lacks. The golden installs the pinned wheel for the
# control process only (`/opt/agent-guest/crypto`, root, 0700), readable by no session account.
GUEST_THIRD_PARTY = {"agent_guest.bootkey": {"cryptography"}}


def module_name(path: Path, src: Path = SRC) -> str:
    parts = list(path.relative_to(src).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


@cache
def imports_of(path: Path, src: Path = SRC) -> set[str]:
    """Absolute names of every module imported by the file (relative imports resolved, `from a import b` as `a.b`)."""
    package = module_name(path, src)
    if path.name != "__init__.py":
        package = package.rpartition(".")[0]
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text("utf-8"))):
        if isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                anchor = package.split(".")[: len(package.split(".")) - (node.level - 1)]
                base = ".".join([*anchor, *([base] if base else [])])
            found.add(base)
            found |= {f"{base}.{alias.name}" for alias in node.names}
    return found


def files_of(package: str, src: Path = SRC) -> Iterator[Path]:
    yield from sorted((src / package).rglob("*.py"))


def resolve(name: str, src: Path = SRC) -> Path | None:
    """The file of a first-party module, or None (not a module of `src`, e.g. a name imported from a module)."""
    base = src.joinpath(*name.split("."))
    for candidate in (base / "__init__.py", base.with_suffix(".py")):
        if candidate.is_file():
            return candidate
    return None


def first_party(names: Iterable[str]) -> set[str]:
    return {name for name in names if name.split(".")[0] in PLATFORM + LEGACY}


def third_party(names: Iterable[str]) -> set[str]:
    return {name.split(".")[0] for name in names if name.split(".")[0] not in STDLIB} - set(PLATFORM + LEGACY)


def closure(start: Iterable[Path], src: Path = SRC) -> tuple[set[Path], set[str]]:
    """Files reachable from `start` through first-party imports (with parent packages) and their third-party imports."""
    todo, seen, outside = list(start), set[Path](), set[str]()
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        names = imports_of(path, src)
        outside |= third_party(names)
        for name in first_party(names):
            parts = name.split(".")
            for end in range(1, len(parts) + 1):
                target = resolve(".".join(parts[:end]), src)
                if target is not None:
                    todo.append(target)
    return seen, outside


def allowed(name: str, modules: frozenset[str]) -> bool:
    """`name` is an allowed module, one of its parent packages or a name imported from an allowed module."""
    return any(name == module or module.startswith(name + ".") or name.startswith(module + ".") for module in modules)


def violations(package: str, forbidden: tuple[str, ...], legacy: frozenset[str], src: Path = SRC) -> list[str]:
    """Imports of `package` into a forbidden package, or into a legacy package beyond the allowed modules."""
    found = []
    for path in files_of(package, src):
        for name in sorted(first_party(imports_of(path, src))):
            top = name.split(".")[0]
            if top in forbidden or (top in LEGACY and not allowed(name, legacy)):
                found.append(f"{path.relative_to(src)}: {name}")
    return found


def requirement_names(requirements: Iterable[str]) -> set[str]:
    names = set()
    for requirement in requirements:
        match = REQUIREMENT_NAME.match(requirement)
        names.add((match.group(0) if match else requirement).lower().replace("_", "-"))
    return names


def uncovered(imports: Iterable[str], requirements: Iterable[str]) -> list[str]:
    """Third-party import names that no requirement of the list provides."""
    names = requirement_names(requirements)
    return sorted(
        name
        for name in imports
        if DISTRIBUTION_OF.get(name, name).lower().replace("_", "-") not in names and PROVIDED_BY.get(name) not in names
    )


def test_hub_imports_neither_runner_nor_guest() -> None:
    forbidden = ("agent_runner", "agent_guest", "agent_doubles", "agent_platform", "agent_gitmirror", "agent_cli")
    assert violations("agent_hub", forbidden, HUB_LEGACY) == []


@pytest.mark.parametrize("package", ["agent_runner", "agent_platform"])
def test_runner_and_tool_import_nothing_of_the_hub(package: str) -> None:
    assert violations(package, ("agent_hub", "agent_core", "agent_gitmirror"), RUNNER_LEGACY) == []


def test_the_git_mirror_imports_only_itself_the_standard_library_and_cryptography() -> None:
    """The service runs in a VM of its own (ADR-4717): no part of the platform and no further library belongs there."""
    paths = list(files_of("agent_gitmirror"))
    assert paths
    for path in paths:
        names = imports_of(path)
        assert third_party(names) <= {"cryptography"}, path
        assert {name.split(".")[0] for name in first_party(names)} <= {"agent_gitmirror"}, path


@pytest.mark.parametrize("package", ["agent_guest", "agent_doubles"])
def test_guest_and_doubles_use_the_standard_library_only(package: str) -> None:
    """The stated exception (key-model.md KM-37, ADR-538 section 3): the boot key module of the guest imports pyca
    `cryptography`, the wheel the golden pins for the control process, and nothing else does."""
    for path in files_of(package):
        names = imports_of(path)
        assert third_party(names) == GUEST_THIRD_PARTY.get(module_name(path), set()), path
        assert {name.split(".")[0] for name in first_party(names)} <= {package}, path
    assert {name.split(".")[0] for name in GUEST_THIRD_PARTY} == {"agent_guest"}


def test_the_guests_cryptography_is_imported_only_when_a_boot_key_is_made() -> None:
    """Every other process that loads the guest package (the API process, the agent tool in `/opt/agent-orch`, the
    sandbox helpers) must stay without the library: the exception's module imports it inside its functions only, and
    only the control process imports that module."""
    path = SRC / "agent_guest" / "bootkey.py"
    tree = ast.parse(path.read_text("utf-8"))
    top = {
        alias.name if isinstance(node, ast.Import) else (node.module or "")
        for node in tree.body
        if isinstance(node, ast.Import | ast.ImportFrom)
        for alias in node.names
    }
    assert third_party(top) == set()

    def importers_of(*names: str) -> set[str]:
        return {module_name(file) for file in files_of("agent_guest") if set(names) & imports_of(file)}

    # the control process makes the key (`control`); the session grant of the central model relay is opened with it in
    # the control process as well (ADR-538 section 3a): `relay_grant` names the key's type and calls its method, and
    # only the control route that provisions a session imports `relay_grant` - a module of `control_routes`, which
    # only the control process discovers (`registry.control_routes`) and no other module imports
    # the guest's part of a handed-over operation (ADR-538 section 4b) seals to the named executor and opens with the
    # boot key in the control process too: `handover` calls the key's method and the module's primitives, and only the
    # control route of the hand-over imports `handover` - a module of `control_routes` as well
    # the session VM's own link to the hub (ML-06 second part) makes its Ed25519 key in the control process too:
    # `hublink` calls `bootkey.ed25519_key`, and only the control route of the link imports `hublink`
    assert importers_of("agent_guest.bootkey", "agent_guest.bootkey.create") == {
        "agent_guest.control",
        "agent_guest.relay_grant",
        "agent_guest.handover",
        "agent_guest.hublink",
    }
    assert importers_of("agent_guest.hublink") == {"agent_guest.control_routes.hub_link"}
    assert importers_of("agent_guest.control_routes.hub_link") == set()
    assert importers_of("agent_guest.relay_grant", "agent_guest.relay_grant.open_grant") == {
        "agent_guest.control_routes.credential"
    }
    assert importers_of("agent_guest.handover") == {"agent_guest.control_routes.handover"}
    assert importers_of("agent_guest.control_routes.credential") == set()
    assert importers_of("agent_guest.control_routes.handover") == set()


@pytest.mark.parametrize("module", ["agent_platform.inbox", "agent_platform.orgskills"])
def test_the_agent_tool_imports_inbox_first_without_a_cycle(module: str) -> None:
    """A fresh interpreter whose first import is `inbox` (or `orgskills`, which imports it first) loads without an
    ImportError: `subsummary` once took `now_ms` from `inbox` and closed the cycle `inbox` -> `optimize` -> `tasks` ->
    `urgencyhold` -> `subsummary` -> `inbox`, which the test process hid because another module imported `tasks`
    first."""
    done = subprocess.run(
        [sys.executable, "-c", f"import {module}"], capture_output=True, text=True, check=False, cwd=REPO_ROOT
    )
    assert done.returncode == 0, done.stderr


HUB_START = (
    "import agent_hub.cli\n"  # `python -m agent_hub`, the command of the hub image
    "from agent_hub.app import collect_routes, discovered_routers\n"  # what `create_app` loads first
    "assert collect_routes(discovered_routers())\n"
)


@pytest.mark.parametrize(
    "first",
    [
        pytest.param(HUB_START, id="the start of the hub"),
        pytest.param("import agent_hub.agents.store", id="agents.store"),
        pytest.param("import agent_hub.agents.proof", id="agents.proof"),
    ],
)
def test_the_hub_starts_without_an_import_cycle(first: str) -> None:
    """A fresh interpreter loads the hub as its start does: the entry point, then every route module. `agents.store`
    once took `void` from `agents.proof` and closed the cycle `agents.store` -> `agents.proof` -> `agents.notify` ->
    `notifications.rules` -> `agents.store`, so no hub could start (ADR-4880). A test process hides such a cycle when
    another test imported one of these modules first, so each case has a process of its own."""
    done = subprocess.run([sys.executable, "-c", first], capture_output=True, text=True, check=False, cwd=REPO_ROOT)
    assert done.returncode == 0, done.stderr


def test_hub_image_needs_only_its_packages_and_the_hub_extra() -> None:
    reached, outside = closure(files_of("agent_hub"))
    assert {module_name(path).split(".")[0] for path in reached} <= set(HUB_IMAGE_PACKAGES)
    extras = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text("utf-8"))["project"]["optional-dependencies"]
    native = outside & set(NATIVE)
    outside -= native
    assert uncovered(outside, extras["hub"]) == []
    # a native module comes from its directory in this repository, never from the extra (an index could serve a
    # foreign package of that name)
    assert native == set(NATIVE)
    for name, directory in NATIVE.items():
        project = tomllib.loads((REPO_ROOT / directory / "pyproject.toml").read_text("utf-8"))
        assert project["tool"]["maturin"]["module-name"] == name
        assert project["project"]["name"] not in requirement_names(extras["hub"])
    # the extra names nothing the hub does not reach (except the server runtime the image starts and the WebSocket
    # library of the device channel's server side)
    reached_names = {DISTRIBUTION_OF.get(name, name) for name in outside} | {"uvicorn", "websockets"}
    assert requirement_names(extras["hub"]) <= {name.lower() for name in reached_names}


# The checker itself, on a small tree.


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    files = {
        "agent_hub/__init__.py": "",
        "agent_hub/a.py": "import json\nfrom . import b\nfrom .b import x\nimport fastapi.routing\n",
        "agent_hub/b.py": "def f():\n    from agent_core.signing import y\n    import yaml\n",
        "agent_hub/sub/__init__.py": "from .. import a\nfrom ..b import x\n",
        "agent_core/__init__.py": "import starlette\n",
        "agent_core/signing.py": "import agent_core.teams\n",
        "agent_core/teams.py": "import psycopg_pool\n",
        "agent_core/app.py": "",
        "agent_runner/__init__.py": "import agent_hub\nfrom agent_cli import pg\nfrom agent_cli.main import run\n",
    }
    for rel, text in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text(text, "utf-8")
    return tmp_path


def test_imports_are_resolved(tree: Path) -> None:
    assert imports_of(tree / "agent_hub" / "a.py", tree) == {
        "json",
        "agent_hub",
        "agent_hub.b",
        "agent_hub.b.x",
        "fastapi.routing",
    }
    assert imports_of(tree / "agent_hub" / "sub" / "__init__.py", tree) == {
        "agent_hub",
        "agent_hub.a",
        "agent_hub.b",
        "agent_hub.b.x",
    }
    assert module_name(tree / "agent_hub" / "sub" / "__init__.py", tree) == "agent_hub.sub"


def test_closure_follows_first_party_imports(tree: Path) -> None:
    reached, outside = closure([tree / "agent_hub" / "a.py"], tree)
    assert sorted(module_name(path, tree) for path in reached) == [
        "agent_core",
        "agent_core.signing",
        "agent_core.teams",
        "agent_hub",
        "agent_hub.a",
        "agent_hub.b",
    ]
    assert outside == {"fastapi", "yaml", "starlette", "psycopg_pool"}
    assert uncovered(outside, ["fastapi>=1", "PyYAML", "psycopg-pool"]) == []
    assert uncovered(outside, ["PyYAML"]) == ["fastapi", "psycopg_pool", "starlette"]
    assert resolve("agent_hub.b.x", tree) is None


def test_violations_name_the_file_and_import(tree: Path) -> None:
    assert violations("agent_hub", ("agent_runner",), frozenset({"agent_core.signing"}), tree) == []
    assert violations("agent_hub", ("agent_runner",), frozenset(), tree) == [
        "agent_hub/b.py: agent_core.signing",
        "agent_hub/b.py: agent_core.signing.y",
    ]
    assert violations("agent_runner", ("agent_hub",), frozenset({"agent_cli.pg"}), tree) == [
        "agent_runner/__init__.py: agent_cli.main",
        "agent_runner/__init__.py: agent_cli.main.run",
        "agent_runner/__init__.py: agent_hub",
    ]


def test_allowed_and_requirement_names() -> None:
    modules = frozenset({"agent_core.passkey.errors"})
    assert allowed("agent_core", modules)
    assert allowed("agent_core.passkey", modules)
    assert allowed("agent_core.passkey.errors.PasskeyError", modules)
    assert not allowed("agent_core.passkey.storage", modules)
    assert requirement_names(["uvicorn[standard]>=0.32", "PyYAML>=6", "psycopg_pool", "!"]) == {
        "uvicorn",
        "pyyaml",
        "psycopg-pool",
        "!",
    }
