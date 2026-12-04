"""`scripts/ci_plan.py`: the outputs of a CI workflow's `plan` job - a pull request tests what its change touches
(`affected_tests.plan`), every other event everything."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load() -> ModuleType:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    spec = importlib.util.spec_from_file_location("ci_plan", REPO_ROOT / "scripts" / "ci_plan.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PLAN = _load()
FULL: dict[str, Any] = {
    "targets": ["tests/platform"],
    "shards": 12,
    "cover": [],
    "guest_linux": True,
    "legacy": "all",
    "web": True,
}


def test_everything_runs_outside_a_pull_request(tmp_path: Path) -> None:
    assert PLAN.changed_paths({"EVENT": "push"}, tmp_path) is None
    assert PLAN.changed_paths({"EVENT": "pull_request"}, tmp_path) is None  # no target branch
    assert PLAN.changed_paths({"EVENT": "pull_request", "BASE_REF": "develop"}, tmp_path) is None  # no checkout
    assert PLAN.outputs("platform", FULL, True, tmp_path) == {
        "targets": "tests/platform",
        "shards": "12",
        "shard_list": json.dumps(list(range(1, 13))),
        "cover": "",
        "guest_linux": "true",
    }
    assert PLAN.outputs("legacy", FULL, True, tmp_path) == {"mode": "all", "targets": "", "shard_list": "[1, 2]"}
    assert PLAN.outputs("web", FULL, True, tmp_path) == {"run": "true"}


def test_a_pull_request_gets_its_selection(tmp_path: Path) -> None:
    (tmp_path / "src/agent_guest").mkdir(parents=True)
    (tmp_path / "src/agent_guest/attach.py").write_text("")
    plan = {
        "targets": ["tests/platform/guest", "tests/platform/test_x.py"],
        "shards": 2,
        "cover": ["src/agent_guest/attach.py", "src/agent_guest/gone.py"],
        "guest_linux": False,
        "legacy": ["tests/test_a.py", "tests/test_b.py"],
        "web": False,
    }
    assert PLAN.outputs("platform", plan, False, tmp_path) == {
        "targets": "tests/platform/guest tests/platform/test_x.py",
        "shards": "2",
        "shard_list": "[1, 2]",
        "cover": "*/src/agent_guest/attach.py",  # a deleted module has nothing to gate
        "guest_linux": "false",
    }
    assert PLAN.outputs("legacy", plan, False, tmp_path) == {
        "mode": "some",
        "targets": "tests/test_a.py tests/test_b.py",
        "shard_list": "[1]",
    }
    assert PLAN.outputs("web", plan, False, tmp_path) == {"run": "false"}
    nothing = {**plan, "cover": [], "legacy": []}
    assert PLAN.outputs("platform", nothing, False, tmp_path)["cover"] == "none"
    assert PLAN.outputs("legacy", nothing, False, tmp_path) == {"mode": "none", "targets": "", "shard_list": "[]"}
    with pytest.raises(ValueError, match="unknown suite"):
        PLAN.outputs("other", plan, False, tmp_path)


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def test_the_command_reads_the_change_against_the_target_branch(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    root = tmp_path
    (root / "tests/platform").mkdir(parents=True)
    (root / "tests/platform/test_top.py").write_text("")
    _git(root, "init", "-q", "-b", "develop")
    _git(root, "add", ".")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "a")
    _git(root, "update-ref", "refs/remotes/origin/develop", "HEAD")
    (root / "web").mkdir()
    (root / "web/x.ts").write_text("")
    _git(root, "add", ".")
    _git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q", "-m", "b")
    env = {"EVENT": "pull_request", "BASE_REF": "develop"}
    assert PLAN.changed_paths(env, root) == ["web/x.ts"]
    assert PLAN.main(["web"], env, root) == 0
    assert capsys.readouterr().out == "run=true\n"
    assert PLAN.main(["legacy"], env, root) == 0
    assert capsys.readouterr().out.splitlines() == ["mode=none", "targets=", "shard_list=[]"]
    assert PLAN.main(["platform"], {"EVENT": "push"}, root) == 0
    assert "targets=tests/platform\n" in capsys.readouterr().out
    assert PLAN.main(["nonsense"], env, root) == 2
    assert PLAN.main([], env, root) == 2
