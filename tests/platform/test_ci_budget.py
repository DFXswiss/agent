"""The default CI budget (CONTRIBUTING.md, "Default CI budget"; ADR-1998, amendment on runners of their own): all
automatic CI of one push or one pull request update uses at most 10 runner-minutes in total, the running time of every
job of every workflow summed. The budget is held by measurement: `INVENTORY` names every automatic job of every event
with its longest measured running time, each event's sum stays within `BUDGET_SECONDS`, and the job `check` of
platform-pr-check warns when the whole event nears the budget (ADR-2775). `docs/ci-runner-budget.md` holds the same
figures for its readers, and the tests compare the two (ADR-3413). The `timeout-minutes` of every light job is a
safety net against a hung job, never the budget. The part `platform` of platform-pr-check runs the static checks with
its one setup, two parts beside it share the fast consistency tests (ADR-1998, amendment of 2027-01-02), and the light
jobs cache their Python environment and mypy's results under the scope rule of ADR-2775,
which the tests at the end of this file pin."""

from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.platform import ci_workflows, dispatch_status, doc_rows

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
far above the figure of every light job (`INVENTORY`, `MEASURED`); the one job that ran the static checks and the
consistency tests together came up to it on a slow runner (`SLOW_RUN`), which is why three parts share its work.
A lower limit, or an expression that lowers it for some event, fails
`test_every_light_job_has_its_safety_net_of_ten_minutes_on_every_event`."""
WARN_SECONDS = 420
"""A part that took more than 7 minutes warns in its run (its step `The time of this part`), long before its safety
net."""
MARGIN_SECONDS = 60
"""The margin below the budget above which the job `check` warns: it warns when the whole event passes 540 s."""
LIMIT_SECONDS = BUDGET_SECONDS - MARGIN_SECONDS
"""The job `check` warns when the whole event passes 540 s (ADR-2775)."""
PARTS = {
    "platform": "platform tests",
    "tests1": "platform consistency tests 1 of 2",
    "tests2": "platform consistency tests 2 of 2",
    "web": "web checks and release build",
}
"""The parts of platform-pr-check, each a job on a runner of its own, by ID and name; no name is a required check's or
starts with `check`, `static` or a required name and ` / ` (ADR-2111 point 6, the hub's `check_matches`)."""
TESTS = ("tests1", "tests2")
"""The parts that share the fast consistency tests, which the part `platform` ran itself before the amendment of
ADR-1998 of 2027-01-02."""
BEGIN = "begin"
BEGIN_NAME = "earlier results"
"""The job beside the parts that takes earlier results off the commit: it holds a token that writes, which no part may
have, since the parts run code of the branch."""
FINAL = "check"
"""The job after the parts: the required check, green only when every job before it is green."""
BUDGET_STEP = "The running time of this event against the CI budget"
"""The step of the job `check` that sums the running time of the whole event and warns when it nears the budget."""

ESTIMATE = "estimate"
"""A figure no run has measured yet, each with its basis in `ESTIMATES`; the first run after the merge measures it and
replaces it."""
PUSH_WEB_RUNS: dict[str, tuple[tuple[int, str], ...]] = {
    "develop": (
        (6, "53137646266"),
        (4, "53136752649"),
        (4, "53099745885"),
        (5, "53097921199"),
        (4, "53097074240"),
        (5, "53095637832"),
        (3, "53093970095"),
        (4, "53091376980"),
    ),
    "staging": (
        (4, "53136210466"),
        (6, "53133664333"),
        (3, "53132193014"),
        (3, "53130247624"),
        (4, "53038264653"),
        (5, "53036742032"),
        (4, "53011409349"),
        (3, "52998281508"),
    ),
    "main": (
        (6, "53136916783"),
        (5, "53130421270"),
        (4, "53038308496"),
        (4, "53034027455"),
        (3, "53010676386"),
        (5, "52987259274"),
        (5, "52917181710"),
        (4, "52866796801"),
    ),
}
"""The part `web` on a push, as the eight newest successful push runs of each branch measured it on GitHub's run page:
it starts, decides that the run does not need its work and ends within seconds. They replaced its former estimate of
15 s."""


def push_web(event: str) -> tuple[int, str]:
    """The figure of the part `web` on a push to `event`: the longest of its measured runs, with its run."""
    return max(PUSH_WEB_RUNS[event], key=lambda measured: measured[0])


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
STATIC_ESTIMATE = 5
"""The job `static` of platform-static on a push since ADR-2775: its head check and one shell step, no checkout and no
setup. The dispatched runs of a pull request measured 2 s (`COLD_UPDATE`); no push has run since ADR-2775."""
BEGIN_ESTIMATE = 4
"""The job `begin` on every event: the head check and a shell step, as the job `static` runs them in 2 s
(`COLD_UPDATE`), and one read of the commit's statuses with at most two posts, which the part `platform` made before. No
run has measured it yet, and the figures of the parts keep those calls, so the sums err on the long side."""
SETUP_RUN = "51644832146"
SETUP_SAVED = 31
"""The setup the static checks no longer make on a runner of their own since ADR-2775, as `SETUP_RUN` measured it for a
job of platform-pr-check: 4 s job start, 1 s set up, 12 s checkout, 3 s Python, 11 s pip."""
SAVES_ESTIMATE = 20
"""The saves of the Python environment and of mypy's cache in the part `platform` (ADR-2775) where a push run writes
them, which no push run has measured yet: a push writes mypy's cache on every head."""
LISTS_ESTIMATE = {"develop": 10}
"""The step `The two lists of the release gate` of the part `platform` (ADR-2559, amendment of 2026-12-27), which
judges both lists on develop and on a pull request; on staging and main it ends at once. `scripts/list_checks.py` took
9.6 s on one core over the whole repository; no run has measured the step yet."""
KINDS_ESTIMATE = {"develop": 27}
KINDS_RUN = "tr-20a195ed259c"
"""The check of the subscription kinds in the static checks of the part `platform` (ADR-3383), which staging and main
get with the next release: the longest of three runs of `scripts/subscription_kinds.py` on one core in the platform's
test run `KINDS_RUN`, rounded up, without the fetch of develop's history. Each run read the whole tree
and of the merge base the files it asks for, because places inherited from develop stand above the allow-list. It
counts in full although it runs beside mypy, and no run of the job has measured it yet."""
PLATFORM_BASIS: dict[str, tuple[tuple[int, str], tuple[int, str]]] = {
    "develop": ((265, "51646842928"), (109, "51639683775")),
    "staging": ((250, "51611509571"), (109, "51639683775")),
    "main": ((151, "51613397607"), (109, "51639683775")),
}
"""Per push event the longest measured part `platform` and the longest measured job `static` before ADR-2775, each with
its run: the part `platform` runs the static checks since then, and the consistency tests, nearly all of the part
before, run in the parts `TESTS` since the amendment of ADR-1998 of 2027-01-02."""
STATIC_BASIS = (109, "51639683775")
"""The job `static` before ADR-2775 with its setup, the basis of the part `platform` on every event."""
SLOW_RUN = "53222242515"
SLOW_STEPS: tuple[tuple[str, int], ...] = (
    ("`The fast consistency tests of the platform`", 380),
    ("`Static checks for this branch`", 134),
    ("`The two lists of the release gate`, not finished", 56),
    ("The whole job `platform tests`, cancelled by its safety net", 603),
)
"""The one job `platform tests` of `SLOW_RUN`, before the consistency tests left it: nothing in it was red. The runs of
that day took far more than the figures of `INVENTORY` on a slow runner, so an update there passes the budget before the
split and after it; docs/ci-runner-budget.md says so beside the sums ("Slow runners")."""


def platform_estimate(event: str) -> int:
    """The part `platform` of a cold run: the static checks with their setup, the saves of the caches, and on a push the
    step of the two lists and the check of the subscription kinds, which the sum of a pull request update leaves out
    and its test names (`test_the_cold_update_passes_the_warning_and_its_later_steps_the_budget`)."""
    steps = LISTS_ESTIMATE.get(event, 0) + KINDS_ESTIMATE.get(event, 0)
    return STATIC_BASIS[0] + SAVES_ESTIMATE + steps


def share_estimate(event: str) -> int:
    """Each of the parts `TESTS`: half of what the one job took besides the work the part `platform` keeps, rounded up,
    and a setup of its own. What the guards and the Markdown checks took stays in it, so it errs on the long side."""
    if event == "pull_request":
        # this run held the static checks and the saves in the job already
        work = COLD_UPDATE[(CHECK, "platform")][0] - STATIC_BASIS[0] - SAVES_ESTIMATE
    else:
        work = PLATFORM_BASIS[event][0][0] - SETUP_SAVED
    return -(-work // len(TESTS)) + SETUP_SAVED


WEB_UPDATE = (194, "51677963302")
"""The longest measured part `web` of a pull request update before ADR-2775 (`MEASURED`), which installed neither
`login` nor the cached environment."""
COLD_UPDATE: dict[tuple[str, str], tuple[int, str]] = {
    (CHECK, "platform"): (308, "51930691708"),
    (CHECK, "web"): (166, "51930691708"),
    (STATIC, "static"): (2, "51930693701"),
}
"""The jobs of a pull request update that ADR-2775 changed, cold: the longer of the two dispatches of the hub on its
branch with no cache from before, each with its run. Run 51930691708 at 7e93b781 measured the part `platform` at 308 s
and the part `web` at 166 s, and its run of platform-static 51930693701 the job `static` at 2 s; run 51934542603 at
1cab3c27 measured 278 s and 152 s, and its run of platform-static 51934544641 2 s. The part `platform` of 51930691708
ended red at its last step, `scripts/due_tests.py check` (a stale row), after every test had run, so it saved no cache
and the run at 1cab3c27 was cold too; that run passed and measured the saves of both caches. `INVENTORY` keeps the
longest measurement of every job: its cold runs since ADR-2775 took at most 166 s, so the part `web` keeps its longest
run before it, 194 s (`WEB_UPDATE`). The job `static` (111 s before) took a new figure although a shorter measurement
never lowers one: it changed in kind with ADR-2775 and runs no check any more. The part `platform` of these runs still
ran the consistency tests; its 308 s are the basis of the three estimates that replaced it (`share_estimate`)."""
WARM_UPDATE: dict[tuple[str, str], tuple[int, str]] = {
    (CHECK, "platform"): (193, "51945072520"),
    (CHECK, "web"): (150, "51945072520"),
    (CHECK, "check"): (6, "51945072520"),
    (STATIC, "static"): (2, "51945074512"),
}
"""The warm pull request update of ADR-2775: the dispatch at 4a30657d restored the caches the run 51934542603 at
1cab3c27 had saved. 351 s of jobs, 364 s with the gate's dispatch; named beside the cold figures of the same jobs, when
the part `platform` still ran the consistency tests."""
ESTIMATES: dict[tuple[str, tuple[str, str]], int] = {
    **{(event, (CHECK, "platform")): platform_estimate(event) for event in ("pull_request", *PLATFORM_BASIS)},
    **{(event, (CHECK, job)): share_estimate(event) for event in ("pull_request", *PLATFORM_BASIS) for job in TESTS},
    **{(event, (STATIC, "static")): STATIC_ESTIMATE for event in PLATFORM_BASIS},
    **{(event, (CHECK, BEGIN)): BEGIN_ESTIMATE for event in ("pull_request", *PLATFORM_BASIS)},
}
"""Every estimate of `INVENTORY` by event and job, with its figure; no other figure is an estimate. The job `begin` and
the three parts that share the former part `platform` are estimates on every event until their first runs, the job
`static` on a push, whose runs since ADR-2775 this file has not taken in yet; the part `web` of a push is measured
(`PUSH_WEB_RUNS`). The other jobs of the pull request update are measured cold (`COLD_UPDATE`) and warm (`WARM_UPDATE`,
the run of the next head of the branch of ADR-2775; docs/ci-runner-budget.md, "Warm pull request update")."""
SKIPPED = "skipped"
"""A run whose job its condition skips (or a canceller, whose job takes no runner): 0 s."""
INVENTORY: dict[str, dict[tuple[str, str], tuple[int, str]]] = {
    # an update of a feature pull request: the push to its branch, the Review 1 comment and the gate's dispatch
    "pull_request": {
        (CANCEL, "cancel"): (0, SKIPPED),
        (REVIEW, "dispatch"): (13, "51537943037"),
        (CHECK, BEGIN): (BEGIN_ESTIMATE, ESTIMATE),
        # the three parts that share the one job of the cold run 51930691708 (308 s, `COLD_UPDATE`), two setups more
        (CHECK, "platform"): (platform_estimate("pull_request"), ESTIMATE),
        **{(CHECK, job): (share_estimate("pull_request"), ESTIMATE) for job in TESTS},
        # the part itself, which runs the web checks and the release build on one runner: the longest of the runs
        # 51677963302 (194 s) and 51679698191 (192 s) before ADR-2775 and the cold runs 51930691708 (166 s) and
        # 51934542603 (152 s) since, with the extra `login` and the cached environment
        (CHECK, "web"): WEB_UPDATE,
        # the longest of the runs 51677963302 (9 s), 51679698191 (8 s), 51934542603 (6 s) and 51930691708 (4 s)
        (CHECK, "check"): (9, "51677963302"),
        # its head check and one shell step since ADR-2775: the runs 51930693701 and 51934544641 (2 s each)
        (STATIC, "static"): COLD_UPDATE[(STATIC, "static")],
    },
    # the one job `check` of a push before the first split did the work of the parts `platform` and `TESTS`, with the
    # step scripts/due_tests.py check but without the static checks (`PLATFORM_BASIS`)
    "develop": {
        (CHECK, BEGIN): (BEGIN_ESTIMATE, ESTIMATE),
        (CHECK, "platform"): (platform_estimate("develop"), ESTIMATE),
        **{(CHECK, job): (share_estimate("develop"), ESTIMATE) for job in TESTS},
        (CHECK, "web"): push_web("develop"),
        (CHECK, "check"): (4, "51629369440"),
        (STATIC, "static"): (STATIC_ESTIMATE, ESTIMATE),
        (OPEN, "create-release-pr"): (10, "51635180184"),
        # the release pull request into staging that the push updates
        (SOURCE, "source"): (29, "51637569614"),
        # the gate the automation dispatches where this push has it open the release pull request into main (`started`)
        (GATE, "gate"): (40, "52480487882"),
    },
    # staging and main hold the step scripts/due_tests.py check only after the next release: a push run there measures
    # it then and replaces its figure
    "staging": {
        (CHECK, BEGIN): (BEGIN_ESTIMATE, ESTIMATE),
        (CHECK, "platform"): (platform_estimate("staging"), ESTIMATE),
        **{(CHECK, job): (share_estimate("staging"), ESTIMATE) for job in TESTS},
        (CHECK, "web"): push_web("staging"),
        (CHECK, "check"): (4, "51629369440"),
        (STATIC, "static"): (STATIC_ESTIMATE, ESTIMATE),
        (OPEN, "create-release-pr"): (10, "51635180184"),
        # the release pull request into main that the push updates
        (SOURCE, "source"): (29, "51637569614"),
        # that release pull request; the run's second attempt, which the former limit of 32 s ended before a verdict
        (GATE, "gate"): (40, "52480487882"),
    },
    "main": {
        (CHECK, BEGIN): (BEGIN_ESTIMATE, ESTIMATE),
        (CHECK, "platform"): (platform_estimate("main"), ESTIMATE),
        **{(CHECK, job): (share_estimate("main"), ESTIMATE) for job in TESTS},
        (CHECK, "web"): push_web("main"),
        (CHECK, "check"): (4, "51629369440"),
        (STATIC, "static"): (STATIC_ESTIMATE, ESTIMATE),
    },
}
"""Every automatic job of every event with its longest measured running time in seconds and the run that measured it
(the running time of the job on GitHub's run page, without queue time and without GitHub's rounding to a whole billed
minute), or an estimate of `ESTIMATES`. A longer measurement replaces its figure; a total above `BUDGET_SECONDS` is no
reason to lower an estimate or to raise the budget: work beyond the budget moves to the heavy test runs
(CONTRIBUTING.md)."""
REPEATED: dict[str, tuple[str, str]] = {"develop": (SOURCE, "source")}
"""The job an event runs a second time, which counts with its figure of `INVENTORY` once more: a push to develop that
has the automation open both release pull requests dispatches the release source check for each of them (ADR-1821
section 15). The step `BUDGET_STEP` counts it once: it only warns."""


def repeated_seconds(event: str) -> int:
    """The figure of the job `event` runs a second time; 0 where there is none."""
    return INVENTORY[event][REPEATED[event]][0] if event in REPEATED else 0


SUMS = {"pull_request": 593, "develop": 589, "staging": 509, "main": 330}
"""The sum of each event, as docs/ci-runner-budget.md names it, with the job of `REPEATED`, each of a cold run and
partly estimated. Two setups more than before the amendment of ADR-1998 of 2027-01-02 stand in each."""
PUSHES = ("develop", "staging", "main")
DISPATCHED = (CHECK, STATIC)
"""The workflows the gate `ci-after-review-1.yml` dispatches after the Review 1 comment of a head (ADR-1921)."""

MEASURED: dict[str, tuple[tuple[str, int, str], ...]] = {
    "platform": (
        ("platform tests", 308, "51930691708"),
        ("platform tests", 278, "51934542603"),
        ("platform tests", 273, "51677963302"),
        ("platform tests", 225, "51679698191"),
        ("platform tests", 252, "51644832146"),
        ("platform tests", 172, "51618189195"),
    ),
    "web": (
        ("web checks and release build", 166, "51930691708"),
        ("web checks and release build", 152, "51934542603"),
        ("web checks and release build", 194, "51677963302"),
        ("web checks and release build", 192, "51679698191"),
    ),
}
"""The longest running times of the parts measured on runners of their own until ADR-2775, each with its run: the
platform tests took 308 s with the static checks since ADR-2775 (273 s before), while they still ran the consistency
tests, the part `web` 194 s before ADR-2775 and 166 s since. The budget is the sum per event of `INVENTORY`."""


@pytest.fixture(scope="module")
def files() -> dict[str, Any]:
    return {p.name: yaml.safe_load(p.read_text("utf-8")) for p in WORKFLOWS.glob("*.y*ml")}


def light_jobs(files: dict[str, Any]) -> dict[tuple[str, str], dict[str, Any]]:
    return {(name, job_name): job for name in (CHECK, STATIC) for job_name, job in files[name]["jobs"].items()}


def test_every_light_job_has_its_safety_net_of_ten_minutes_on_every_event(files: dict[str, Any]) -> None:
    """Every light job has the same safety net on every event, and none depends on the event or the input `extended`,
    which stays accepted without effect."""
    jobs = light_jobs(files)
    assert set(jobs) == {(CHECK, job) for job in (BEGIN, *PARTS, FINAL)} | {(STATIC, "static")}
    for key, job in jobs.items():
        assert job["timeout-minutes"] == SAFETY_NET_MINUTES, key
        assert "strategy" not in job, key
        assert "uses" not in job, key
        assert not job.get("continue-on-error"), key
    for name in (CHECK, STATIC):
        assert "${{" not in str([job["timeout-minutes"] for job in files[name]["jobs"].values()])
        assert "inputs.extended" not in (WORKFLOWS / name).read_text("utf-8")


def test_the_safety_net_lies_far_above_every_measured_healthy_run() -> None:
    """No healthy run is cancelled by the safety net: every figure of a light job stays under the warning of 7 minutes,
    so 3 minutes are left to the net. Also the slowest run measured, whose one job the net cancelled, leaves no part
    near it: its consistency tests in halves, and the rest of its work, each with the setup of a part."""
    for event, jobs in INVENTORY.items():
        for (name, job), (seconds, _run) in jobs.items():
            if name in (CHECK, STATIC):
                assert seconds < WARN_SECONDS, (event, name, job)
    tests, *_others, (_whole, cancelled) = SLOW_STEPS
    assert cancelled >= SAFETY_NET_MINUTES * 60
    assert tests[1] / len(TESTS) + SETUP_SAVED <= 300
    assert cancelled - tests[1] <= 300


def test_the_parts_run_on_runners_of_their_own_and_the_last_job_decides(files: dict[str, Any]) -> None:
    """Four part jobs at once and beside them the job `begin` for seconds (the organization has 20 concurrent jobs),
    none waits for another, and the job `check` starts after all, so a run holds at most five runners at once."""
    jobs = files[CHECK]["jobs"]
    assert list(jobs) == [BEGIN, *PARTS, FINAL]
    assert len(PARTS) == 4
    for job_name, name in {BEGIN: BEGIN_NAME, **PARTS}.items():
        assert jobs[job_name]["name"] == name
        assert "needs" not in jobs[job_name]
        assert not name.startswith(("check", "static")), name
        assert " / " not in name, name
    assert jobs[FINAL]["needs"] == [BEGIN, *PARTS]
    assert "name" not in jobs[FINAL]
    assert jobs[FINAL]["if"].startswith("always() && (")
    assert len(files[STATIC]["jobs"]) == 1


def test_each_part_says_its_time_and_warns_over_seven_minutes(files: dict[str, Any]) -> None:
    """Each part notes its start right after the checkout and says its time last; over `WARN_SECONDS` it warns.
    The part `web` runs both steps only where the run needs its work (its deciding step `need`)."""
    for job_name, name in PARTS.items():
        steps = files[CHECK]["jobs"][job_name]["steps"]
        start = {"name": "The start of this part", "run": 'echo "PART_START=$(date -u +%s)" >> "$GITHUB_ENV"'}
        decided = {"if": "steps.need.outputs.needed == 'yes'"} if job_name == "web" else {}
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


def total_of(seconds: Iterable[object]) -> int:
    """The sum of the running times of an event's jobs; an unknown time is an error and never counts as 0."""
    total = 0
    for value in seconds:
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            raise ValueError(f"no measured runner time: {value}")
        total += value
    return total


def within_budget(total: int) -> bool:
    return 0 < total <= BUDGET_SECONDS


def test_600_seconds_pass_601_fail_and_an_unknown_time_never_counts() -> None:
    assert within_budget(total_of([300, 300]))
    assert not within_budget(total_of([300, 301]))
    # an event without a measured time proves nothing
    assert not within_budget(total_of([]))
    for unknown in (None, 1.5, -1, True, "300"):
        with pytest.raises(ValueError, match="no measured runner time"):
            total_of([300, unknown])


def test_every_event_stays_within_the_budget() -> None:
    """The sum of the longest measured running times of all automatic jobs of each event stays within 10 minutes, the
    job an event runs a second time counted twice."""
    spent = {
        event: total_of([*(seconds for seconds, _run in jobs.values()), repeated_seconds(event)])
        for event, jobs in INVENTORY.items()
    }
    assert all(within_budget(total) for total in spent.values()), spent
    assert spent == SUMS
    # the merge queue of develop is off (ci_workflows.MERGE_QUEUE): no event starts a merge_group run; once it is on,
    # its event needs an entry here
    assert not ci_workflows.MERGE_QUEUE


def test_the_budget_test_sees_an_event_over_the_budget() -> None:
    """Mutation: the platform tests of a pull request update longer by the room the event leaves and one second cross
    the budget."""
    jobs = dict(INVENTORY["pull_request"])
    seconds, run = jobs[(CHECK, "platform")]
    room = BUDGET_SECONDS - SUMS["pull_request"]
    assert room == 7
    jobs[(CHECK, "platform")] = (seconds + room + 1, run)
    assert not within_budget(total_of(value for value, _run in jobs.values()))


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
    assert (longest[1], longest[2]) == WEB_UPDATE == (194, "51677963302")
    assert longest[1] <= estimate == 202
    # since ADR-2775 the part installs `login` as well and restores the cached environment; its cold runs since then
    # stayed below the longest run before it, which stays its figure: a longer measurement replaces a figure, a shorter
    # one never lowers it
    assert COLD_UPDATE[(CHECK, "web")] == (166, "51930691708")
    since = [took for _piece, took, run in MEASURED["web"] if run in ("51930691708", "51934542603")]
    assert max(since) == 166 < WEB_UPDATE[0]
    assert INVENTORY["pull_request"][(CHECK, "web")] == WEB_UPDATE


@pytest.mark.parametrize("event", PUSHES)
def test_the_part_web_of_a_push_is_its_longest_measured_run(event: str) -> None:
    """The part `web` of a push carries the longest of the measured push runs of its branch, each a run of its own, and
    no estimate any more; every one of them stayed below the former estimate of 15 s."""
    runs = PUSH_WEB_RUNS[event]
    assert len({run for _seconds, run in runs}) == len(runs)
    assert all(run.isdigit() and 0 < seconds < 15 for seconds, run in runs)
    assert INVENTORY[event][(CHECK, "web")] == push_web(event)
    assert push_web(event)[0] == max(seconds for seconds, _run in runs)
    assert (event, (CHECK, "web")) not in ESTIMATES
    assert set(PUSH_WEB_RUNS) == set(PUSHES)


def test_the_cold_update_is_measured_with_the_longest_run_of_each_job() -> None:
    """ADR-2775: the cold dispatches of its branch measured the jobs it changed; each figure is the longest of them,
    with its run. The part `platform` ran the consistency tests then, so its measurement is the basis of the estimates
    of the three parts that share its work, which hold all of it and two setups more."""
    assert COLD_UPDATE == {
        (CHECK, "platform"): (308, "51930691708"),
        (CHECK, "web"): (166, "51930691708"),
        (STATIC, "static"): (2, "51930693701"),
    }
    assert INVENTORY["pull_request"][(STATIC, "static")] == COLD_UPDATE[(STATIC, "static")]
    before = COLD_UPDATE[(CHECK, "platform")]
    assert before == max(((took, run) for _piece, took, run in MEASURED["platform"]), key=lambda measured: measured[0])
    shared = sum(INVENTORY["pull_request"][(CHECK, job)][0] for job in ("platform", *TESTS))
    assert 0 <= shared - (before[0] + len(TESTS) * SETUP_SAVED) < len(TESTS)
    # the job `begin` and the three parts are new, so no run has measured them yet
    estimated = {key for event, key in ESTIMATES if event == "pull_request"}
    assert estimated == {(CHECK, job) for job in (BEGIN, "platform", *TESTS)}


def cold_before(key: tuple[str, str]) -> tuple[int, str]:
    """The cold figure of a job of `WARM_UPDATE` as it was then: the part `platform` with the consistency tests."""
    return COLD_UPDATE[key] if key == (CHECK, "platform") else INVENTORY["pull_request"][key]


def test_the_warm_update_is_named_beside_the_cold_figures_and_changes_none() -> None:
    """ADR-2775: the warm run took 351 s of jobs, 364 s with the gate's dispatch; every job of it stays at or below its
    cold figure of the same time (`cold_before`), so it changes no figure and no sum."""
    jobs = INVENTORY["pull_request"]
    assert sum(seconds for seconds, _run in WARM_UPDATE.values()) == 351
    assert 351 + jobs[(REVIEW, "dispatch")][0] == 364
    for key, (seconds, run) in WARM_UPDATE.items():
        assert run.isdigit(), key
        assert seconds <= cold_before(key)[0], key
        assert cold_before(key)[1] != run, key


@pytest.mark.parametrize("event", sorted(PLATFORM_BASIS))
def test_the_three_parts_of_a_push_hold_the_work_of_the_two_measured_jobs(event: str) -> None:
    """On a push the three parts hold both measured jobs, the saves of a cold run, the two lists and the check of the
    kinds, with one setup more than the two jobs had. Their figures are estimates until a push run measures them, and
    each stays under 5 minutes, half of its safety net."""
    (part, run), static = PLATFORM_BASIS[event]
    assert run.isdigit()
    assert static == STATIC_BASIS
    assert static[1].isdigit()
    steps = SAVES_ESTIMATE + LISTS_ESTIMATE.get(event, 0) + KINDS_ESTIMATE.get(event, 0)
    figures = [INVENTORY[event][(CHECK, job)] for job in ("platform", *TESTS)]
    assert 0 <= sum(seconds for seconds, _run in figures) - (part + static[0] + SETUP_SAVED + steps) < len(TESTS)
    assert all(run == ESTIMATE and seconds <= SAFETY_NET_MINUTES * 60 / 2 for seconds, run in figures)
    assert INVENTORY[event][(STATIC, "static")] == (STATIC_ESTIMATE, ESTIMATE)
    assert set(PLATFORM_BASIS) == set(PUSHES)


BUDGET_DOC = ROOT / "docs" / "ci-runner-budget.md"
"""The file every reader takes the figures from (docs/a38.md, "Pull request quality rules", rule 7). Its tables hold the
constants of this file and nothing else, so the two never differ (`doc_problems`)."""
EVENT_NAMES = {
    "pull_request": "Feature pull request update after Review 1",
    "develop": "Push to `develop`",
    "staging": "Push to `staging`",
    "main": "Push to `main`",
}
Rows = list[tuple[str, ...]]


def run_link(run: str) -> str:
    return f"[{run}](https://github.com/DFXswiss/agent/actions/runs/{run})"


def basis_cell(run: str) -> str:
    """The cell that says where a figure of `INVENTORY` comes from: its run, or that it is none."""
    said = {SKIPPED: "skipped, takes no runner", ESTIMATE: "estimate, [basis](#basis-of-the-estimates)"}
    return said.get(run) or run_link(run)


def job_cell(job: str) -> str:
    return f"`{ {BEGIN: BEGIN_NAME, **PARTS}.get(job, job) }`"


def documented() -> list[tuple[str, tuple[str, ...], Rows]]:
    """Every table with figures `BUDGET_DOC` holds: its heading, its headers and its rows, all from the constants of
    this file."""
    update = INVENTORY["pull_request"]
    cold_sum = sum(cold_before(key)[0] for key in WARM_UPDATE)
    warm_sum = sum(seconds for seconds, _run in WARM_UPDATE.values())
    dispatch = update[(REVIEW, "dispatch")][0]
    return [
        (
            "## Limits",
            ("Limit", "Seconds", "What it means"),
            [
                (
                    "Budget",
                    str(BUDGET_SECONDS),
                    "All automatic jobs of one push or one pull request update together take at most"
                    f" {BUDGET_SECONDS // 60} runner-minutes.",
                ),
                (
                    "Warning of `check`",
                    str(LIMIT_SECONDS),
                    "The job `check` warns when the whole event passes it, and never fails or cancels a job for it.",
                ),
                (
                    "Warning of a part",
                    str(WARN_SECONDS),
                    f"A part of `platform-pr-check` that takes longer than {WARN_SECONDS // 60} minutes warns in its"
                    " run.",
                ),
                (
                    "Safety net",
                    str(SAFETY_NET_MINUTES * 60),
                    f"`timeout-minutes: {SAFETY_NET_MINUTES}` of every light job stops a hung one; it is not the"
                    " budget.",
                ),
            ],
        ),
        ("## Sum per event", ("Event", "Seconds"), [(EVENT_NAMES[event], str(total)) for event, total in SUMS.items()]),
        (
            "## Seconds per job",
            ("Event", "Workflow", "Job", "Seconds", "Run or basis"),
            [
                (EVENT_NAMES[event], f"`{workflow}`", job_cell(job), str(seconds), basis_cell(run))
                for event, jobs in INVENTORY.items()
                for (workflow, job), (seconds, run) in jobs.items()
            ],
        ),
        (
            "## Seconds per job",
            ("Job that runs a second time", "Event of both runs", "Seconds more", "Run of its figure"),
            [
                (job_cell(key[1]), EVENT_NAMES[event], str(repeated_seconds(event)), run_link(INVENTORY[event][key][1]))
                for event, key in REPEATED.items()
            ],
        ),
        (
            "## Basis of the estimates",
            ("Term of an estimate", "Seconds", "Basis"),
            [
                (
                    f"{job_cell('static')} on a push",
                    str(STATIC_ESTIMATE),
                    "One head check and one shell step, without checkout or setup.",
                ),
                (
                    f"{job_cell(BEGIN)} on every event",
                    str(BEGIN_ESTIMATE),
                    "Typical: the head check, one read of the statuses, at most two posts, no checkout.",
                ),
                (
                    "Setup of a part",
                    str(SETUP_SAVED),
                    f"measured by run {run_link(SETUP_RUN)}",
                ),
                (
                    "Static checks with their setup",
                    str(STATIC_BASIS[0]),
                    f"measured by run {run_link(STATIC_BASIS[1])}",
                ),
                (
                    "The former one job `platform tests` of a pull request update",
                    str(COLD_UPDATE[(CHECK, "platform")][0]),
                    f"measured by run {run_link(COLD_UPDATE[(CHECK, 'platform')][1])}",
                ),
                (
                    "Saves of the two caches",
                    str(SAVES_ESTIMATE),
                    "an allowance for the Python environment and mypy's results",
                ),
                *(
                    (
                        f"The two lists of the release gate on a push to `{event}`",
                        str(seconds),
                        "`scripts/list_checks.py` over the whole repository on one core, not measured by a run yet",
                    )
                    for event, seconds in LISTS_ESTIMATE.items()
                ),
                *(
                    (
                        f"The check of the subscription kinds on a push to `{event}`",
                        str(seconds),
                        f"`scripts/subscription_kinds.py` on one core, measured by test run {KINDS_RUN};"
                        " no run of the job yet",
                    )
                    for event, seconds in KINDS_ESTIMATE.items()
                ),
            ],
        ),
        (
            "## Basis of the estimates",
            (
                "Pushed branch",
                "Platform tests before",
                "Run of the platform tests",
                "Estimate of `platform tests`",
                "Estimate of each part of the consistency tests",
            ),
            [
                (f"`{event}`", str(part), run_link(run), str(platform_estimate(event)), str(share_estimate(event)))
                for event, ((part, run), _static) in PLATFORM_BASIS.items()
            ],
        ),
        (
            "## Slow runners",
            ("Work in the former one job", "Seconds", "Run"),
            [(what, str(seconds), run_link(SLOW_RUN)) for what, seconds in SLOW_STEPS],
        ),
        (
            "## Warm pull request update",
            ("Job of the update", "Cold", "Warm", "Run of the warm figure"),
            [
                *(
                    (job_cell(key[1]), str(cold_before(key)[0]), str(seconds), run_link(run))
                    for key, (seconds, run) in WARM_UPDATE.items()
                ),
                ("Sum of these jobs", str(cold_sum), str(warm_sum), ""),
                ("Sum with `dispatch`", str(cold_sum + dispatch), str(warm_sum + dispatch), ""),
            ],
        ),
    ]


def example_lines() -> tuple[str, str]:
    """The runs the example of `BUDGET_DOC` reads and the total it gives: the warm pull request update."""
    runs = " ".join(sorted({run for _seconds, run in WARM_UPDATE.values()}))
    total = sum(seconds for seconds, _run in WARM_UPDATE.values())
    return f"for run in {runs}; do", f"The result is {total} runner-seconds."


def section(text: str, heading: str) -> str:
    """The text under `heading` up to the next heading of level 2 or 3; empty where the heading is missing."""
    _before, _heading, rest = text.partition(f"\n{heading}\n")
    return re.split(r"\n#{2,3} ", rest, maxsplit=1)[0]


def stated_seconds(text: str) -> list[str]:
    """Every number of seconds the prose of `text` states. The tables and the lines of the example are compared with the
    constants of this file, so they do not count, and neither do code blocks and link targets."""
    text = re.sub(r"^```.*?^```$", "", text, flags=re.MULTILINE | re.DOTALL)
    compared = example_lines()
    prose = "\n".join(line for line in text.splitlines() if not line.startswith("|") and line not in compared)
    prose = re.sub(r"\]\([^)]*\)", "]", prose)
    return re.findall(r"\b\d+(?:[.,]\d+)?[\s-]*(?:runner-)?(?:s|sec|seconds?)\b", prose, flags=re.IGNORECASE)


def doc_problems(path: Path) -> list[str]:
    """What `path` says otherwise than the constants of this file: a missing file, every table and line of the example
    that differs, with a row too few or too many as well, and every number of seconds its prose states, which nothing
    would compare."""
    if not path.is_file():
        return [f"{path.name} is missing"]
    text = path.read_text("utf-8")
    found = []
    for heading, headers, rows in documented():
        entries = doc_rows.entries(section(text, heading), headers[0], headers[1:])
        named = [tuple(doc_rows.cells(entry, headers)) for entry in entries]
        if named != rows:
            found.append(f"{heading}, {headers[0]}: {named} instead of {rows}")
    lines = text.splitlines()
    found += [f"missing line: {line}" for line in example_lines() if line not in lines]
    return found + [f"seconds in the prose: {figure}" for figure in stated_seconds(text)]


def test_the_budget_document_holds_exactly_these_figures() -> None:
    """docs/a38.md, rule 7: every limit, every sum, every automatic job of every event with its run or its basis, the
    estimates and the warm update stand in the document as they stand here."""
    assert doc_problems(BUDGET_DOC) == []


def test_a_missing_budget_document_is_found(tmp_path: Path) -> None:
    assert doc_problems(tmp_path / "ci-runner-budget.md") == ["ci-runner-budget.md is missing"]


@pytest.mark.parametrize(
    ("heading", "headers", "rows"),
    documented(),
    ids=[headers[0] for _heading, headers, _rows in documented()],
)
def test_every_changed_missing_or_added_row_of_the_budget_document_is_found(
    tmp_path: Path, heading: str, headers: tuple[str, ...], rows: Rows
) -> None:
    """Mutation: each row of the real document left out, written twice or with another value in any of its cells is a
    problem of exactly its table."""
    lines = BUDGET_DOC.read_text("utf-8").split("\n")
    changed = tmp_path / "ci-runner-budget.md"

    def problems(at: int, *instead: str) -> list[str]:
        changed.write_text("\n".join([*lines[:at], *instead, *lines[at + 1 :]]), encoding="utf-8")
        return doc_problems(changed)

    for row in rows:
        start = f"| {' | '.join(row)}".rstrip()
        [at] = [number for number, line in enumerate(lines) if line.startswith(f"{start} |")]
        rest = lines[at][len(start) :]
        others = [(*row[:cell], f"{row[cell]}1", *row[cell + 1 :]) for cell in range(len(row))]
        mutations: Rows = [(), (lines[at], lines[at])]
        mutations += [(f"| {' | '.join(other)}{rest}",) for other in others]
        for instead in mutations:
            [problem] = problems(at, *instead)
            assert problem.startswith(f"{heading}, {headers[0]}: "), (row, instead)
        assert problems(at, lines[at]) == []


def test_a_lost_heading_and_another_example_are_found(tmp_path: Path) -> None:
    """Mutation: without its heading a table is not found, and the example names the runs and the total of
    `WARM_UPDATE`."""
    text = BUDGET_DOC.read_text("utf-8")
    changed = tmp_path / "ci-runner-budget.md"
    changed.write_text(text.replace("\n## Sum per event\n", "\n"), encoding="utf-8")
    [problem] = doc_problems(changed)
    assert problem.startswith("## Sum per event, Event: [] instead of ")
    for line in example_lines():
        changed.write_text(text.replace(f"{line}\n", ""), encoding="utf-8")
        assert doc_problems(changed) == [f"missing line: {line}"]


@pytest.mark.parametrize("figure", ["10 s", "10 seconds", "9.6 seconds", "10 runner-seconds"])
def test_seconds_stated_in_the_prose_of_the_budget_document_are_found(tmp_path: Path, figure: str) -> None:
    """Mutation: the sentence on the two lists states its estimate itself again instead of naming the table, where the
    figure is compared with `LISTS_ESTIMATE`."""
    text = BUDGET_DOC.read_text("utf-8")
    pointer = "With the estimates of both in [Basis of the estimates](#basis-of-the-estimates) the sum"
    assert text.count(pointer) == 1
    changed = tmp_path / "ci-runner-budget.md"
    changed.write_text(text.replace(pointer, f"With about {figure} of both the sum"), encoding="utf-8")
    assert doc_problems(changed) == [f"seconds in the prose: {figure}"]


def test_the_contributing_guide_points_to_the_budget_document_and_repeats_no_figure() -> None:
    """The figures have one place a reader looks at: the section "Default CI budget" links the document and names no
    seconds of its own."""
    text = section((ROOT / "CONTRIBUTING.md").read_text("utf-8"), "### Default CI budget")
    assert "](docs/ci-runner-budget.md)" in text
    assert re.findall(r"\b\d+ s\b|\b\d+ seconds\b", text) == []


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
    comment and the gate's dispatch of a feature pull request, and every follow-up of these runs (workflow_run). A push
    to develop also starts the release gate: the automation it starts may open the release pull request into main and
    then dispatches the gate for it (ADR-1821 section 15)."""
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
        if event == "develop" and OPEN in found:
            found.add(GATE)
    names = {str(live[name].get("name")): name for name in found}
    for name, doc in live.items():
        followed = (ci_workflows.events_of(doc).get("workflow_run") or {}).get("workflows") or []
        if any(other in names for other in followed):
            found.add(name)
    return found


def automatic_jobs(files: dict[str, Any], event: str) -> set[tuple[str, str]]:
    """Every job of every workflow the event starts."""
    return {(name, job) for name in started(files, event) for job in ci_workflows.jobs_of(files[name])}


@pytest.mark.parametrize("event", sorted(INVENTORY))
def test_the_inventory_names_exactly_the_automatic_jobs_of_each_event(files: dict[str, Any], event: str) -> None:
    """Every job of every workflow the event starts is in the inventory, and nothing else: a new automatic workflow or
    job cannot be forgotten in the sum."""
    assert set(INVENTORY[event]) == automatic_jobs(files, event)


def test_a_new_workflow_on_a_push_to_develop_is_missing_in_the_inventory(files: dict[str, Any]) -> None:
    """Mutation: a workflow nobody measured starts on a push to develop and stands out against the inventory."""
    new = {"name": "new", "on": {"push": {"branches": ["develop"]}}, "jobs": {"a": {}}}
    found = automatic_jobs({**files, "new.yml": new}, "develop")
    assert found - set(INVENTORY["develop"]) == {("new.yml", "a")}


def test_the_gate_dispatches_exactly_the_light_workflows(files: dict[str, Any]) -> None:
    gate = files[REVIEW]["jobs"]["dispatch"]["steps"][0]["run"]
    for name in DISPATCHED:
        assert name in gate, name


def test_the_skipped_runs_take_no_runner(files: dict[str, Any]) -> None:
    """A job counted with 0 s is a canceller's."""
    for event, jobs in INVENTORY.items():
        for (name, _job), (_seconds, run) in jobs.items():
            if run != SKIPPED:
                continue
            assert ci_workflows.is_canceller(files[name], files), (event, name)


def other_work(events: tuple[str, ...]) -> int:
    """The longest measured automatic work of these events outside the two light workflows: the gate's dispatch of a
    pull request update, the release pull request, the release source check and the release gate of a push, each once:
    a push that opens both release pull requests runs the source check twice, which the sum of the event counts
    (`REPEATED`)."""
    return max(
        sum(s for (name, _job), (s, _run) in INVENTORY[event].items() if name not in (CHECK, STATIC))
        for event in events
    )


def static_work(events: tuple[str, ...]) -> int:
    """The figure of platform-static of these events, which the step counts where it cannot read the run of its head:
    its one job, which ends within seconds since ADR-2775 (measured for a pull request update, an estimate for a push
    until a push run measures it)."""
    return max(INVENTORY[event][(STATIC, "static")][0] for event in events)


def budget_step(files: dict[str, Any]) -> dict[str, Any]:
    steps = files[CHECK]["jobs"][FINAL]["steps"]
    [step] = [step for step in steps if step.get("name") == BUDGET_STEP]
    return dict(step)


def test_the_figures_of_the_budget_step_follow_from_the_inventory(files: dict[str, Any]) -> None:
    """The limit is 600 s less the margin; the other work is 13 s for a dispatch and the merge queue (the gate's
    dispatch) and 79 s for a push (10 + 29 + 40, on develop and staging); static counts its figure where its run
    cannot be read, 2 s measured for a dispatch, the same figure applied to the merge queue, which is off and so has no
    measurement of its own, and its estimate of 5 s for a push. A new measurement moves them, each event kind on its own
    line."""
    dispatch = (other_work(("pull_request",)), static_work(("pull_request",)))
    push = (other_work(PUSHES), static_work(PUSHES))
    assert (LIMIT_SECONDS, dispatch, push) == (540, (13, 2), (79, 5))
    step = budget_step(files)
    assert step["run"].startswith(
        f"limit={LIMIT_SECONDS}\nother={dispatch[0]}\nstatic={dispatch[1]}\n"
        f'if [ "$EVENT" = push ]; then other={push[0]}; static={push[1]}; fi\n'
    )


def test_the_cold_update_passes_the_warning_and_its_later_steps_the_budget() -> None:
    """The jobs of this workflow take 578 s of an update: the three parts that share the former part `platform`
    (129 + 2 x 121), the longest measurement of the others (194 + 9) and the estimate of the job `begin` (4). The whole
    event takes 593 s, within the budget and over the warning, so the job `check` warns of it. The step of the two lists
    and the check of the kinds came after the runs the figures are from: with their estimates the update passes the
    budget, which docs/ci-runner-budget.md says beside the sum. This states the cost as it is: the budget is not raised
    for it and no figure lowered, and the first runs of the three parts replace their estimates."""
    own = sum(INVENTORY["pull_request"][(CHECK, job)][0] for job in (BEGIN, *PARTS, FINAL))
    assert own == 578
    total = own + static_work(("pull_request",)) + other_work(("pull_request",))
    assert total == SUMS["pull_request"] == 593
    assert LIMIT_SECONDS < total <= BUDGET_SECONDS
    assert total + LISTS_ESTIMATE["develop"] + KINDS_ESTIMATE["develop"] > BUDGET_SECONDS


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


FAKE_GH = """#!/bin/sh
echo "$*" >> "$CALLS"
case "$*" in
  *"/actions/runs/1/attempts/1/jobs"*) echo "$OWN" ;;
  *"/actions/workflows/platform-static.yml/runs?head_sha=0123abc&event="*) echo "$RUN" ;;
  *"/actions/runs/77/jobs"*) echo "$STATIC" ;;
  *) exit 1 ;;
esac
"""
"""The API as the step reads it: this run's jobs, the newest run of platform-static for the head and event, and that
run's jobs. An empty value stands for an answer without a number."""


def _run_budget_step(
    files: dict[str, Any],
    tmp_path: Path,
    event: str,
    own: str,
    *,
    run: str = "77",
    static: str = "100",
    gh: str = FAKE_GH,
) -> subprocess.CompletedProcess[str]:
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
        "GITHUB_SHA": "0123abc",
        "CALLS": str(tmp_path / "calls"),
        "OWN": own,
        "RUN": run,
        "STATIC": static,
    }
    script = str(budget_step(files)["run"])
    return subprocess.run(["bash", "-e", "-c", script], env=env, capture_output=True, text=True, check=False)


@pytest.mark.parametrize(
    ("event", "own", "static", "total", "warns"),
    [
        # 13 s of other work for a dispatch and the merge queue, 79 s for a push; static read from its run
        ("workflow_dispatch", "427", "100", 540, False),
        ("workflow_dispatch", "428", "100", 541, True),
        ("merge_group", "428", "100", 541, True),
        ("push", "361", "100", 540, False),
        ("push", "362", "100", 541, True),
        # the figure of each job of an update, 578 s of this run, 2 s of static and 13 s of the gate: 593 s
        ("workflow_dispatch", "578", "2", 593, True),
    ],
)
def test_the_budget_step_warns_when_the_event_passes_the_limit(
    files: dict[str, Any], tmp_path: Path, *, event: str, own: str, static: str, total: int, warns: bool
) -> None:
    result = _run_budget_step(files, tmp_path, event, own, static=static)
    assert result.returncode == 0, result.stderr
    assert f"this run {own} s, platform-static {static} s (its run 77)" in result.stdout
    assert f": {total} s of the 600 s of the event" in result.stdout
    assert ("::warning title=CI budget::" in result.stdout) is warns
    calls = (tmp_path / "calls").read_text(encoding="utf-8")
    assert f"/actions/workflows/platform-static.yml/runs?head_sha=0123abc&event={event}&per_page=1" in calls


@pytest.mark.parametrize(
    ("event", "run", "static", "figure"),
    [
        ("workflow_dispatch", "", "100", 2),
        ("workflow_dispatch", "77", "", 2),
        ("workflow_dispatch", "77", "1.5", 2),
        ("merge_group", "", "100", 2),
        ("push", "x", "100", 5),
    ],
)
def test_an_unread_static_run_counts_with_its_figure(
    files: dict[str, Any], tmp_path: Path, *, event: str, run: str, static: str, figure: int
) -> None:
    result = _run_budget_step(files, tmp_path, event, "300", run=run, static=static)
    assert result.returncode == 0, result.stderr
    assert f"platform-static {figure} s (its figure of the inventory; its run of this head could not be read)" in (
        result.stdout
    )
    other = 79 if event == "push" else 13
    assert f": {300 + figure + other} s of the 600 s of the event" in result.stdout


@pytest.mark.parametrize("own", ["", "1.5"])
def test_a_failed_read_of_this_run_leaves_the_comparison_out(files: dict[str, Any], tmp_path: Path, own: str) -> None:
    result = _run_budget_step(files, tmp_path, "push", own)
    assert result.returncode == 0, result.stderr
    assert "could not be read" in result.stdout
    assert "::warning" not in result.stdout


def test_a_failing_api_leaves_the_comparison_out(files: dict[str, Any], tmp_path: Path) -> None:
    result = _run_budget_step(files, tmp_path, "workflow_dispatch", "300", gh="#!/bin/sh\nexit 1\n")
    assert result.returncode == 0, result.stderr
    assert "could not be read" in result.stdout
    assert "::warning" not in result.stdout


@pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq for the filter of the step")
def test_the_filter_sums_the_running_time_of_the_jobs_that_ran(files: dict[str, Any], tmp_path: Path) -> None:
    """Finished jobs count from start to end, the running job until now, a skipped one not at all; the same filter
    sums this run's jobs and those of the run of platform-static."""
    run = str(budget_step(files)["run"])
    match = re.search(r"\n *filter='(.+?)'\n", run, re.S)
    assert match
    assert run.count('--jq "$filter"') == 2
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


def test_the_automatic_static_checks_are_light_only(files: dict[str, Any]) -> None:
    """The static checks run the Python checks alone, on every event, with no condition by branch: no `npm ci`, no web
    or E2E static check (ADR-1998; an ordered run of the heavy suites runs them, ADR-2559). Since ADR-2775 they are a
    step of the part `platform` of platform-pr-check, which runs on every event platform-static runs for, and the job
    `static` runs its head check and one shell step."""
    steps = files[CHECK]["jobs"]["platform"]["steps"]
    checks = steps[_index(steps, id="static")]
    assert checks == {"name": "Static checks for this branch", "id": "static", "run": STATIC_RUN}
    # the job `check` posts the result of the static checks of a dispatched run as their commit status (ADR-2111)
    assert dispatch_status.static_result() in files[CHECK]["jobs"][FINAL]["steps"]
    # the key step reads the ref for the scope of the caches alone (ADR-2775); no check depends on the branch
    commands = "\n".join(str(step.get("run") or "") for step in steps if step.get("id") != KEY_ID)
    for moved in ("npm", "platform-static-web", "platform-static-e2e", "GITHUB_REF"):
        assert moved not in commands, moved
    assert not any("setup-node" in str(step.get("uses") or "") for step in steps)
    assert files[CHECK]["jobs"]["platform"]["if"] == files[STATIC]["jobs"]["static"]["if"]
    static = _steps(files, STATIC, "static")
    assert len(static) == 2
    assert set(static[1]) == {"name", "run"}
    assert static[1]["run"].startswith("echo ")


STATIC_RUN = "make -j2 --output-sync=target PYTHON=python3 MYPY_WORKERS=2 platform-types platform-lint"
"""The static checks on every event (ADR-1998): Python lint, format, migrations, Markdown and types; since ADR-2775 in
the part `platform` of platform-pr-check."""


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
    # the check of the heavy results costs an event no minute (ADR-2559)
    assert set(ci_workflows.triggers(files["platform-heavy-results-check.yml"])) == {"workflow_dispatch"}
    assert files[GATE]["permissions"]["actions"] == "read"
    # the pull request into main alone starts it, and once the automation that opened that pull request, whose own run
    # GitHub holds (ADR-1821 section 15): an event of develop or of a pull request into develop costs nothing
    assert set(ci_workflows.triggers(files[GATE])) == {"pull_request", "workflow_dispatch"}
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
        # one group per workflow and ref: a newer commit cancels every job of the run, on develop as well (ADR-957); the
        # canceller chain holds the group of a feature branch
        assert files[name]["concurrency"] == {
            "group": name.removesuffix(".yml") + "-${{ github.ref }}",
            "cancel-in-progress": True,
        }


@pytest.mark.parametrize(
    ("base", "checks"),
    [
        # the files of develop and staging hold no rule: GitHub never holds the owner's merge by hand (ADR-1921,
        # tests/platform/test_develop_merge_gate.py)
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


# --- the caches of the light jobs (ADR-2775) --------------------------------------------------------------------------

CACHE_RESTORE = "actions/cache/restore@55cc8345863c7cc4c66a329aec7e433d2d1c52a9"
CACHE_SAVE = "actions/cache/save@55cc8345863c7cc4c66a329aec7e433d2d1c52a9"
"""The two halves of actions/cache v6.1.0, the commit the heavy workflows pin for `actions/cache`; neither has a `pre`
or `post` hook, so nothing saves at the end of a job by itself."""
KEY_ID = "cachekey"
KEY_STEP = "The keys of the caches of this job"
USE_STEP = "The Python environment of the cache when it fits this Python, else a new one"
VENV = "~/light-venv"
MYPY = ".mypy_cache"
NEED = "steps.need.outputs.needed == 'yes'"
CACHED_JOBS: dict[tuple[str, str], tuple[str, tuple[str, ...]]] = {
    (CHECK, "platform"): ("platform+platform-test+login", ("venv", "mypy")),
    (CHECK, "tests1"): ("platform+platform-test+login", ()),
    (CHECK, "tests2"): ("platform+platform-test+login", ()),
    (CHECK, "web"): ("platform+platform-test+login", ()),
}
"""Each light job that installs the Python environment, with the extras its install command names and the caches it
restores and saves: the part `platform`, which runs the static checks since ADR-2775, both; the other parts install
what the part `platform` installs and only read its environment. The job `check` installs nothing, and the job
`static` of platform-static runs no check any more."""
SAVE_IF = (
    "steps.{cache}.outputs.cache-hit != 'true' && (steps.cachekey.outputs.save == 'always' || "
    "(steps.cachekey.outputs.save == 'new' && steps.{cache}.outputs.cache-matched-key == ''))"
)
"""A push saves when its exact key missed; a dispatch only when it restored nothing at all, so a pull request's run
that restored develop's cache uploads no copy of it, and the first run of a branch without any cache saves one under
its own ref (the warm measurement before a merge, ADR-2775); the merge queue never saves (`save=no`)."""
LAST_CHECK = {
    (CHECK, "platform"): "The guards of what this change touches",
}
"""The step after which a job that saves a cache has run all its checks."""


def _steps(files: dict[str, Any], name: str, job: str) -> list[dict[str, Any]]:
    return list(files[name]["jobs"][job]["steps"])


def _index(steps: list[dict[str, Any]], **match: Any) -> int:
    [found] = [i for i, step in enumerate(steps) if all(step.get(key) == value for key, value in match.items())]
    return found


def _uses(steps: list[dict[str, Any]], prefix: str) -> int:
    [found] = [i for i, step in enumerate(steps) if str(step.get("uses", "")).startswith(prefix)]
    return found


def test_every_light_job_that_installs_python_uses_the_cache_as_pinned(files: dict[str, Any]) -> None:
    """The key step, the restores, the step that uses the environment only when it fits, the unchanged install command
    and, after every check, the saves, in this order; the other parts restore the environment of the part `platform`
    and save nothing."""
    texts: dict[str, set[str]] = {"key": set(), "use": set()}
    for (name, job), (extras, saved) in CACHED_JOBS.items():
        steps = _steps(files, name, job)
        decided = {"if": NEED} if job == "web" else {}
        checkout = _uses(steps, "actions/checkout@")
        python = _uses(steps, "actions/setup-python@")
        if job in TESTS:
            # its input `cache` saves pip's downloads at the end of the job by itself, and these jobs save nothing
            assert steps[python]["with"] == {"python-version": "3.12"}, (name, job)
        key = _index(steps, id=KEY_ID)
        assert steps[key] == {
            "name": KEY_STEP,
            **decided,
            "id": KEY_ID,
            "env": {
                "EVENT": "${{ github.event_name }}",
                "EXTRAS": extras,
                "DEPS": "${{ hashFiles('pyproject.toml') }}",
            },
            "run": steps[key]["run"],
        }
        texts["key"].add(steps[key]["run"])
        restores = {step["id"]: i for i, step in enumerate(steps) if step.get("uses") == CACHE_RESTORE}
        assert set(restores) == ({"venv", "mypy"} if job == "platform" else {"venv"}), (name, job)
        for cache, index in restores.items():
            assert steps[index] == {
                "uses": CACHE_RESTORE,
                **decided,
                "id": cache,
                "with": {
                    "path": VENV if cache == "venv" else MYPY,
                    "key": "${{ steps.cachekey.outputs." + cache + "_key }}",
                    "restore-keys": "${{ steps.cachekey.outputs." + cache + "_restore }}",
                },
            }
        use = _index(steps, name=USE_STEP)
        assert set(steps[use]) == {"name", "run", *decided}
        texts["use"].add(steps[use]["run"])
        install = _index(steps, run=f'python3 -m pip install -q -e ".[{extras.replace("+", ",")}]"')
        assert checkout < python < key < min(restores.values()) <= max(restores.values()) < use < install, (name, job)
        saves = [i for i, step in enumerate(steps) if step.get("uses") == CACHE_SAVE]
        assert [steps[i] for i in saves] == [
            {
                "uses": CACHE_SAVE,
                "if": SAVE_IF.format(cache=cache),
                "with": {
                    "path": VENV if cache == "venv" else MYPY,
                    "key": "${{ steps.cachekey.outputs." + cache + "_key }}",
                },
            }
            for cache in saved
        ]
        # a save follows the step that runs the checks and has no status function, so only a run whose checks all
        # passed writes a cache
        if saved:
            last_check = _index(steps, name=LAST_CHECK[(name, job)])
            assert all(i > last_check for i in saves), (name, job)
    # one text of each step for every job, so the rule cannot differ between them
    assert len(texts["key"]) == 1
    assert len(texts["use"]) == 1
    for name, job in ((CHECK, FINAL), (STATIC, "static")):
        assert not any(step.get("uses") in (CACHE_RESTORE, CACHE_SAVE) for step in _steps(files, name, job))


def _outputs(path: Path) -> dict[str, str]:
    """The step outputs as GitHub reads `$GITHUB_OUTPUT`: `name=value` or a block `name<<DELIMITER` ... `DELIMITER`."""
    found: dict[str, str] = {}
    lines = path.read_text(encoding="utf-8").splitlines()
    while lines:
        line = lines.pop(0)
        if "<<" in line:
            name, _sign, delimiter = line.partition("<<")
            end = lines.index(delimiter)
            found[name], lines = "\n".join(lines[:end]), lines[end + 1 :]
        else:
            name, _sign, value = line.partition("=")
            found[name] = value
    return found


def _keys(
    files: dict[str, Any],
    tmp_path: Path,
    event: str,
    ref: str,
    deps: str = "d1",
    *,
    python: str = "/opt/hostedtoolcache/Python/3.12.9/x64",
    sha: str = "abc123",
    extras: str = "x",
) -> dict[str, str]:
    step = files[CHECK]["jobs"]["platform"]["steps"][_index(_steps(files, CHECK, "platform"), id=KEY_ID)]
    output = tmp_path / f"output-{len(list(tmp_path.iterdir()))}"
    output.write_text("", encoding="utf-8")
    env = {
        "PATH": "/usr/bin:/bin",
        "EVENT": event,
        "EXTRAS": extras,
        "DEPS": deps,
        "GITHUB_REF": ref,
        "GITHUB_SHA": sha,
        "GITHUB_OUTPUT": str(output),
        "RUNNER_OS": "Linux",
        "RUNNER_ARCH": "X64",
        "ImageOS": "ubuntu24",
        "pythonLocation": python,
    }
    subprocess.run(["bash", "-e", "-c", step["run"]], env=env, check=True)
    return _outputs(output)


LONG_LIVED = ("refs/heads/develop", "refs/heads/staging", "refs/heads/main")


@pytest.mark.parametrize(
    ("event", "ref", "save", "reads"),
    [
        ("push", "refs/heads/develop", "always", ()),
        ("push", "refs/heads/staging", "always", ()),
        ("push", "refs/heads/main", "always", ()),
        ("workflow_dispatch", "refs/heads/develop", "new", ()),
        ("workflow_dispatch", "refs/heads/staging", "new", ()),
        # a pull request's branch reads its own caches, then develop's; it saves under its own ref alone, and only
        # when it restored nothing
        ("workflow_dispatch", "refs/heads/feature", "new", ("refs/heads/develop",)),
        # bash compares with case: a branch `Develop` is a feature branch like any other
        ("workflow_dispatch", "refs/heads/Develop", "new", ("refs/heads/develop",)),
        ("workflow_dispatch", "refs/heads/develop-next", "new", ("refs/heads/develop",)),
        # the merge queue reads develop's caches and saves nothing
        ("merge_group", "refs/heads/gh-readonly-queue/develop/pr-1-abc", "no", ("refs/heads/develop",)),
    ],
)
def test_a_run_reads_its_own_ref_and_develop_and_saves_under_its_own_ref(
    files: dict[str, Any], tmp_path: Path, *, event: str, ref: str, save: str, reads: tuple[str, ...]
) -> None:
    """The scope rule of ADR-2775 in the keys themselves, on top of GitHub's scope of a cache by the ref that wrote
    it: develop, staging and main read only keys their own ref wrote, so no key a pull request's branch wrote can
    reach them; the environment's keys are exact (this week's), mypy's are prefixes, since mypy checks its cache."""
    keys = _keys(files, tmp_path, event, ref)
    assert keys["save"] == save
    week = keys["venv_key"].rpartition("~")[2]
    base = "Linux-X64-ubuntu24-_opt_hostedtoolcache_Python_3.12.9_x64-d1"
    assert keys["venv_key"] == f"light-venv-x-{base}-{ref}~{week}"
    assert keys["venv_restore"] == "\n".join(f"light-venv-x-{base}-{other}~{week}" for other in reads)
    assert keys["mypy_key"] == f"light-mypy-{base}-{ref}~abc123"
    assert keys["mypy_restore"].split("\n") == [f"light-mypy-{base}-{other}~" for other in (ref, *reads)]
    if ref in LONG_LIVED:
        named = "\n".join(value for name, value in keys.items() if name != "save")
        assert all(other not in named for other in LONG_LIVED if other != ref)
        assert named.count("refs/heads/") == 3
    # `~` cannot stand in a ref name, so the prefix of develop matches no key of a branch `develop-next`
    assert "~" not in ref


KEY_MOST = 512
"""The longest key actions/cache takes; it takes no comma in a key either."""
REAL: dict[str, str] = {
    "deps": "f" * 64,
    "sha": "0" * 40,
    "extras": CACHED_JOBS[(CHECK, "platform")][0],
}
"""The values of a real run: the extras of the install command, a SHA-256 of pyproject.toml and a commit SHA."""
COMMA = "refs/heads/fix,comma"
LONG = "refs/heads/" + "a-very-long-branch-name/" * 30
"""A branch name of 731 characters: alone longer than a key may be."""
BASE = "Linux-X64-ubuntu24-_opt_hostedtoolcache_Python_3.12.9_x64-d1"
"""The base of the keys `_keys` makes by default."""


def _all_keys(keys: dict[str, str]) -> list[str]:
    return [
        keys["venv_key"],
        keys["mypy_key"],
        *[key for key in keys["venv_restore"].split("\n") if key],
        *keys["mypy_restore"].split("\n"),
    ]


def _ref_of(key: str) -> str:
    """The part of a key of the default base that names the ref: between the base and the `~` that ends it."""
    return key.partition(f"-{BASE}-")[2].partition("~")[0]


@pytest.mark.parametrize(
    "ref",
    [
        COMMA,
        LONG,
        LONG + "x",
        "refs/heads/fix;comma",
        "refs/heads/fix_comma",
        "refs/heads/ünïcode",
        "refs/heads/quote\"and'$(x)",
        "refs/heads/develop",
        "refs/heads/staging",
        "refs/heads/main",
    ],
)
def test_any_branch_name_gives_valid_keys_of_at_most_512_characters(
    files: dict[str, Any], tmp_path: Path, ref: str
) -> None:
    """A comma, an odd character or a long branch name broke actions/cache when the raw ref went into the keys: every
    key and restore key now holds only characters actions/cache takes and at most 512 of them, a ref of
    [A-Za-z0-9._/-] that fits is named as it is, and every other ref by the SHA-256 of its bytes after `+`, which no
    plain ref holds. Each key still names the writing ref ended by `~`."""
    for event in ("push", "workflow_dispatch", "merge_group"):
        for key in _all_keys(_keys(files, tmp_path, event, ref, **REAL)):
            assert 0 < len(key) <= KEY_MOST, (event, len(key))
            assert re.fullmatch(r"[A-Za-z0-9._/+~-]+", key), key
    keys = _keys(files, tmp_path, "workflow_dispatch", ref)
    named = _ref_of(keys["venv_key"])
    assert named == _ref_of(keys["mypy_key"]) == _ref_of(keys["mypy_restore"].split("\n")[0])
    if re.fullmatch(r"[A-Za-z0-9._/-]+", ref) and ref not in (LONG, LONG + "x"):
        assert named == ref
    else:
        digest = hashlib.sha256(ref.encode("utf-8")).hexdigest()
        assert named.endswith(f"+{digest}"), named
        assert named.startswith("refs/heads/")


def test_two_refs_never_share_a_key(files: dict[str, Any], tmp_path: Path) -> None:
    """A replaced character alone would join `fix,comma`, `fix;comma` and the plain `fix_comma`, and a cut alone two
    long names with the same beginning; the hash after `+` keeps them apart, also in the prefixes mypy restores by."""
    refs = [COMMA, "refs/heads/fix;comma", "refs/heads/fix_comma", LONG, LONG + "x", "refs/heads/develop"]
    named = {ref: _ref_of(_keys(files, tmp_path, "workflow_dispatch", ref)["venv_key"]) for ref in refs}
    assert len(set(named.values())) == len(refs), named
    assert named["refs/heads/fix_comma"] == "refs/heads/fix_comma"
    for ref, own in named.items():
        for other, theirs in named.items():
            if ref != other:
                assert not f"{theirs}~".startswith(f"{own}~"), (ref, other)


@pytest.mark.parametrize("ref", LONG_LIVED)
def test_develop_staging_and_main_read_only_their_own_keys(files: dict[str, Any], tmp_path: Path, ref: str) -> None:
    """The three long-lived branches are named as they are and read only their own keys; an odd or long branch name
    reads its own and develop's, and none of its keys is a key or a restore prefix of the three."""
    for event in ("push", "workflow_dispatch"):
        keys = _keys(files, tmp_path, event, ref)
        assert {_ref_of(key) for key in _all_keys(keys)} == {ref}
    own = set(_all_keys(_keys(files, tmp_path, "push", ref)))
    for branch in (COMMA, LONG):
        keys = _keys(files, tmp_path, "workflow_dispatch", branch)
        assert [_ref_of(key) for key in keys["mypy_restore"].split("\n")][1:] == ["refs/heads/develop"]
        written = {keys["venv_key"], keys["mypy_key"]}
        assert not written & own
        assert not any(key.startswith(prefix) for key in written for prefix in own if prefix.endswith("~"))


def test_a_long_python_location_keeps_every_key_within_512_characters(files: dict[str, Any], tmp_path: Path) -> None:
    """The base of the keys holds the location of the Python; above 200 characters it is named by its hash as well, so
    the ref keeps its room and no key passes 512 characters."""
    python = "/opt/" + "deep/" * 80 + "Python/3.12.9/x64"
    short = _keys(files, tmp_path, "push", LONG, **REAL)
    keys = _keys(files, tmp_path, "push", LONG, python=python, **REAL)
    assert all(len(key) <= KEY_MOST for key in _all_keys(keys))
    assert keys["venv_key"] != short["venv_key"]
    assert "+" in keys["mypy_key"].removeprefix("light-mypy-").partition("-refs/heads/")[0]


def test_every_value_that_defines_the_cached_content_moves_its_key(files: dict[str, Any], tmp_path: Path) -> None:
    """A new pyproject.toml, Python, runner image or week gives a new key of the environment, and a new head a new key
    of mypy's cache."""
    first = _keys(files, tmp_path, "push", "refs/heads/develop")
    other = _keys(files, tmp_path, "push", "refs/heads/develop", deps="d2")
    assert first["venv_key"] != other["venv_key"]
    assert first["mypy_key"] != other["mypy_key"]
    assert "-d1-" in first["venv_key"]
    assert "-d2-" in other["venv_key"]
    assert re.fullmatch(r".*~\d{4}-W\d{2}", first["venv_key"])


def _use(files: dict[str, Any], tmp_path: Path, venv: str | None) -> tuple[list[str], str, Path]:
    """Run the step that uses the environment with `venv` as its restored state: None (nothing restored), `fits` or
    `other` (made by another Python)."""
    home = tmp_path / "home"
    location = tmp_path / "python"
    target = home / "light-venv"
    if venv is not None:
        (target / "bin").mkdir(parents=True)
        (target / "bin" / "python").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (target / "bin" / "python").chmod(0o755)
        (target / "marker").write_text("", encoding="utf-8")
        cfg = f"home = {location}/bin\n" if venv == "fits" else "home = /elsewhere/bin\n"
        (target / "pyvenv.cfg").write_text(cfg + "version = 3.12.9\n", encoding="utf-8")
    stubs = tmp_path / "bin"
    stubs.mkdir()
    (stubs / "python3").write_text(f'#!/bin/sh\necho "$*" >> {tmp_path}/calls\nmkdir -p "$3"\n', encoding="utf-8")
    (stubs / "python3").chmod(0o755)
    github_path = tmp_path / "github-path"
    step = _steps(files, CHECK, "platform")[_index(_steps(files, CHECK, "platform"), name=USE_STEP)]
    env = {
        "PATH": f"{stubs}{os.pathsep}/usr/bin:/bin",
        "HOME": str(home),
        "pythonLocation": str(location),
        "GITHUB_PATH": str(github_path),
    }
    subprocess.run(["bash", "-e", "-c", step["run"]], env=env, check=True)
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines() if (tmp_path / "calls").exists() else []
    return calls, github_path.read_text(encoding="utf-8"), target


@pytest.mark.parametrize(("venv", "kept"), [(None, False), ("other", False), ("fits", True)])
def test_a_restored_environment_is_used_only_when_it_fits_this_python(
    files: dict[str, Any], tmp_path: Path, venv: str | None, kept: bool
) -> None:
    """An environment of another Python is removed and made anew, so a wrong cache costs time and never a check; in
    every case the environment comes first on PATH, and the unchanged install command after it checks what it holds."""
    calls, path, target = _use(files, tmp_path, venv)
    assert path == f"{target}/bin\n"
    assert (target / "marker").exists() is kept
    assert calls == ([] if kept else [f"-m venv {target}"])
