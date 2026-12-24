"""`scripts/agent_ci_check.py` and `.agent/ci.json` (ADR-817): the platform CI runs this repository's suites as their
GitHub workflows do.

Every step runs through a recording double of `Steps` (no package is installed, no server started, nothing fetched);
the scope rules are compared with the committed workflows, so the platform CI and GitHub skip the same suites for the
same change, and `.agent/ci.json` is parsed by the controller's own `definition.parse`.
"""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import subprocess
import sys
import textwrap
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

from agent_runner.ci.definition import parse

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("agent_ci_check_under_test", ROOT / "scripts" / "agent_ci_check.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ci = load()

SHA = "a" * 40
BASE = "c" * 40
ENV = {
    "AGENT_CI_REPOSITORY": "DFXswiss/agent",
    "AGENT_CI_PULL_REQUEST": "817",
    "AGENT_CI_HEAD_SHA": SHA,
    "AGENT_CI_BASE_REF": "develop",
}


class Recorder:
    """The commands of one check: `run` answers 0 unless `fail` names its step; `read` answers git and the plan."""

    def __init__(self, files: Sequence[str] = ("src/agent_runner/x.py",), plan: str = "") -> None:
        self.files = files
        self.plan = plan
        self.ran: list[tuple[list[str], dict[str, str]]] = []
        self.read_calls: list[list[str]] = []
        self.fail: dict[str, int] = {}
        self.lines: list[str] = []
        self.steps = ci.Steps(run=self.run, read=self.read, log=self.lines.append)

    def run(self, argv: Sequence[str], env: Mapping[str, str]) -> int:
        self.ran.append((list(argv), dict(env)))
        what = self.steps.done[-1]
        return self.fail.get(what, 0)

    def read(self, argv: Sequence[str], env: Mapping[str, str]) -> tuple[int, str]:
        self.read_calls.append(list(argv))
        if argv[:2] == ["git", "merge-base"]:
            return 0, f"{BASE}\n"
        if argv[:2] == ["git", "diff"]:
            return 0, "".join(f"M\t{path}\n" for path in self.files)
        if argv[1:3] == ["scripts/ci_plan.py", "platform"]:
            assert env == {"EVENT": "pull_request", "BASE_REF": "develop"}
            return 0, self.plan
        if argv == [f"{ci.IMAGE_RUST}/bin/rustc", "--version"]:
            return self.rustc
        if argv == [f"{ci.IMAGE_RUST}/bin/cargo", "--version"]:
            return self.cargo
        if argv == [f"{ci.IMAGE_PG}/16/bin/postgres", "--version"]:
            return self.postgres
        raise AssertionError(argv)

    rustc: tuple[int, str] = (0, "rustc 1.100.1 (20ddd0171 2026-11-25)\n")
    cargo: tuple[int, str] = (0, "cargo 1.100.1 (840b83a10 2026-11-20)\n")
    postgres: tuple[int, str] = (0, "postgres (PostgreSQL) 16.11 (Ubuntu 16.11-0ubuntu0.24.04.1)\n")

    @property
    def done(self) -> list[str]:
        return list(self.steps.done)


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A workspace as the CI VM has it: GitHub's archive, no `.git`."""
    (tmp_path / "web").mkdir()
    (tmp_path / "web/.nvmrc").write_text("24\n", encoding="utf-8")
    (tmp_path / "tests/platform/guest_linux").mkdir(parents=True)
    (tmp_path / "tests/platform/guest_linux/test_landlock.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(ci, "ROOT", tmp_path)
    monkeypatch.setattr(ci, "pg_bin", lambda root=None: "/usr/lib/postgresql/16/bin")
    monkeypatch.setattr(ci.os, "cpu_count", lambda: 16)
    # The VM these tests run in may be a work image with the CI toolchains; the suites below describe a VM without
    # them unless a test says otherwise (test_the_work_images_toolchains_are_reused).
    monkeypatch.setattr(ci, "image_owned", lambda path: False)
    return tmp_path


# --- the definition -------------------------------------------------------------------------------------------------


def test_the_definition_runs_every_suite_once_through_the_script() -> None:
    checks = parse((ROOT / ".agent/ci.json").read_bytes())
    assert [check.name for check in checks] == list(ci.SUITES)
    for check in checks:
        assert check.command == f"python3 -I scripts/agent_ci_check.py {check.name}"
        assert check.cwd == "."
    sizes = {check.name: (check.size, check.cpus, check.timeout_seconds) for check in checks}
    # ADR-1085: the checks name their cores, no former size name, and each a size every device class offers
    # (E-78: runner devices are interchangeable); the platform suite takes 8, the largest size both classes offer:
    # its 1,100 test files and the coverage gate in one VM
    assert sizes == {
        "platform": (None, 8, 3600),
        "legacy": (None, 8, 2400),
        "static": (None, 4, 1800),
        "web": (None, 8, 1800),
    }


# --- the scope: the same rules as the workflows ---------------------------------------------------------------------


def workflow(name: str) -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load((ROOT / ".github/workflows" / name).read_text(encoding="utf-8"))
    return data


def gate_prefixes(name: str) -> tuple[str, ...] | None:
    """The path prefixes for which the gate `ci-after-review-1.yml` dispatches the light workflow `name` (its `LIGHT`
    table, the paths that workflow's pull_request trigger had until ADR-902)."""
    steps = [step for job in workflow("ci-after-review-1.yml")["jobs"].values() for step in job.get("steps", [])]
    scripts = [step["run"] for step in steps if "\nLIGHT = {" in "\n" + str(step.get("run", ""))]
    assert len(scripts) == 1
    tree = ast.parse(textwrap.dedent(scripts[0]))
    tables = [
        node.value
        for node in tree.body
        if isinstance(node, ast.Assign) and [ast.unparse(target) for target in node.targets] == ["LIGHT"]
    ]
    assert len(tables) == 1
    light: dict[str, tuple[str, ...] | None] = ast.literal_eval(tables[0])
    return light[name]


def test_the_path_filters_are_those_of_the_workflows() -> None:
    # platform-static.yml runs on pull requests only after Review 1 (ADR-902), and the gate dispatches it for every
    # change since its job `static` is a required check of the develop merge gate (ADR-1921); the platform check
    # `static` of .agent/ci.json keeps the paths the gate's table had until then
    assert gate_prefixes("platform-static.yml") is None
    assert gate_prefixes("platform-pr-check.yml") is None
    assert ci.STATIC_PATHS == (
        "src/**",
        "scripts/**",
        "deploy/monitoring/**",
        "tests/platform/**",
        "native/**",
        "pyproject.toml",
        "Makefile",
        ".agent/migrations.json",
        ".github/workflows/platform-static.yml",
    )
    # no trigger of platform-static.yml has a paths filter (no pull_request trigger at all since ADR-957)
    assert all("paths" not in (spec or {}) for spec in workflow("platform-static.yml")[True].values())
    # platform-web.yml runs only by hand since ADR-889, or called by the release suites on staging (ADR-1065 section 9);
    # the check `web` keeps the paths it had on pull requests
    on = workflow("platform-web.yml")[True]
    assert set(on) == {"workflow_dispatch", "workflow_call"}
    assert on["workflow_dispatch"] is None
    assert ci.WEB_PATHS == (
        "web/**",
        "contracts/**",
        "tests/vectors/**",
        "src/agent_platform/guide.md",
        ".github/workflows/platform-web.yml",
    )


def test_the_legacy_rule_names_the_platform_areas() -> None:
    """The rule the job `scope` of test.yml applied until that suite became manual-only (ADR-863): the files the legacy
    run loads always count, the platform areas of ADR-001 never, every other file does."""
    assert ci.LEGACY_ALWAYS == (
        "scripts/pytest_shard.py",
        "tests/platform/conftest.py",
        "tests/platform/threadcheck.py",
        "src/agent_runner/__init__.py",
        "src/agent_runner/bulkio.py",
    )
    assert "src/agent_hub/*" in ci.LEGACY_NEVER
    assert "tests/platform/*" in ci.LEGACY_NEVER
    assert "*" not in ci.LEGACY_NEVER


@pytest.mark.parametrize(
    ("files", "legacy"),
    [
        ([], True),
        (["docs/platform/adr/817-x.md"], False),
        (["src/agent_runner/ci/area.py", "tests/platform/runner/ci/test_area.py"], False),
        (["src/agent_runner/bulkio.py"], True),
        (["scripts/pytest_shard.py"], True),
        (["src/agent_cli/a38_guard.py"], True),
        (["README.md"], True),
        ([".github/workflows/test.yml"], True),
    ],
)
def test_legacy_needed(files: list[str], legacy: bool) -> None:
    assert ci.legacy_needed(files) is legacy


@pytest.mark.parametrize(
    ("path", "static", "web"),
    [
        ("src/agent_platform/guide.md", True, True),
        ("web/src/app.ts", False, True),
        ("webx/a", False, False),
        ("Makefile", True, False),
        ("sub/Makefile", False, False),
        ("docs/platform/x.md", False, False),
        (".github/workflows/platform-web.yml", False, True),
    ],
)
def test_matches_reads_paths_as_github_does(path: str, static: bool, web: bool) -> None:
    assert ci.matches(path, ci.STATIC_PATHS) is static
    assert ci.matches(path, ci.WEB_PATHS) is web


def test_a_suite_with_nothing_to_check_passes_at_once(root: Path) -> None:
    recorder = Recorder(files=["docs/platform/x.txt"])
    assert ci.main(["static"], ENV, recorder.steps) == 0
    assert recorder.lines[-1] == "agent-ci: static: no file platform-static.yml checks changed"
    # a change of Markdown files alone runs `static`: `make platform-lint` checks their layout (ADR-1040)
    assert ci.needed("static", ["docs/platform/adr/817-x.md"]) is None
    assert ci.needed("static", ["README.md"]) is None
    assert ci.needed("web", ["docs/x.md"]) == "no file platform-web.yml checks changed"
    assert ci.needed("legacy", ["docs/platform/x.md"]).startswith("only platform areas changed")
    assert ci.needed("platform", ["docs/x.md"]) is None  # the plan decides
    assert ci.needed("static", []) is None  # an unreadable change runs everything
    # nothing was installed for it, only the history and the scope were read
    assert recorder.done == [
        "git trusts the workspace",
        "git init",
        "git remote",
        f"git fetch {SHA[:12]} and develop",
        "git reset (index only)",
        "merge develop into the head, as GitHub tests it",
    ]


# --- the history ----------------------------------------------------------------------------------------------------


def test_the_history_of_the_head_and_its_base_is_fetched_from_the_public_repository(root: Path) -> None:
    recorder = Recorder()
    head = ci.head_of(ENV)
    ci.history(recorder.steps, head)
    assert [argv for argv, _env in recorder.ran] == [
        ["git", "config", "--global", "--add", "safe.directory", str(root)],
        ["git", "init", "-q"],
        ["git", "remote", "add", "origin", "https://github.com/DFXswiss/agent.git"],
        ["git", "fetch", "-q", "--filter=blob:none", "origin", SHA, "+refs/heads/develop:refs/remotes/origin/develop"],
        ["git", "reset", "-q", SHA],
        # what GitHub tests: the merge of the head into its base (refs/pull/<n>/merge)
        [
            "git",
            "-c",
            "user.name=agent-ci",
            "-c",
            "user.email=agent-ci@localhost",
            "merge",
            "-q",
            "--no-ff",
            "--no-edit",
            "origin/develop",
        ],
    ]
    assert ci.scope(recorder.steps, head) == ["src/agent_runner/x.py"]
    assert recorder.read_calls == [
        ["git", "merge-base", "origin/develop", SHA],
        ["git", "diff", "--name-status", "--no-renames", BASE, SHA],
    ]
    # a checkout that is one already (a run outside the CI VM) is only trusted
    (root / ".git").mkdir()
    again = Recorder()
    ci.history(again.steps, head)
    assert again.done == ["git trusts the workspace"]


def test_a_git_directory_that_cannot_be_read_ends_the_check(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """CONTRIBUTING.md "Python versions": only a missing `.git` means "no checkout"; any other error ends the check
    instead of a `git init` over it."""
    real_stat = Path.stat

    def stat(path: Path, *args: Any, **kwargs: Any) -> Any:
        if path.name == ".git":
            raise PermissionError(13, "Permission denied")
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", stat)
    recorder = Recorder()
    assert ci.main(["static"], ENV, recorder.steps) == 1
    assert recorder.lines[-1] == f"agent-ci: {root / '.git'} cannot be read (Permission denied) ended with 1"
    assert "git init" not in recorder.done


@pytest.mark.parametrize(
    "changes",
    [
        {"AGENT_CI_REPOSITORY": ""},
        {"AGENT_CI_PULL_REQUEST": "x"},
        {"AGENT_CI_HEAD_SHA": "abc"},
        {"AGENT_CI_BASE_REF": ""},
    ],
)
def test_without_the_head_of_the_controller_the_check_fails(root: Path, changes: dict[str, str]) -> None:
    recorder = Recorder()
    assert ci.main(["platform"], {**ENV, **changes}, recorder.steps) == 2
    assert "named no head" in recorder.lines[-1]
    assert recorder.ran == []


# --- the suites -----------------------------------------------------------------------------------------------------


def _as_ci(argv: list[str]) -> bool:
    return argv[:4] == ["runuser", "-u", "ci", "--"]


def test_the_platform_suite_runs_like_platform_runner_yml(root: Path) -> None:
    recorder = Recorder(
        plan="targets=tests/platform/runner/ci tests/platform/test_x.py\nshards=2\n"
        "cover=*/src/agent_runner/ci/area.py\nguest_linux=true\n"
    )
    assert ci.main(["platform"], ENV, recorder.steps) == 0
    assert recorder.lines[-1] == "agent-ci: platform: platform suite passed"
    done = recorder.done
    for step in (
        "PostgreSQL",
        "Node.js 24",
        "Rust (rustup)",
        "OPAQUE binding",
        "Chromium (Playwright)",
        "PostgreSQL 5432",
        "password of postgres",
        "npm ci contracts",
        "platform tests (2 targets)",
        "Linux guest tests (root)",
        "coverage combine",
        "every changed module measured",
        "coverage gate",
    ):
        assert step in done, step
    commands = {what: argv for what, (argv, _env) in zip(done, recorder.ran, strict=True)}
    tests = commands["platform tests (2 targets)"]
    assert _as_ci(tests)  # initdb refuses root
    assert tests[-2:] == ["tests/platform/runner/ci", "tests/platform/test_x.py"]
    assert tests[tests.index("-n") + 1] == "16"
    assert "AGENT_HUB_TEST_POSTGRES=postgresql://postgres:postgres@127.0.0.1:5432/postgres" in tests
    assert not _as_ci(commands["Linux guest tests (root)"])  # Landlock, nftables: root, as in the guest workflow
    assert commands["coverage gate"][-1] == "--include=*/src/agent_runner/ci/area.py"
    measured_env = recorder.ran[done.index("every changed module measured")][0]
    assert "COVER=*/src/agent_runner/ci/area.py" in measured_env


def test_the_platform_suite_without_guest_tests_or_platform_modules(root: Path) -> None:
    recorder = Recorder(plan="targets=tests/platform\nshards=12\ncover=none\nguest_linux=false\n")
    assert ci.main(["platform"], ENV, recorder.steps) == 0
    assert "Linux guest tests (root)" not in recorder.done
    assert "coverage gate" not in recorder.done
    assert recorder.lines[-1] == "agent-ci: platform: platform suite passed; it changed no platform module"
    # the whole gate: no --include
    whole = Recorder(plan="targets=tests/platform\ncover=\n")
    assert ci.main(["platform"], ENV, whole.steps) == 0
    gate = whole.ran[whole.done.index("coverage gate")][0]
    assert gate[-1] == "--rcfile=.coveragerc-platform"
    # no guest test file at all: nothing to run as root
    for path in (root / "tests/platform/guest_linux").iterdir():
        path.unlink()
    bare = Recorder(plan="guest_linux=true\n")
    assert ci.main(["platform"], ENV, bare.steps) == 0
    assert "Linux guest tests (root)" not in bare.done
    assert "platform tests (1 targets)" in bare.done


def test_the_legacy_suite_runs_like_test_yml(root: Path) -> None:
    recorder = Recorder(files=["src/agent_cli/main.py"])
    assert ci.main(["legacy"], ENV, recorder.steps) == 0
    done = recorder.done
    assert "Node.js 24" not in done
    assert "Rust (rustup)" not in done
    assert done[-11:] == [
        "trust on 5432",
        "PostgreSQL 5432",
        "agent@5432",
        "cluster record",
        "trust on 5433",
        "PostgreSQL 5433",
        "agent@5433",
        "legacy suite",
        "coverage combine",
        "coverage report (fail_under)",
        "timing tests",
    ]
    assert done.index("ci may use docker") < done.index("legacy suite")  # A38_TEST_DOCKER
    # the workspace belongs to ci after every install that wrote into it as root
    assert done.index("the workspace belongs to ci") > done.index("pip install .[test]")
    pip = recorder.ran[done.index("pip install .[test]")][0]
    assert pip[-3:] == ["-e", ".[test]", "pytest-xdist>=3.8"]
    suite = recorder.ran[done.index("legacy suite")][0]
    assert _as_ci(suite)
    assert suite[-8:] == ["coverage", "run", "-m", "pytest", "-n", "16", "-m", "not timing"]
    assert "AGENT_CORE_TEST_POSTGRES=host=127.0.0.1 port=5433 user=agent dbname=postgres" in suite


def test_the_static_and_web_suites(root: Path) -> None:
    static = Recorder(files=["src/agent_runner/x.py"])
    assert ci.main(["static"], ENV, static.steps) == 0
    assert static.done[-1] == "platform-lint/types"
    assert "PostgreSQL" not in static.done
    web = Recorder(files=["web/src/app.ts"])
    assert ci.main(["web"], ENV, web.steps) == 0
    assert web.done[-6:] == [
        "npm ci",
        "npm run build:check",
        "npm run lint",
        "npm run typecheck",
        "npm run test:coverage",
        "npm run build",
    ]
    assert "virtual environment" not in web.done  # the web client needs no Python
    assert all(_as_ci(argv) for argv, _env in web.ran[-6:])


def test_the_first_step_that_fails_ends_the_check_with_its_code(root: Path) -> None:
    recorder = Recorder()
    recorder.fail["platform-lint/types"] = 2
    assert ci.main(["static"], ENV, recorder.steps) == 2
    assert recorder.lines[-1] == "agent-ci: platform-lint/types ended with 2"
    reading = Recorder()
    reading.steps.read = lambda _argv, _env: (128, "")
    assert ci.main(["static"], ENV, reading.steps) == 128
    assert reading.lines[-1] == "agent-ci: git merge-base origin/develop ended with 128"


@pytest.mark.parametrize(("argv", "message"), [([], "usage"), (["a", "b"], "usage"), (["unit"], "unknown suite")])
def test_a_wrong_command_line_ends_with_2(root: Path, argv: list[str], message: str) -> None:
    recorder = Recorder()
    assert ci.main(argv, ENV, recorder.steps) == 2
    assert message in recorder.lines[-1]


# --- the pieces -----------------------------------------------------------------------------------------------------


def test_the_newest_postgresql_is_found(tmp_path: Path) -> None:
    assert ci.pg_bin(tmp_path) == str(tmp_path / "16" / "bin")
    for name in ("14", "16", "x"):
        (tmp_path / name / "bin").mkdir(parents=True)
    assert ci.pg_bin(tmp_path) == str(tmp_path / "16" / "bin")


def test_a_command_as_the_account_ci_keeps_no_environment_of_root(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ci, "pg_bin", lambda root=None: "/pg/bin")
    assert ci.pg_version() == "pg"
    argv = ci.as_user(["pytest"], {"A": "1"})
    assert argv[:6] == [
        "runuser",
        "-u",
        "ci",
        "--",
        "env",
        f"PATH={ci.VENV}/bin:{ci.NODE_DIR}/bin:{ci.CARGO_HOME}/bin:/pg/bin:/usr/local/bin:/usr/bin:/bin",
    ]
    assert argv[6:] == ["HOME=/home/ci", "A=1", "pytest"]


def test_the_real_steps_run_commands_in_the_workspace() -> None:
    steps = ci.Steps(log=lambda _line: None)
    steps(["true"], what="true")
    with pytest.raises(ci.CheckFailed, match="false ended with 1"):
        steps(["false"], what="false")
    assert steps.output([sys.executable, "-c", "print('x')"]) == "x\n"
    with pytest.raises(ci.CheckFailed):
        steps.output([sys.executable, "-c", "raise SystemExit(3)"])


# --- the toolchains of the work image (images/README.md, "CI toolchains") -------------------------------------------


def image(root: Path, monkeypatch: pytest.MonkeyPatch, rust: str | None = "1.100.1") -> None:
    """A work image with the toolchains, and the head's pins."""
    monkeypatch.setattr(ci, "image_owned", lambda path: True)
    (root / "images").mkdir(exist_ok=True)
    pins = {} if rust is None else {"rust": rust}
    (root / "images/versions.json").write_text(json.dumps(pins), encoding="utf-8")


def test_the_work_images_toolchains_are_reused(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    image(root, monkeypatch)
    recorder = Recorder(plan="targets=tests/platform\n")
    assert ci.main(["platform"], ENV, recorder.steps) == 0
    done = recorder.done
    commands = {what: (argv, env) for what, (argv, env) in zip(done, recorder.ran, strict=True)}
    # PostgreSQL: no apt-get; a fresh cluster of this job, then the server as before
    assert "apt-get update" not in done
    assert "PostgreSQL" not in done
    assert commands["PostgreSQL of the work image"][0] == ["bash", "-c", ci.PG_CLUSTER_SCRIPT, "pg", "16"]
    assert done.index("PostgreSQL of the work image") < done.index("PostgreSQL 5432")
    # Rust: the image's toolchain first on PATH, the job's own CARGO_HOME, no rustup
    assert "Rust (rustup)" not in done
    assert "agent-ci: Rust of the work image (/opt/rust/toolchain)" in recorder.lines
    opaque = commands["OPAQUE binding"][1]
    assert opaque["PATH"].startswith("/opt/rust/toolchain/bin:")
    assert opaque["CARGO_HOME"] == ci.CARGO_HOME
    # Python: the image's wheels first into this job's own virtual environment, the index as fallback
    pip = commands["pip install .[platform,platform-test,login] (image wheels first)"][0]
    assert pip[-2:] == ["pip", ".[platform,platform-test,login]"]
    assert f"--no-index --find-links {ci.IMAGE_WHEELS}" in pip[2]
    assert done.index("virtual environment") < done.index(
        "pip install .[platform,platform-test,login] (image wheels first)"
    )
    # Browser support stays
    assert "Chromium (Playwright)" in done


@pytest.mark.parametrize(
    ("rust", "rustc"),
    [
        ("1.101.0", (0, "rustc 1.100.1 (x)\n")),  # the head pins another Rust than the image carries
        ("1.100.1", (1, "")),  # a toolchain that does not run
        (None, (0, "rustc 1.100.1 (x)\n")),  # a head without the pin
    ],
)
def test_another_rust_falls_back_to_rustup(
    root: Path, monkeypatch: pytest.MonkeyPatch, rust: str | None, rustc: tuple[int, str]
) -> None:
    image(root, monkeypatch, rust)
    recorder = Recorder(plan="targets=tests/platform\n")
    recorder.rustc = rustc
    assert ci.main(["platform"], ENV, recorder.steps) == 0
    assert "Rust (rustup)" in recorder.done
    opaque = recorder.ran[recorder.done.index("OPAQUE binding")][1]
    assert not opaque["PATH"].startswith("/opt/rust")


@pytest.mark.parametrize("broken", ["missing", "fails", "other version"])
def test_a_toolchain_without_a_working_cargo_falls_back_to_rustup(
    root: Path, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    image(root, monkeypatch)
    recorder = Recorder(plan="targets=tests/platform\n")
    if broken == "missing":
        monkeypatch.setattr(ci, "image_owned", lambda path: path.name != "cargo")
    elif broken == "fails":
        recorder.cargo = (127, "")
    else:
        recorder.cargo = (0, "cargo 1.99.0 (x)\n")
    assert ci.main(["platform"], ENV, recorder.steps) == 0
    assert "Rust (rustup)" in recorder.done


@pytest.mark.parametrize("broken", ["pg_ctl", "postgres", "pg_createcluster", "pg_lsclusters", "fails", "15"])
def test_an_incomplete_or_other_postgresql_takes_apt(root: Path, monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    """A half-installed PostgreSQL (a removed binary, the cluster tools of postgresql-common missing), one whose
    server does not run, or another major installs from apt as before."""
    image(root, monkeypatch)
    recorder = Recorder(plan="targets=tests/platform\n")
    if broken == "fails":
        recorder.postgres = (1, "")
    elif broken == "15":
        recorder.postgres = (0, "postgres (PostgreSQL) 15.9\n")
    else:
        monkeypatch.setattr(ci, "image_owned", lambda path: path.name != broken)
    assert ci.main(["platform"], ENV, recorder.steps) == 0
    done = recorder.done
    assert "PostgreSQL of the work image" not in done
    assert [s for s in done if s in ("apt-get update", "PostgreSQL")] == ["apt-get update", "PostgreSQL"]
    # Review 1 of agent#1854: on this image apt creates no cluster (the package is configured already, creation is
    # off), so the job's own `main` comes from the cluster script before the server is restarted.
    cluster = recorder.ran[done.index("PostgreSQL cluster of this job")][0]
    assert cluster == ["bash", "-c", ci.PG_CLUSTER_SCRIPT, "pg", "16"]
    assert done.index("PostgreSQL") < done.index("PostgreSQL cluster of this job") < done.index("PostgreSQL 5432")


def test_the_legacy_suite_takes_the_images_postgresql_and_wheels(root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    image(root, monkeypatch)
    recorder = Recorder(files=["src/agent_cli/main.py"])
    assert ci.main(["legacy"], ENV, recorder.steps) == 0
    done = recorder.done
    assert "PostgreSQL of the work image" in done
    assert "apt-get update" not in done
    assert "pip install .[test] (image wheels first)" in done
    assert "Rust (rustup)" not in done  # the legacy suite builds no Rust
    assert done.index("PostgreSQL of the work image") < done.index("cluster record")


def test_only_what_root_owns_and_nobody_else_may_write_is_the_images(tmp_path: Path) -> None:
    real = ci.image_owned  # this test takes no `root` fixture, so the function is the module's own
    assert real(Path("/")) is True
    assert real(tmp_path / "missing") is False
    loop = tmp_path / "loop"
    loop.symlink_to(loop)
    assert real(loop) is False
    if os.getuid() != 0:
        assert real(tmp_path) is False  # the test account's directory
    writable = tmp_path / "w"
    writable.mkdir()
    writable.chmod(0o777)
    assert real(writable / ".") is False


@pytest.mark.parametrize(("clusters", "created"), [("16 main 5432 down postgres\n", False), ("", True)])
def test_the_cluster_script_creates_main_only_when_the_vm_has_none(
    tmp_path: Path, clusters: str, created: bool
) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "pg_lsclusters").write_text(f"#!/bin/sh\nprintf '{clusters}'\n", encoding="utf-8")
    (bin_dir / "pg_createcluster").write_text(f'#!/bin/sh\necho "$@" >"{tmp_path}/created"\n', encoding="utf-8")
    for path in bin_dir.iterdir():
        path.chmod(0o755)
    done = subprocess.run(
        ["bash", "-c", ci.PG_CLUSTER_SCRIPT, "pg", "16"],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    made = tmp_path / "created"
    assert made.exists() is created
    if created:
        assert made.read_text(encoding="utf-8").split() == ["16", "main", "--port", "5432"]


def test_the_platform_check_keeps_its_database_in_a_tmpfs(root: Path) -> None:
    """#2117: the check `platform` moves its cluster's data directory and WAL into a tmpfs before the server starts,
    as the workflows' service containers keep theirs, and prints how full it is after the platform tests."""
    recorder = Recorder(plan="targets=tests/platform\nguest_linux=true\n")
    assert ci.main(["platform"], ENV, recorder.steps) == 0
    done = recorder.done
    commands = {what: argv for what, (argv, _env) in zip(done, recorder.ran, strict=True)}
    assert commands["PostgreSQL data in a tmpfs"] == [
        "bash",
        "-c",
        ci.PG_TMPFS_SCRIPT,
        "pg-tmpfs",
        "16",
        ci.PG_TMPFS_SIZE,
        str(ci.PG_TMPFS_MIN_GIB),
    ]
    assert done.index("PostgreSQL cluster of this job") < done.index("PostgreSQL data in a tmpfs")
    assert done.index("PostgreSQL data in a tmpfs") + 1 == done.index("PostgreSQL 5432")
    assert commands["the test database's tmpfs"] == ["bash", "-c", ci.PG_DF_SCRIPT, "pg-df", "16"]
    assert done.index("platform tests (1 targets)") + 1 == done.index("the test database's tmpfs")
    assert done.index("the test database's tmpfs") < done.index("Linux guest tests (root)")
    assert (ci.PG_TMPFS_SIZE, ci.PG_TMPFS_MIN_GIB) == ("10G", 15)


def test_the_tmpfs_is_shown_after_failed_platform_tests_too(root: Path) -> None:
    """#2117: a full tmpfs makes PostgreSQL PANIC and stop, so the tests fail; the step that shows the tmpfs and the
    server's log still runs after them, and the check ends with the tests' code, not with the step's."""
    recorder = Recorder(plan="targets=tests/platform\nguest_linux=true\n")
    recorder.fail["platform tests (1 targets)"] = 1
    recorder.fail[ci.PG_DF_WHAT] = 3
    assert ci.main(["platform"], ENV, recorder.steps) == 1
    done = recorder.done
    assert done[-2:] == ["platform tests (1 targets)", ci.PG_DF_WHAT]
    assert recorder.ran[-1][0] == ["bash", "-c", ci.PG_DF_SCRIPT, "pg-df", "16"]
    assert recorder.lines[-2:] == [
        f"agent-ci: {ci.PG_DF_WHAT} ended with 3 (observability only)",
        "agent-ci: platform tests (1 targets) ended with 1",
    ]


def test_a_failed_tmpfs_step_after_passed_tests_ends_nothing(root: Path) -> None:
    recorder = Recorder(plan="targets=tests/platform\nguest_linux=true\n")
    recorder.fail[ci.PG_DF_WHAT] = 1
    assert ci.main(["platform"], ENV, recorder.steps) == 0
    assert f"agent-ci: {ci.PG_DF_WHAT} ended with 1 (observability only)" in recorder.lines
    assert recorder.done.index(ci.PG_DF_WHAT) < recorder.done.index("Linux guest tests (root)")


def test_the_legacy_check_keeps_its_clusters_as_before(root: Path) -> None:
    recorder = Recorder(files=["src/agent_cli/main.py"])
    assert ci.main(["legacy"], ENV, recorder.steps) == 0
    assert "PostgreSQL data in a tmpfs" not in recorder.done
    assert "the test database's tmpfs" not in recorder.done


def _pg_stubs(tmp_path: Path, clusters: str, mounted: bool, stop: int = 0) -> tuple[Path, Path]:
    """Doubles of the cluster and mount commands on PATH, each recording its arguments in `calls`; `install` and `id`
    stand in for the account `postgres`, which the test's machine need not have. The real `mv`, `cp`, `rm` and `awk`
    run."""
    bin_dir, calls = tmp_path / "bin", tmp_path / "calls"
    bin_dir.mkdir()
    record = f'echo "$(basename "$0") $*" >>"{calls}"'
    stubs = {
        "pg_lsclusters": f"printf '{clusters}'",
        "mountpoint": f"{record}\nexit {0 if mounted else 1}",
        "mount": record,
        "pg_ctlcluster": f'{record}\n[ "$3" = stop ] && exit {stop}\nexit 0',
        "install": f'{record}\nfor last in "$@"; do :; done\nmkdir -p "$last"',
        "id": "echo 4242",
        "df": record,
    }
    for name, body in stubs.items():
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    return bin_dir, calls


def _tmpfs_script(bin_dir: Path, least: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", ci.PG_TMPFS_SCRIPT, "pg-tmpfs", "16", "10G", str(least)],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )


def _calls(calls: Path) -> list[str]:
    return calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []


@pytest.mark.parametrize("stop", [0, 1])
def test_the_tmpfs_script_moves_the_cluster_into_a_tmpfs(tmp_path: Path, stop: int) -> None:
    """The cluster is stopped (a stop that fails, of a server that does not run, is no failure), its data directory
    moved aside, a tmpfs of the size mounted in its place, its files copied in, the old directory removed, the server
    started and `df` printed."""
    data = tmp_path / "16" / "main"
    (data / "pg_wal").mkdir(parents=True)
    (data / "PG_VERSION").write_text("16\n", encoding="utf-8")
    (data / "pg_wal" / "000000010000000000000001").write_text("wal", encoding="utf-8")
    bin_dir, calls = _pg_stubs(
        tmp_path, f"16 main 5432 down postgres {data} /var/log/x.log\n", mounted=False, stop=stop
    )
    done = _tmpfs_script(bin_dir, least=0)
    assert done.returncode == 0, done.stderr
    assert _calls(calls) == [
        f"mountpoint -q {data}",
        "pg_ctlcluster 16 main stop",
        f"install -d -o postgres -g postgres -m 0700 {data}",
        f"mount -t tmpfs -o size=10G,mode=0700,uid=4242,gid=4242 tmpfs {data}",
        "pg_ctlcluster 16 main start",
        f"df -h {data}",
    ]
    assert (data / "PG_VERSION").read_text(encoding="utf-8") == "16\n"
    assert (data / "pg_wal" / "000000010000000000000001").read_text(encoding="utf-8") == "wal"
    assert not (tmp_path / "16" / "main.disk").exists()


def test_the_tmpfs_script_keeps_the_cluster_on_disk_below_the_memory(tmp_path: Path) -> None:
    """A VM with less memory than the least asked keeps the cluster where it is, mounts nothing and says why."""
    data = tmp_path / "16" / "main"
    data.mkdir(parents=True)
    (data / "PG_VERSION").write_text("16\n", encoding="utf-8")
    bin_dir, calls = _pg_stubs(tmp_path, f"16 main 5432 down postgres {data} /var/log/x.log\n", mounted=False)
    done = _tmpfs_script(bin_dir, least=1_000_000)
    assert done.returncode == 0, done.stderr
    assert "below 1000000 GiB: the data directory and WAL stay on disk" in done.stdout
    assert f"({data})" in done.stdout
    assert _calls(calls) == []
    assert sorted(path.name for path in data.iterdir()) == ["PG_VERSION"]
    assert not (tmp_path / "16" / "main.disk").exists()


def test_the_tmpfs_script_fails_without_the_cluster(tmp_path: Path) -> None:
    bin_dir, calls = _pg_stubs(tmp_path, "", mounted=False)
    done = _tmpfs_script(bin_dir, least=0)
    assert done.returncode == 1
    assert "agent-ci: no cluster main of PostgreSQL 16" in done.stderr
    assert _calls(calls) == []


def test_the_tmpfs_script_only_prints_a_tmpfs_already_mounted(tmp_path: Path) -> None:
    data = tmp_path / "16" / "main"
    data.mkdir(parents=True)
    bin_dir, calls = _pg_stubs(tmp_path, f"16 main 5432 online postgres {data} /var/log/x.log\n", mounted=True)
    done = _tmpfs_script(bin_dir, least=0)
    assert done.returncode == 0, done.stderr
    assert _calls(calls) == [f"mountpoint -q {data}", f"df -h {data}"]


def test_the_df_script_prints_the_clusters_file_system(tmp_path: Path) -> None:
    data = tmp_path / "16" / "main"
    bin_dir, calls = _pg_stubs(
        tmp_path, f"15 main 5433 down postgres /x /y\n16 main 5432 online postgres {data} /z\n", False
    )
    done = subprocess.run(
        ["bash", "-c", ci.PG_DF_SCRIPT, "pg-df", "16"],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert _calls(calls) == [f"df -h {data}"]
    assert "agent-ci:" not in done.stdout


def test_the_df_script_prints_the_log_of_a_stopped_server(tmp_path: Path) -> None:
    """A server that stopped (a full tmpfs makes PostgreSQL PANIC and stop): `df` of the data directory and the end of
    the cluster's log, which names the cause."""
    data, log = tmp_path / "16" / "main", tmp_path / "postgresql-16-main.log"
    log.write_text(
        "".join(f"line {n}\n" for n in range(60))
        + 'PANIC:  could not write to file "pg_wal/xlogtemp.1": No space left on device\n',
        encoding="utf-8",
    )
    bin_dir, calls = _pg_stubs(tmp_path, f"16 main 5432 down postgres {data} {log}\n", False)
    done = subprocess.run(
        ["bash", "-c", ci.PG_DF_SCRIPT, "pg-df", "16"],
        env={"PATH": f"{bin_dir}:/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert _calls(calls) == [f"df -h {data}"]
    lines = done.stdout.splitlines()
    assert lines[0] == f"agent-ci: the cluster main of PostgreSQL 16 is down; the end of its log ({log}):"
    assert len(lines) == 51
    assert lines[1] == "line 11"
    assert lines[-1].endswith("No space left on device")


@pytest.mark.parametrize(("offline", "calls"), [(0, 1), (1, 2)])
def test_the_wheels_step_falls_back_to_the_index(
    root: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, offline: int, calls: int
) -> None:
    image(root, monkeypatch)
    recorder = Recorder(files=["src/agent_cli/main.py"])
    assert ci.main(["legacy"], ENV, recorder.steps) == 0
    argv = recorder.ran[recorder.done.index("pip install .[test] (image wheels first)")][0]
    log = tmp_path / "pip.log"
    fake = tmp_path / "pip"
    fake.write_text(
        f'#!/bin/sh\necho "$*" >>"{log}"\ncase "$*" in *--no-index*) exit {offline};; esac\nexit 0\n', encoding="utf-8"
    )
    fake.chmod(0o755)
    script = argv[2].replace(f"{ci.VENV}/bin/pip", str(fake))
    done = subprocess.run(["bash", "-c", script, *argv[3:]], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    assert len(lines) == calls
    assert "--no-index" in lines[0]
    assert lines[0].endswith("-e .[test] pytest-xdist>=3.8")
    if calls == 2:
        assert "--no-index" not in lines[1]
        assert "the index follows" in done.stdout
