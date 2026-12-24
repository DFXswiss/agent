"""The limits of the light checks (CONTRIBUTING.md, "Default CI budget"; ADR-1998, amendment of 2026-12-24 on the time
limits): every light job has 10 minutes on every event, the parts of platform-pr-check run on runners of their own, and
the measured longest time of each part stays under the 7 minutes at which its run warns."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.platform import ci_workflows, dispatch_status

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
CHECK = "platform-pr-check.yml"
STATIC = "platform-static.yml"
REVIEW = "ci-after-review-1.yml"
OPEN = "auto-release-pr.yaml"
SOURCE = "platform-release-source.yml"
GATE = "platform-release-gate.yml"

LIGHT_MINUTES = 10
"""The limit of every light job on every event: the owner's CI concept allows light checks at most 10 minutes, and no
healthy head may end cancelled by the limit (owner order on #2602). A `timeout-minutes` below it, or an expression
that lowers it for some event, fails `test_every_light_job_has_ten_minutes_on_every_event`."""
WARN_SECONDS = 420
"""A part that took more than 7 minutes warns in its run (its step `The time of this part`), so growth is seen while
3 minutes are left."""
PARTS = {"platform": "platform tests", "web": "web checks", "build": "release build"}
"""The parts of platform-pr-check, each a job on a runner of its own, by ID and name; no name is a required check's or
starts with `check`, `static` or a required name and ` / ` (ADR-2111 point 6, the hub's `check_matches`)."""
FINAL = "check"
"""The job after the parts: the required check, green only when every part is green."""
MEASURED: dict[str, tuple[tuple[str, int, str], ...]] = {
    "platform": (("platform tests", 321, "51580358544"), ("platform tests", 286, "51592347768")),
    "web": (("web part", 334, "51592347768"), ("web part", 331, "51579094277")),
    "build": (
        ("launcher check", 120, "51547383463"),
        ("launcher check", 88, "51592347768"),
        ("release build checks", 111, "51547383463"),
    ),
}
"""The longest times measured on GitHub's runners per part, each with its run, while the parts still shared one job
(seconds of the part itself): the platform tests took 321 s, the web part 334 s; the launcher check 120 s and the
release build checks 111 s, which now run one after the other in the job `build`. A new measurement that is longer is
added here, and the sum per job must stay under `WARN_SECONDS`."""


@pytest.fixture(scope="module")
def files() -> dict[str, Any]:
    return {p.name: yaml.safe_load(p.read_text("utf-8")) for p in WORKFLOWS.glob("*.y*ml")}


def light_jobs(files: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(name, job_name): job for name in (CHECK, STATIC) for job_name, job in files[name]["jobs"].items()}


def test_every_light_job_has_ten_minutes_on_every_event(files: dict[str, Any]) -> None:
    """No light job has a limit under 10 minutes, and none depends on the event or the input `extended`, which stays
    accepted without effect."""
    jobs = light_jobs(files)
    assert set(jobs) == {(CHECK, job) for job in (*PARTS, FINAL)} | {(STATIC, "static")}
    for key, job in jobs.items():
        assert job["timeout-minutes"] == LIGHT_MINUTES, key
        assert "strategy" not in job, key
        assert "uses" not in job, key
        assert not job.get("continue-on-error"), key
    for name in (CHECK, STATIC):
        assert "${{" not in str([job["timeout-minutes"] for job in files[name]["jobs"].values()])
        assert "inputs.extended" not in (WORKFLOWS / name).read_text("utf-8")


def test_the_parts_run_on_runners_of_their_own_and_the_last_job_decides(files: dict[str, Any]) -> None:
    """At most three part jobs at once (the organization has 20 concurrent jobs), none waits for another, and the job
    `check` starts after all of them, so a run holds at most three runners."""
    jobs = files[CHECK]["jobs"]
    assert list(jobs) == [*PARTS, FINAL]
    assert len(PARTS) <= 3
    for job_name, name in PARTS.items():
        assert jobs[job_name]["name"] == name
        assert "needs" not in jobs[job_name]
        assert not name.startswith(("check", "static")), name
        assert " / " not in name, name
    assert jobs[FINAL]["needs"] == list(PARTS)
    assert "name" not in jobs[FINAL]
    assert jobs[FINAL]["if"].startswith("always() && (")
    assert len(files[STATIC]["jobs"]) == 1


def test_each_part_says_its_time_and_warns_over_seven_minutes(files: dict[str, Any]) -> None:
    """Each part notes its start right after the checkout and says its time last; over `WARN_SECONDS` it warns. The
    parts `web` and `build` run both steps only where the run needs their work (their deciding step `need`)."""
    for job_name, name in PARTS.items():
        steps = files[CHECK]["jobs"][job_name]["steps"]
        start = {"name": "The start of this part", "run": 'echo "PART_START=$(date -u +%s)" >> "$GITHUB_ENV"'}
        decided = {"if": "steps.need.outputs.needed == 'yes'"} if job_name != "platform" else {}
        assert {**start, **decided} in steps, job_name
        before = steps[steps.index({**start, **decided}) - 1]
        assert str(before.get("uses") or "").startswith("actions/checkout@"), job_name
        last = steps[-1]
        assert last["name"] == "The time of this part"
        assert last["env"] == {"PART": name}
        assert {key: value for key, value in last.items() if key == "if"} == decided
        assert f'if [ "$took" -gt {WARN_SECONDS} ]; then' in last["run"]
        assert "::warning title=${PART}::" in last["run"]


@pytest.mark.parametrize("job_name", sorted(MEASURED))
def test_the_measured_longest_time_of_each_part_stays_under_the_warning(job_name: str) -> None:
    """The longest measured time of each piece of a part, summed per job, stays under 7 minutes of its 10."""
    longest: dict[str, int] = {}
    for piece, took, run in MEASURED[job_name]:
        assert run.isdigit(), run
        longest[piece] = max(longest.get(piece, 0), took)
    assert 0 < sum(longest.values()) < WARN_SECONDS, longest
    assert sum(longest.values()) < LIGHT_MINUTES * 60


def test_the_automatic_static_run_is_light_only(files: dict[str, Any]) -> None:
    """The push run of `static` runs the Python checks alone, with no condition by branch: no `npm ci`, no web or E2E
    static check, no web consistency or UI test (ADR-1998; an ordered run of the heavy suites runs them, ADR-2559)."""
    steps = files[STATIC]["jobs"]["static"]["steps"]
    # the last step posts a dispatched run's result as its commit status and checks nothing (ADR-2111)
    assert steps[-1] == dispatch_status.light_final(STATIC, "static")
    last = steps[-2]
    assert last == {"name": "Static checks for this branch", "run": STATIC_RUN}
    commands = "\n".join(str(step.get("run") or "") for step in steps)
    for moved in ("npm", "light_consistency", "platform-static-web", "platform-static-e2e", "GITHUB_REF"):
        assert moved not in commands, moved
    assert not any("setup-node" in str(step.get("uses") or "") for step in steps)


STATIC_RUN = "make -j2 --output-sync=target PYTHON=python3 MYPY_WORKERS=2 platform-types platform-lint"
"""The only work of `static` on every event (ADR-1998): Python lint, format, migrations, Markdown and types."""


def test_no_unaccounted_automatic_or_heavy_work(files: dict[str, Any]) -> None:
    # test_ci_workflows pins the branch filters, event types and job conditions of this inventory.
    automatic = {
        name
        for name, workflow in files.items()
        if name not in ci_workflows.DISABLED
        and set(ci_workflows.events_of(workflow)) - {"workflow_call", "workflow_dispatch"}
        and not ci_workflows.is_canceller(workflow, files)
    }
    assert automatic == {CHECK, STATIC, REVIEW, OPEN, SOURCE, GATE}
    assert not ci_workflows.PLATFORM_CI
    # neither the run of every heavy suite nor the check of its results costs an event a minute (ADR-2559)
    for name in ("heavy-results.yml", "platform-heavy-results-check.yml"):
        assert set(ci_workflows.triggers(files[name])) == {"workflow_dispatch"}, name
    assert files[GATE]["permissions"]["actions"] == "read"
    assert "workflow_run.run_attempt == 1" in files[GATE]["jobs"]["gate"]["if"]
    assert "extended" not in (WORKFLOWS / REVIEW).read_text("utf-8")
    # ADR-1478: the coordinator can start both before Review 1; the gate checks the dispatch history for each and only
    # starts missing workflows (test_ci_start_rule runs the script)
    gate = files[REVIEW]["jobs"]["dispatch"]["steps"][0]["run"]
    assert gate.index("if already_dispatched(") < gate.index(
        "    dispatch(repo, workflow, branch, number, head, inputs, reporting)"
    )
    for name in (CHECK, STATIC):
        inputs = ci_workflows.triggers(files[name])["workflow_dispatch"]["inputs"]
        assert inputs["extended"]["type"] == "boolean"
        assert inputs["extended"]["default"] is False
        assert inputs["head"]["required"] is True
        # one group per workflow and ref: a newer commit cancels every job of the run (the canceller chain holds it)
        assert files[name]["concurrency"] == {
            "group": name.removesuffix(".yml") + "-${{ github.ref }}",
            "cancel-in-progress": "${{ github.event_name != 'push' || github.ref != 'refs/heads/develop' }}",
        }


@pytest.mark.parametrize(
    ("base", "checks"),
    [
        # develop has no rule file: no ruleset of develop requires a check (the correction of ADR-1921, owner order of
        # 2026-12-21; tests/platform/test_develop_merge_gate.py keeps it so)
        ("staging", ["check", "static", "release source branch", "heavy results check"]),
        ("main", ["check", "static", "release source branch", "release gate"]),
    ],
)
def test_direct_merge_protection_has_no_queue_or_base_update(base: str, checks: list[str]) -> None:
    path = ROOT / "docs/platform/runbooks/ci-rules" / f"{base}.json"
    data = json.loads(path.read_text("utf-8"))
    assert data["target"] == "branch"
    assert data["enforcement"] == "active"
    assert data["conditions"] == {"ref_name": {"include": [f"refs/heads/{base}"], "exclude": []}}
    assert not data.get("bypass_actors")
    (rule,) = data["rules"]
    assert rule["type"] == "required_status_checks"
    params = rule["parameters"]
    assert params["strict_required_status_checks_policy"] is False
    assert params["required_status_checks"] == [{"context": name, "integration_id": 15368} for name in checks]
    for name in checks:
        assert name not in PARTS.values()
