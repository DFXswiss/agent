"""The fast consistency tests run in the light check `platform-pr-check` (CONTRIBUTING.md "Heavy test suites").

A test that reads repository files only and needs no service, database, browser, Docker or network ran only in the heavy
suites, which start by hand: pull requests that broke one were merged into develop (14 December 2026). The job `check`
of `platform-pr-check.yml`, the required check of every pull request, now runs every test of
`tests/platform/light-consistency.json` through `scripts/light_consistency.py`. These tests keep the list, the script
and the job in step: every listed test exists, the tests that broke develop stay listed, the job runs both suites after
its fail-closed first step, and the script runs exactly the listed tests.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "light_consistency.py"
WORKFLOW = ROOT / ".github" / "workflows" / "platform-pr-check.yml"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("light_consistency", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["light_consistency"] = module
    spec.loader.exec_module(module)
    return module


TOOL = _script()

INCIDENT = {
    "platform": (
        "tests/platform/test_without_person.py",
        "tests/platform/test_fixed_limits.py",
        "tests/platform/test_konzept.py",
        "tests/platform/test_hygiene.py",
        "tests/platform/tool/test_modes.py",
        "tests/platform/test_agent_parity.py::test_every_route_of_the_client_is_in_the_table",
        "tests/platform/test_key_model.py",
        "tests/platform/test_skeleton.py",
    ),
    "web": (
        "tests/scripts/list-markup.test.ts",
        "tests/core/monitoring/audit.test.ts",
        "tests/core/work/kinds.test.ts",
        "tests/core/config.test.ts",
    ),
}
"""The consistency tests that pull requests broke on develop while they ran only in the heavy suites (14 December 2026):
each stays in the light check."""

RUN = {suite: f"python3 -I scripts/light_consistency.py {suite}" for suite in TOOL.SUITES}
"""The step of the job `check` that runs the consistency tests of each suite."""
NODE_PROJECT = re.compile(r"tests/(?:core|build|scripts)/[\w./-]+\.test\.ts")
"""The files of the Vitest project `node` (web/vitest.config.ts: `tests/{core,build,scripts}/**/*.test.ts`)."""


def check_job() -> dict[str, Any]:
    job: dict[str, Any] = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["check"]
    return job


def step_index(steps: list[dict[str, Any]], **match: str) -> int:
    found = [index for index, step in enumerate(steps) if all(step.get(key) == value for key, value in match.items())]
    assert len(found) == 1, (match, found)
    return found[0]


def test_every_listed_test_exists() -> None:
    for suite, tests in TOOL.listed().items():
        assert TOOL.missing(suite, tests) == [], suite
        for test in tests:
            if "::" in test:
                path, name = test.split("::", 1)
                assert re.search(rf"^def {re.escape(name)}\(", (ROOT / path).read_text("utf-8"), re.M), test


def test_the_list_is_sorted_and_without_duplicates() -> None:
    for suite, tests in TOOL.listed().items():
        assert tests == sorted(set(tests)), suite


def test_the_tests_that_broke_develop_stay_listed() -> None:
    listed = TOOL.listed()
    for suite, tests in INCIDENT.items():
        assert set(tests) - set(listed[suite]) == set(), suite


def test_this_test_is_listed_itself() -> None:
    assert "tests/platform/test_light_consistency.py" in TOOL.listed()["platform"]


def test_the_platform_tests_are_platform_tests_and_the_web_tests_node_tests() -> None:
    listed = TOOL.listed()
    assert all(TOOL.file_of(test).startswith("tests/platform/") for test in listed["platform"])
    assert all(NODE_PROJECT.fullmatch(test) for test in listed["web"]), listed["web"]


def test_the_light_job_runs_every_listed_test() -> None:
    """Both suites run in the required job `check`, after its fail-closed first step and without a condition of their
    own; the platform tests run before `npm ci`, whose node_modules the hygiene scan would walk."""
    steps = check_job()["steps"]
    platform = step_index(steps, run=RUN["platform"])
    web = step_index(steps, run=RUN["web"])
    python = step_index(steps, uses="actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0")
    install = step_index(steps, run='python3 -m pip install -q -e ".[platform,platform-test]"')
    node = step_index(steps, uses="actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce")
    npm = step_index(steps, run="npm ci --prefix web")
    assert 0 < python < install < platform < node < npm < web
    for index in (python, install, platform, node, npm, web):
        assert set(steps[index]) <= {"name", "run", "uses", "with"}, steps[index]
    assert steps[node]["with"]["node-version-file"] == "web/.nvmrc"


def test_the_light_job_stays_light() -> None:
    """The job keeps the limit of a light check (CONTRIBUTING.md: under about five minutes on the runner, borderline is
    heavy): its limit stays under ten minutes, and it calls no other script of the repository."""
    job = check_job()
    assert job["timeout-minutes"] <= 8
    scripts = {found for step in job["steps"] for found in re.findall(r"scripts/[\w./-]+", str(step.get("run") or ""))}
    assert scripts == {"scripts/check_markdown.py", "scripts/light_consistency.py"}


def test_the_script_runs_exactly_the_listed_tests() -> None:
    listed = TOOL.listed()
    platform = TOOL.command("platform", listed["platform"])
    assert platform[1:3] == ["-m", "pytest"]
    assert platform[platform.index("-c") + 1] == "tests/platform/pytest.ini"
    assert platform[-len(listed["platform"]) :] == listed["platform"]
    web = TOOL.command("web", listed["web"])
    assert web[: web.index("--project") + 2] == ["npx", "--no-install", "vitest", "run", "--project", "node"]
    assert web[-len(listed["web"]) :] == listed["web"]
    assert TOOL.base("platform") == ROOT
    assert TOOL.base("web") == ROOT / "web"


def test_main_refuses_a_missing_test_and_a_wrong_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert TOOL.main([]) == 2
    assert TOOL.main(["legacy"]) == 2
    data = json.loads(TOOL.LIST.read_text("utf-8"))
    data["web"] = [*data["web"], "tests/core/gone.test.ts"]
    changed = tmp_path / "light-consistency.json"
    changed.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(TOOL, "LIST", changed)
    monkeypatch.setattr(TOOL, "ROOT", tmp_path)
    assert TOOL.main(["web"]) == 2
    assert "web: tests/core/gone.test.ts does not exist" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda data: data.update({"schema": "other/v1"}), "schema"),
        (lambda data: data.update({"web": []}), "web is no non-empty list"),
        (lambda data: data.pop("platform"), "platform is no non-empty list"),
        (lambda data: data.update({"platform": [""]}), "platform is no non-empty list"),
    ],
)
def test_a_malformed_list_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: Any, message: str
) -> None:
    data = json.loads(TOOL.LIST.read_text("utf-8"))
    change(data)
    changed = tmp_path / "light-consistency.json"
    changed.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(TOOL, "LIST", changed)
    monkeypatch.setattr(TOOL, "ROOT", tmp_path)
    with pytest.raises(ValueError, match=message):
        TOOL.listed()
