"""`scripts/ci_workflow_table.py`: the CI workflow table from its record, its check and its measurement.

GitHub is a fake here; no test reaches the network. That the files of this repository pass is in test_ci_workflows.py.
"""

from __future__ import annotations

import copy
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from email.message import Message
from fractions import Fraction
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
    "check.yml": {
        "on": {"push": {"branches": ["develop"]}, "pull_request": {"branches": ["develop"]}},
        "jobs": {"test": {"steps": [{"run": "make test"}]}},
    },
    "ship.yml": {
        "on": {"push": {"branches": ["develop", "main"]}},
        "jobs": {"test": {"steps": [{"run": "make test"}]}, "roll": {"name": "Deploy app", "steps": [{"run": "x"}]}},
    },
    "gate.yml": {"on": {"pull_request": {"branches": ["main"]}}, "jobs": {"gate": {}}},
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

Starts nothing by itself:
[hand.yaml](../.github/workflows/hand.yaml),
[agent/lint](../.agent/ci.json).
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
    subprocess.run(["git", "-C", str(tmp_path), "init", "-q", "-b", "develop"], check=True)
    commit(tmp_path, "Base.")
    return tmp_path


def commit(repo: Path, message: str) -> None:
    for args in (["add", "."], ["commit", "-q", "-m", message]):
        who = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false"]
        subprocess.run(["git", "-C", str(repo), *who, *args], check=True)


def test_the_table_shows_times_brackets_dashes_and_the_total() -> None:
    assert m.render(RECORD) == TABLE


def test_an_incomplete_total_says_so_and_a_bracketed_time_is_left_out() -> None:
    assert m.total_text(record(main={"mean": "1.1"}), "main") == "≥ 1.1 min"
    assert m.total_text(record(main={"deploy": {"mean": "9.0"}}), "develop") == "1.0 min"
    assert m.total(RECORD, "main") == 0


def test_a_time_is_shown_rounded_up_to_one_decimal() -> None:
    """A mean of 3:01 is over the limit, so its cell must not read 3.0."""
    assert m.cell_text({"runs": [[1, "push", T0, "2027-01-01T10:03:00Z"]]}) == "3.0 min"
    over = {"runs": [[1, "push", T0, "2027-01-01T10:03:01Z"]]}
    assert m.cell_text(over) == "3.1 min"
    assert m.over_limit(record(PR=over)) == [("check", "PR", Fraction(181, 60))]
    assert m.minutes({"runs": []}) is None


def test_a_total_adds_the_exact_times_before_it_is_rounded() -> None:
    """Four runs of together 599 seconds are within 10 minutes, though each of them is shown rounded up."""

    def rows(*seconds: int) -> dict[str, Any]:
        ends = [f"2027-01-01T10:{one // 60:02d}:{one % 60:02d}Z" for one in seconds]
        cells = [{"PR": {"runs": [[1, "push", T0, end]]}} for end in ends]
        return {"rows": [{"name": str(n), "files": [f"{n}.yml"], "cells": cell} for n, cell in enumerate(cells)]}

    assert m.total_text(rows(151, 149, 149, 150), "PR") == "10.0 min"
    assert m.judge(rows(151, 149, 149, 150), rows(149, 149, 149, 150), {"0.yml"}) == ([], [])
    over = m.judge(rows(153, 149, 149, 150), rows(149, 149, 149, 150), {"0.yml"})
    assert over == (["Total, PR: 10.1 min, at most 10 min"], [])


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
    assert m.deploy_errors({**row, "deploy_jobs": ["test"]}, FILES) == [
        "ship: the job test carries out no deployment, or has checks in it"
    ]
    for gone in ("gone", "roll/gone"):
        assert m.deploy_errors({**row, "deploy_jobs": [gone]}, FILES) == [f"ship: no job {gone} in its workflow files"]
    assert m.record_errors(record(PR={"deploy": {"mean": "9.0"}})) == [
        "check, PR: brackets, but the row names no deployment job"
    ]


@pytest.mark.parametrize(
    ("name", "step", "expected"),
    [
        ("image", {"uses": "docker/build-push-action@v6", "with": {"push": True}}, True),
        ("image", {"uses": "docker/build-push-action@v6", "with": {"outputs": "type=image,push=true"}}, True),
        # an image that is only built is the check that it builds
        ("image", {"uses": "docker/build-push-action@v6"}, False),
        ("image", {"uses": "docker/build-push-action@v6", "with": {"push": False}}, False),
        ("site", {"run": "set -e\nnpx wrangler pages deploy dist"}, True),
        ("site", {"uses": "actions/deploy-pages@v4"}, True),
        ("results", {"uses": "EnricoMi/publish-unit-test-result-action@v2"}, False),
        ("image", {"run": "docker push image"}, True),
        ("image", {"run": "docker buildx build \\\n  --tag image \\\n  --push ."}, True),
        ("image", {"run": "# docker push image\npublish(verdict)"}, False),
        ("site", {"run": "npx wrangler deploy --dry-run"}, False),
        # by its ID alone, but never by the name of a step
        ("deploy", {"run": "./ship.sh"}, True),
        ("deploy-test", {"run": "./ship.sh"}, True),
        ("lint", {"name": "Check the deploy environments", "run": "npm run check:deploy-environments"}, False),
        # a job with checks in it is no deployment, whatever else it does
        ("deploy", {"run": "npm run test:e2e\nnpx wrangler deploy"}, False),
        ("test-and-deploy", {"run": "./all.sh && docker push image"}, False),
        ("deploy-check", {"run": "./all.sh"}, False),
        ("deploy", {"uses": "golangci/golangci-lint-action@v6"}, False),
        ("deploy", {"uses": "aquasecurity/trivy-action@v1"}, False),
        ("deploy", {"uses": "wagoid/commitlint-github-action@v6"}, False),
        ("deploy", {"uses": "ludeeus/action-shellcheck@v2"}, False),
        ("deploy", {"uses": "o/deploy-test-action@v1"}, False),
        ("deploy", {"uses": "super-linter/super-linter@v7"}, False),
        ("deploy", {"uses": "flint-tools/deploy@v1"}, True),
        ("deploy", {"run": "fastlane ios test"}, False),
        ("deploy", {"run": "fastlane ios beta"}, True),
        ("deploy", {"uses": "actions/checkout@v4"}, True),
    ],
)
def test_a_job_is_a_deployment_by_what_it_does(name: str, step: dict[str, Any], expected: bool) -> None:
    assert m.deploys(name, {"steps": [step]}, {}) is expected


@pytest.mark.parametrize(
    "line",
    [
        "pytest",
        "CI=1 pytest -q",
        'CI="a b" pytest',
        "uv run pytest",
        "uv run --extra dev pytest",
        "poetry run -C app pytest",
        "timeout 600 pytest",
        "coverage run -m pytest",
        "cd app && python3.12 -m pytest",
        "xvfb-run npx playwright test",
        "timeout 600 npx jest",
        "if ! npx eslint .; then exit 1; fi",
        "docker run --rm img npx jest",
        'docker run --rm img sh -c "npx jest --ci"',
        "dotenv -- npx jest",
        "npx jest@29",
        "./node_modules/.bin/vitest run",
        "npx tsc --noEmit",
        "npx prettier --check .",
        "npm test",
        "npm run test:e2e",
        "npm --prefix app run lint",
        "pnpm -r test",
        "pnpm --filter web type-check",
        "yarn workspace web test",
        "npm ci && npm test",
        "go test ./...",
        "cargo clippy",
        "make check-deploy",
        "make install test",
        "timeout 60 make -C app test",
        "./gradlew clean :app:testDebug",
        "mvn -B verify",
        "echo it's done; pytest",
        "npm -w web test",
        "pnpm -w test",
        "npm --prefix ci test",
        "npm --prefix ci exec jest",
        "make deploy test",
        # in a quoted text, also one that goes on in another line
        'npm test"',
        'npx concurrently "npm run lint" "npm test"',
        'eval "make check-all"',
        'ssh host "cd app && npm test"',
        'output="$(npm test)"',
        'echo "$(npm test)"',
        'echo "## Tests" >> "$GITHUB_STEP_SUMMARY" && make check-all',
        # behind a word that only looks like an installation
        "docker compose run --rm ci npm test",
        "docker run -w /ci node:22 npx jest",
        "doppler run --config ci -- npm test",
        "make test/unit",
        "make check/unit",
        "npm run test.unit",
        "npm run test${{ matrix.suffix }}",
        "npx jest-cli",
        "turbo run test",
        "turbo run build lint",
        "npm run build:check",
        "cargo xtask test",
        "nx run-many -t test",
        "deno test",
        "cargo +nightly test",
        "cargo fmt --check",
        "node --test",
        "python -m unittest",
        "bundle exec rspec",
        "./scripts/lint.sh",
        "npm run ci:test",
        "make deploy check-all",
        "make deploy test/unit",
        "nx test app",
        "nx affected --target=build,test",
        "npm t",
        "npm run validate",
        "npm audit",
        "composer test",
        "npx mocha",
        "npx @biomejs/biome check",
        "python -m coverage run app.py",
        "python manage.py test",
        "bash -c './run-tests.sh'",
        "./gradlew lintDebug",
        "helm lint ./chart",
        "kubectl exec pod -- jest",
        "npm run web:build-and-test",
        "make ci-build-and-test",
        "npm run app:start-server-and-test",
        "npm run ci:setup:test",
        "make check-env",
        "helm --debug lint ./chart",
        "helm -n prod test app",
        "just lint",
        "npx hardhat --network test test",
        "forge test",
        "./gradlew publish :app:testDebug",
        "./scripts/async-test.js",
        "./scripts/docker-lint.sh",
    ],
)
def test_a_command_that_tests_or_lints_is_a_check(line: str) -> None:
    assert m.line_checks(line)


@pytest.mark.parametrize(
    "line",
    [
        "",
        "npx tsc",
        "npx playwright install",
        "npx wrangler deploy",
        "npm run build",
        "npm run deploy:test",
        "npm --prefix test run deploy",
        "npm run deploy -- test",
        "npm ci",
        "npm install eslint",
        "pip install pytest ruff",
        "uv tool install ruff",
        "make deploy ENV=test",
        "make -C test deploy",
        "./gradlew publish -x test",
        "mvn deploy -DskipTests",
        'echo "make sure to check"',
        "./ship.sh # after the lint",
        "rm -rf node_modules/.cache/eslint",
        "docker push image:test",
        "docker push org/eslint",
        "git push origin lint",
        "npm publish --tag test",
        "yarn deploy test",
        "dotnet publish -o test",
        "make deploy test-env",
        "npm run build:test",
        "npm run migrate:test",
        "make build-test",
        "npm run build -w test",
        "npm -w test run build",
        "yarn workspace test deploy",
        "cargo build --target test",
        "npx cypress install",
        "aws s3 cp dist s3://b/eslint",
        "npm run db:migrate:test",
        "npm run web:build:test",
        "npm run prebuild:test",
        "npm run docker:test",
        "npm run config:test",
        "nx build test",
        "make build test-env",
        "npm i eslint",
        "npm uninstall jest",
        "gem install rspec",
        "cargo install cargo-lint",
        "go install github.com/golangci/golangci-lint@latest",
        "chmod +x scripts/lint.sh",
        "kubectl rollout restart deployment/eslint",
        "helm upgrade lint ./chart",
        "python manage.py migrate test",
        "./scripts/deploy-test.sh",
        "just deploy test",
        "npx hardhat --network test deploy",
        "npx hardhat verify --network mainnet 0x0",
        "forge verify-contract 0x0 Token",
        "fastlane test_flight",
        "fastlane run validate_play_store_json_key",
        "make deploy app-test",
        "helm -n test upgrade lint ./chart",
        "./scripts/push-test.sh",
        "./scripts/sync-test.sh",
        "./scripts/docker-test.sh",
        "./scripts/prepare-test.sh",
        "./scripts/config-test.sh",
        "./scripts/rollout-test.sh",
        "node upload.js config-test.js",
    ],
)
def test_a_command_that_only_names_a_check_is_none(line: str) -> None:
    assert not m.line_checks(line)


def test_many_options_of_a_command_are_read_at_once() -> None:
    """A pattern with nested repeats took a time that doubled with each option."""
    assert not m.line_checks("npm " + "-a b " * 2000 + "run build")


def test_no_job_of_a_release_check_is_a_deployment() -> None:
    gate = yaml.safe_load((ROOT / ".github/workflows/platform-release-gate.yml").read_text(encoding="utf-8"))["jobs"]
    assert not any(m.exempt(name, gate, {}) for name in gate)
    row = {**RECORD["rows"][1], "release": True}
    assert m.deploy_errors(row, FILES) == ["ship: a release check is no deployment"]


def test_a_build_is_exempt_only_when_a_deployment_waits_for_it() -> None:
    jobs = {
        "verify": {"name": "Lint and test"},
        "build-app": {"steps": [{"run": "npm run build"}]},
        "build-lint": {"name": "Lint and build"},
        "bundle": {"needs": "build-app"},
        "deploy": {"needs": ["verify", "bundle", "build-lint"], "steps": [{"run": "npx wrangler pages deploy dist"}]},
        "build-docs": {"steps": [{"run": "make docs"}]},
    }
    assert {name for name in jobs if m.exempt(name, jobs, {})} == {"build-app", "deploy"}


CALLED: dict[str, Any] = {
    "release.yml": {
        "on": "workflow_call",
        "jobs": {"test": {}, "push": {"name": "Push", "steps": [{"run": "docker push image"}]}},
    },
    "caller.yml": {"on": "push", "jobs": {"ship": {"name": "Ship", "uses": "./.github/workflows/release.yml"}}},
    "foreign.yml": {"on": "push", "jobs": {"ship": {"uses": "o/r/.github/workflows/deploy.yml@v1"}}},
}


def test_the_tests_of_a_called_workflow_are_no_deployment() -> None:
    def errors(file: str, path: str, files: dict[str, Any] = CALLED) -> list[str]:
        found: list[str] = m.deploy_errors({"name": "x", "files": [file], "deploy_jobs": [path]}, files)
        return found

    assert errors("caller.yml", "ship/push") == []
    for path in ("ship", "ship/test"):
        assert "has checks in it" in errors("caller.yml", path)[0]
    assert "name those that do as `ship/<job>`" in errors("caller.yml", "ship")[0]
    only = {**CALLED, "release.yml": {"jobs": {"push": CALLED["release.yml"]["jobs"]["push"]}}}
    assert errors("caller.yml", "ship", only) == []
    # the jobs of another repository's workflow cannot be read, so each is named and known by its name
    assert "has checks in it" in errors("foreign.yml", "ship")[0]
    assert errors("foreign.yml", "ship/deploy") == []
    assert "has checks in it" in errors("foreign.yml", "ship/test")[0]


def test_the_measurement_keeps_the_tests_of_a_called_workflow_apart() -> None:
    row = {"name": "x", "files": ["caller.yml"], "deploy_jobs": ["ship/push"], "cells": {"main": {}}}
    patterns = m.job_patterns(row, CALLED)
    jobs = [job("Ship / test", T0, T90), job("Ship / Push (arm)", T90, T300)]
    assert m.spans(run(0, "push", "main"), jobs, patterns) == ([0, "push", T0, T90], [0, "push", T90, T300])
    caller = m.jobs_in(CALLED, ["caller.yml"])
    assert m.check_paths(caller, CALLED, ["ship/push"]) == ["ship/test"]
    assert m.check_paths(caller, CALLED, ["ship/push", "ship/test"]) == []
    foreign = {"name": "x", "files": ["foreign.yml"], "deploy_jobs": ["ship/deploy"], "cells": {"main": {}}}
    jobs = [job("ship / test", T0, T90), job("ship / deploy", T90, T300)]
    assert m.spans(run(0, "push", "main"), jobs, m.job_patterns(foreign, CALLED))[1] == [0, "push", T90, T300]


def test_a_job_that_could_be_a_check_by_its_name_counts_as_one() -> None:
    def deployed(check: str, deploy: str, name: str, matrix: Any = None) -> bool:
        strategy = {"strategy": {"matrix": matrix}}
        inner = {"jobs": {"test": {"name": check, **strategy}, "push": {"name": deploy}}}
        files = {"x.yml": {"jobs": {"ship": {"uses": "./.github/workflows/in.yml"}}}, "in.yml": inner}
        patterns = m.job_patterns({"files": ["x.yml"], "deploy_jobs": ["ship/push"]}, files)
        return any(re.fullmatch(pattern, f"ship / {name}") for pattern in patterns)

    assert not deployed("Run tests", "Run ${{ matrix.target }}", "Run tests")
    assert not deployed("Run tests", "Run ${{ matrix.target }}", "Run tests (arm)", {"os": ["arm", "x64"]})
    assert not deployed("Package", "Package (arm, 22)", "Package (arm, 22)", {"os": ["arm"], "node": [20, 22]})
    assert deployed("Run tests", "Run ${{ matrix.target }}", "Run web")
    # the check may have any name, so a name that is not fixed proves nothing
    assert not deployed("${{ matrix.name }}", "Run ${{ matrix.target }}", "Run web")
    assert not deployed("${{ matrix.name }}", "Deploy", "Deploy")
    assert not deployed("${{ matrix.name }}", "Deploy", "Deploy", {"name": "${{ fromJSON(inputs.names) }}"})
    assert not deployed("${{ matrix.name }}", "Deploy", "Deploy", {"name": ["unit"], "include": [{"name": "Deploy"}]})
    # the matrix lists the names, and the deployment has none of them
    assert deployed("${{ matrix.name }}", "Deploy", "Deploy", {"name": ["unit", "e2e"], "include": [{"os": "arm"}]})


@pytest.mark.parametrize(
    ("name", "matrix", "could_be"),
    [
        ("Package", None, False),
        ("Package", {"os": ["arm", "x64"]}, False),
        ("Package", {"include": [{"os": "arm"}, {"os": "x64"}]}, False),
        ("Package", {"os": ["arm"], "include": [{"os": "x64"}, {"os": "arm", "fast": True}]}, False),
        ("Package", {"os": ["arm", "prod"], "exclude": [{"os": "prod"}]}, False),
        ("Package", {"os": ["arm"], "node": "${{ fromJSON(inputs.node) }}"}, False),
        ("${{ matrix.n }}", {"include": [{"n": "Package"}]}, False),
        ("${{ matrix.suite.name }}", {"suite": [{"name": "unit"}]}, False),
        ("${{ matrix.n || matrix.t }}", {"t": ["unit"], "include": [{"t": "unit", "n": "Unit"}]}, False),
        ("${{ matrix.n || matrix.t }}", {"t": ["Package (prod)"]}, True),
        ("${{ matrix['t'] }}", {"t": ["unit"]}, False),
        ("${{ Matrix.T }}", {"t": ["Package (prod)"]}, True),
        ("${{ format('Test {0}', matrix.t) }}", {"t": ["unit"]}, False),
        ("${{ format('{0} (prod)', matrix.t) }}", {"t": ["Package"]}, True),
        ("${{ matrix.n || matrix.t }}", {"t": ["unit"], "os": "${{ fromJSON(inputs.os) }}"}, False),
        ("${{ matrix.n || matrix.t }}", "${{ fromJSON(inputs.matrix) }}", True),
        ("${{ matrix.t.n || 'unit' }}", {"t": "${{ fromJSON(inputs.t) }}"}, True),
        # a text with doubled braces, one that is no literal, and a place without a value
        ("${{ format('{{{0}}}', 'a') }}", None, True),
        ("${{ format(inputs.text, 'a') }}", None, True),
        ("${{ format('Package{1}', 'a') }}", None, True),
        ("${{ format('Test{1}', 'a') }}", None, False),
        ("${{ github.event_name == 'push' && 'Unit' }}", None, False),
        ("${{ github.event_name == 'push' && 'Package (prod)' }}", None, True),
        ("${{ github.ref == 'a || b' && 'A' || 'It''s' }}", None, False),
        ("${{ github.ref == 'x' && 'A' || 'Package (prod)' }}", None, True),
        ("${{ (github.ref == 'x' || inputs.y) && 'A' || inputs.name }}", None, True),
        ("${{ github.event_name == 'push' }}", None, False),
        ("Package", {"t": [{"env": "dev"}]}, False),
        ("Package", {"t": [["dev", "x"]]}, False),
        ("Package", {"os": ["arm"], "t": "${{ fromJSON(inputs.t) }}", "include": [{"t": "x"}]}, False),
        ("Package", "${{ fromJSON(inputs.matrix) }}", True),
        ("Package", {"os": "${{ fromJSON(inputs.os) }}"}, True),
        ("Package", {"os": "${{ fromJSON(inputs.os) }}", "include": [{"os": "arm"}]}, True),
        ("Package", {"include": "${{ fromJSON(inputs.jobs) }}"}, True),
        ("Package", {"os": [{"name": "prod"}]}, True),
        ("Package", {"os": ["arm"], "include": [{"os": "prod"}]}, True),
        ("Package", {"os": ["prod"], "include": [{"os": "prod", "fast": True}]}, True),
        ("Package (${{ matrix.os }})", {"os": ["arm", "prod"]}, True),
        ("${{ matrix.suite.name }}", {"suite": [{"name": "Package (prod)"}]}, True),
    ],
)
def test_a_check_has_the_names_its_matrix_gives_it(name: str, matrix: Any, could_be: bool) -> None:
    check = {"name": name, "strategy": {"matrix": matrix}}
    files = {"x.yml": {"jobs": {"test": check, "push": {"name": "Package (prod)", "steps": []}}}}
    (pattern,) = m.job_patterns({"files": ["x.yml"], "deploy_jobs": ["push"]}, files)
    assert (re.fullmatch(pattern, "Package (prod)") is None) is could_be


def test_a_condition_that_does_not_hold_leaves_its_own_value_as_the_name() -> None:
    pattern = m.expression_pattern(" github.event_name == 'push' && 'Unit' ", {})
    names = ["Unit", "false", "0", "", "true", "Deploy"]
    assert [name for name in names if re.fullmatch(pattern, name)] == names[:4]


def test_the_values_of_a_workflow_file_are_read_as_github_reads_them(repo: Path) -> None:
    matrix = "{v: [no, on, 12:30, 1_0, 2027-01-02, 010, 0x10, 1e3, 3.10, true, ~]}"
    job = f"{{name: 'Deploy ${{{{ matrix.v }}}}', strategy: {{matrix: {matrix}}}}}"
    (repo / m.WORKFLOWS / "plain.yml").write_text(f"on: push\njobs:\n  a: {job}\n")
    plain = m.workflow_files(repo)["plain.yml"]
    assert plain["on"] == "push"
    assert plain["jobs"]["a"]["strategy"]["matrix"]["v"] == [
        *("no", "on", "12:30", "1_0", "2027-01-02"),
        *(10, 16, 1000.0, 3.1, True, None),
    ]
    (pattern,) = m.job_patterns({"files": ["plain.yml"], "deploy_jobs": ["a"]}, {"plain.yml": plain})
    for name in ("no", "on", "12:30", "1_0", "10", "1000", "3.1", "true"):
        assert re.fullmatch(pattern, f"Deploy {name}")
    assert not re.fullmatch(pattern, "Deploy false")


def test_the_values_of_a_matrix_stand_in_a_name_as_github_writes_them() -> None:
    def names(name: str, matrix: Any) -> str:
        return str(m.listed([(name, {"strategy": {"matrix": matrix}})], check=True))

    assert re.fullmatch(names("Test", {"v": [1.0]}), "Test (1)")
    assert re.fullmatch(names("Test", {"v": [3.12], "fast": [False]}), "Test (3.12, false)")
    assert not re.fullmatch(names("Test", {"v": [1]}), "Test")  # GitHub always adds the values to a fixed name
    # a job of another repository's workflow may call one itself
    foreign = {"files": ["foreign.yml"], "deploy_jobs": ["ship/deploy"]}
    assert re.fullmatch(m.job_patterns(foreign, CALLED)[0], "ship / deploy / push")


def test_a_check_of_any_name_is_told_apart_from_a_deployment_elsewhere() -> None:
    checks = {"jobs": {"any": {"name": "${{ inputs.name }}"}}}
    files: dict[str, Any] = {
        **CALLED,
        "qa.yml": checks,
        "x.yml": {
            "jobs": {
                "qa": {"name": "QA", "uses": "./.github/workflows/qa.yml"},
                "ship": {"name": "Ship", "uses": "./.github/workflows/release.yml"},
                "top": {"name": "Top ${{ inputs.name }}"},
            }
        },
    }
    row = {"files": ["x.yml"], "deploy_jobs": ["ship/push"]}
    jobs = [job("QA / Push", T0, T90), job("Ship / test", T0, T90), job("Top", T0, T90), job("Ship / Push", T90, T300)]
    found = m.spans(run(0, "push", "main"), jobs, m.job_patterns(row, files))
    assert found == ([0, "push", T0, T90], [0, "push", T90, T300])
    # one beside the callers may be called `Ship / Push` itself
    files["x.yml"]["jobs"]["top"]["name"] = "${{ inputs.name }}"
    assert not any(re.fullmatch(pattern, "Ship / Push") for pattern in m.job_patterns(row, files))


def test_a_build_is_exempt_when_the_job_that_waits_for_it_calls_a_named_deployment() -> None:
    def errors(ship: str, *paths: str, build: Any = None) -> list[str]:
        jobs = {"build": build or {"steps": [{"run": "npm run build"}]}, "ship": {"needs": "build", "uses": ship}}
        files = {**CALLED, "x.yml": {"jobs": jobs}}
        found: list[str] = m.deploy_errors({"name": "x", "files": ["x.yml"], "deploy_jobs": [*paths]}, files)
        return found

    here, foreign = "./.github/workflows/release.yml", "o/r/.github/workflows/release.yml@v1"
    assert errors(here, "build", "ship/push") == []
    assert errors(foreign, "build", "ship/deploy") == []
    # nothing the record names is deployed by the job that waits for the build
    for ship in (here, foreign):
        assert "the job build carries out no deployment" in errors(ship, "build")[0]
    # a job of the same name in another workflow is another job
    other = {"rel": {"uses": "./.github/workflows/caller.yml"}}
    files = {**CALLED, "x.yml": {"jobs": {**other, "build": {}, "ship": {"needs": "build", "uses": here}}}}
    row = {"name": "x", "files": ["x.yml"], "deploy_jobs": ["build", "rel/ship/push"]}
    assert m.deploy_errors(row, files) == ["x: the job build carries out no deployment, or has checks in it"]
    # the jobs of a build in another repository cannot be read
    assert "the job build" in errors(here, "build", "ship/push", build={"uses": foreign})[0]


def test_a_malformed_record_fails_by_name_and_computes_nothing(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / m.RECORD).write_text(json.dumps(record(PR={"mean": "about 5"})))
    assert m.main(["--root", str(repo), "check"]) == 1
    assert "the reading about 5 is no time in minutes" in capsys.readouterr().out


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[]",
        "{}",
        json.dumps({**RECORD, "release": None}),
        json.dumps(record(PR=None)),
        json.dumps(record(PR={"deploy": None}, develop={"runs": [[1, "push", T0]]})),
        json.dumps(record(PR={"runs": [[1, "push", T0, "soon"]]})),
    ],
)
def test_a_record_of_a_wrong_shape_is_a_named_error(text: str, repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / m.RECORD).write_text(text)
    assert m.main(["--root", str(repo), "check"]) == 1
    assert "shape" in capsys.readouterr().out


def test_a_broken_workflow_file_is_a_named_error(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / m.WORKFLOWS / "check.yml").write_text("on: [push\n")
    assert m.main(["--root", str(repo), "check"]) == 1
    assert "or a workflow file has a wrong shape (ParserError" in capsys.readouterr().out


def test_a_wrong_record_is_named() -> None:
    assert m.record_errors(RECORD) == []
    run = [1, "push", T0, T90]
    assert m.record_errors(record(PR={"runs": [run, run]})) == ["check, PR: a run is recorded twice"]
    assert m.record_errors(record(PR={"runs": [[1, "push", T90, T0]]})) == ["check, PR: run 1 ends before it starts"]
    assert m.record_errors(record(PR={"runs": [run], "mean": "1.0"})) == ["check, PR: a reading beside recorded runs"]
    for mean in ("about 5", 2.2, 2):  # a number is not exact: 2.2 would be shown as 2.3
        assert "no time in minutes" in m.record_errors(record(PR={"mean": mean}))[0]
    assert m.cell_text({"mean": "2.2"}) == "2.2 min"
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
    touched = {"check.yml"}
    assert m.judge(slow, base, touched) == (text, [])
    # the workflow is not touched, or the change makes it no slower
    assert m.judge(slow, base, {"ship.yml"}) == ([], text)
    assert m.judge(slow, slow, touched) == ([], text)
    # exactly the limit passes
    assert m.judge(record(PR={"mean": "3.0"}), None, touched) == ([], [])


def test_a_time_the_base_did_not_measure_is_an_open_defect() -> None:
    slow, touched = record(PR={"mean": "4.0"}), {"check.yml"}
    text = ["check, PR: 4.0 min, at most 3 min"]
    # the pull request that adopts the table, and the first measurement of a cell
    assert m.judge(slow, None, touched) == ([], text)
    assert m.judge(slow, record(PR={"runs": []}), touched) == ([], text)
    # a row with a new name keeps its time
    renamed = copy.deepcopy(slow)
    renamed["rows"][0]["name"] = "new name"
    assert m.judge(renamed, slow, touched) == ([], ["new name, PR: 4.0 min, at most 3 min"])
    assert m.judge(renamed, record(PR={"mean": "3.5"}), touched)[0] == ["new name, PR: 4.0 min, at most 3 min"]
    # a new workflow, or one that starts in a new column, brings all of its time
    assert m.judge(slow, record(develop={"mean": "1.0"}), touched) == (text, [])
    assert m.judge(slow, {**RECORD, "rows": RECORD["rows"][1:]}, touched) == (text, [])


def test_only_the_platform_check_a_change_touches_is_judged(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def write(lint: str, types: str, command: str) -> None:
        found = copy.deepcopy(RECORD)
        for name, mean in (("lint", lint), ("types", types)):
            found["rows"].append({"name": name, "files": [f"agent/{name}"], "cells": {"PR": {"mean": mean}}})
        found["others"].remove("agent/lint")
        m.write(repo, found)
        checks = [{"name": "lint", "command": command}, {"name": "types"}]
        (repo / ".agent" / "ci.json").write_text(json.dumps({"checks": checks}))

    write("2.0", "2.0", "old")
    commit(repo, "Two platform checks.")
    subprocess.run(["git", "-C", str(repo), "branch", "base"], check=True)
    write("3.5", "3.6", "new")
    assert m.main(["--root", str(repo), "check", "--base", "base"]) == 1
    out = capsys.readouterr().out
    assert "::error title=CI workflow table::lint, PR: 3.5 min, at most 3 min" in out
    assert "::warning title=CI workflow table, open defect::types, PR: 3.6 min, at most 3 min" in out


def test_an_error_the_base_already_has_is_an_open_defect(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (repo / m.WORKFLOWS / "late.yml").write_text("on: workflow_dispatch\n")
    (repo / m.TABLE).write_text("by hand\n")
    commit(repo, "A wrong table.")
    subprocess.run(["git", "-C", str(repo), "branch", "base"], check=True)
    (repo / "readme").write_text("x")
    commit(repo, "Another change.")
    args = ["--root", str(repo), "check", "--base", "base"]
    assert m.main(args) == 0
    out = capsys.readouterr().out
    assert "open defect::nothing names late.yml" in out
    assert f"open defect::{m.STALE}" in out
    assert m.main(args[:3]) == 1  # a push has no base: the error is red on the branch itself
    # a new error is the change's own, and who writes the table writes it right
    (repo / m.WORKFLOWS / "new.yml").write_text("on: workflow_dispatch\n")
    (repo / m.TABLE).write_text("by hand again\n")
    capsys.readouterr()
    assert m.main(args) == 1
    out = capsys.readouterr().out
    assert "::error title=CI workflow table::nothing names new.yml" in out
    assert f"::error title=CI workflow table::{m.STALE}" in out
    assert "open defect::nothing names late.yml" in out


def test_a_workflow_that_starts_by_itself_cannot_stay_below_the_table(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (repo / m.WORKFLOWS / "hand.yaml").write_text("on: {push: {branches: [main]}}\njobs: {a: {}}\n")
    assert m.main(["--root", str(repo), "check", "--base", "develop"]) == 1
    assert "hand.yaml starts by itself (main) and belongs to a row" in capsys.readouterr().out


def test_where_a_workflow_starts_is_held_against_the_table() -> None:
    def errors(on: Any, jobs: Any = None, **more: Any) -> list[str]:
        files = {**FILES, "hand.yaml": {"on": on, "jobs": jobs or {"a": {}}}, **more}
        found: list[str] = m.start_errors(RECORD, files)
        return found

    def starting(where: str) -> list[str]:
        return [f"hand.yaml starts by itself ({where}) and belongs to a row"]

    assert m.start_errors(RECORD, FILES) == []
    assert errors("push") == starting("develop, main, staging")
    assert errors({"push": {"branches": ["**", "!develop", "!staging"]}}) == starting("main")
    assert errors({"push": {"branches-ignore": ["develop", "main"]}}) == starting("staging")
    assert errors({"push": {"tags": ["v*"]}}) == []
    assert errors(["pull_request"]) == starting("PR")
    assert errors({"pull_request": {"branches": "staging"}}) == starting("staging")
    # the close of a pull request starts a job as well, unless it only calls skipped ones as a canceller does
    assert errors({"pull_request": {"types": ["closed"]}}) == starting("PR")
    assert errors({"pull_request": {"types": ["closed"]}}, {"a": {"if": False}}) == []
    assert errors({"schedule": [{"cron": "1 * * * *"}]}) == starting("schedule")
    assert errors({"workflow_call": None}) == []
    # a job that is skipped or calls only such jobs starts nothing; what a condition leaves open is not judged
    assert errors("push", {"a": {"if": False}}) == []
    call = {"a": {"uses": "./.github/workflows/nothing.yml"}}
    assert errors("push", call, **{"nothing.yml": {"jobs": {"n": {"if": False}}}}) == []
    assert errors("push", {"a": {"if": "github.repository == 'o/other'"}, "b": {"needs": "a"}}) == []
    assert errors("push", {"a": {"if": "x && (y || always() || z)"}}) == []
    assert errors("push", {"a": {"if": "${{ github.ref == 'refs/heads/main' && always() }}"}}) == starting("main")
    # the row of a workflow that starts on a further branch lacks a cell
    more = {**FILES, "check.yml": {**FILES["check.yml"], "on": {"push": {"branches": ["develop", "staging"]}}}}
    assert m.start_errors(RECORD, more) == ["check: no cell for staging, where check.yml starts by itself"]


def test_a_workflow_switched_off_on_github_says_since_when_that_is_known() -> None:
    files = {**FILES, "hand.yaml": {"on": "push", "jobs": {"a": {}}}}
    assert m.start_errors({**RECORD, "disabled": {"hand.yaml": "2027-01-01"}}, files) == []
    assert m.start_errors({**RECORD, "disabled": {"hand.yaml": ""}}, files) == [
        "hand.yaml is disabled, without the day that was read"
    ]
    assert m.start_errors({**RECORD, "disabled": {"check.yml": "2027-01-01"}}, files)[0] == (
        "check.yml is disabled and belongs to `others`"
    )


def test_a_repository_without_a_release_path_is_held_to_the_branches_of_its_cells() -> None:
    row = {"name": "check", "files": ["check.yml"], "cells": {"PR": {}, "main": {}}}
    only = {"release": {}, "rows": [row], "others": []}
    files = {"check.yml": {"on": ["push", "pull_request"], "jobs": {"test": {}}}}
    assert m.start_errors(only, files) == []
    assert m.long_lived({**only, "rows": []}) == ["develop", "staging", "main"]


def test_the_total_has_its_own_limit_and_brackets_count_in_neither() -> None:
    full = record(develop={"mean": "3.0"})
    full["rows"] += [{"name": str(n), "files": [f"{n}.yml"], "cells": {"develop": {"mean": "3.0"}}} for n in range(2)]
    assert m.over_limit(full) == []  # 3 + 1 + 3 + 3, beside 5.8 minutes of a deployment
    full["rows"][0]["cells"]["develop"] = {"mean": "3.0"}
    full["rows"][1]["cells"]["develop"]["mean"] = "1.1"
    assert m.over_limit(full) == [("Total", "develop", Fraction("10.1"))]
    less = copy.deepcopy(full)
    less["rows"][3]["cells"]["develop"]["mean"] = "2.8"
    assert m.judge(full, less, {"0.yml"})[0] == ["Total, develop: 10.1 min, at most 10 min"]


def test_a_total_is_red_only_for_a_change_that_made_its_own_workflow_slower() -> None:
    def rows(own: str, other: str) -> dict[str, Any]:
        means = {"0": own, "1": other, "2": "3.0", "3": "3.0"}
        cells = [{"name": n, "files": [f"{n}.yml"], "cells": {"PR": {"mean": mean}}} for n, mean in means.items()]
        return {"rows": cells, "others": []}

    base, touched = rows("2.0", "2.0"), {"0.yml"}
    text = ["Total, PR: 10.5 min, at most 10 min"]
    assert m.judge(rows("1.5", "3.0"), base, touched) == ([], text)
    assert m.judge(rows("2.5", "2.0"), base, touched) == (text, [])
    # slower itself, but the total fell
    assert m.judge(rows("2.5", "2.0"), rows("2.0", "3.0"), touched) == ([], text)


def test_a_first_measurement_does_not_make_a_total_red() -> None:
    def rows(**means: str | None) -> dict[str, Any]:
        cells = {name: {"PR": {"mean": mean} if mean else {}} for name, mean in means.items()}
        return {"rows": [{"name": name, "files": [f"{name}.yml"], "cells": cell} for name, cell in cells.items()]}

    base = rows(a="1.0", b=None)
    text = ["b, PR: 9.5 min, at most 3 min", "Total, PR: 10.6 min, at most 10 min"]
    assert m.judge(rows(a="1.1", b="9.5"), base, {"a.yml"}) == ([], text)
    # over the limit without it as well
    assert m.judge(rows(a="10.1", b="9.5"), base, {"a.yml"})[0] == [
        "a, PR: 10.1 min, at most 3 min",
        "Total, PR: 19.6 min, at most 10 min",
    ]


def test_a_change_of_a_called_workflow_counts_for_its_callers() -> None:
    files = {"top.yml": {"jobs": {"a": {"uses": "./.github/workflows/caller.yml"}}}, **CALLED}
    assert m.with_callers({"release.yml"}, files) == {"release.yml", "caller.yml", "top.yml"}
    assert m.with_callers(set(), files) == set()


def test_a_base_that_cannot_be_read_leaves_the_change_unjudged(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    git = m.git
    monkeypatch.setattr(m, "git", lambda root, *args: None if args[0] == "show" else git(root, *args))
    assert m.main(["--root", str(repo), "check", "--base", "develop"]) == 2
    assert "the change against develop could not be read" in capsys.readouterr().out


def test_the_check_reads_the_base_from_git(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    m.write(repo, record(PR={"mean": "4.0"}, develop={"mean": "2.9"}))
    assert m.main(["--root", str(repo), "check", "--base", "develop"]) == 0
    (repo / ".github" / "workflows" / "check.yml").write_text("on: {push: {branches: [develop]}}\njobs: {test: {}}\n")
    assert m.main(["--root", str(repo), "check", "--base", "develop"]) == 1
    assert "::error title=CI workflow table::check, PR: 4.0 min, at most 3 min" in capsys.readouterr().out
    # without the history the change is not judged, but a wrong table still fails
    assert m.main(["--root", str(repo), "check", "--base", "gone"]) == 2
    assert "could not be read" in capsys.readouterr().out
    (repo / m.TABLE).unlink()
    assert m.main(["--root", str(repo), "check", "--base", "gone"]) == 1
    assert "is not the table" in capsys.readouterr().out


def test_a_reading_the_base_holds_as_a_number_does_not_hide_a_slower_workflow(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def write(check_mean: str, ship_mean: str | float) -> None:
        found = record(PR={"mean": check_mean})
        found["rows"][1]["cells"]["develop"]["mean"] = ship_mean
        (repo / m.RECORD).write_text(json.dumps(found))

    write("2.0", 1.5)
    commit(repo, "A record with a number.")
    subprocess.run(["git", "-C", str(repo), "branch", "base"], check=True)
    write("4.0", "1.5")
    assert m.main(["--root", str(repo), "render"]) == 0
    path = repo / ".github" / "workflows" / "check.yml"
    path.write_text(path.read_text() + "# slower\n")
    assert m.main(["--root", str(repo), "check", "--base", "base"]) == 1
    assert "::error title=CI workflow table::check, PR: 4.0 min, at most 3 min" in capsys.readouterr().out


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
    assert m.spans(run(1, "push", "main"), jobs, [m.listed([("Deploy app", {"uses": "x"})])]) == (
        [1, "push", "2027-01-01T10:00:01Z", T90],
        [1, "push", T0, T300],
    )


def test_an_expression_in_the_name_of_a_deployment_job_stands_for_any_text() -> None:
    pattern = m.listed([("Deploy ${{ matrix.app }} (${{ matrix.os }})", {})])
    assert re.fullmatch(pattern, "Deploy web (linux/arm64)")
    assert not re.fullmatch(pattern, "Test web (linux/arm64)")
    # such a name alone would name every job, so its time counts as a check, unless the matrix lists its values
    assert m.listed([("${{ matrix.name }}", {})]) is None
    pattern = m.listed([("${{ matrix.name }}", {"strategy": {"matrix": {"name": ["Web", True]}}})])
    assert [name for name in ("Web", "true", "Test") if re.fullmatch(pattern, name)] == ["Web", "true"]
    row = {"files": ["x.yml"], "deploy_jobs": ["deploy", "gone"]}
    assert m.job_patterns(row, {"x.yml": {"jobs": {"deploy": {"name": "${{ matrix.name }}"}}}}) == []


def test_a_check_after_a_deployment_leaves_out_what_only_the_deployment_took() -> None:
    at = "2027-01-01T10:{}:00Z".format
    jobs = [job("test", T0, at("01")), job("roll", at("01"), at("04")), job("smoke", at("04"), at("05"))]
    checks, ships = m.spans(run(0, "push", "main"), jobs, ["roll"])
    assert checks == [0, "push", T0, at("02")]
    assert ships == [0, "push", at("01"), at("04")]
    # beside a check the deployment takes nothing extra, and its time after the last check does not count
    jobs = [job("test", T0, at("05")), job("roll", at("01"), at("08"))]
    assert m.spans(run(0, "push", "main"), jobs, ["roll"])[0] == [0, "push", T0, at("05")]


def test_an_unmeasured_part_stays_visible_and_a_part_no_run_did_is_left_out() -> None:
    def cell(runs: list[Any], jobs: list[Any], *, others: bool = True) -> Any:
        github = GitHub({("ship.yml", "push", "main"): runs}, jobs)
        row = RECORD["rows"][1]
        return m.measured(github, "o/r", row, "main", {}, since=T0, deploy=["roll"], others=others)

    assert cell([], []) == {"runs": [], "deploy": {"runs": []}}
    assert m.cell_text(cell([], [])) == "not measured (not measured)"
    assert cell([], [], others=False) == {"deploy": {"runs": []}}
    # a workflow that deploys from one branch shows no deployment in a column that had none
    checks = m.measured(GitHub({}, []), "o/r", RECORD["rows"][1], "PR", {}, since=T0, deploy=["roll"])
    assert checks == {"runs": []}
    one = [run(0, "push", "main")]
    assert cell(one, [job("test", T0, T90)]) == {"runs": [[0, "push", T0, T90]]}
    assert cell(one, [job("roll", T0, T90)]) == {"deploy": {"runs": [[0, "push", T0, T90]]}}


def test_the_row_of_a_platform_check_keeps_its_reading(repo: Path) -> None:
    kept = copy.deepcopy(RECORD)
    kept["rows"].append({"name": "lint", "files": ["agent/lint"], "cells": {"PR": {"mean": "0.5"}}})
    kept["others"].remove("agent/lint")
    m.write(repo, kept)
    m.measure(repo, GitHub({}, []), "o/r", T0)
    found = json.loads((repo / m.RECORD).read_text())
    assert found["rows"][-1]["cells"] == {"PR": {"mean": "0.5"}}
    assert found["reading"] == RECORD["reading"]


def job(name: str, start: str, end: str, conclusion: str = "success") -> dict[str, str]:
    return {"name": name, "started_at": start, "completed_at": end, "conclusion": conclusion}


def run(number: int, event: str, head: str, attempt: int = 1, title: str = "check") -> dict[str, Any]:
    created = f"2027-01-01T10:00:{number:02d}Z"
    return {
        "id": number,
        "event": event,
        "head_branch": head,
        "head_sha": f"sha-{number}",
        "run_attempt": attempt,
        "created_at": created,
        "display_title": title,
    }


class GitHub:
    """Runs by (file, event, branch), the jobs of every run, the questions asked, and the version of every workflow file
    at a branch or commit: `v1`, or the one `versions` names; None: the file is not there."""

    def __init__(
        self,
        runs: dict[tuple[str, str, str | None], list[Any]],
        jobs: list[Any],
        versions: dict[str | None, str | None] | None = None,
    ) -> None:
        self.runs, self.jobs, self.versions = runs, jobs, versions or {}
        self.asked: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, path: str, params: dict[str, Any]) -> Any:
        self.asked.append((path, params))
        if path.endswith("/commits"):
            return [{"commit": {"committer": {"date": T0}}}]
        if "/contents/" in path:
            version = self.versions.get(params.get("ref"), "v1")
            if version is None:
                raise urllib.error.HTTPError(path, 404, "Not Found", Message(), None)
            return {"sha": version}
        page = params["page"]
        if path.endswith("/jobs"):
            return {"jobs": self.jobs[100 * (page - 1) : 100 * page]}
        found = self.runs.get((path.split("/")[-2], params["event"], params.get("branch")), [])
        return {"workflow_runs": found[100 * (page - 1) : 100 * page]}


def test_only_runs_of_the_present_version_of_the_file_on_their_branch_count() -> None:
    runs: dict[tuple[str, str, str | None], list[Any]] = {
        ("check.yml", "push", "main"): [run(2, "push", "main"), run(1, "push", "main")]
    }

    def ids(versions: dict[str | None, str | None]) -> tuple[list[int], GitHub]:
        github = GitHub(runs, [job("test", T0, T90)], versions)
        cell = m.measured(github, "o/r", RECORD["rows"][0], "main", {}, since=None, deploy=[])
        return [entry[0] for entry in cell["runs"]], github

    # the default branch has a newer version already, and main changed between its two runs
    found, github = ids({None: "v3", "main": "v2", "sha-2": "v2"})
    assert found == [2]
    assert {params["sha"] for path, params in github.asked if path.endswith("/commits")} == {"main"}
    assert ids({"main": None})[0] == []


def test_another_error_than_a_missing_file_is_no_missing_file() -> None:
    def refused(path: str, params: dict[str, Any]) -> Any:
        raise urllib.error.HTTPError(path, 403, "Forbidden", Message(), None)

    with pytest.raises(urllib.error.HTTPError):
        m.version(refused, "o/r", "check.yml", None)


def test_the_jobs_of_a_large_matrix_are_read_to_the_last_page() -> None:
    jobs = [job("test", T0, T90)] * 100 + [job("test", T0, T300), job("roll", T0, T300)]
    github = GitHub({("ship.yml", "push", "main"): [run(0, "push", "main")]}, jobs)
    cell = m.measured(github, "o/r", RECORD["rows"][1], "main", {}, since=T0, deploy=["roll"])
    assert cell == {"runs": [[0, "push", T0, T300]], "deploy": {"runs": [[0, "push", T0, T300]]}}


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
    assert ship["main"] == {"runs": [], "deploy": {"runs": []}}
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
    # the platform starts the gate of a pull request there too, and a start by hand names none
    assert m.belongs(run(1, "workflow_dispatch", "develop", title="gate pr 12 dispatch"), "PR")
    assert not m.belongs(run(1, "workflow_dispatch", "develop", title="platform-static for 12ab"), "PR")
    assert not m.belongs(run(1, "pull_request", "develop", title="Release PR 12"), "PR")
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
