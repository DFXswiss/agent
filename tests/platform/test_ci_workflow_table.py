"""`scripts/ci_workflow_table.py`: the CI workflow table from its record, its check and its measurement.

GitHub is a fake here; no test reaches the network. That the files of this repository pass is in test_ci_workflows.py.
"""

from __future__ import annotations

import copy
import importlib.util
import io
import json
import os
import subprocess
import sys
import urllib.request
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    path = ROOT / "scripts" / "ci_workflow_table.py"
    spec = importlib.util.spec_from_file_location("ci_workflow_table_under_test", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


m = load()

T0, T90, T300 = "2027-01-01T10:00:00Z", "2027-01-01T10:01:30Z", "2027-01-01T10:05:00Z"
FILES: dict[str, Any] = {
    "check.yml": {"on": "push", "jobs": {"test": {"steps": [{"run": "make test"}]}}},
    "ship.yml": {
        "on": "push",
        "jobs": {"test": {"steps": [{"run": "make test"}]}, "roll": {"name": "Deploy app", "steps": [{"run": "x"}]}},
    },
    "gate.yml": {"on": "pull_request", "jobs": {"gate": {}}},
    "hand.yaml": {"on": "workflow_dispatch", "jobs": {"a": {}}},
}
RECORD: dict[str, Any] = {
    "release": {"develop": "staging", "staging": "main"},
    "reading": {"read_at": "2027-01-01", "basis": "read by a person"},
    "rows": [
        {
            "name": "check",
            "files": ["check.yml"],
            "cells": {"PR": {"runs": [[2, "push", T0, T90], [1, "push", T0, T300]]}, "develop": {"mean": "2.9"}},
        },
        {
            "name": "ship",
            "files": ["ship.yml"],
            "deploy_jobs": ["roll"],
            "cells": {
                "develop": {"mean": "1.0", "deploy": {"mean": "5.8"}},
                "main": {"deploy": {"runs": [[3, "push", T0, T300]]}},
            },
        },
        {"name": "gate", "files": ["gate.yml"], "note": "release PR only", "release": True, "cells": {"main": {}}},
    ],
    "others": ["hand.yaml", "agent/lint"],
}
TABLE = """\
| Workflow | PR | develop | staging | main |
| --- | --- | --- | --- | --- |
| [check](../.github/workflows/check.yml) | 3.3 min | 2.9 min | ~ | ~ |
| [ship](../.github/workflows/ship.yml) | ~ | 1.0 min (5.8 min) | ~ | (5.0 min) |
| [gate](../.github/workflows/gate.yml) (release PR only) | ~ | ~ | ~ | not measured |
| Total | 3.3 min | 3.9 min | ~ | not measured |

Starts nothing by itself: `hand.yaml`, `agent/lint`.
""".replace("~", m.NONE)


def record(**cells: Any) -> dict[str, Any]:
    """The record with other cells of the row `check`."""
    found = copy.deepcopy(RECORD)
    found["rows"][0]["cells"] = cells or found["rows"][0]["cells"]
    return found


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A repository with the files above and a correct table, committed."""
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    for name, doc in FILES.items():
        (tmp_path / ".github" / "workflows" / name).write_text(yaml.safe_dump(doc))
    (tmp_path / ".agent").mkdir()
    (tmp_path / ".agent" / "ci.json").write_text('{"checks": [{"name": "lint"}]}')
    (tmp_path / "docs").mkdir()
    m.write(tmp_path, RECORD)
    for args in (["init", "-q", "-b", "develop"], ["add", "."], ["commit", "-q", "-m", "Base."]):
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", "-C", str(tmp_path), *who, *args], check=True)
    return tmp_path


def test_the_table_shows_times_brackets_dashes_and_the_total() -> None:
    assert m.render(RECORD) == TABLE


def test_an_incomplete_total_says_so_and_a_bracketed_time_is_left_out() -> None:
    assert m.total_text(record(main={"mean": "1.1"}), "main") == "≥ 1.1 min"
    assert m.total_text(record(main={"deploy": {"mean": "9.0"}}), "develop") == "1.0 min"
    assert m.total(RECORD, "main") == 0


def test_the_mean_is_rounded_half_up_to_one_decimal() -> None:
    assert m.minutes({"runs": [[1, "push", T0, "2027-01-01T10:00:09Z"]]}) == Decimal("0.2")
    assert m.minutes({"runs": []}) is None


def test_a_correct_repository_passes_and_its_open_defect_is_only_named(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert m.main(["--root", str(repo), "check"]) == 0
    assert capsys.readouterr().out == (
        "::warning title=CI workflow table, open defect::check, PR: 3.3 min, at most 3 min\n"
    )


def test_a_hand_written_table_a_missing_one_and_a_missing_record_fail(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / m.TABLE).write_text(TABLE.replace("| 3.3 min | 2.9", "| (3.3 min) | 2.9"))
    assert m.main(["--root", str(repo), "check"]) == 1
    assert "is not the table" in capsys.readouterr().out
    assert m.main(["--root", str(repo), "render"]) == 0
    assert (repo / m.TABLE).read_text() == TABLE
    (repo / m.TABLE).unlink()
    assert m.main(["--root", str(repo), "check"]) == 1
    (repo / m.RECORD).unlink()
    assert m.main(["--root", str(repo), "check"]) == 1
    assert "is missing" in capsys.readouterr().out


def test_every_workflow_file_and_platform_check_is_named_exactly_once() -> None:
    assert m.file_errors(RECORD, FILES, ["agent/lint"]) == []
    assert m.file_errors(RECORD, {**FILES, "new.yml": {}}, ["agent/lint"]) == ["nothing names new.yml"]
    assert m.file_errors(RECORD, FILES, []) == ["agent/lint is no workflow file and no platform check"]
    twice = copy.deepcopy(RECORD)
    twice["others"].append("check.yml")
    assert m.file_errors(twice, FILES, ["agent/lint"]) == ["check.yml is named twice"]


def test_brackets_need_a_job_that_deploys() -> None:
    row = RECORD["rows"][1]
    assert m.deploy_errors(row, FILES) == []
    assert m.deploy_errors({**row, "deploy_jobs": ["test"]}, FILES) == ["ship: the job test carries out no deployment"]
    assert m.deploy_errors({**row, "deploy_jobs": ["gone"]}, FILES) == ["ship: no job gone in its workflow files"]
    assert m.record_errors(record(PR={"deploy": {"mean": "9.0"}})) == [
        "check, PR: brackets, but the row names no deployment job"
    ]


def test_a_wrong_record_is_named() -> None:
    assert m.record_errors(RECORD) == []
    run = [1, "push", T0, T90]
    assert m.record_errors(record(PR={"runs": [run, run]})) == ["check, PR: a run is recorded twice"]
    assert m.record_errors(record(PR={"runs": [[1, "push", T90, T0]]})) == ["check, PR: run 1 ends before it starts"]
    assert m.record_errors(record(PR={"runs": [run], "mean": "1.0"})) == ["check, PR: a reading beside recorded runs"]
    assert "no time in minutes" in m.record_errors(record(PR={"mean": "about 5"}))[0]
    many = [[n, "push", T0, T90] for n in range(21)]
    assert m.record_errors(record(PR={"runs": many})) == ["check, PR: 21 runs, at most 20"]
    assert m.record_errors(record(other={})) == ["check, other: no column of the table"]
    unread = {**RECORD, "reading": None}
    del unread["reading"]
    assert all("`reading` does not say where it is from" in error for error in m.record_errors(unread))
    assert len(m.record_errors(unread)) == 3
    empty = copy.deepcopy(RECORD)
    empty["rows"][0]["cells"] = {}
    assert m.record_errors(empty) == ["check: starts nowhere by itself and belongs to `others`"]


def test_a_limit_is_red_only_for_the_change_that_breaks_it() -> None:
    slow, base = record(PR={"mean": "4.0"}), record(PR={"mean": "3.5"})
    text = ["check, PR: 4.0 min, at most 3 min"]
    touched = {".github/workflows/check.yml"}
    assert m.judge(slow, base, touched) == (text, [])
    assert m.judge(slow, None, touched) == (text, [])
    # the workflow is not touched, or the change makes it no slower
    assert m.judge(slow, base, {"src/x.py"}) == ([], text)
    assert m.judge(slow, slow, touched) == ([], text)
    # exactly the limit passes
    assert m.judge(record(PR={"mean": "3.0"}), None, touched) == ([], [])


def test_the_total_has_its_own_limit_and_brackets_count_in_neither() -> None:
    full = record(develop={"mean": "3.0"})
    full["rows"] += [{"name": str(n), "files": [f"{n}.yml"], "cells": {"develop": {"mean": "3.0"}}} for n in range(2)]
    assert m.over_limit(full) == []  # 3 + 1 + 3 + 3, beside 5.8 minutes of a deployment
    full["rows"][0]["cells"]["develop"] = {"mean": "3.0"}
    full["rows"][1]["cells"]["develop"]["mean"] = "1.1"
    assert m.over_limit(full) == [("Total", "develop", Decimal("10.1"))]
    assert m.judge(full, None, {".github/workflows/0.yml"})[0] == ["Total, develop: 10.1 min, at most 10 min"]


def test_the_check_reads_the_base_from_git(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    m.write(repo, record(PR={"mean": "4.0"}, develop={"mean": "2.9"}))
    assert m.main(["--root", str(repo), "check", "--base", "develop"]) == 0
    (repo / ".github" / "workflows" / "check.yml").write_text("on: push\njobs: {test: {}}\n")
    assert m.main(["--root", str(repo), "check", "--base", "develop"]) == 1
    assert "::error title=CI workflow table::check, PR: 4.0 min, at most 3 min" in capsys.readouterr().out
    # without the history the change is not judged, but a wrong table still fails
    assert m.main(["--root", str(repo), "check", "--base", "gone"]) == 2
    assert "could not be read" in capsys.readouterr().out
    (repo / m.TABLE).unlink()
    assert m.main(["--root", str(repo), "check", "--base", "gone"]) == 1
    assert "is not the table" in capsys.readouterr().out


def test_the_action_runs_the_script_of_its_own_commit_and_no_code_of_the_checkout(repo: Path, tmp_path: Path) -> None:
    """The exact shell step of the composite action, in a checkout that holds a planted module and a planted script."""
    action = yaml.safe_load((ROOT / ".github/actions/ci-workflow-table/action.yml").read_text(encoding="utf-8"))
    install, check = action["runs"]["steps"]
    assert "PyYAML==" in install["run"]
    marker = tmp_path / "planted-code-ran"
    planted = f"from pathlib import Path\nPath({str(marker)!r}).touch()\n"
    (repo / "yaml.py").write_text(planted)
    (repo / "scripts").mkdir()
    (repo / "scripts" / "ci_workflow_table.py").write_text(planted)
    python = tmp_path / "temp" / "ci-workflow-table" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')
    python.chmod(0o755)
    path = str(ROOT / ".github/actions/ci-workflow-table")
    assert check["env"]["BASE"] == "${{ inputs.base }}"
    assert "${{" not in install["run"] + check["run"]
    script = check["env"]["SCRIPT"].replace("${{ github.action_path }}", path)
    env = {**os.environ, "PYTHONPATH": str(repo), "RUNNER_TEMP": str(tmp_path / "temp"), "SCRIPT": script}
    for base, code in (("", 0), ("develop", 0), ("gone", 2)):
        done = subprocess.run(
            ["bash", "-c", check["run"]],
            cwd=repo,
            env={**env, "GITHUB_WORKSPACE": str(repo), "BASE": base},
            capture_output=True,
            text=True,
            check=False,
        )
        assert done.returncode == code, done.stdout + done.stderr
        assert "check, PR: 3.3 min, at most 3 min" in done.stdout or code == 2
    assert not marker.exists()


def test_a_job_of_a_called_workflow_or_a_matrix_is_known_by_its_name() -> None:
    jobs = [job("Deploy app / push", T0, T90), job("Deploy app (arm)", T90, T300), job("Deploy apples", T0, T90)]
    assert m.spans(run(1, "push", "main"), jobs, ["Deploy app"]) == (
        [1, "push", "2027-01-01T10:00:01Z", T90],
        [1, "push", T0, T300],
    )


def job(name: str, start: str, end: str, conclusion: str = "success") -> dict[str, str]:
    return {"name": name, "started_at": start, "completed_at": end, "conclusion": conclusion}


def run(number: int, event: str, head: str, attempt: int = 1) -> dict[str, Any]:
    created = f"2027-01-01T10:00:{number:02d}Z"
    return {"id": number, "event": event, "head_branch": head, "run_attempt": attempt, "created_at": created}


class GitHub:
    """Runs by (file, event, branch), the jobs of every run, and the questions asked."""

    def __init__(self, runs: dict[tuple[str, str, str | None], list[Any]], jobs: list[Any]) -> None:
        self.runs, self.jobs = runs, jobs
        self.asked: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, path: str, params: dict[str, Any]) -> Any:
        self.asked.append((path, params))
        if path.endswith("/commits"):
            return [{"commit": {"committer": {"date": T0}}}]
        if path.endswith("/jobs"):
            return {"jobs": self.jobs}
        found = self.runs.get((path.split("/")[-2], params["event"], params.get("branch")), [])
        page = params["page"]
        return {"workflow_runs": found[100 * (page - 1) : 100 * page]}


def test_the_measurement_replaces_every_cell_by_recorded_runs(repo: Path) -> None:
    jobs = [job("test", T0, T90), job("Deploy app", T90, T300), job("skipped", T0, T300, "skipped")]
    github = GitHub(
        {
            ("check.yml", "workflow_dispatch", None): [run(1, "workflow_dispatch", "feature")],
            ("check.yml", "push", "develop"): [run(2, "push", "develop"), run(3, "push", "develop", attempt=2)],
            ("ship.yml", "push", "develop"): [run(4, "push", "develop")],
            ("gate.yml", "pull_request", "staging"): [run(5, "pull_request", "staging")],
        },
        jobs,
    )
    m.measure(repo, github, "o/r", None)
    found = json.loads((repo / m.RECORD).read_text())
    assert "reading" not in found
    check, ship, gate = (row["cells"] for row in found["rows"])
    # without a deployment job in its row, every job of the run counts
    assert check["PR"] == {"runs": [[1, "workflow_dispatch", "2027-01-01T10:00:01Z", T300]]}
    assert [entry[0] for entry in check["develop"]["runs"]] == [2]
    assert ship["develop"] == {
        "runs": [[4, "push", "2027-01-01T10:00:04Z", T90]],
        "deploy": {"runs": [[4, "push", T90, T300]]},
    }
    assert ship["main"] == {"deploy": {"runs": []}}
    assert [entry[0] for entry in gate["main"]["runs"]] == [5]
    assert (repo / m.TABLE).read_text() == m.render(found)
    assert m.errors_of(repo, found) == []
    lists = [params for path, params in github.asked if path.endswith("/runs")]
    assert {params["created"] for params in lists} == {f">={T0}"}
    assert {params["status"] for params in lists} == {"success"}


def test_the_column_of_the_pull_request_leaves_out_long_lived_branches() -> None:
    assert m.belongs(run(1, "workflow_dispatch", "feature"), "PR")
    assert not m.belongs(run(1, "workflow_dispatch", "develop"), "PR")
    assert not m.belongs(run(1, "pull_request", "staging"), "PR")
    # GitHub names the default branch for a run a comment started
    assert m.belongs(run(1, "issue_comment", "develop"), "PR")
    assert m.belongs(run(1, "push", "develop"), "develop")


def test_at_most_twenty_of_the_newest_runs_are_recorded_over_several_pages(repo: Path) -> None:
    old = [run(1, "workflow_dispatch", "develop")] * 100
    new = [run(n, "workflow_dispatch", "feature") for n in range(59, 30, -1)]
    github = GitHub({("check.yml", "workflow_dispatch", None): old + new}, [job("test", T0, T300)])
    cell = m.measured(github, "o/r", RECORD["rows"][0], "PR", RECORD["release"], since=T0, deploy=[])
    assert [entry[0] for entry in cell["runs"]] == list(range(59, 39, -1))
    assert not any(path.endswith("/commits") for path, _ in github.asked)


def test_github_is_asked_with_the_token_only_when_there_is_one(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[urllib.request.Request] = []

    def answer(request: urllib.request.Request, timeout: int) -> io.BytesIO:
        assert timeout == 30
        seen.append(request)
        return io.BytesIO(b'{"jobs": []}')

    monkeypatch.setattr(urllib.request, "urlopen", answer)
    assert m.github("t")("repos/o/r/x", {"page": 1}) == {"jobs": []}
    m.github(None)("repos/o/r/x", {})
    assert seen[0].full_url == "https://api.github.com/repos/o/r/x?page=1"
    assert [request.get_header("Authorization") for request in seen] == ["Bearer t", None]


def test_the_command_measures_with_the_token_of_the_environment(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tokens: list[str | None] = []

    def github(token: str | None) -> GitHub:
        tokens.append(token)
        return GitHub({}, [])

    monkeypatch.setattr(m, "github", github)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setenv("GH_TOKEN", "g")
    assert m.main(["--root", str(repo), "measure", "--repo", "o/r", "--since", T0]) == 0
    assert tokens == ["g"]
    assert "not measured" in (repo / m.TABLE).read_text()
