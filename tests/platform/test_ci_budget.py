"""The default CI budget (CONTRIBUTING.md, "Default CI budget"; ADR-1998, amendment on runners of their own): all
automatic CI of one push or one pull request update uses at most 10 runner-minutes in total, the running time of every
job of every workflow summed. The budget is held by measurement: `INVENTORY` names every automatic job of every event
with its longest measured running time, each event's sum stays within `BUDGET_SECONDS`, and the job `check` of
platform-pr-check warns when the jobs of its run pass the run's share. The `timeout-minutes` of every light job is a
safety net against a hung job, never the budget."""

from __future__ import annotations

import fnmatch
import json
import os
import re
import shutil
import subprocess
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
CANCEL = "ci-cancel.yml"

BUDGET_SECONDS = 600
"""All automatic CI of one push or one pull request update: at most 10 runner-minutes in total, queue time not
counted."""
SAFETY_NET_MINUTES = 10
"""The `timeout-minutes` of every light job on every event: a safety net against a hung job, never the budget. It lies
far above the longest measured healthy run of every light job (`INVENTORY`, `MEASURED`), so no healthy run is
cancelled by it. A lower limit, or an expression that lowers it for some event, fails
`test_every_light_job_has_its_safety_net_of_ten_minutes_on_every_event`."""
WARN_SECONDS = 420
"""A part that took more than 7 minutes warns in its run (its step `The time of this part`), long before its safety
net."""
MARGIN_SECONDS = 60
"""The margin the run's share keeps below what the other automatic work of its event leaves of the budget."""
PARTS = {"platform": "platform tests", "web": "web checks and release build"}
"""The parts of platform-pr-check, each a job on a runner of its own, by ID and name; no name is a required check's or
starts with `check`, `static` or a required name and ` / ` (ADR-2111 point 6, the hub's `check_matches`)."""
FINAL = "check"
"""The job after the parts: the required check, green only when every part is green."""
BUDGET_STEP = "The running time of this run against its share of the CI budget"
"""The step of the job `check` that sums the running time of the jobs of its run and warns above the run's share."""

ESTIMATE = "estimate"
"""A figure no run has measured yet, each with its basis in `ESTIMATES`; the first run after the merge measures it and
replaces it."""
PUSH_ESTIMATE = 15
"""The part `web` on a push: it starts, decides that the run does not need its work and ends within seconds."""
WEB_ESTIMATE: tuple[tuple[str, int, str], ...] = (
    ("the longest job `web checks` on a runner of its own", 169, "51618189195"),
    ("the longest job `release build` on a runner of its own, with the launcher check", 153, "51644832146"),
    ("less the launcher check, which no automatic job runs any more", -88, "51592347768"),
    ("less the setup of the second runner: job start, set up, checkout, Python, pip, Node", -32, "51644832146"),
)
"""The former estimate of the part `web` of a pull request update, which runs the web checks and then the release build
checks on one runner: the two jobs it replaced, each at its longest measurement on a runner of its own, less what left
them, each with the run that measured it. The launcher check counted with the smaller of its two measurements (88 s, not
120 s), the guard of its build with 0 s (no run measured it alone), and the second `npm ci` the release build no longer
runs with 0 s, so the estimate erred on the long side. The setup is the smaller figure of the two jobs of run
51644832146 (4 s start, 1 s set up, 12 s checkout, 3 s Python, 11 s pip, 1 s Node). The runs of the part itself
(`MEASURED`) replaced it, and stayed below it."""
ESTIMATES: dict[tuple[str, tuple[str, str]], int] = {
    (event, (CHECK, "web")): PUSH_ESTIMATE for event in ("develop", "staging", "main")
}
"""Every estimate of `INVENTORY` by event and job, with its figure; no other figure is an estimate."""
SKIPPED = "skipped"
"""A run whose job its condition skips (or a canceller, whose job takes no runner): 0 s."""
INVENTORY: dict[str, dict[tuple[str, str], tuple[int, str]]] = {
    # an update of a feature pull request: the push to its branch, the Review 1 comment and the gate's dispatch
    "pull_request": {
        (CANCEL, "cancel"): (0, SKIPPED),
        (REVIEW, "dispatch"): (13, "51537943037"),
        # with the step scripts/due_tests.py check of develop; the larger of the runs 51677963302 (273 s) and
        # 51679698191 (225 s) of the dispatched pr-check
        (CHECK, "platform"): (273, "51677963302"),
        # the part itself, which runs the web checks and the release build on one runner: the larger of the runs
        # 51677963302 (194 s) and 51679698191 (192 s); it replaced the estimate of 202 s (`WEB_ESTIMATE`)
        (CHECK, "web"): (194, "51677963302"),
        # the larger of the runs 51677963302 (9 s) and 51679698191 (8 s)
        (CHECK, "check"): (9, "51677963302"),
        # the larger of the dispatched static runs 51677967827 (111 s) and 51679701323 (86 s)
        (STATIC, "static"): (111, "51677967827"),
        # the Review 1 comment and the dispatched runs start it; its condition skips it
        (GATE, "gate"): (0, SKIPPED),
    },
    # the one job `check` of a push before the split did exactly the work of the part `platform`, with the step
    # scripts/due_tests.py check
    "develop": {
        (CHECK, "platform"): (265, "51646842928"),
        (CHECK, "web"): (PUSH_ESTIMATE, ESTIMATE),
        (CHECK, "check"): (4, "51629369440"),
        (STATIC, "static"): (109, "51639683775"),
        (OPEN, "create-release-pr"): (10, "51635180184"),
        # the release pull request into staging that the push updates
        (SOURCE, "source"): (29, "51637569614"),
        # the push runs of the light workflows start it; its condition skips every branch but staging
        (GATE, "gate"): (0, SKIPPED),
    },
    # staging and main hold the step scripts/due_tests.py check only after the next release: a push run there measures
    # it then and replaces its figure
    "staging": {
        (CHECK, "platform"): (250, "51611509571"),
        (CHECK, "web"): (PUSH_ESTIMATE, ESTIMATE),
        (CHECK, "check"): (4, "51629369440"),
        (STATIC, "static"): (109, "51639683775"),
        (OPEN, "create-release-pr"): (10, "51635180184"),
        # the release pull request into main that the push updates
        (SOURCE, "source"): (29, "51637569614"),
        # that release pull request; the push runs of the light workflows start it as well, and its condition skips
        # their first attempt
        (GATE, "gate"): (32, "51623419108"),
    },
    "main": {
        (CHECK, "platform"): (151, "51613397607"),
        (CHECK, "web"): (PUSH_ESTIMATE, ESTIMATE),
        (CHECK, "check"): (4, "51629369440"),
        (STATIC, "static"): (109, "51639683775"),
        (GATE, "gate"): (0, SKIPPED),
    },
}
"""Every automatic job of every event with its longest measured running time in seconds and the run that measured it
(the running time of the job on GitHub's run page, without queue time and without GitHub's rounding to a whole billed
minute), or an estimate of `ESTIMATES`. A longer measurement replaces its figure; a total above `BUDGET_SECONDS` is no
reason to lower an estimate or to raise the budget: work beyond the budget moves to the manual suites
(CONTRIBUTING.md)."""
SUMS = {"pull_request": 600, "develop": 432, "staging": 449, "main": 279}
"""The sum of each event, as the pull request text and CONTRIBUTING.md name it."""
PUSHES = ("develop", "staging", "main")
DISPATCHED = (CHECK, STATIC)
"""The workflows the gate `ci-after-review-1.yml` dispatches after the Review 1 comment of a head (ADR-1921)."""

MEASURED: dict[str, tuple[tuple[str, int, str], ...]] = {
    "platform": (
        ("platform tests", 273, "51677963302"),
        ("platform tests", 225, "51679698191"),
        ("platform tests", 252, "51644832146"),
        ("platform tests", 172, "51618189195"),
    ),
    "web": (
        ("web checks and release build", 194, "51677963302"),
        ("web checks and release build", 192, "51679698191"),
    ),
}
"""The longest running times of the parts measured on runners of their own, each with its run: the platform tests took
273 s, the part `web` 194 s. They show how far each part stays below its warning and its safety net; the budget is the
sum per event of `INVENTORY`."""


@pytest.fixture(scope="module")
def files() -> dict[str, Any]:
    return {p.name: yaml.safe_load(p.read_text("utf-8")) for p in WORKFLOWS.glob("*.y*ml")}


def light_jobs(files: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(name, job_name): job for name in (CHECK, STATIC) for job_name, job in files[name]["jobs"].items()}


def test_every_light_job_has_its_safety_net_of_ten_minutes_on_every_event(files: dict[str, Any]) -> None:
    """Every light job has the same safety net on every event, and none depends on the event or the input `extended`,
    which stays accepted without effect."""
    jobs = light_jobs(files)
    assert set(jobs) == {(CHECK, job) for job in (*PARTS, FINAL)} | {(STATIC, "static")}
    for key, job in jobs.items():
        assert job["timeout-minutes"] == SAFETY_NET_MINUTES, key
        assert "strategy" not in job, key
        assert "uses" not in job, key
        assert not job.get("continue-on-error"), key
    for name in (CHECK, STATIC):
        assert "${{" not in str([job["timeout-minutes"] for job in files[name]["jobs"].values()])
        assert "inputs.extended" not in (WORKFLOWS / name).read_text("utf-8")


def test_the_safety_net_lies_far_above_every_measured_healthy_run() -> None:
    """No healthy run is cancelled by the safety net: every measured running time of a light job stays under the
    warning of 7 minutes, so 3 minutes are left to the net."""
    for event, jobs in INVENTORY.items():
        for (name, job), (seconds, _run) in jobs.items():
            if name in (CHECK, STATIC):
                assert seconds < WARN_SECONDS, (event, name, job)


def test_the_parts_run_on_runners_of_their_own_and_the_last_job_decides(files: dict[str, Any]) -> None:
    """Two part jobs at once (the organization has 20 concurrent jobs), none waits for another, and the job `check`
    starts after both, so a run holds at most two runners at once."""
    jobs = files[CHECK]["jobs"]
    assert list(jobs) == [*PARTS, FINAL]
    assert len(PARTS) == 2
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
    part `web` runs both steps only where the run needs its work (its deciding step `need`)."""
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
    """The longest measured time of each piece of a part, summed per job, stays under 7 minutes, far below its safety
    net."""
    longest: dict[str, int] = {}
    for piece, took, run in MEASURED[job_name]:
        assert run.isdigit(), run
        longest[piece] = max(longest.get(piece, 0), took)
    assert 0 < sum(longest.values()) < WARN_SECONDS, longest
    assert sum(longest.values()) < SAFETY_NET_MINUTES * 60


def test_every_event_stays_within_the_budget() -> None:
    """The sum of the longest measured running times of all automatic jobs of each event stays within 10 minutes."""
    spent = {event: sum(seconds for seconds, _run in jobs.values()) for event, jobs in INVENTORY.items()}
    assert all(0 < total <= BUDGET_SECONDS for total in spent.values()), spent
    assert spent == SUMS
    # the merge queue of develop is off (ci_workflows.MERGE_QUEUE): no event starts a merge_group run; once it is on,
    # its event needs an entry here
    assert not ci_workflows.MERGE_QUEUE


def test_the_budget_test_sees_an_event_over_the_budget() -> None:
    """Mutation: one more minute of the platform tests of a pull request update crosses the budget."""
    jobs = dict(INVENTORY["pull_request"])
    seconds, run = jobs[(CHECK, "platform")]
    jobs[(CHECK, "platform")] = (seconds + 60, run)
    assert sum(value for value, _run in jobs.values()) > BUDGET_SECONDS


def test_every_figure_names_its_run() -> None:
    """A figure is a run's measurement; an estimate only where `ESTIMATES` names it with its figure; a skipped job
    0 s."""
    estimated = set()
    for event, jobs in INVENTORY.items():
        for key, (seconds, run) in jobs.items():
            if run == SKIPPED:
                assert seconds == 0, (event, key)
            elif run == ESTIMATE:
                assert ESTIMATES[(event, key)] == seconds, (event, key)
                estimated.add((event, key))
            else:
                assert run.isdigit(), (event, key)
                assert seconds > 0, (event, key)
    assert estimated == set(ESTIMATES)


def test_the_part_web_is_measured_and_its_former_estimate_erred_long() -> None:
    """The former estimate of the part `web` of a pull request update was the sum of its basis, each line a measurement
    of a run: the two jobs it replaced, at most what left them taken off (the launcher check at its smaller measurement,
    the setup of the second runner), nothing for what no run measured. The runs of the part replaced it with their
    longest time, which stayed below it."""
    assert all(run.isdigit() for _what, _seconds, run in WEB_ESTIMATE)
    added = [seconds for _what, seconds, _run in WEB_ESTIMATE if seconds > 0]
    taken = [seconds for _what, seconds, _run in WEB_ESTIMATE if seconds < 0]
    assert added == [169, 153]
    assert taken == [-88, -32]
    # the launcher check took 88 s and 120 s on its runner: the smaller one is taken off, so the estimate errs long
    assert -taken[0] == min(took for _piece, took, _run in MEASURED_LAUNCHER)
    estimate = sum(seconds for _what, seconds, _run in WEB_ESTIMATE)
    longest = max(MEASURED["web"], key=lambda piece: piece[1])
    assert INVENTORY["pull_request"][(CHECK, "web")] == (longest[1], longest[2]) == (194, "51677963302")
    assert longest[1] <= estimate == 202
    assert ("pull_request", (CHECK, "web")) not in ESTIMATES


MEASURED_LAUNCHER = (("launcher check", 120, "51547383463"), ("launcher check", 88, "51592347768"))
"""The check of the launcher, measured while it still ran automatically; no automatic job runs it any more."""


def _matches(patterns: list[str], branch: str) -> bool:
    """A branch filter as GitHub reads it: the last pattern that matches decides, `!` excludes."""
    found = False
    for pattern in patterns:
        negated = pattern.startswith("!")
        if fnmatch.fnmatchcase(branch, pattern.removeprefix("!").replace("**", "*")):
            found = not negated
    return found


def _filtered(spec: Any, branch: str) -> bool:
    spec = spec or {}
    if "branches" in spec:
        return _matches(list(spec["branches"]), branch)
    if "branches-ignore" in spec:
        return not _matches(list(spec["branches-ignore"]), branch)
    return True


def _push_starts(doc: dict[str, Any], branch: str) -> bool:
    on = ci_workflows.events_of(doc)
    return "push" in on and _filtered(on["push"], branch)


def _update_starts(doc: dict[str, Any], base: str) -> bool:
    """A new commit of a pull request into `base` (the event pull_request with the type synchronize)."""
    on = ci_workflows.events_of(doc)
    if "pull_request" not in on:
        return False
    spec = on["pull_request"] or {}
    types = spec.get("types", ["opened", "synchronize", "reopened"])
    return "synchronize" in types and _filtered(spec, base)


def started(files: dict[str, Any], event: str) -> set[str]:
    """The workflows an event starts by itself: a push to its branch, a new commit of the pull request it updates (a
    feature pull request into develop, the release pull request a push to develop or staging updates), the Review 1
    comment and the gate's dispatch of a feature pull request, and every follow-up of these runs (workflow_run)."""
    live = {
        name: doc
        for name, doc in files.items()
        if name not in ci_workflows.DISABLED and not ci_workflows.other_repository(doc)
    }
    if event == "pull_request":
        found = {name for name, doc in live.items() if _push_starts(doc, "feature") or _update_starts(doc, "develop")}
        found |= {name for name, doc in live.items() if "issue_comment" in ci_workflows.events_of(doc)}
        found |= set(DISPATCHED)
    else:
        updated = {"develop": "staging", "staging": "main"}.get(event)
        found = {
            name
            for name, doc in live.items()
            if _push_starts(doc, event) or (updated is not None and _update_starts(doc, updated))
        }
    names = {str(live[name].get("name")): name for name in found}
    for name, doc in live.items():
        followed = (ci_workflows.events_of(doc).get("workflow_run") or {}).get("workflows") or []
        if any(other in names for other in followed):
            found.add(name)
    return found


@pytest.mark.parametrize("event", sorted(INVENTORY))
def test_the_inventory_names_exactly_the_automatic_jobs_of_each_event(files: dict[str, Any], event: str) -> None:
    """Every job of every workflow the event starts is in the inventory, and nothing else: a new automatic workflow or
    job cannot be forgotten in the sum."""
    expected = {(name, job) for name in started(files, event) for job in ci_workflows.jobs_of(files[name])}
    assert set(INVENTORY[event]) == expected


def test_the_gate_dispatches_exactly_the_light_workflows(files: dict[str, Any]) -> None:
    gate = files[REVIEW]["jobs"]["dispatch"]["steps"][0]["run"]
    for name in DISPATCHED:
        assert name in gate, name


def test_the_skipped_runs_take_no_runner(files: dict[str, Any]) -> None:
    """A job counted with 0 s is a canceller's, or the release gate's, whose condition admits only the release pull
    request into main, a release record, a schedule or a dispatch on main, and a light run on staging after its first
    push attempt."""
    for event, jobs in INVENTORY.items():
        for (name, _job), (_seconds, run) in jobs.items():
            if run != SKIPPED:
                continue
            if name == GATE:
                condition = " ".join(str(files[GATE]["jobs"]["gate"]["if"]).split())
                assert "github.event.workflow_run.head_branch == 'staging'" in condition, event
                assert "<!-- A38-RELEASE-RECORD:v1 " in condition, event
                assert "github.head_ref == 'staging' && github.base_ref == 'main'" in condition, event
            else:
                assert ci_workflows.is_canceller(files[name], files), (event, name)


def share(events: tuple[str, ...]) -> int:
    """The run's share of the budget: 600 s less the longest measured other automatic work of these events and the
    margin, rounded down to a whole minute."""
    other = max(sum(s for (name, _job), (s, _run) in INVENTORY[event].items() if name != CHECK) for event in events)
    return (BUDGET_SECONDS - other - MARGIN_SECONDS) // 60 * 60


def budget_step(files: dict[str, Any]) -> dict[str, Any]:
    steps = files[CHECK]["jobs"][FINAL]["steps"]
    [step] = [step for step in steps if step.get("name") == BUDGET_STEP]
    return dict(step)


def test_the_share_of_the_run_follows_from_the_inventory(files: dict[str, Any]) -> None:
    """360 s for a dispatch and the merge queue (600 - 13 - 111 - 60 = 416, rounded down to a whole minute; 420 s
    before `static` was measured at 111 s in run 51677967827), 360 s for a push (600 - 109 - 10 - 29 - 32 - 60 on
    staging); a new measurement moves them."""
    dispatch, push = share(("pull_request",)), share(PUSHES)
    assert (dispatch, push) == (360, 360)
    step = budget_step(files)
    assert step["run"].startswith(f'share={dispatch}\nif [ "$EVENT" = push ]; then share={push}; fi\n')


def test_the_budget_step_reads_through_env_and_never_fails_the_job(files: dict[str, Any]) -> None:
    """The step runs after the verdict and before the status of a dispatched run, on every event; its values come
    through env (ADR-2111), and it posts nothing."""
    steps = files[CHECK]["jobs"][FINAL]["steps"]
    step = budget_step(files)
    assert steps.index(step) == len(steps) - 2
    assert steps[-1] == dispatch_status.light_final(CHECK, FINAL)
    assert set(step) == {"name", "env", "run"}
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}", "EVENT": "${{ github.event_name }}"}
    assert "${{" not in step["run"]
    assert "/statuses/" not in step["run"]
    assert "exit 1" not in step["run"]
    assert files[CHECK]["jobs"][FINAL]["permissions"]["actions"] == "read"


def _run_budget_step(files: dict[str, Any], tmp_path: Path, event: str, gh: str) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "gh").write_text(gh, encoding="utf-8")
    (bin_dir / "gh").chmod(0o755)
    env = {
        "PATH": f"{bin_dir}{os.pathsep}/usr/bin:/bin",
        "EVENT": event,
        "GITHUB_REPOSITORY": "example/repository",
        "GITHUB_RUN_ID": "1",
        "GITHUB_RUN_ATTEMPT": "1",
    }
    script = str(budget_step(files)["run"])
    return subprocess.run(["bash", "-e", "-c", script], env=env, capture_output=True, text=True, check=False)


@pytest.mark.parametrize(
    ("event", "took", "warns"),
    [
        ("workflow_dispatch", "360", False),
        ("workflow_dispatch", "361", True),
        ("merge_group", "361", True),
        ("push", "360", False),
        ("push", "361", True),
    ],
)
def test_the_budget_step_warns_above_the_share(
    files: dict[str, Any], tmp_path: Path, event: str, took: str, warns: bool
) -> None:
    result = _run_budget_step(files, tmp_path, event, f"#!/bin/sh\necho {took}\n")
    assert result.returncode == 0, result.stderr
    assert f"ran {took} s together" in result.stdout
    assert ("::warning title=CI budget::" in result.stdout) is warns


@pytest.mark.parametrize("gh", ["#!/bin/sh\nexit 1\n", "#!/bin/sh\necho 1.5\n", "#!/bin/sh\necho\n"])
def test_a_failed_read_leaves_the_comparison_out(files: dict[str, Any], tmp_path: Path, gh: str) -> None:
    result = _run_budget_step(files, tmp_path, "push", gh)
    assert result.returncode == 0, result.stderr
    assert "could not be read" in result.stdout
    assert "::warning" not in result.stdout


@pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq for the filter of the step")
def test_the_filter_sums_the_running_time_of_the_jobs_that_ran(files: dict[str, Any], tmp_path: Path) -> None:
    """Finished jobs count from start to end, the running job until now, a skipped one not at all."""
    match = re.search(r"--jq '(.+?)' 2> /dev/null", str(budget_step(files)["run"]), re.S)
    assert match
    jobs = {
        "jobs": [
            {"started_at": "1970-01-01T00:01:40Z", "completed_at": "1970-01-01T00:04:32Z", "conclusion": "success"},
            {"started_at": "1970-01-01T00:01:41Z", "completed_at": "1970-01-01T00:04:30Z", "conclusion": "success"},
            {"started_at": None, "completed_at": None, "conclusion": "skipped"},
            {"started_at": "1970-01-01T00:05:00Z", "completed_at": None, "conclusion": None},
        ]
    }
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps(jobs), encoding="utf-8")
    env = {**os.environ, "NOW": "310"}
    result = subprocess.run(
        ["jq", "-r", match.group(1), str(path)], env=env, capture_output=True, text=True, check=False
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(172 + 169 + 10)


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
    assert {name for jobs in INVENTORY.values() for name, _job in jobs} == automatic | {CANCEL}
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
        ("staging", ["check", "static", "release source branch"]),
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
