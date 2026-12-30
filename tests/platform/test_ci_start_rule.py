"""No CI before Review 1 (ADR-902, CONTRIBUTING.md "CI start rule") in this
repository's GitHub workflows and `.agent/ci.json`.

On a pull request no run that takes a runner starts before a Review 1 comment names its current head: no light check,
no control or signal workflow. The only way the light checks of an ordinary pull request start is the gate
`ci-after-review-1.yml` (`issue_comment`, its job only for a trusted author's first-review comment), which checks the
comment against the current head through the API and dispatches every light workflow with that head; a light job runs
for a dispatch or for a push to develop, staging or main, whose result on the head's commit is the release pull
request's (develop -> staging or staging -> main, ADR-957; no review comments by the repository's rule), and a light
job of `QUEUE_FILES` also for the merge queue of develop, on the merge result of a pull request that enters it at its
merge (ADR-1458), and a
dispatched job whose `inputs.head != github.sha` fails closed in its first step, without checkout. A newer commit
cancels everything of the older one at once without a runner (`ci-cancel.yml`, one run per push: its one job starts a
chain of links `ci-cancel-<target>.yml`, each entering the group of one light workflow or heavy suite of the branch and
calling the next, ending in `ci-cancel-nothing.yml`, whose job is skipped by `if: false`; a heavy suite a person
started by hand on develop, staging or main runs to its end). A heavy suite starts only on a person's order, by hand or
as part of `heavy-results.yml`: no push, pull request, schedule or gate starts one, and no release needs one on its head
(ADR-2559; `RELEASE_GATE_STARTS` is empty); the deploy workflows keep their serialization.

The allowlists below are explicit: a new workflow or job has to be named in one of them before it may start on an
automatic trigger, and what a light, control, gate or deploy job may run is pinned (a control workflow's triggers and
jobs exactly, `CONTROL_PINS`; the gate's and the light jobs' conditions exactly, and the guard's on its consumer
examples, since this repository runs no guard any more, ADR-871 phase 3).

This file runs in the heavy run `repository/ci rules`. That the committed workflows, and the scripts the control
workflows run, keep the rule and its pins is checked by `tests/platform/test_ci_pins.py`, in the light checks of every
pull request.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_runner.ci.definition import HEAVY, LIGHT, parse
from tests.platform import dispatch_status, harness_text

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"

LIGHT_JOBS = frozenset(
    {
        ("platform-static.yml", "static"),
        ("platform-pr-check.yml", "begin"),
        ("platform-pr-check.yml", "platform"),
        ("platform-pr-check.yml", "web"),
        ("platform-pr-check.yml", "check"),
    }
)
"""Light jobs: format, lint, types, build, unit tests without services, each on its own runner, all automatic jobs of
an event within the default CI budget of 10 runner-minutes in total (tests/platform/test_ci_budget.py). The parts
`platform` and `web` of platform-pr-check, its first job `begin` beside them and its required job `check` after them
(ADR-1998, amendment on runners of their own)."""
LIGHT_FILES = frozenset(name for name, _job in LIGHT_JOBS)
HEAVY_SUITES = frozenset({"test.yml", "platform-runner.yml", "platform-web.yml", "platform-web-e2e.yml"})
"""The heavy suites a person starts by hand on a branch; a newer commit of a feature branch cancels them as well, a
newer commit of develop, staging or main does not (the run reports on the commit it started on)."""
CALLED_SUITES = HEAVY_SUITES | {"platform-guest-linux.yml", "platform-hub-volume.yml"}
"""Every workflow that runs heavy tests: the suites above, the guest tests that `platform-runner.yml` calls and the
volume run of the hub."""
HEAVY_RESULTS_FILE = "heavy-results.yml"
"""The one workflow that runs every heavy suite, on a person's order, and enters the results (ADR-2559)."""
DUE_TESTS_FILE = "due-tests.yml"
"""The one workflow that runs single heavy test runs, the ones a branch touches, on a person's order (ADR-2968)."""
BY_ORDER = CALLED_SUITES | {HEAVY_RESULTS_FILE, DUE_TESTS_FILE}
"""Every workflow that runs heavy tests on a hosted runner; only an order of a person starts one."""
HEAVY_RUNNER = {"group": "heavy-runner-${{ github.ref_name }}", "queue": "max"}
"""The group every job of a heavy workflow waits in: one hosted runner per branch, and so per pull request. Without
`queue: max` a third waiting job would silently cancel the second one."""
GATE_FILE = "ci-after-review-1.yml"
GATE_JOB = "dispatch"
CANCEL_FILE = "ci-cancel.yml"
"""The canceller (ADR-957): one run per push or closed pull request; its one job `cancel` starts the chain of
`CANCEL_CHAIN`, whose link of each target enters the group of `<target>` on that branch and cancels its running or
waiting run (no runner, ADR-957, addendum "One canceller row")."""
CANCEL_NOTHING = "ci-cancel-nothing.yml"
"""The end of the canceller's chain: one job, skipped by `if: false`, so no job of a canceller run takes a runner and
only this job lists a check."""
CANCEL_USES = f"./.github/workflows/{CANCEL_NOTHING}"
CANCEL_JOB = "cancel"
"""The one job of the canceller and of each link of its chain."""
CANCEL_CHAIN = (
    "test.yml",
    "platform-runner.yml",
    "platform-web.yml",
    "platform-web-e2e.yml",
    "platform-static.yml",
    "platform-pr-check.yml",
)
"""The targets in the order of the chain: the heavy suites first, so a light run the hub dispatches in the seconds the
chain runs, which cancels the link that holds its group and the links after it, never keeps a heavy suite's older run
going; its own group cancels the older light run."""


def stem(target: str) -> str:
    """The canceller link's name of a target (`platform-static.yml` -> `platform-static`)."""
    return target.rsplit(".", 1)[0]


def link(target: str) -> str:
    """The workflow file of the chain's link of `target` (`test.yml` -> `ci-cancel-test.yml`)."""
    return f"ci-cancel-{stem(target)}.yml"


CANCEL_LINKS = {link(target): target for target in CANCEL_CHAIN}
"""Each link of the chain and the target whose group it holds."""
CANCEL_CALLS = dict(
    zip(
        (CANCEL_FILE, *(link(target) for target in CANCEL_CHAIN)),
        (*(f"./.github/workflows/{link(target)}" for target in CANCEL_CHAIN), CANCEL_USES),
        strict=True,
    )
)
"""What the job of the canceller and of each link calls: the next link, the last one `ci-cancel-nothing.yml`."""
CANCELLERS = frozenset({CANCEL_FILE, CANCEL_NOTHING, *CANCEL_LINKS})
CANCEL_TARGETS = LIGHT_FILES | HEAVY_SUITES
ADR_957 = "957-fewer-ci-runs-per-head.md"
"""The ADR of one canceller run per push, the release pull requests' light results from the push runs of their heads
and the guard's filtered `workflow_run`."""


def canceller_job(workflows: dict[str, dict[Any, Any]], target: str) -> dict[str, Any]:
    """The job of the canceller's chain that cancels `target`: the one job of its link."""
    job: dict[str, Any] = workflows[link(target)]["jobs"][CANCEL_JOB]
    return job


def canceller_group(workflows: dict[str, dict[Any, Any]], target: str) -> str:
    """The concurrency group of the canceller's job for `target`, as written."""
    return str(canceller_job(workflows, target)["concurrency"]["group"])


RELEASE_GATE_FILE = "platform-release-gate.yml"
"""Stage 3 (ADR-1065): the release gate of the release pull request staging -> main; it reads the light runs, the
results of the heavy tests (ADR-2559) and the records of the head through the API and posts the one commit status
`release gate`, which the hub's merge waits for (exception: ADR-1821 section 12), with every item in its run's job
summary (a former `release gate / <item>` status already on a head is kept up to date)."""
HEAVY_CHECK_FILE = "platform-heavy-results-check.yml"
"""ADR-2559: the heavy results check of the release pull request develop -> staging once more. A person starts it; it
reads the result file at the head and posts the status `heavy results check`, which no ruleset requires and which the
push run of develop posts by itself. It is pinned whole (`CONTROL_FILE_PINS`)."""
CONTROL = frozenset({"platform-release-source.yml", "auto-release-pr.yaml", RELEASE_GATE_FILE})
"""Control workflows: no build and no test; their triggers and jobs are pinned exactly (`CONTROL_PINS`). The A38 guard
(`a38-guard.yml`) and its release signal (`a38-pr-event.yml`) are no workflows of this repository any more: the approval
gate of agent.dfx.swiss judges A38 itself (ADR-871 section 7, phase 3), so a guard workflow added again starts on an
automatic trigger without being allowlisted and fails (`GUARD_REMOVED`)."""
GUARD_REMOVED = ("a38-guard.yml", "a38-pr-event.yml")
"""The guard's workflow files this repository removed (ADR-871 section 7, phase 3); the consumer examples
(`examples/a38-guard.yml`, `examples/a38-pr-event.yml`) stay for the repositories that still run the guard."""
CONTROL_PINS = {
    "auto-release-pr.yaml": "0e76bd7b7517b42f8dca3bf59a1d43b757e1031fd6da71cbb8f1fa77473f8641",
    "platform-release-source.yml": "5da63f57777d6dc87c4991d73187d9afab3799adc7b421fed8b10593a04b5108",
    RELEASE_GATE_FILE: "8f2e83f712b43f73e2b082d7f859f2dc2fc99b31f623cc2b5b6f2903b34884ec",
}
"""SHA-256 of the triggers and the jobs of each control workflow (`pin`): a new trigger, a new step, command, action,
runner or job fails until the owner's rule covers it and the pin is updated here."""
CONTROL_SCRIPTS = {
    "scripts/release-ancestry.sh": "4c4beee89914e9cf149ad5b603d83dfab8402876c178db0bc32a364779b54d6c",
    "scripts/heavy_results_check.py": "075c63ef24d07aeedd43554b1f045c1c9239006fd8364173d131f68e0f63a854",
    "scripts/heavy_tests.py": "e177d05e282d6f3a0883ab9b3ad1ab40f0f1c537a702990ffb1b5ed186fb4dcd",
    "scripts/last_test_results.py": "1960f727b85decddc9b6ca15e6231726e023c9b79cc89ece9707462f398f86b4",
    "scripts/list_entries.py": "26512f3113b5ba3c7129e873885aa490c97a87647035d960338b4ebae027cddb",
    "scripts/measure_response_time.py": "de7d203cfe4aa1ed92fa50e1a390f83b759f610051a46334fe27f73aa1651017",
    "scripts/response_times.py": "f211a84dc75850ed8d08221719b86ddfb3f225b68f464f154e46c8343294e66f",
    "scripts/response_times_check.py": "6d0f86dfc9fb546159674052543a6818f949ba82c27081f58539ab9e222d2a4e",
    "scripts/response_times_recorder.py": "ae0ff8daa49cbc85df47765c07333a8897f068419f136f21c622b6ed91acf246",
    "tests/platform/hub_call_inventory.py": "b92bcc520a6f9706f1ff9dacd6e59e80745d30d8e0fa25fb7acefe44cc331e79",
}
"""SHA-256 of every repository script a control job runs, and of every script such a script names (Review 2 of #895):
the pin of `CONTROL_PINS` covers the workflow file, not the script a control job runs from the pull request's head, so
a heavy command appended to it would pass. A changed or new script fails until the pin is updated here."""
CONTROL_STARTS = {
    RELEASE_GATE_FILE: frozenset(
        {"scripts/heavy_results_check.py", "scripts/response_times_check.py", "tests/platform/hub_call_inventory.py"}
    )
}
"""Scripts a control job starts by a path it puts together, which `SCRIPT` does not find in its commands: the release
gate runs the checks of the two lists from the checkout of its own workflow file (ADR-2559), and the check of the
response times loads the reader of the route files, which lies outside of `scripts/`."""
SCRIPT = re.compile(
    r"(?<![\w./-])(?:\./)?((?:scripts|\.github|tools|ci|bin)/[\w./-]+\.(?:sh|bash|py|js|mjs|ts|rb|pl))\b"
)
"""A path of a repository script in a command."""
WF = ".github/workflows/"
CONTROL_FILE_PINS = {
    f"{WF}ci-after-review-1.yml": "534186ad76e2c960bef1e5e6fcd4d5d37037c66ec717cbb1b4779e00a9307725",
    f"{WF}ci-cancel.yml": "fd670803a0737b160a50c2133b68332ba166e8092f55e4a4ea2843efb803dde6",
    f"{WF}ci-cancel-test.yml": "c235e196adcce7163a125049754cce0d9492f04497aa64299f6876d8fb48dbcf",
    f"{WF}ci-cancel-platform-runner.yml": "a4b1e28bbccec9b0c7306e7cd03d699c425f76c8f53770ed64d6ab682775c14e",
    f"{WF}ci-cancel-platform-web.yml": "d8124c2f3d0c79615fd7d147c20f607faf43bc784eb927b9b2a2cc1b96ea656c",
    f"{WF}ci-cancel-platform-web-e2e.yml": "a305b9817f482e288dcde794d9dea792509caf8f5f8531fd9884dfc0f682d195",
    f"{WF}ci-cancel-platform-static.yml": "b0a902181b8d4b23de1977ab811f8ecd0d3253d3600e2f1733ba1c06bd15d00c",
    f"{WF}ci-cancel-platform-pr-check.yml": "efce5080f7d673c84c2d7a54b20146a6c45ee59a104abdda0c07023d1c7f1d87",
    f"{WF}ci-cancel-nothing.yml": "b14273d0af1bed28f763d0c98775c3f74dac1c1167a6db25c1655c0bc8b91a52",
    f"{WF}platform-release-source.yml": "c4366135712ad60192a854ecaf78e2286f862afdf3d8d9595d4137d09537fd27",
    f"{WF}{RELEASE_GATE_FILE}": "c558e94640e2395d47ebe46f4317b97204727a49f41942065b493230f66e149d",
    f"{WF}{HEAVY_CHECK_FILE}": "88506157aae811b50d21df538667e1c225c66d42d94796d3ded7e1d2cfbb28b9",
    "examples/a38-guard.yml": "1b447fbacd6c65908fcbd2cd3111800fa4661ee8aa28a19946f9e54be1aebef6",
    "examples/a38-pr-event.yml": "5fc82bf9d7abc319af7aae11bfa161c58d3bc026ca7f64423048dc64182c979a",
}
"""Extends `CONTROL_PINS`: the stable control workflow files of this rule, each pinned whole by the SHA-256 of its
normalised text (`normalised_file`: line endings LF, exactly one final newline; nothing else, since indentation and
whitespace inside a block scalar change what runs). Any change of such a file - a comment included - fails until the
pin here is updated, so every change shows as a visible pin update in the pull request. The light workflows
`platform-static` and `platform-pr-check` are not pinned whole; their structural checks stay."""
RUNNERS = frozenset({"ubuntu-latest"})
"""The only runner of an automatically started light, control or gate job: a standard GitHub runner, no larger size."""
GATE_SCRIPT_SHA256 = "41a87913435096c058d712c8f248b3b99194bafc47bad46ce1a7199f199f23fc"
"""SHA-256 of the exact text of the gate step's script (`run`, ADR-902): the whole script is pinned, so no part of it
- its light-workflow list, its one dispatch, its checks of the review, the draft, the state and the head - can change
without the owner's review and a new pin here. Its behaviour is tested by running it with a fake `gh`."""
GATE_STEP = {
    "name": "Check the Review 1 comment of the head and dispatch the light checks",
    "shell": "python3 -I {0}",
    "env": {
        "GH_TOKEN": "${{ github.token }}",
        "REPO": "${{ github.repository }}",
        "PR": "${{ github.event.issue.number || inputs.pr }}",
        "COMMENT_ID": "${{ github.event.comment.id }}",
        "RUN_URL": "${{ github.server_url }}/${{ github.repository }}/actions/runs/${{ github.run_id }}",
    },
}
"""The gate step's keys besides its script, exactly; `RUN_URL` is the link of the commit statuses it posts before each
dispatch (ADR-2111)."""
GATE_SCRIPT_CHANGED = "the gate's script is not the pinned script"
GATE_SCRIPT_EXPRESSION = "the gate's script holds a ${{ expression"
"""Every value of the event reaches the gate's script through the step's `env`; an expression in the script would
paste a comment's body, a title or a branch name into the code (script injection)."""
LIGHT_NEEDS: dict[str, Any] = {"platform-pr-check.yml/check": ["begin", "platform", "web"]}
"""The exact `needs` of each light job (`<file>/<job>` -> value): only the required job `check` of platform-pr-check
waits for the jobs before it, every other light job has none, so any other `needs` is refused."""
LIGHT_RUNS_ON = "ubuntu-latest"
"""The exact `runs-on` of each light job (a string, not a list of labels or a group)."""
CONTROL_USES = {
    # auto-release-pr.yaml uses no action: it fetches the commit graph with git itself (the release pull request opens
    # within seconds of a merge, owner 2026-12-11)
    # the release ancestry check reads the history of a release pull request's head (git only, no build or test)
    "platform-release-source.yml": ("actions/checkout@",),
    # the release gate checks out the scripts of its own workflow commit, never of the head it judges (ADR-2559)
    RELEASE_GATE_FILE: ("actions/checkout@",),
}
"""The only actions a control job may use (pinned per file; any other `uses` fails)."""
DEPLOY = frozenset({"agent-core-dev.yaml", "agent-core-prd.yaml"})
"""Deploy workflows: unchanged, with their own serialization (today: no concurrency group)."""
TRUSTED_ASSOCIATION = (
    "(github.event.comment.user.type != 'Bot' && "
    'contains(fromJSON(\'["OWNER","MEMBER","COLLABORATOR","CONTRIBUTOR"]\'), github.event.comment.author_association))'
)
"""A person's accepted association. A bot's association never counts: GitHub gives a bot account `CONTRIBUTOR` once one
of its commits is on the default branch (`github-actions[bot]`, `renovate[bot]`, `dependabot[bot]`), so the type check
keeps every bot but the allowlisted platform App out (found in a review of another repository of the rule)."""
PLATFORM_APP_CLAUSE = (
    "(github.event.comment.user.type == 'Bot' && "
    "contains(fromJSON('[\"dfx-agent[bot]\"]'), github.event.comment.user.login))"
)
"""The platform App whose comments count (ADR-902): a pull request it opened gets its Review 1 comment from
that App, which is no collaborator. Any other bot is refused, whatever its association."""
TRUSTED_POSTER = f"({TRUSTED_ASSOCIATION} || {PLATFORM_APP_CLAUSE})"
RELEASE_RUN = (
    "(github.event.workflow_run.event == 'pull_request' && github.event.workflow_run.conclusion == 'success' && "
    "github.event.workflow_run.head_repository.full_name == github.repository && "
    "(github.event.workflow_run.head_branch == 'develop' || github.event.workflow_run.head_branch == 'staging'))"
)
"""In the guard's consumer example (`examples/a38-guard.yml`; this repository runs no guard since ADR-871 phase 3), a
completed `pull_request` run counts only as a release pull request's: its head is develop or staging of the
repository (a pull request from a fork or into another base never starts the guard through it), and only when it ended
`success`: GitHub compares `head_branch` without case, so a case variant (`Develop` into staging) passes the branch
check, but its first steps fail in bash, and a failed run starts no guard job (the schedule reads a failed release
run)."""
GUARD_RUN_EVENTS = f"({RELEASE_RUN} || github.event.workflow_run.event == 'workflow_dispatch')"
GUARD_CONDITION = (
    "${{ github.event_name == 'schedule' || github.event_name == 'workflow_dispatch' || (github.event_name == "
    "'issue_comment' && (contains(github.event.comment.body, '<!-- A38-REVIEW:v1 -->') || "
    "contains(github.event.comment.body, '<!-- DFX-LOCAL-CI:v1 -->')) && " + TRUSTED_POSTER + ") || "
    "(github.event_name == 'workflow_run' && github.event.workflow_run.conclusion != 'cancelled' && "
    "github.event.workflow_run.conclusion != 'skipped' && " + GUARD_RUN_EVENTS + ") }}"
)
"""The exact condition of the guard's job in the consumer example: a trusted author's A38 review comment, a successful
run of a release pull request (`pull_request`, only release pull requests have such runs) or a light run dispatched
after Review 1 (`workflow_dispatch`), the schedule and a manual run. Never a cancelled or skipped run, never a push
run."""
SERIALIZED_GROUPS: dict[str, str | None] = {
    # one group per branch: a push to staging neither waits behind a run of develop nor is replaced by one
    "auto-release-pr.yaml": "auto-release-pr-${{ github.ref }}",
    "agent-core-dev.yaml": None,
    "agent-core-prd.yaml": None,
    # the gate has no group, so no concurrency cancels it: a skipped run of an ordinary comment must not replace a
    # waiting gate run
    GATE_FILE: None,
    # the release gate has no group either: a superseded run that GitHub cancels would leave a cancelled, red check run
    # on the newest commit (the owner's words of 2026-12-16: "auf dem neusten commit, da verlange ich grüne ci"); its
    # script keeps the order itself and a superseded run ends green
    RELEASE_GATE_FILE: None,
    # the release source check has no group either: the run of another event of the release pull request for the same
    # head, or a new attempt of an earlier run of that head (a re-run, or the approval of a run that waited for
    # approval), cancelled the run in the group, whose cancelled check run turned the release pull request red (run
    # 51043233105 of #1997, `ready_for_review`, cancelled by the approved attempt 2 of the `opened` run 51037535471);
    # every run and attempt ends within its minute and reports on its own head
    "platform-release-source.yml": None,
    # one run at a time on every branch: two runs would enter results in the same file next to each other
    "heavy-results.yml": "heavy-results",
}
"""Workflows serialized on purpose and today's group (None: no concurrency at all). A group holds one running and one
pending run: `cancel-in-progress: false` keeps a release step in progress from being cancelled, while a
newer run of the group replaces the waiting one and the newest run decides; the deploys, the gates and the release
source check have no group. So
none of them may get `cancel-in-progress: true` or another group."""
MANUAL = frozenset({"workflow_dispatch", "workflow_call"})
LIGHT_TRIGGERS = frozenset({"push", "workflow_dispatch"})
"""A light workflow has no `pull_request` trigger at all (ADR-957): the release pull requests take the result of the
push run of their head's commit."""
BRANCHES = frozenset({"develop", "staging", "main"})
CANCEL_PATHS = ["**", ".*", ".*/**", "**/.*", "**/.*/**"]
"""The path filter of the canceller's push (ADR-957, addendum "No canceller run on a release commit"): every file, dot
files included (the dot patterns are a margin in case GitHub's `**` skipped them). With a path filter GitHub starts a
push run only when the push changes a file that matches, so the creation of a branch at an existing commit - the tip of
develop, whose checks would show on the release pull request - starts no run, whoever creates the branch."""
CANCEL_PUSH = {"branches": ["**", "!develop", "!staging", "!main", "!gh-readonly-queue/**"], "paths": CANCEL_PATHS}
"""The push trigger of the canceller: every branch, nested names included, but exactly develop, staging and main and
the merge queue's branches (ADR-957, addendum; ADR-1458). A push to develop, staging or main starts no canceller run,
so it shows no cancel check and cancels nothing: the push runs of these branches are the light checks and the release
pull requests' results, and a heavy suite a person started there runs to its end. The queue's run of a light workflow
is keyed by its branch, and a canceller of the queue's push would join that group and cancel the run. A filter of
branches alone starts no run for a tag push. Only a push that changes a file starts one (`CANCEL_PATHS`)."""
CANCEL_CLOSE = {"types": ["closed"], "branches-ignore": ["staging", "main"]}
"""The close trigger of the canceller: the close of a pull request into any base but the release bases. A release pull
request's close ran on its head, the tip of develop or staging - the head of a release pull request - and keyed its own
`refs/pull/<n>/merge`, in which no light workflow or heavy suite runs, so it cancelled nothing (ADR-957, addendum "No
canceller run on a release commit")."""
RELEASE_BASES = frozenset({"staging", "main"})
"""The bases of the release pull requests: the only `pull_request` branch filter a workflow may have."""
RELEASE_TYPES = ["opened", "synchronize", "reopened"]
"""`pull_request` types a mutation gives a light workflow back (a light workflow has no `pull_request` trigger)."""
LIGHT_GATE = (
    "(github.event_name == 'push' && (github.ref == 'refs/heads/develop' || github.ref == 'refs/heads/staging' || "
    "github.ref == 'refs/heads/main')) || "
    "github.event_name == 'workflow_dispatch' || "
    "(github.event_name == 'merge_group' && startsWith(github.ref, 'refs/heads/gh-readonly-queue/develop/'))"
)
"""The exact job condition of a light job (whitespace-normalised): a push to develop, staging or main (the release pull
requests take its result, ADR-957); a dispatch whose head is still the branch's tip; a run of the merge queue of develop
(ADR-1458), which only the workflows of `QUEUE_FILES` name as an event, so it never fires for another light job.
`startsWith` compares without case; the first step compares the queue's branch with case."""


def light_condition(where: str) -> str:
    """The exact condition of the light job `<file>/<job>`: `LIGHT_GATE` - also for the part `web` of
    platform-pr-check, which never stands skipped on a run the release gate counts and decides in a step whether the
    run needs its work (`NEED_STEP`) - and for its job `check` the light gate after `always()`, so that the verdict also
    runs when a part failed or was cancelled."""
    if where == "platform-pr-check.yml/check":
        return f"always() && ({LIGHT_GATE})"
    return LIGHT_GATE


QUEUE_FILES = frozenset({"platform-pr-check.yml", "platform-static.yml"})
"""The light workflows the merge queue of develop runs (ADR-1458, ADR-1921): both required checks, `check` and `static`,
on the merge result of every queued pull request. No other workflow may name the event `merge_group`."""
QUEUE_TRIGGER = {"types": ["checks_requested"], "branches": ["develop"]}
"""The exact `merge_group` trigger of a workflow of `QUEUE_FILES`: the queue of develop only."""
RELEASE_GATE = (
    "github.event.pull_request.head.repo.full_name == github.repository && "
    "((github.head_ref == 'develop' && github.base_ref == 'staging') || "
    "(github.head_ref == 'staging' && github.base_ref == 'main'))"
)
"""The exact job condition of the release signal of the consumer example (`examples/a38-pr-event.yml`)."""
RELEASE_GATE_CONDITION = (
    "(github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/staging') || "
    "(github.event.pull_request.head.repo.full_name == github.repository && "
    "github.head_ref == 'staging' && github.base_ref == 'main')"
)
"""The exact job condition of the release gate: the release pull request staging -> main of this repository, by its own
event or by the dispatch of the release automation on staging (`GATE_DISPATCH`), whose number the script checks. Any
other pull request into main gets a skipped job, which posts no status; a skipped job counts as passed for a required
workflow, so this job holds nothing for such a pull request by itself: the required workflow `release source branch`
(`platform-release-source.yml`, `REFUSAL`), which runs on every pull request into main and fails for any head other
than staging of this repository, blocks it. The status main requires stays missing only because the skipped job's check
run (`release gate run`) carries no status context's name: a skipped check run named `release gate` would satisfy the
required status `release gate`."""
RELEASE_GATED: dict[tuple[str, str], str] = {(RELEASE_GATE_FILE, "gate"): RELEASE_GATE_CONDITION}
"""Every job that may take a runner on `pull_request`, with its exact condition."""
REFUSAL = frozenset({("platform-release-source.yml", "source")})
"""Stated deviation: the refusal of a pull request into staging or main that is no release pull request runs on every
pull request into those bases (never on one into develop). A skipped required job reports success, so gating it would
open a path into the STG and production environments (ADR-902, "Deviations")."""
GATE_CONDITION = (
    "github.event_name == 'workflow_dispatch' || (github.event_name == 'issue_comment' && "
    "github.event.issue.pull_request && contains(github.event.comment.body, '<!-- A38-REVIEW:v1 -->') && "
    "(contains(github.event.comment.body, 'First review with ') || "
    "contains(github.event.comment.body, 'Erster Review mit ')) && "
    "contains(github.event.comment.body, '\"defects\":0') && " + TRUSTED_POSTER + ")"
)
"""The exact condition of the gate's job: every other comment gives a skipped job, which takes no runner."""
GATE_PERMISSIONS = {
    "actions": "write",
    "contents": "read",
    "issues": "read",
    "pull-requests": "read",
    "statuses": "write",
}
"""`statuses: write` for the `pending` (and, after a refused dispatch, `error`) status of each dispatch (ADR-2111)."""
PR_EVENTS = frozenset(
    {
        "pull_request",
        "pull_request_target",
        "pull_request_review",
        "pull_request_review_comment",
        "issue_comment",
        "workflow_run",
    }
)
"""The events of a pull request (a comment, a review, a run of a pull request) on which a run may start."""
FORBIDDEN_EVENTS = frozenset({"pull_request_target", "pull_request_review", "pull_request_review_comment"})
GROUP = "${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}"
"""The exact concurrency group `_concurrency_breaches` demands of a workflow with a `pull_request` trigger that is
neither light, heavy nor serialized: today only the release signal of the consumer example
(`examples/a38-pr-event.yml`). It was also the group of the release refusal (`platform-release-source.yml`, `REFUSAL`),
which has no group since #2001 (`SERIALIZED_GROUPS`); the mutation cases `K-release-source-gets-a-group...` give it
this group and expect a breach."""
REF_GROUP = "${{ github.workflow }}-${{ github.ref }}"
"""The exact concurrency group of every other workflow that is not serialized (a heavy suite: by branch)."""
PER_HEAD_KEY = "${{ github.ref == 'refs/heads/develop' && format('head-of-develop-{0}', github.sha) || github.ref }}"
"""The superseded key of a light workflow, a group per head of develop, which kept the runs of older heads alive
(ADR-957, addendum "A newer head of develop cancels the light runs of older heads"); refused."""
DOCKER = re.compile(r"\bdocker(?:-compose|\s+(?:build|compose|buildx|run))\b")
DOCKER_USES = re.compile(r"^docker(?:/|://)")
"""A Docker action or a container image as a step (`docker/build-push-action`, `docker://postgres:16`)."""
SERVICE = re.compile(r"\bsystemctl\s+start\b|\bservice\s+\S+\s+start\b|\bpg_ctl\b|\binitdb\b")
"""A step that starts a service (the platform tests need PostgreSQL: that is why they are heavy)."""
BROWSER = re.compile(r"playwright\s+install|playwright\s+test|puppeteer|cypress", re.IGNORECASE)
TOOLS = re.compile(r"(?:^|[\s;&|(`])(?:npm|npx|node|pip3?|pytest|make|docker|python3?\s+-m\s+pytest)\b")
"""What a control step may not call: a build, a test or a container."""
STARTS = re.compile(r"gh\s+workflow\s+run|/dispatches\b|gh\s+run\s+rerun|/rerun\b")
"""A step that starts another workflow run."""
RELEASE_GATE_STARTS: frozenset[str] = frozenset()
"""The control jobs that may start workflow runs of the heavy suites: none. Until 2026-12-19 the release gate
dispatched each heavy suite without a counted run at the newest staging head (ADR-1065 section 8); the default CI
budget (section 11) ended that, so a step of the gate that starts a run is a breach like in any other control job.
`tests/platform/test_release_gate.py` runs the gate's script and proves that it dispatches nothing."""
SOURCE_DISPATCH = 'gh workflow run platform-release-source.yml --ref "$head" -f pr="$number"'
"""One of the two runs a control job besides the gates starts: GitHub holds the `pull_request` run of a pull request the
workflow token opened, so the release automation dispatches the release source check on the head branch of the release
pull request it just opened. The check builds and tests nothing (`CONTROL`); any other start in the same job, also a
dispatch of another workflow, stays a breach."""
GATE_DISPATCH = 'gh workflow run platform-release-gate.yml --ref "$head" -f pr="$number"'
"""The other one, for the same reason and only for staging -> main (owner's order of 2026-12-28, ADR-1821): the release
gate, whose status would be missing until a person approved the held run."""
SOURCE_DISPATCHERS = frozenset({"auto-release-pr.yaml/create-release-pr"})
"""The jobs that may run `SOURCE_DISPATCH` and `GATE_DISPATCH`: the release automation's only job."""
HEAVY_COMMAND = re.compile(
    r"\bpytest\b|python3?\s+-m\s+pytest|agent_ci_check\.py\s+(?:platform|legacy|web)\b|test:e2e|playwright\s+test"
    r"|\bmake\b[^\n]*\bplatform-(?:test|ci|e2e|web(?!-check\b))\S*"
    r"|\b(?:npm|pnpm|yarn)\s+(?:run\s+)?test\b"
    r"|\bvitest\b"
)
"""The commands of the heavy suites (`make PYTHON=python3 platform-lint platform-types` stays light, and so does
`python3 -I scripts/light_consistency.py platform|web` of `platform-pr-check`, which runs only the fast consistency
tests of tests/platform/light-consistency.json, pinned by tests/platform/test_light_consistency.py, and
`make platform-web-check`, the release build checks of the web client in `platform-pr-check`: about a minute, no
service, database, browser or Docker; `make platform-web` and `make platform-web-e2e` stay heavy)."""
LABEL_LITERAL = re.compile(r"label\.name\s*[!=]=\s*'([^']*)'|labels\.\*\.name\s*,\s*'([^']*)'")


def normal(text: str) -> str:
    return " ".join(text.split())


def load(path: Path) -> dict[Any, Any]:
    data: dict[Any, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return data


def triggers(data: dict[Any, Any]) -> dict[str, Any]:
    on = data[True] if True in data else data["on"]  # YAML 1.1 reads the key `on` as True
    if isinstance(on, str):
        return {on: None}
    if isinstance(on, list):
        return dict.fromkeys(on)
    return dict(on)


ALLOWED_EVENTS = frozenset(
    {"push", "pull_request", "issue_comment", "workflow_dispatch", "workflow_call", "schedule", "workflow_run"}
)
"""The only events a workflow of this repository may name; `status`, `check_suite`, `check_run`, `merge_group`,
`repository_dispatch`, `pull_request_target`, the review events and every other event are refused. The one exception:
`merge_group` in a workflow of `QUEUE_FILES`, with exactly `QUEUE_TRIGGER` (ADR-1458)."""
LIGHT_TRIGGER_SET = {
    "workflow_dispatch": {"inputs": ["extended", "head", "pr"]},
    "push": {"branches": ["develop", "staging", "main"]},
}
SIGNAL_TYPES = ["opened", "reopened", "synchronize", "edited", "ready_for_review"]
RELEASE_SOURCE_TYPES = ["opened", "reopened", "synchronize", "edited"]
"""The `pull_request` types of the release source check: no `ready_for_review`, since marking the draft ready changes
neither its head nor a fact the check reads, and the result of the head stands already (the automation dispatches the
check when it opens the release pull request, `SOURCE_DISPATCH`)."""
CANCEL_TRIGGER_SET = {"push": CANCEL_PUSH, "pull_request": CANCEL_CLOSE}
"""The canceller: a push that changes a file of every branch but develop, staging, main and the merge queue's (ADR-957,
ADR-1458) and the close of a pull request into any base but staging and main."""
CANCEL_EXPRESSION = (
    "github.event_name == 'pull_request' && (github.event.pull_request.head.repo.full_name == github.repository && "
    "github.head_ref != 'develop' && github.head_ref != 'staging' && github.head_ref != 'main' && "
    "format('refs/heads/{0}', github.head_ref) || format('refs/pull/{0}/merge', github.event.pull_request.number)) "
    "|| github.ref"
)
CANCEL_KEY = "${{ " + CANCEL_EXPRESSION + " }}"
"""The key of every canceller group, light and heavy: the pushed ref of a feature branch (the trigger `CANCEL_PUSH`
starts no run for develop, staging, main or the merge queue), or for a closed pull request the ref of its head branch
in this repository (`refs/heads/<head_ref>`, what a dispatched run's `github.ref` is). A closed release pull request,
fork pull request or other pull request whose head is develop, staging or main keys by its own `refs/pull/<n>/merge`
(the group of its own `pull_request` runs), built from its number: `github.ref` of a pull request closed by its merge
is its base branch, so it is never the key, and the close never cancels the push runs of its head or its base."""
PUSH_GUARD_KEY = (
    "${{ (github.event_name == 'push' && (github.ref == 'refs/heads/develop' || github.ref == 'refs/heads/staging' || "
    "github.ref == 'refs/heads/main')) && format('none-{0}', github.run_id) || (" + CANCEL_EXPRESSION + ") }}"
)
"""The former key, with a group of its own for a push to develop, staging or main: redundant since the trigger leaves
those pushes out, so a canceller job that still carries it is a breach (the mutations X-*-keeps-the-push-guard)."""


def _glob(pattern: str) -> re.Pattern[str]:
    """A branch filter pattern of GitHub's filter cheat sheet, for the special characters the canceller's patterns use:
    `**` any characters, `*` any but `/`, the other characters literally. A pattern with a special character this model
    does not cover (`?`, `+`, `[`, `]`) is refused, so a new pattern cannot pass on a wrong reading of it."""
    assert not set(pattern) & set("?+[]"), f"the push filter model does not cover {pattern!r}"
    out = ""
    index = 0
    while index < len(pattern):
        if pattern.startswith("**", index):
            out, index = out + ".*", index + 2
        elif pattern[index] == "*":
            out, index = out + "[^/]*", index + 1
        else:
            out, index = out + re.escape(pattern[index]), index + 1
    return re.compile(out)


def _matches(patterns: Any, name: str) -> bool:
    """GitHub's ordered patterns: a `!` pattern excludes what an earlier one included, and the last match decides."""
    matched = False
    for pattern in patterns or []:
        text = str(pattern)
        if text.startswith("!"):
            matched = matched and not _glob(text[1:]).fullmatch(name)
        elif _glob(text).fullmatch(name):
            matched = True
    return matched


def paths_start_a_run(spec: Any, changed: Sequence[str]) -> bool:
    """Whether the path filter of a trigger (`paths` or `paths-ignore`) lets a run start for the `changed` files:
    without one every push runs; with `paths` at least one changed file must match, with `paths-ignore` at least one
    must not be ignored. A push that changes no file - the creation of a branch at an existing commit, an empty commit
    - starts no run under either filter."""
    spec = spec if isinstance(spec, dict) else {}
    if "paths" in spec:
        return any(_matches(spec["paths"], path) for path in changed)
    if "paths-ignore" in spec:
        return any(not _matches(spec["paths-ignore"], path) for path in changed)
    return True


def close_starts_a_run(spec: Any, base: str) -> bool:
    """Whether GitHub starts a `pull_request` run for the close of a pull request into `base`: its `branches` and
    `branches-ignore` name the base branch (never the head)."""
    spec = spec if isinstance(spec, dict) else {}
    if "closed" not in (spec.get("types") or []):
        return False
    if "branches-ignore" in spec:
        return not any(_glob(str(pattern)).fullmatch(base) for pattern in spec["branches-ignore"])
    if "branches" in spec:
        return _matches(spec["branches"], base)
    return True


def push_starts_a_run(spec: Any, ref: str, changed: Sequence[str] = ("src/app.py",)) -> bool:
    """Whether GitHub starts a `push` run of a workflow whose push trigger is `spec` for the pushed `ref` that changes
    the files `changed` (empty: a branch created at an existing commit, or an empty commit): no filter runs for every
    branch and tag; a filter of branches alone (`branches` or `branches-ignore`) runs for no tag, and a filter of tags
    alone for no branch. Under `branches` the patterns are read in order, a `!` pattern excludes what an earlier one
    included, and the last match decides; a path filter decides last (`paths_start_a_run`)."""
    spec = spec if isinstance(spec, dict) else {}
    return _ref_starts_a_run(spec, ref) and paths_start_a_run(spec, changed)


def _ref_starts_a_run(spec: dict[str, Any], ref: str) -> bool:
    """The branch and tag part of `push_starts_a_run`."""
    branch = ref.removeprefix("refs/heads/") if ref.startswith("refs/heads/") else None
    tag = ref.removeprefix("refs/tags/") if ref.startswith("refs/tags/") else None
    has_branches = "branches" in spec or "branches-ignore" in spec
    has_tags = "tags" in spec or "tags-ignore" in spec
    name, include, ignore = (
        (branch, spec.get("branches"), spec.get("branches-ignore"))
        if branch is not None
        else (tag, spec.get("tags"), spec.get("tags-ignore"))
    )
    if name is None:
        return False
    if not has_branches and not has_tags:
        return True
    if (branch is not None and not has_branches) or (tag is not None and not has_tags):
        return False
    if ignore is not None:
        return not any(_glob(str(pattern)).fullmatch(name) for pattern in ignore)
    return _matches(include, name)


CALL_TRIGGER = {"inputs": ["commit"]}
"""The call of a heavy suite; the input is the commit of develop that `heavy-results.yml` tests."""
HEAVY_TRIGGER_SET: dict[str, dict[str, Any]] = {"workflow_dispatch": {}, "workflow_call": CALL_TRIGGER}
"""A heavy suite: by hand, or called by the workflow a person started (`HEAVY_RESULTS_FILE`)."""
TRIGGER_SETS: dict[str, dict[str, dict[str, Any]]] = {
    "agent-core-dev.yaml": {"push": {"branches": ["develop"]}, "workflow_dispatch": {}},
    "agent-core-prd.yaml": {"push": {"branches": ["main"]}, "workflow_dispatch": {}},
    "auto-release-pr.yaml": {"push": {"branches": ["develop", "staging"]}, "workflow_dispatch": {}},
    "ci-after-review-1.yml": {"issue_comment": {"types": ["created"]}, "workflow_dispatch": {"inputs": ["pr"]}},
    CANCEL_FILE: CANCEL_TRIGGER_SET,
    CANCEL_NOTHING: {"workflow_call": {}},
    **{name: {"workflow_call": {}} for name in CANCEL_LINKS},
    # by hand only: every heavy suite on one commit of develop, and the pull request with their results
    "heavy-results.yml": {"workflow_dispatch": {"inputs": ["commit"]}},
    # by hand only: the heavy test runs a branch touches, or the ones the input names (ADR-2968)
    DUE_TESTS_FILE: {"workflow_dispatch": {"inputs": ["runs"]}},
    # its caller names its own commit status, which a repeat of the failed guest tests alone takes off (ADR-3794)
    "platform-guest-linux.yml": {"workflow_dispatch": {}, "workflow_call": {"inputs": ["commit", "suite"]}},
    # the volume run of the hub: by hand, with the name of its own branch from the hub, or called by `heavy-results.yml`
    "platform-hub-volume.yml": {"workflow_dispatch": {"inputs": ["ref"]}, "workflow_call": CALL_TRIGGER},
    "platform-pr-check.yml": LIGHT_TRIGGER_SET | {"merge_group": QUEUE_TRIGGER},
    "platform-release-source.yml": {
        "pull_request": {"branches": ["staging", "main"], "types": RELEASE_SOURCE_TYPES},
        # the dispatch of the release automation for the release pull request it opened (`SOURCE_DISPATCH`)
        "workflow_dispatch": {"inputs": ["pr"]},
    },
    # an ordinary check of the release pull request: no schedule, no comment and no other run starts it (the owner's
    # order of 2026-12-26, ADR-1065 section 13), only its own events and the dispatch of the automation that opened it
    # (`GATE_DISPATCH`, owner's order of 2026-12-28)
    RELEASE_GATE_FILE: {
        "pull_request": {"branches": ["main"], "types": ["opened", "reopened", "synchronize"]},
        "workflow_dispatch": {"inputs": ["pr"]},
    },
    # by hand only: the heavy results check of the release pull request develop -> staging (ADR-2559)
    HEAVY_CHECK_FILE: {"workflow_dispatch": {}},
    # by hand also with the test files of a storage comparison
    "platform-runner.yml": HEAVY_TRIGGER_SET | {"workflow_dispatch": {"inputs": ["storage_comparison"]}},
    "platform-static.yml": LIGHT_TRIGGER_SET | {"merge_group": QUEUE_TRIGGER},
    "platform-web-e2e.yml": HEAVY_TRIGGER_SET,
    "platform-web.yml": HEAVY_TRIGGER_SET,
    "test.yml": HEAVY_TRIGGER_SET,
}
"""The complete trigger set of EVERY workflow (`trigger_set`): its events with their branches, ignored branches,
types, paths, followed workflows, crons and dispatch input names. A new workflow, a new event, a new branch or type,
another followed workflow or another cron fails until it is named here."""
TRIGGER_KEYS = ("branches", "branches-ignore", "tags", "tags-ignore", "types", "paths", "paths-ignore", "workflows")


def trigger_set(data: dict[Any, Any]) -> dict[str, dict[str, Any]]:
    """The complete trigger set of a workflow, in the form of `TRIGGER_SETS`."""
    found: dict[str, dict[str, Any]] = {}
    for event, value in triggers(data).items():
        spec = value if isinstance(value, dict) else {}
        entry: dict[str, Any] = {key: spec[key] for key in TRIGGER_KEYS if key in spec}
        if event == "schedule":
            entry["cron"] = [item.get("cron") if isinstance(item, dict) else item for item in (value or [])]
        if isinstance(spec.get("inputs"), dict):
            entry["inputs"] = sorted(spec["inputs"])
        found[str(event)] = entry
    return found


def _trigger_set_breaches(name: str, data: dict[Any, Any]) -> list[str]:
    """D, the allowlist of every workflow's complete trigger set and of the events at all."""
    allowed = ALLOWED_EVENTS | ({"merge_group"} if name in QUEUE_FILES else set())
    found = [f"{name}: event {event} refused" for event in sorted(set(triggers(data)) - allowed)]
    if name not in TRIGGER_SETS:
        found.append(f"{name}: trigger set not allowlisted ({trigger_set(data)})")
    elif trigger_set(data) != TRIGGER_SETS[name]:
        found.append(f"{name}: trigger set changed ({trigger_set(data)})")
    return found


def required_names() -> frozenset[str]:
    """The check names branch protection or the lifecycle may require: the light jobs, the release refusal and the
    `required_checks` of `.github/pr-guard.json`. No skipped or cancelling job may carry one of them."""
    config = json.loads((ROOT / ".github" / "pr-guard.json").read_text(encoding="utf-8"))
    names = {job for _file, job in LIGHT_JOBS} | {"release source branch"}
    for listed in config["lifecycle"]["required_checks"].values():
        names |= set(listed)
    return frozenset(names)


def _job_name(job_name: str, job: dict[str, Any]) -> str:
    return str(job.get("name") or job_name)


def _group(data: dict[Any, Any]) -> str | None:
    concurrency = data.get("concurrency")
    return normal(str(concurrency.get("group"))) if isinstance(concurrency, dict) else None


def _resolved_group(data: dict[Any, Any]) -> str | None:
    """The group as GitHub evaluates it on a branch: `${{ github.workflow }}` is the workflow's name."""
    group = _group(data)
    return None if group is None else group.replace("${{ github.workflow }}", str(data.get("name")))


def light_group(data: dict[Any, Any]) -> str:
    """The exact group of a light workflow: its name and the ref, on develop as on every other branch (ADR-957, addendum
    "A newer head of develop cancels the light runs of older heads"), so the canceller of a push to the same branch
    joins it (a workflow's own `github.workflow` is not the canceller's)."""
    return f"{data.get('name')}-${{{{ github.ref }}}}"


def _light_trigger_breaches(name: str, on: dict[str, Any]) -> list[str]:
    """A light workflow has exactly the shared triggers: a dispatch with the inputs `pr` and `head` and a push to
    exactly develop, staging and main, and for a workflow of `QUEUE_FILES` also the merge queue of develop, exactly
    `QUEUE_TRIGGER` (ADR-1458). No `pull_request`: the release pull requests take the result of their head's push run
    (ADR-957)."""
    allowed = LIGHT_TRIGGERS | ({"merge_group"} if name in QUEUE_FILES else set())
    found = [f"{name}: trigger {event} not allowed in a light workflow" for event in sorted(set(on) - allowed)]
    if name in QUEUE_FILES and on.get("merge_group") != QUEUE_TRIGGER:
        found.append(f"{name}: the merge queue trigger is not exactly {QUEUE_TRIGGER!r}")
    dispatch = on.get("workflow_dispatch")
    inputs = dispatch.get("inputs") if isinstance(dispatch, dict) else None
    inputs = inputs if isinstance(inputs, dict) else {}
    if "workflow_dispatch" not in on:
        found.append(f"{name}: light workflow without workflow_dispatch")
    elif not isinstance(inputs.get("head"), dict) or inputs["head"].get("required") is not True or "pr" not in inputs:
        found.append(f"{name}: light workflow_dispatch without the input head (required) and pr")
    push = on.get("push") if "push" in on else None
    branches = (push or {}).get("branches") if isinstance(push, dict) else None
    if "push" not in on:
        found.append(f"{name}: light workflow without push")
    elif not isinstance(branches, list) or set(branches) != BRANCHES:
        found.append(f"{name}: push of a light workflow must name exactly the branches {sorted(BRANCHES)}")
    return found


def _heavy_group_breaches(name: str, data: dict[Any, Any], group: str | None, cancel: Any) -> list[str]:
    """A heavy suite's group names it in words: in a run `heavy-results.yml` calls, `github.workflow` is the caller's
    name, which would put all four suites into one group with the caller (a deadlock, and suites that cancel each
    other); by hand it is the same group as `REF_GROUP`, the one the canceller of its branch joins."""
    want = f"{data.get('name')}-${{{{ github.ref }}}}"
    if group != normal(want):
        return [f"{name}: concurrency group is not {want}"]
    if cancel is not True:
        return [f"{name}: concurrency without cancel-in-progress: true"]
    return []


def _concurrency_breaches(name: str, data: dict[Any, Any], on: dict[str, Any]) -> list[str]:
    """K and E: the group and the cancel of every workflow."""
    concurrency = data.get("concurrency")
    group = _group(data)
    cancel = concurrency.get("cancel-in-progress") if isinstance(concurrency, dict) else None
    found: list[str] = []
    if name in CANCELLERS:
        return found  # `_canceller_breaches`
    if name in SERIALIZED_GROUPS:
        pinned = SERIALIZED_GROUPS[name]
        if pinned is None and concurrency is not None:
            found.append(f"{name}: serialized workflow got a concurrency group")
        elif pinned is not None and group != normal(pinned):
            found.append(f"{name}: serialized workflow's group changed")
        elif pinned is not None and cancel is not False:
            found.append(f"{name}: serialized workflow must keep cancel-in-progress: false")
    elif name in HEAVY_SUITES:
        found += _heavy_group_breaches(name, data, group, cancel)
    elif not ("workflow_call" in on and not set(on) - MANUAL):  # only a workflow run by hand or called by one runs
        # in its caller's group; one with an automatic trigger next to `workflow_call` needs its own
        if name in LIGHT_FILES:
            want = light_group(data)
        elif "pull_request" in on or "pull_request_target" in on:
            want = GROUP
        else:
            want = REF_GROUP
        if group != normal(want):
            found.append(f"{name}: concurrency group is not {want}")
        elif cancel is not True:
            found.append(f"{name}: concurrency without cancel-in-progress: true")
    return found


def _workflow_file(uses: str) -> str:
    """The file name a `uses` names (`./.github/workflows/x.yml` or `owner/repo/.../x.yml@ref` -> `x.yml`)."""
    return uses.rsplit("/", maxsplit=1)[-1].split("@", maxsplit=1)[0]


def _light_workflow(uses: str) -> bool:
    """A `uses` that names a light workflow of this repository: a local path only - a remote reusable workflow of the
    same file name (`owner/repo/.github/workflows/platform-static.yml@ref`) is another workflow."""
    return uses.startswith("./.github/workflows/") and _workflow_file(uses) in LIGHT_FILES


def pin(data: dict[Any, Any]) -> str:
    """The digest of a workflow's triggers and jobs (`CONTROL_PINS`)."""
    text = json.dumps({"on": triggers(data), "jobs": data.get("jobs")}, sort_keys=True, default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def _pull_request_breaches(name: str, data: dict[Any, Any], on: dict[str, Any]) -> list[str]:
    """R, the owner rule itself: no job takes a runner on an event of an ordinary pull request (a `pull_request*`
    event, a review, a comment, a completed run of a pull request) unless it is the gate's exactly, and a push of a
    feature branch takes no runner. A `pull_request` trigger names only the release bases, and its jobs carry the
    exact release condition (`RELEASE_GATED`) or are the stated refusal (`REFUSAL`)."""
    found = [
        f"{name}: {event} starts a run on an ordinary pull request (ADR-902)"
        for event in sorted(set(on) & FORBIDDEN_EVENTS)
    ]
    jobs = data.get("jobs") or {}
    closed_only = on.get("pull_request") == CANCEL_CLOSE and all(_takes_no_runner(job) for job in jobs.values())
    if "pull_request" in on and not (name == CANCEL_FILE and closed_only):
        found += _release_breaches(name, jobs, on.get("pull_request"))
        found += _release_trigger_breaches(name, on.get("pull_request"))
    found += _comment_and_run_breaches(name, jobs, on)
    if "push" in on:
        push = on.get("push")
        branches = push.get("branches") if isinstance(push, dict) else None
        if not (isinstance(branches, list) and set(branches) <= BRANCHES and "branches-ignore" not in (push or {})):
            for job_name, job in jobs.items():
                if not _takes_no_runner(job):
                    found.append(f"{name}/{job_name}: a push of a feature branch takes a runner")
    return found


def _takes_no_runner(job: dict[str, Any]) -> bool:
    """A job that is skipped by `if: false`, or that only calls a link of the canceller's chain or its end
    `ci-cancel-nothing.yml` (whose own job is skipped by `if: false`, `_canceller_breaches`) with no `if`, `needs`,
    `strategy` or `with` of its own (ADR-957)."""
    if job.get("if") is False:
        return True
    return job.get("uses") in set(CANCEL_CALLS.values()) and set(job) <= {"name", "concurrency", "uses"}


def _release_breaches(name: str, jobs: dict[str, Any], filters: Any) -> list[str]:
    """`pull_request` only into the release bases, each job with its exact release condition or the stated refusal."""
    found: list[str] = []
    filters = filters if isinstance(filters, dict) else {}
    branches = filters.get("branches")
    if not isinstance(branches, list) or not set(branches) <= RELEASE_BASES or "branches-ignore" in filters:
        found.append(f"{name}: pull_request reaches an ordinary pull request (branches {branches})")
    for job_name, job in jobs.items():
        want = RELEASE_GATED.get((name, job_name))
        if (name, job_name) in REFUSAL:
            continue
        if want is None or normal(str(job.get("if") or "")) != normal(want):
            found.append(f"{name}/{job_name}: takes a runner on pull_request of an ordinary pull request")
    return found


RELEASE_NEWER_COMMIT = "a newer commit of a release pull request may start no run"
"""Every newer commit of a release pull request starts a newer run of each release workflow, which judges the new head
(no canceller fires for a commit of develop or staging as the head of a pull request, and no release workflow has a
concurrency group, so the older run ends by itself and reports on the older head only)."""


def _release_trigger_breaches(name: str, filters: Any) -> list[str]:
    """A release pull request's newer commit must start a newer run of every workflow that ran for the older one: no
    `paths` or `paths-ignore` filter (a newer commit that drops every matching change would start none) and the type
    `synchronize` (GitHub's default types include it)."""
    filters = filters if isinstance(filters, dict) else {}
    found = [
        f"{name}: pull_request with {key}: {RELEASE_NEWER_COMMIT}"
        for key in ("paths", "paths-ignore")
        if key in filters
    ]
    types = filters.get("types")
    if types is not None and "synchronize" not in (types if isinstance(types, list) else [types]):
        found.append(f"{name}: pull_request without synchronize: {RELEASE_NEWER_COMMIT}")
    return found


RELEASE_WORKFLOWS = ("platform-release-source.yml", RELEASE_GATE_FILE)
"""Every workflow with a `pull_request` trigger for the release pull requests (the canceller's `closed` aside). The
light workflows have none: a release pull request takes the result of its head's push run (ADR-957)."""
RELEASE_COMMIT_RULE = (
    "On a release pull request no canceller fires for a newer commit, so every workflow that runs for it has no "
    "`paths` or `paths-ignore` filter on its `pull_request` trigger and runs on `synchronize`: each newer commit that "
    "leaves the pull request without a merge conflict starts a newer run, also when the newer commit drops every "
    "change such a filter would match. Neither `release source branch` nor the release gate has a concurrency group, "
    "so GitHub cancels none of their runs: a run of an older head ends by itself and reports on that older head only, "
    "and no cancelled check run of a second run for the same head turns the release pull request red."
)
RELEASE_CONFLICT_RULE = (
    "For the same reason a newer commit of `develop` or `staging` that leaves a release pull request with a merge "
    "conflict starts no `pull_request` run: the run of the older head goes on to its end, and its check runs stay on "
    "the older head. So the new head has no run of `release source branch`, and where the branch protection requires "
    "that check, the missing check blocks the merge until the conflict is resolved and a newer commit starts a run; a "
    "missing required check never passes. The light checks of a release pull request "
    "are the push runs of its head's commit (ADR-957): with or without a merge conflict, a push on `develop` or "
    "`staging` cancels the light run of the older head."
)
"""A review of another repository of the rule: GitHub starts no `pull_request` run while a pull request has a merge
conflict, so a conflicted
release pull request starts no newer run and its older head keeps the only run; its new head lacks the required check
`release source branch`, which blocks the merge (a missing required check never passes) until a newer commit without a
conflict starts a run, so no workflow changes."""
RELEASE_WRONG = (
    "each newer commit starts a newer run in the same group",
    # Review 1 of #2001: not cancelling is the rule for every release pull request, not a gap of the conflicted one
    "No workflow closes this gap",
    "a newer commit that leaves a release pull request with a merge conflict, a commit with a skip",
    "a conflicted release pull request, a skip instruction",
    # the testing spec without the conflict limit (Review 1 at 6d03e219)
    "runs both on every commit, also",
    "runs it on every commit,",
    "runs it on every commit)",
    "every commit of the release PRs into `staging` or `main` (opened",
)
"""Wordings no document of the rule may hold: the unqualified claim that every commit of a release pull request starts
a run (a conflicted release pull request starts no newer run), and the former claims that a newer run of a release
pull request cancels the older one in a shared group, that a conflicted release pull request leaves a gap no workflow
closes, and that only a conflicted release pull request is an exception to cancelling (none of its runs is cancelled
since #2001)."""


def test_exactly_these_workflows_run_on_a_release_pull_request() -> None:
    workflows = committed()
    with_trigger = {
        name for name, data in workflows.items() if "pull_request" in triggers(data) and name != CANCEL_FILE
    }
    assert with_trigger == set(RELEASE_WORKFLOWS)


@pytest.mark.parametrize("name", sorted(LIGHT_FILES))
def test_a_release_pull_request_takes_the_light_result_of_its_head_s_push_run(name: str) -> None:
    """ADR-957: no light workflow runs on `pull_request`; its push run of develop or staging - the head branches of the
    release pull requests - runs on every commit of these branches without a paths filter and keeps its required job
    unskipped there, so the check run (`static`, `check`) of exactly the release pull request's head commit exists and
    reports the real result (a skipped job would count as passed). The part `web` of platform-pr-check has no work on
    a push; its job `check` runs on it and needs only the part `platform` green there (ADR-1998)."""
    data = load(WORKFLOWS / name)
    on = triggers(data)
    assert "pull_request" not in on
    assert set(on["push"]) == {"branches"}
    assert {"develop", "staging"} <= set(on["push"]["branches"])
    assert {(name, job) for job in data["jobs"]} <= LIGHT_JOBS
    for job_name, job in data["jobs"].items():
        assert normal(str(job["if"])) == normal(light_condition(f"{name}/{job_name}"))
    assert _resolved_group(data) == f"{data['name']}-${{{{ github.ref }}}}"


def test_the_required_check_of_a_release_pull_request_comes_from_the_push_run() -> None:
    """The lifecycle reads every run of the head's commit, whatever its event (`ci_state`: `_runs(..., event=None)`),
    so the push run's `check` is the release pull request's required check (ADR-957)."""
    import inspect  # noqa: PLC0415

    from agent_cli import pr_lifecycle  # noqa: PLC0415

    source = inspect.getsource(pr_lifecycle.ci_state)
    assert "_runs(api, assessment.repo, assessment.head_sha, event=None)" in source


@pytest.mark.parametrize("name", RELEASE_WORKFLOWS)
def test_a_release_pull_request_s_newer_commit_without_a_conflict_starts_a_newer_run_and_cancels_none(
    name: str,
) -> None:
    """Evidence per workflow: no paths filter and `synchronize` among the types, so every newer commit starts a newer
    run - whenever GitHub starts a `pull_request` run, that is unless the newer commit leaves the pull request with a
    merge conflict (`RELEASE_CONFLICT_RULE`) -, and no concurrency group at the workflow or the job level, so GitHub
    cancels no run and no cancelled check run stays on a release head. The release gate's script keeps the order of
    its runs, and a run that finds a newer judging run ends green (`tests/platform/test_release_gate.py`); a run of the
    release source check ends within its minute and reports on the head it started on (the `ready_for_review` run
    51043233105 of #1997 was cancelled by the approved attempt 2 of the `opened` run 51037535471 for the same head and
    turned the release pull request red)."""
    data = load(WORKFLOWS / name)
    trigger = triggers(data)["pull_request"]
    assert not {"paths", "paths-ignore"} & set(trigger)
    assert "synchronize" in trigger["types"]
    assert SERIALIZED_GROUPS[name] is None
    assert "concurrency" not in data
    assert all("concurrency" not in job for job in data["jobs"].values())


@pytest.mark.parametrize("relative", ["docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md"])
def test_the_docs_state_when_a_release_pull_request_s_newer_commit_starts_a_newer_run(relative: str) -> None:
    text = _doc(relative)
    assert normal(RELEASE_COMMIT_RULE) in text
    assert normal(RELEASE_CONFLICT_RULE) in text
    assert [wrong for wrong in RELEASE_WRONG if wrong in text] == []


def test_the_a38_manifest_classifies_the_gate_and_the_cancellers_under_adr_902() -> None:
    """Review 2: the gate, the job of the canceller, the job of each link of its chain and the job at its end are
    exclusions of `.github/a38.json` with their reasons, and the reason of `platform-pr-check` states ADR-902, not the
    label rule of ADR-889 (`tests/test_a38_policy_manifest.py` proves the inventory complete)."""
    manifest = json.loads((ROOT / ".github" / "a38.json").read_text(encoding="utf-8"))
    reasons = {(entry["workflow"], entry["job"]): entry["reason"] for entry in manifest["exclusions"]}
    assert "part of the review process" in reasons[(f"{WF}{GATE_FILE}", GATE_JOB)]
    assert set(CANCEL_CHAIN) == CANCEL_TARGETS
    for name in sorted({CANCEL_FILE, *CANCEL_LINKS}):
        assert "skipped by if: false" in reasons[(f"{WF}{name}", CANCEL_JOB)]
    assert "skipped by if: false" in reasons[(f"{WF}{CANCEL_NOTHING}", "nothing")]
    check = reasons[(f"{WF}platform-pr-check.yml", "check")]
    assert "ADR-902" in check
    assert "draft or carries the label ci" not in check
    assert all(len(reason) <= 500 for reason in reasons.values())


TESTING_SPEC = "docs/platform/spec/07-testing.md"
TESTING_SENTENCES = (
    "a newer run of the same pull request (a newer head) or of the same branch cancels the older run in the "
    "same workflow, on `develop` as well (ADR-957). Only the current commit counts for release. "
    "The guard keeps at most one waiting run per pr group: one group "
    "per pull request, keyed by its number, and a fallback group keyed by head repository and branch for a completed "
    "run that names no pull request (docs/a38-guard.md).",
    # Review 2: the superseded rule is gone from the spec, the heavy suites stay as present text
    "Only the release pull requests and the pushes of `develop`, `staging` and `main` run them without it: a release "
    "pull request `develop` -> `staging` or `staging` -> `main` "
    "([ADR-758](../adr/758-three-environments-each-follows-its-branch.md)) of this repository takes both from the "
    "push run of its head's commit, which runs on every commit of `develop` and `staging`, also while the pull request "
    "is a draft or has a merge conflict, since the light jobs check no draft and no label "
    "([ADR-957](../adr/957-fewer-ci-runs-per-head.md)).",
    "The heavy suites (`test`, `platform-runner` with `platform-guest-linux`, `platform-web`, `platform-web-e2e`, "
    "`platform-hub-volume`) run only on an explicit manual start",
    # the reviews of this repository are records: the hub dispatches on the record, the gate on a comment
    "dispatch by the hub on the Review 1 record of the head, or by the gate `ci after review 1` on its Review 1 "
    "comment, only for an open PR of this repository into `develop` (inputs",
    "dispatch by the hub on the Review 1 record of the head, or by the gate `ci after review 1` on its Review 1 "
    "comment, only for an open PR of this repository into `develop`, whatever it changes (ADR-1921;",
    "on that record the hub itself (its job `prflow.dispatch`) then dispatches `platform-pr-check` and "
    "`platform-static` for that head, whatever the change touches, on a draft as well",
    "The gate `ci after review 1` (`ci-after-review-1.yml`) starts on a new Review 1 comment or by a dispatch with the "
    "pull request's number (`workflow_dispatch`). After either start its job itself checks that a defect-free Review 1 "
    "comment names the current head, and only then dispatches the same two workflows, on a draft only with the label "
    "`ci`.",
    "`check` of `platform-pr-check` and `static` of `platform-static`; the release gate judges every job of the runs "
    "of both light workflows (ADR-1921).",
    "The hub dispatches both for every ordinary pull request, and a release pull request takes both from the push "
    "run of its head on every commit.",
    "A draft gets no run of `platform-pr-check` until the hub dispatches it, which needs the defect-free Review 1 "
    "record of its head and no label, so its author marks it ready only after both.",
    # Review 2 of #3793: the push of the rows of the heavy runs stands between the light checks and Ready (ADR-3478)
    "The flow of a pull request into `develop` of this repository: defect-free Review 1 record, green light checks, "
    "the heavy runs the change owes, one push that changes nothing but the CSV files with their rows, light checks and "
    "a green `heavy test rows` at that head, Ready",
    # ADR-871 phase 3: no guard or lifecycle runs here; auto-merge requires platform-pr-check
    "Since ADR-871 phase 3 no guard and no lifecycle run in this repository: Draft and Ready are the author's, and the "
    "approval gate's `agent/approval` judges A38.",
    "A fork's pull request gets no CI from the gate, and no workflow approves a held run of it.",
    "`platform-static`, which the hub dispatches for every ordinary pull request (a release pull request takes it "
    "from the push run of its head on every commit), and `platform-pr-check`, two parts on runners of their own and "
    "the required job `check` after them, which runs no test and is green only when every part is green.",
    "Its part `platform tests` runs the fast consistency tests of `tests/platform/light-consistency.json`, and its "
    "part `web checks and release build`, when the change touches what the release build reads, also the release "
    "build checks of the web client (`npm run build:check`, the check of `make platform-web-check`).",
)
"""Review 1 pass 7: the CI definitions of the testing spec, as ADR-902 and the workflows have them."""
TESTING_WRONG = (
    # the gate also starts by workflow_dispatch
    "(`ci-after-review-1.yml`) starts only on a Review 1 comment",
    "(a newer head, or the label `ci`)",
    "The guard keeps at most one waiting run per pull request",
    "for its paths, `platform-static`",
    "`platform-static` runs only for its paths",
    "`platform-static` only for changes of its paths",
    # ADR-1921: static is required and dispatched for every change
    "the platform paths its script lists",
    "into `develop` that changes `src/`",
    "`platform-pr-check` alone:",
    "skipped until the label `ci` is set",
    "a run skipped for a label other than `ci`",
    # Review 2: the superseded ADR-889 sentences
    "The rest of this paragraph is the earlier rule",
    "superseding the start parts below",
    "`opened, synchronize, reopened, labeled`",
    "every job has the condition of ADR-889",
    "every `labeled` event of any other pull request runs the light checks again",
    "so a person sets `ci`, which starts the real run that decides the merge",
    "its `pull_request` run ends `skipped`",
    "PR to `develop`, `staging` or `main` that changes",
    "`platform-review-hold.yml` and its signal are gone",
    "a pull request has up to two such groups",
    # ADR-871 phase 3: no guard sets Ready or approves held runs here any more
    "so the lifecycle marks a draft ready only after both",
    "The guard approves the two light workflows for a fork's pull request",
    "the PR guard cannot mark a PR ready without them",
)


@pytest.mark.parametrize("sentence", TESTING_SENTENCES)
def test_the_testing_spec_states_the_current_ci_definitions(sentence: str) -> None:
    assert normal(sentence) in _doc(TESTING_SPEC)


def test_the_testing_spec_names_the_conflict_limit_of_a_release_pull_request() -> None:
    """The testing spec keeps no unqualified claim that a release pull request's own `pull_request` runs start on every
    commit (they start only while GitHub reports no merge conflict); its light checks are its head's push runs
    (ADR-957)."""
    text = _doc(TESTING_SPEC)
    assert [wrong for wrong in RELEASE_WRONG if wrong in text] == []


def test_the_testing_spec_keeps_no_stale_ci_claim() -> None:
    text = _doc(TESTING_SPEC)
    assert [wrong for wrong in TESTING_WRONG if wrong in text] == []


CANCEL_PUSH_REFS = [
    ("refs/heads/develop", False),
    ("refs/heads/staging", False),
    ("refs/heads/main", False),
    ("refs/heads/gh-readonly-queue/develop/pr-7-" + "a" * 40, False),
    ("refs/heads/gh-readonly-queue/main/pr-8-" + "b" * 40, False),
    ("refs/tags/v1.2.3", False),
    ("refs/tags/develop", False),
    ("refs/heads/feature", True),
    ("refs/heads/fix/a", True),
    ("refs/heads/fix/a/b", True),
    ("refs/heads/develop/feature", True),
    ("refs/heads/feature/develop", True),
    ("refs/heads/main-hotfix", True),
    ("refs/heads/staging2", True),
    ("refs/heads/gh-readonly-queue", True),
]
"""Which pushes start a canceller run: no push of exactly develop, staging or main, of the merge queue's branches or of
a tag; every other branch, nested names and names that only contain a long-lived branch's name included."""


@pytest.mark.parametrize(("ref", "starts"), CANCEL_PUSH_REFS)
def test_the_canceller_runs_for_feature_pushes_only(ref: str, starts: bool) -> None:
    """ADR-957, addendum: a push to develop, staging or main starts no canceller run, so it shows no cancel check and
    cancels nothing; a push of any feature branch still starts one."""
    assert push_starts_a_run(triggers(committed()[CANCEL_FILE])["push"], ref) is starts


@pytest.mark.parametrize("ref", ["refs/heads/feature", "refs/heads/fix/agent-parity-github-pull-screen"])
def test_a_branch_created_at_an_existing_commit_starts_no_canceller_run(ref: str) -> None:
    """ADR-957, addendum "No canceller run on a release commit": the creation of a feature branch at the tip of develop
    - by `github.create_branch`, a `git push` of an existing commit or GitHub's web page - changes no file, so GitHub
    starts no canceller run and no cancel check lands on the release pull request whose head is that commit (#1537,
    `5518400`, run 50164700882). An empty commit changes no file either."""
    on = triggers(committed()[CANCEL_FILE])
    assert push_starts_a_run(on["push"], ref, changed=()) is False
    # without the path filter the same push ran (the former trigger)
    assert push_starts_a_run({"branches": on["push"]["branches"]}, ref, changed=()) is True


@pytest.mark.parametrize(
    "changed",
    [
        ["src/agent_runner/github/push.py"],
        ["README.md"],
        [".gitignore"],
        [".github/workflows/ci-cancel.yml"],
        ["web/.env.example"],
        ["web/.storybook/main.ts"],
        ["docs/a.md", "src/b.py"],
    ],
)
def test_a_push_that_changes_a_file_still_starts_a_canceller_run(changed: list[str]) -> None:
    """Every push of a feature branch that changes any file, a dot file or a file below a dot directory included, still
    starts the canceller run that cancels the older runs of its branch (no loss of coverage beyond a push without a
    changed file)."""
    on = triggers(committed()[CANCEL_FILE])
    assert push_starts_a_run(on["push"], "refs/heads/feature", changed=changed) is True
    for branch in sorted(BRANCHES):
        assert push_starts_a_run(on["push"], f"refs/heads/{branch}", changed=changed) is False


@pytest.mark.parametrize(
    ("base", "starts"),
    [
        ("develop", True),
        ("feature", True),
        ("fix/a", True),
        ("staging", False),
        ("main", False),
        ("staging2", True),
        ("main-hotfix", True),
    ],
)
def test_only_the_close_of_a_release_pull_request_starts_no_canceller_run(base: str, starts: bool) -> None:
    """The close of a pull request into staging or main - a release pull request, whose head is develop or staging -
    runs on that head and keyed its own `refs/pull/<n>/merge`, in which no target runs, so it starts no run any more;
    the close of a pull request into develop or any other base (feature, fork, back-merge) cancels as before. The
    filter of `pull_request` names the base, so the exact names only."""
    on = triggers(committed()[CANCEL_FILE])
    assert close_starts_a_run(on["pull_request"], base) is starts


def test_no_target_runs_in_the_group_of_a_release_pull_request_s_close() -> None:
    """Why leaving out the close of a release pull request loses no cancellation: no light workflow or heavy suite runs
    on `pull_request`, so none of their runs is keyed `refs/pull/<n>/merge`."""
    workflows = committed()
    for target in sorted(CANCEL_TARGETS):
        assert "pull_request" not in triggers(workflows[target]), target
        assert "pull_request_target" not in triggers(workflows[target]), target


@pytest.mark.parametrize(
    ("spec", "changed", "starts"),
    [
        (None, [], True),
        ({"paths": ["**"]}, [], False),
        ({"paths": ["**"]}, ["a/b.py"], True),
        ({"paths": ["src/**"]}, ["docs/a.md"], False),
        ({"paths": ["**", "!docs/**"]}, ["docs/a.md"], False),
        ({"paths": ["**", "!docs/**"]}, ["docs/a.md", "src/b.py"], True),
        ({"paths-ignore": ["docs/**"]}, [], False),
        ({"paths-ignore": ["docs/**"]}, ["docs/a.md"], False),
        ({"paths-ignore": ["docs/**"]}, ["src/b.py"], True),
        ({"paths": ["*"]}, ["a/b.py"], False),
        ({"paths": [".*"]}, [".gitignore"], True),
        ({"paths": ["**/.*/**"]}, ["web/.storybook/main.ts"], True),
    ],
)
def test_the_path_filter_model_follows_github_s_rules(spec: Any, changed: list[str], starts: bool) -> None:
    """The model of `paths_start_a_run`: no filter runs always; `paths` needs one changed file that matches (the last
    matching pattern decides), `paths-ignore` one that is not ignored; no changed file starts no run under either."""
    assert paths_start_a_run(spec, changed) is starts


@pytest.mark.parametrize(
    ("spec", "ref", "starts"),
    [
        (None, "refs/tags/v1", True),
        ({"branches": ["**"]}, "refs/tags/v1", False),
        ({"branches-ignore": ["main"]}, "refs/tags/v1", False),
        ({"branches-ignore": ["main"]}, "refs/heads/main", False),
        ({"branches-ignore": ["main"]}, "refs/heads/feature", True),
        ({"tags": ["v*"]}, "refs/heads/feature", False),
        ({"tags": ["v*"]}, "refs/tags/v1", True),
        ({"branches": ["*"]}, "refs/heads/fix/a", False),
        ({"branches": ["**", "!main", "main"]}, "refs/heads/main", True),
        ({"branches": ["fix/*"]}, "refs/heads/fix/a", True),
        ({"branches": ["fix/*"]}, "refs/heads/fix/a/b", False),
        ({"branches": ["fix/**"]}, "refs/heads/fix/a/b", True),
        ({"branches": ["**", "!gh-readonly-queue/**"]}, "refs/heads/develop", True),
        ({"branches": ["**"]}, "refs/pull/1/merge", False),
    ],
)
def test_the_push_filter_model_follows_github_s_rules(spec: Any, ref: str, starts: bool) -> None:
    """The model of `push_starts_a_run`: no filter takes tags, a branch filter alone takes none, `*` stops at `/`, and
    the last matching pattern decides (the former trigger took develop)."""
    assert push_starts_a_run(spec, ref) is starts


@pytest.mark.parametrize("pattern", ["fix/a?", "fix/a+", "fix/[ab]"])
def test_the_push_filter_model_refuses_what_it_does_not_cover(pattern: str) -> None:
    """GitHub reads `?` and `+` as quantifiers of the preceding character and `[...]` as a set; the model covers none of
    them, so a pattern that uses one fails loudly instead of being read wrongly."""
    with pytest.raises(AssertionError, match="does not cover"):
        push_starts_a_run({"branches": [pattern]}, "refs/heads/fix/a")


@pytest.mark.parametrize("name", sorted(CANCEL_TARGETS))
def test_no_push_of_a_long_lived_branch_joins_a_target_s_group(name: str) -> None:
    """No canceller job keeps a group of its own for a push of develop, staging or main any more: such a push starts
    no run, so a heavy suite a person started there goes on; a newer manual run of the same suite still replaces its
    older run. The newer push run of a light workflow cancels the older one itself, by its own group, on develop too."""
    workflows = committed()
    on = triggers(workflows[CANCEL_FILE])
    for branch in sorted(BRANCHES):
        assert not push_starts_a_run(on["push"], f"refs/heads/{branch}")
    assert "none-" not in canceller_group(workflows, name)
    assert "github.run_id" not in canceller_group(workflows, name)
    assert workflows[name]["concurrency"]["cancel-in-progress"] is True


@pytest.mark.parametrize("name", sorted(HEAVY_SUITES))
def test_a_push_of_a_feature_branch_cancels_a_heavy_suite_started_there(name: str) -> None:
    workflows = committed()
    push = _run_on("refs/heads/feature", "push")
    dispatched = evaluate(_resolved_group(workflows[name]) or "", _run_on("refs/heads/feature", "workflow_dispatch"))
    assert evaluate(canceller_group(workflows, name), push) == dispatched


def test_no_two_targets_share_a_canceller_group() -> None:
    """One group per target: a heavy suite a person started is never cancelled by the start of another suite or of a
    light check, only by a newer commit, the close of its pull request or a newer manual run of the same suite."""
    workflows = committed()
    for event in (_run_on("refs/heads/feature", "push"), _closed(11, "feature", "develop")):
        groups = [evaluate(canceller_group(workflows, target), event) for target in sorted(CANCEL_TARGETS)]
        assert len(set(groups)) == len(groups), groups
    own = {_resolved_group(workflows[target]) for target in CANCEL_TARGETS}
    assert len(own) == len(CANCEL_TARGETS)


def _comment_and_run_breaches(name: str, jobs: dict[str, Any], on: dict[str, Any]) -> list[str]:
    """`issue_comment` only for the gate's exact condition; `workflow_run` for no workflow at all: its only user, the
    A38 guard, is removed (ADR-871 section 7, phase 3), and the approval gate of agent.dfx.swiss judges A38 on the
    platform, with no runner of this repository."""
    found: list[str] = []
    allowed = {(GATE_FILE, GATE_JOB): GATE_CONDITION}
    if "issue_comment" in on:
        for job_name, job in jobs.items():
            want = allowed.get((name, job_name))
            if want is None or normal(str(job.get("if") or "")) != normal(want):
                found.append(f"{name}/{job_name}: takes a runner on issue_comment of an ordinary pull request")
    if "workflow_run" in on:
        follows = (on.get("workflow_run") or {}).get("workflows")
        found.append(f"{name}: workflow_run follows {follows}; no workflow of this repository follows another")
        for job_name in jobs:
            found.append(f"{name}/{job_name}: takes a runner on workflow_run of an ordinary pull request")
    return found


def _gate_breaches(data: dict[Any, Any]) -> list[str]:
    """The gate: a new comment or a person's dispatch; one job with the exact condition and permissions; no checkout,
    no action, no code of the pull request; it dispatches every light workflow with the verified head."""
    name = GATE_FILE
    found: list[str] = []
    on = triggers(data)
    if set(on) != {"issue_comment", "workflow_dispatch"}:
        found.append(f"{name}: gate triggers {sorted(on)} are not issue_comment and workflow_dispatch")
    if (on.get("issue_comment") or {}).get("types") != ["created"]:
        found.append(f"{name}: gate must run on created comments only")
    if data.get("permissions") != GATE_PERMISSIONS:
        found.append(f"{name}: gate permissions are not {GATE_PERMISSIONS}")
    jobs = data.get("jobs") or {}
    if set(jobs) != {GATE_JOB}:
        found.append(f"{name}: gate jobs {sorted(jobs)} are not [{GATE_JOB!r}]")
    job = jobs.get(GATE_JOB) or {}
    if normal(str(job.get("if") or "")) != normal(GATE_CONDITION):
        found.append(f"{name}: the gate condition changed")
    steps = job.get("steps") or []
    if any("uses" in step for step in steps) or "services" in job or "container" in job or "uses" in job:
        found.append(f"{name}: the gate checks out or uses something")
    # the whole step is pinned exactly: one step, its name, shell and env by equality, and its script by the SHA-256 of
    # its exact text (indentation decides what Python runs, so no whitespace is normalised away). Any change - another
    # dispatch, a write through `gh api`, a line that overrides a checked value - needs the owner's review and a new
    # pin; the behaviour tests run the pinned script with a fake `gh`.
    if len(steps) != 1:
        found.append(f"{name}: {GATE_SCRIPT_CHANGED} ({len(steps)} steps, not one)")
    step = steps[0] if steps else {}
    if {key: value for key, value in step.items() if key != "run"} != GATE_STEP:
        found.append(f"{name}: {GATE_SCRIPT_CHANGED} (its name, shell or env changed)")
    if hashlib.sha256(str(step.get("run") or "").encode("utf-8")).hexdigest() != GATE_SCRIPT_SHA256:
        found.append(f"{name}: {GATE_SCRIPT_CHANGED}")
    # no expression in the script: GitHub would paste a comment's body, a title or a branch name into the code
    if any("${{" in str(step.get("run") or "") for step in steps):
        found.append(f"{name}: {GATE_SCRIPT_EXPRESSION}")
    return found


def _canceller_breaches(name: str, data: dict[Any, Any], workflows: dict[str, dict[Any, Any]]) -> list[str]:
    """X: the canceller (ADR-957) runs once on a push of any branch but exactly develop, staging, main and the merge
    queue's `gh-readonly-queue/**` (ADR-1458), and on a closed pull request; each of its jobs joins
    exactly one target's group on that branch, cancels, takes no runner (it only calls `ci-cancel-nothing.yml`, whose
    one job is skipped) and never carries a required check name. The trigger leaves develop, staging and main alone
    (`CANCEL_PUSH`), and a close keys a release, fork or back-merge pull request by its own number (`CANCEL_KEY`)."""
    if name == CANCEL_NOTHING:
        return _nothing_breaches(name, data)
    found: list[str] = []
    on = triggers(data)
    if name == CANCEL_FILE:
        if (
            set(on) != {"push", "pull_request"}
            or on.get("push") != CANCEL_PUSH
            or on.get("pull_request") != CANCEL_CLOSE
        ):
            found.append(f"{name}: canceller trigger is not a push {CANCEL_PUSH!r} and a close {CANCEL_CLOSE!r}")
    elif trigger_set(data) != {"workflow_call": {}}:
        found.append(f"{name}: canceller trigger {trigger_set(data)} is not workflow_call alone")
    if data.get("permissions") != {}:
        found.append(f"{name}: canceller with permissions")
    if "concurrency" in data:
        found.append(f"{name}: canceller with a workflow-level group (one run would cancel only one target)")
    jobs = data.get("jobs") or {}
    for job_name in sorted(set(jobs) - {CANCEL_JOB}):
        found.append(f"{name}/{job_name}: cancels {job_name}, which is no light workflow or heavy suite")
    job = jobs.get(CANCEL_JOB)
    target = CANCEL_LINKS.get(name, CANCEL_CHAIN[0])
    if not isinstance(job, dict):
        found.append(f"{name}/{CANCEL_JOB}: {target} has no canceller job")
    elif name == CANCEL_FILE:
        # the start of the chain holds no group: it only calls the first link
        if job != {"name": "cancel older runs", "uses": CANCEL_CALLS[name]}:
            found.append(f"{name}/{CANCEL_JOB}: canceller job runs (keys {sorted(job)}, uses {job.get('uses')!r})")
    else:
        found += _canceller_job_breaches(f"{name}/{CANCEL_JOB}", job, target, workflows.get(target), CANCEL_CALLS[name])
    return found


def _canceller_job_breaches(where: str, job: dict[str, Any], target: str, target_data: Any, uses: str) -> list[str]:
    """The one job of a link of the canceller's chain: its exact keys, the call of the next link (`uses`, the last one
    `ci-cancel-nothing.yml`), its name, `cancel-in-progress` and its group, which is the target's group with the
    canceller key."""
    found: list[str] = []
    if set(job) != {"name", "concurrency", "uses"} or job.get("uses") != uses:
        found.append(f"{where}: canceller job runs (keys {sorted(job)}, uses {job.get('uses')!r})")
    if job.get("name") != stem(target):
        found.append(f"{where}: canceller job name {job.get('name')!r} is not {stem(target)!r}")
    concurrency = job.get("concurrency")
    if not isinstance(concurrency, dict) or concurrency.get("cancel-in-progress") is not True:
        found.append(f"{where}: canceller without cancel-in-progress: true")
        return found
    target_group = _resolved_group(target_data) if isinstance(target_data, dict) else None
    ref = "-${{ github.ref }}"
    if target_group is None or not target_group.endswith(ref):
        found.append(f"{where}: the target's group {target_group} is not keyed by the ref")
    elif normal(str(concurrency.get("group"))) != normal(target_group[: -len(ref)] + "-" + CANCEL_KEY):
        found.append(f"{where}: canceller group {concurrency.get('group')} is not the target's group with its key")
    return found


def _nothing_breaches(name: str, data: dict[Any, Any]) -> list[str]:
    """`ci-cancel-nothing.yml`: only `workflow_call`, no permissions, and every job skipped by `if: false` (so the
    canceller's jobs that call it take no runner, `_takes_no_runner`); nothing it could call or run."""
    found: list[str] = []
    if trigger_set(data) != {"workflow_call": {}}:
        found.append(f"{name}: trigger set {trigger_set(data)} is not workflow_call alone")
    if data.get("permissions") != {}:
        found.append(f"{name}: with permissions")
    jobs = data.get("jobs") or {}
    if not jobs:
        found.append(f"{name}: no job")
    for job_name, job in jobs.items():
        if job.get("if") is not False or "uses" in job or "needs" in job:
            found.append(f"{name}/{job_name}: canceller job runs")
    return found


def _required_name_breaches(name: str, data: dict[Any, Any]) -> list[str]:
    """No canceller or gate job carries a required check name (a skipped job reports success)."""
    if not (name in CANCELLERS or name == GATE_FILE):
        return []
    required = required_names()
    return [
        f"{name}/{job_name}: carries the required check name {_job_name(job_name, job)!r}"
        for job_name, job in (data.get("jobs") or {}).items()
        if _job_name(job_name, job) in required
    ]


def _workflow_breaches(name: str, data: dict[Any, Any]) -> list[str]:
    """The rules D, E, H, K, R and e on the workflow level."""
    found: list[str] = []
    on = triggers(data)
    # e) schedule and workflow_run only in control workflows
    for event in ("schedule", "workflow_run"):
        if event in on and name not in CONTROL:
            found.append(f"{name}: {event} outside CONTROL")
    if name in LIGHT_FILES:
        found += _light_trigger_breaches(name, on)
        # nothing at the workflow level may neutralise the fail-closed first step: no `defaults` (a default shell such
        # as `true {0}` would replace bash, a default `working-directory` would move it), and the workflow `env` is
        # exactly the pinned map (BASH_ENV, ENV,
        # SHELLOPTS, BASHOPTS, BASH_FUNC_*, PATH and the like would change what bash runs)
        if "defaults" in data:
            found.append(f"{name}: workflow-level defaults in a light workflow")
        if (data.get("env") or {}) != LIGHT_WORKFLOW_ENV:
            found.append(f"{name}: workflow env {data.get('env')!r} is not the pinned {LIGHT_WORKFLOW_ENV!r}")
    # the control workflows' triggers and jobs are pinned exactly
    if name in CONTROL and pin(data) != CONTROL_PINS.get(name):
        found.append(f"{name}: control workflow changed its triggers or jobs (pin {pin(data)})")
    found += _trigger_set_breaches(name, data)
    found += _pull_request_breaches(name, data, on)
    found += _concurrency_breaches(name, data, on)
    found += _required_name_breaches(name, data)
    return found


def _step_breaches(where: str, step: dict[str, Any], *, kind: str, name: str, automatic: set[str]) -> list[str]:
    """b, G, J and L for one step of an automatically started job of `kind` light, control, gate or deploy."""
    found: list[str] = []
    run, uses = str(step.get("run") or ""), str(step.get("uses") or "")
    manual_only = normal(str(step.get("if") or "")) in (
        "github.event_name == 'workflow_dispatch'",
        "github.event_name != 'push'" if automatic == {"push"} else "-",
    )
    # the gate's dispatch is its purpose, pinned by `_gate_breaches`; `RELEASE_GATE_STARTS` is empty since ADR-1065
    # section 11 (the release gate starts no suite); the release automation starts the release source check and the
    # release gate and nothing else (`SOURCE_DISPATCH`, `GATE_DISPATCH`); every other automatic job starts no run
    if where in SOURCE_DISPATCHERS:
        run = run.replace(SOURCE_DISPATCH, "").replace(GATE_DISPATCH, "")
    if STARTS.search(run) and not manual_only and kind != "gate" and where not in RELEASE_GATE_STARTS:
        found.append(f"{where}: a step starts another workflow run")
    if "/.github/workflows/" in uses and not _light_workflow(uses):
        found.append(f"{where}: a step uses the workflow {uses}")
    if HEAVY_COMMAND.search(run):
        found.append(f"{where}: a step runs a heavy suite's command")
    if kind == "deploy":
        return found
    if DOCKER.search(run) or DOCKER_USES.search(uses) or uses.startswith("./.github/actions/docker"):
        found.append(f"{where}: {kind} job with a Docker build or compose step")
    if SERVICE.search(run):
        found.append(f"{where}: {kind} job starts a service")
    if BROWSER.search(run) or BROWSER.search(uses) or uses.startswith("browser-actions/"):
        found.append(f"{where}: {kind} job with a browser")
    if kind == "control":
        if TOOLS.search(run):
            found.append(f"{where}: control job calls a build, test or container tool")
        if uses and not uses.startswith(CONTROL_USES.get(name, ())):
            found.append(f"{where}: control job uses {uses}")
    return found


def _light_job_breaches(where: str, job: dict[str, Any], condition: str) -> list[str]:
    """c and D3: the exact light gate, and the fail-closed head check as the first step, before any checkout."""
    found: list[str] = []
    if normal(condition) != normal(light_condition(where)):
        found.append(f"{where}: lacks the light gate of ADR-902")
    found += _light_job_surroundings(where, job)
    # the whole first step, its `run` text included, equals RACE_STEP exactly: no line may be added, removed or changed
    first = (job.get("steps") or [None])[0]
    if first != RACE_STEP:
        found.append(f"{where}: its first step is not the fail-closed head check")
    # nothing may turn the failure into a pass: no continue-on-error (also as an expression), shell, timeout or
    # working directory on the first step, and no continue-on-error on the job
    if isinstance(first, dict) and set(first) != RACE_STEP_KEYS:
        found.append(f"{where}: the fail-closed head check has the keys {sorted(first)}, not {sorted(RACE_STEP_KEYS)}")
    if "continue-on-error" in job:
        found.append(f"{where}: continue-on-error on a light job")
    # no later step runs after a failed first step: no always(), failure() or !cancelled() in its condition. The one
    # step that must run is pinned here exactly: the last step, which posts a dispatched run's result as its commit
    # status (ADR-2111) and runs no code of the head; any other text, key or place of it is a breach. The job `check`
    # has more, each pinned in its one place: the light result of a head of develop, before the budget step (ADR-957),
    # before it the result of the static checks (ADR-2775) and before that the verdicts on the two lists (ADR-2559)
    steps = job.get("steps") or []
    final = _light_final(where)
    for index, step in enumerate(steps[1:], start=1):
        if index == len(steps) - 1 and final is not None and step == final:
            continue
        pinned = {3: dispatch_status.develop_result(), 4: dispatch_status.static_result()}.get(len(steps) - index)
        if where == "/".join(dispatch_status.DEVELOP_RESULT) and step == pinned:
            continue
        if _lists_step(where, steps, index):
            continue
        if "if" in step and runs_after_failure(step["if"]):
            found.append(f"{where}: step {index} runs after a failure ({step.get('if')!r})")
    return found


def _lists_step(where: str, steps: list[dict[str, Any]], index: int) -> bool:
    """Whether this is one of the two steps of the two lists (ADR-2559, amendment of 2026-12-27), the one of the part
    `platform` that judges or the one of the job `check` that posts, in its one place, with exactly its condition. That
    condition needs the static checks to have passed, and they have no condition of their own, so none of this runs
    after a failed head check of the part."""
    step, static = steps[index], [step for step in steps[:index] if step.get("id") == "static"]
    if where == "platform-pr-check.yml/check":
        named = step.get("name") == dispatch_status.LISTS_POST_STEP and len(steps) - index == 5
        return named and step.get("if") == dispatch_status.LISTS_POST_CONDITION
    return (
        where == "platform-pr-check.yml/platform"
        and step.get("name") == dispatch_status.LISTS_STEP
        and len(steps) - index == 2
        and step.get("if") == dispatch_status.LISTS_CONDITION
        and [set(checks) for checks in static] == [{"name", "id", "run"}]
    )


def _light_final(where: str) -> dict[str, Any] | None:
    """The pinned last step of the light job `<file>/<job>` (ADR-2111), or None for a job without one."""
    name, _, job_name = where.partition("/")
    if (name, job_name) not in dispatch_status.LIGHT_CONTEXTS:
        return None
    return dispatch_status.light_final(name, job_name)


FINAL_STEP_EDITS: tuple[tuple[str, Any], ...] = (
    ("runs-code", lambda steps: steps[-1].update({"run": steps[-1]["run"] + "make platform-web-check\n"})),
    ("other-context", lambda steps: steps[-1]["env"].update({"CONTEXT": "check"})),
    ("any-event", lambda steps: steps[-1].update({"if": "always()"})),
    ("not-last", lambda steps: steps.append({"name": "after", "run": "true"})),
    ("twice", lambda steps: steps.insert(-1, dict(steps[-1]))),
    ("before-the-checks", lambda steps: steps.insert(1, steps.pop())),
    ("continue-on-error", lambda steps: steps[-1].update({"continue-on-error": True})),
)
"""Changes of the one step a light job may run after a failure (ADR-2111): each is a breach, since the step is allowed
only exactly as pinned and only as the last step."""


def _of(steps: list[dict[str, Any]], key: str, value: str) -> dict[str, Any]:
    [found] = [step for step in steps if step.get(key) == value]
    return found


@pytest.mark.parametrize(
    ("job", "edit"),
    [
        ("platform", lambda steps: steps[-2].update({"if": "${{ !cancelled() }}"})),
        ("platform", lambda steps: steps[-2].update({"name": "other"})),
        ("platform", lambda steps: steps.insert(1, steps.pop(-2))),
        ("check", lambda steps: steps[-5].update({"if": "${{ !cancelled() }}"})),
        ("check", lambda steps: steps.insert(1, steps.pop(-5))),
        ("platform", lambda steps: _of(steps, "id", "static").update({"if": "always()"})),
        ("platform", lambda steps: _of(steps, "id", "static").update({"continue-on-error": True})),
        ("platform", lambda steps: steps.insert(1, {"id": "static", "run": "true"})),
    ],
    ids=[
        *("any-failure", "other-step", "before-the-checks", "post-any-failure", "post-before-the-checks"),
        *("static-always", "static-may-fail", "two-static"),
    ],
)
def test_the_steps_of_the_two_lists_run_after_a_failed_test_only_exactly_as_pinned(job: str, edit: Any) -> None:
    jobs = committed()["platform-pr-check.yml"]["jobs"]
    assert jobs["platform"]["steps"][-2]["name"] == dispatch_status.LISTS_STEP
    assert jobs["check"]["steps"][-5]["name"] == dispatch_status.LISTS_POST_STEP
    where = f"platform-pr-check.yml/{job}"
    assert _light_job_breaches(where, jobs[job], light_condition(where)) == []
    edit(jobs[job]["steps"])
    found = _light_job_breaches(where, jobs[job], light_condition(where))
    assert any("runs after a failure" in line for line in found)


@pytest.mark.parametrize(("name", "job"), sorted(LIGHT_JOBS & set(dispatch_status.LIGHT_CONTEXTS)))
@pytest.mark.parametrize(("label", "edit"), FINAL_STEP_EDITS, ids=[label for label, _edit in FINAL_STEP_EDITS])
def test_the_status_step_after_a_failure_is_allowed_only_exactly_as_pinned(
    name: str, job: str, label: str, edit: Any
) -> None:
    workflows = committed()
    where = f"{name}/{job}"
    assert _light_job_breaches(where, workflows[name]["jobs"][job], light_condition(where)) == []
    edit(workflows[name]["jobs"][job]["steps"])
    found = violations(workflows)
    assert any(f"{name}/{job}: step " in line and "runs after a failure" in line for line in found), (label, found)


@pytest.mark.parametrize(
    "edit",
    [
        lambda steps: steps[-3].update({"run": steps[-3]["run"] + "make platform-web-check\n"}),
        lambda steps: steps[-3].update({"if": "always()"}),
        lambda steps: steps[-3]["env"].update({"CONTEXT": "check"}),
        lambda steps: steps.insert(1, steps.pop(-3)),
        lambda steps: steps[-4].update({"run": steps[-4]["run"] + "make platform-web-check\n"}),
        lambda steps: steps[-4].update({"if": "always()"}),
        lambda steps: steps[-4]["env"].update({"RESULT": "success"}),
        lambda steps: steps.insert(1, steps.pop(-4)),
    ],
    ids=[
        *("runs-code", "any-ref", "other-context", "before-the-checks"),
        *("static-runs-code", "static-any-event", "static-always-green", "static-before-the-checks"),
    ],
)
def test_the_other_results_after_a_failure_are_allowed_only_exactly_as_pinned(edit: Any) -> None:
    workflows = committed()
    name, job = dispatch_status.DEVELOP_RESULT
    edit(workflows[name]["jobs"][job]["steps"])
    assert any(f"{name}/{job}: step " in line and "runs after a failure" in line for line in violations(workflows))


def _light_job_surroundings(where: str, job: dict[str, Any]) -> list[str]:
    """What around the fail-closed first step could neutralise it: defaults, env, actions, needs, its raw `if`, the
    runner."""
    found: list[str] = []
    if "defaults" in job:
        found.append(f"{where}: job-level defaults in a light job")
    if (job.get("env") or {}) != LIGHT_JOB_ENV:
        found.append(f"{where}: job env {job.get('env')!r} is not the pinned {LIGHT_JOB_ENV!r}")
    # no action outside the pinned ones: an action's `pre` hook (JS `runs.pre`, container `pre-entrypoint`) runs before
    # the first step and could write BASH_ENV or PATH through $GITHUB_ENV / $GITHUB_PATH or start a container
    if "uses" in job:
        found.append(f"{where}: a light job calls the workflow {job['uses']!r}")
    allowed = LIGHT_ACTIONS.get(where, frozenset())
    for index, step in enumerate(job.get("steps") or []):
        uses = step.get("uses") if isinstance(step, dict) else None
        if uses is not None and uses not in allowed:
            found.append(f"{where}: step {index} uses {uses!r}, not a pinned action of this light job")
    # no job dependency unless pinned: a needed job runs before this one, on a runner, whatever the head
    if job.get("needs") != LIGHT_NEEDS.get(where):
        found.append(f"{where}: needs {job.get('needs')!r}, not the pinned {LIGHT_NEEDS.get(where)!r}")
    # the first step's own `if`, raw, before the exact comparison below
    steps = job.get("steps") or []
    if steps and isinstance(steps[0], dict) and "if" in steps[0] and not raw_condition_ok(steps[0]["if"]):
        found.append(f"{where}: padded condition of the fail-closed head check {steps[0]['if']!r}")
    # the runner is pinned exactly: a self-hosted or labelled runner could run the first step differently
    if job.get("runs-on") != LIGHT_RUNS_ON:
        found.append(f"{where}: runs-on {job.get('runs-on')!r} is not the pinned {LIGHT_RUNS_ON!r}")
    return found


def raw_condition_ok(value: Any) -> bool:
    """A job's or step's raw `if:` value, read before any normalising: a boolean, an expression without `${{` and `}}`,
    or exactly one `${{ ... }}` with nothing before or after it. A space or a newline (a `|` block scalar) around the
    template makes GitHub read the value as `format(...)` text, a non-empty string, so the condition is always true."""
    if isinstance(value, bool):
        return True
    if not isinstance(value, str):
        return False
    if "${{" not in value and "}}" not in value:
        return True
    return value.startswith("${{") and value.endswith("}}") and value.count("${{") == 1 and value.count("}}") == 1


PADDINGS = (("trailing-space", "{0} "), ("leading-space", " {0}"), ("block-scalar-newline", "{0}\n"))
"""How a template is padded: GitHub then reads the value as `format(...)` text, a non-empty string, always true."""
PADDED_TARGETS: tuple[tuple[str, str | None], ...] = (
    *sorted(LIGHT_JOBS),
    (CANCEL_NOTHING, None),
    (GATE_FILE, "dispatch"),
    ("platform-release-source.yml", "source"),
    (RELEASE_GATE_FILE, "gate"),
)
"""Every pinned job condition (None: the one job of `ci-cancel-nothing.yml`)."""


def _pad_condition(holder: dict[str, Any], how: str) -> None:
    """Pad the `if` of `holder` (a job or a step) as a template: a condition without `${{` is wrapped in one first."""
    value = holder.get("if", True)
    if isinstance(value, bool):
        value = str(value).lower()
    text = str(value)
    if not text.startswith("${{"):
        text = "${{ " + " ".join(text.split()) + " }}"
    holder["if"] = how.format(text)


def example_breaches(name: str, data: dict[Any, Any]) -> list[str]:
    """The raw-condition rule on a consumer example workflow (examples/*.yml)."""
    return [
        f"{name}/{job_name}: padded condition {job['if']!r}, always true on GitHub"
        for job_name, job in (data.get("jobs") or {}).items()
        if "if" in job and not raw_condition_ok(job["if"])
    ]


def _job_group_breaches(name: str, where: str, job: dict[str, Any]) -> list[str]:
    """The rule K on the job level: the workflow's group decides what a newer commit cancels, and a job's own group
    would keep the older run. Only the jobs of the canceller's links have one each, exactly their target's group
    (`_canceller_job_breaches`, ADR-957), and the jobs of the heavy suites, which share the one runner of their
    branch. The job `cancelled` of a suite tests nothing: it posts one status and would keep it back behind a heavy
    run."""
    if where == f"{name}/{dispatch_status.CANCELLED_JOB}":
        return [f"{where}: the status of a cancelled run waits in a group"] if "concurrency" in job else []
    if name in BY_ORDER:
        return _heavy_runner_breaches(where, job, HEAVY_RUNNER)
    if "concurrency" in job and name not in CANCEL_LINKS:
        return [f"{where}: job-level concurrency"]
    return []


def _heavy_runner_breaches(where: str, job: dict[str, Any], group: dict[str, str]) -> list[str]:
    """At most one hosted runner per pull request for all heavy suites together: every job that takes a runner waits in
    the group of its branch, and a matrix hands in one job at a time, so its jobs never fill the queue of 100."""
    found: list[str] = []
    if "uses" in job:
        # the calling job would hold the group its own called jobs wait for
        if "concurrency" in job:
            found.append(f"{where}: a calling job in a concurrency group waits for itself")
    elif job.get("concurrency") != group:
        found.append(f"{where}: not in the group of the one heavy runner of its branch")
    if "strategy" in job and job["strategy"].get("max-parallel") != 1:
        found.append(f"{where}: a matrix without max-parallel 1")
    return found


def _job_breaches(name: str, job_name: str, job: dict[str, Any], on: dict[str, Any]) -> list[str]:
    """The rules a, b, c, e, G, J and L on the job level."""
    found: list[str] = []
    where = f"{name}/{job_name}"
    light = (name, job_name) in LIGHT_JOBS
    automatic = set(on) - MANUAL
    condition = str(job.get("if") or "")
    canceller = name in CANCELLERS
    gate = name == GATE_FILE
    # a) only allowlisted jobs start on an automatic trigger
    if automatic and not (light or canceller or gate) and name not in CONTROL | DEPLOY:
        found.append(f"{where}: starts on {sorted(automatic)} but is not LIGHT, CONTROL, GATE or DEPLOY")
    if automatic and not canceller:
        # b, J) no service or container in any automatically started job
        if "services" in job or "container" in job:
            found.append(f"{where}: automatic job with services or a container")
        uses = str(job.get("uses") or "")
        if uses and not _light_workflow(uses):
            found.append(f"{where}: an automatic job calls the workflow {uses}")
        kind = "light" if light else "gate" if gate else "control" if name in CONTROL else "deploy"
        if kind == "deploy" and "pull_request" in on:
            kind = "control"  # a deploy job on a pull request is held to the control rules
        # one standard runner per job: no matrix of parallel runners and no larger runner size
        if kind != "deploy" and "strategy" in job:
            found.append(f"{where}: automatic {kind} job with a strategy (matrix)")
        runner = job.get("runs-on")
        if kind != "deploy" and not uses and not (isinstance(runner, str) and runner in RUNNERS):
            found.append(f"{where}: automatic {kind} job runs on {job.get('runs-on')!r}, not {sorted(RUNNERS)}")
        for step in job.get("steps") or []:
            found += _step_breaches(where, step, kind=kind, name=name, automatic=automatic)
    found += _job_group_breaches(name, where, job)
    # c) the exact light gate on every light job
    if light:
        found += _light_job_breaches(where, job, condition)
    # e) no label other than `ci` in a job condition
    for match in LABEL_LITERAL.finditer(condition):
        label = match.group(1) if match.group(1) is not None else match.group(2)
        if label != "ci":
            found.append(f"{where}: names the label {label!r}")
    return found


def read_script(path: str) -> bytes:
    return (ROOT / path).read_bytes()


def _script_breaches(name: str, data: dict[Any, Any], read: Any) -> list[str]:
    """The repository scripts a control workflow runs - and the scripts they name, in turn - are pinned exactly
    (`CONTROL_SCRIPTS`)."""
    steps = [step for job in (data.get("jobs") or {}).values() for step in job.get("steps") or []]
    runs = " ".join(str(step.get("run") or "") for step in steps)
    todo, seen = set(SCRIPT.findall(runs)) | CONTROL_STARTS.get(name, frozenset()), set()
    found: list[str] = []
    while todo:
        path = min(todo)
        todo.discard(path)
        seen.add(path)
        if path not in CONTROL_SCRIPTS:
            found.append(f"{name}: control job runs the unpinned script {path}")
            continue
        content = read(path)
        if hashlib.sha256(content).hexdigest() != CONTROL_SCRIPTS[path]:
            found.append(f"{name}: control script {path} changed (pin {hashlib.sha256(content).hexdigest()})")
        todo |= set(SCRIPT.findall(content.decode(errors="replace"))) - seen
    return found


def violations(workflows: dict[str, dict[Any, Any]], read: Any = read_script) -> list[str]:
    """Every breach of the rule in `workflows` (file name -> parsed workflow), as `<file>[/<job>]: <rule>`; `read`
    reads a repository script (`CONTROL_SCRIPTS`)."""
    found: list[str] = []
    for name in sorted(CANCELLERS):
        if name not in workflows:
            found.append(f"{name}: the canceller is missing, so a newer commit cancels nothing")
    if GATE_FILE not in workflows:
        found.append(f"{GATE_FILE}: the gate is missing")
    for name in sorted(set(GUARD_REMOVED) & set(workflows)):
        found.append(f"{name}: the A38 guard workflows are removed (ADR-871 phase 3); the approval gate judges A38")
    for name, data in sorted(workflows.items()):
        found += _workflow_breaches(name, data)
        if name in CONTROL:
            found += _script_breaches(name, data, read)
        if name == GATE_FILE:
            found += _gate_breaches(data)
        if name in CANCELLERS:
            found += _canceller_breaches(name, data, workflows)
        elif name.startswith("ci-cancel"):
            found.append(f"{name}: a canceller outside {CANCEL_FILE} (one run per push, ADR-957)")
        # every job condition raw first, before any normalising: a padded template is a string, always true on GitHub
        found += example_breaches(name, data)
        for job_name, job in (data.get("jobs") or {}).items():
            found += _job_breaches(name, job_name, job, triggers(data))
    return found


def committed() -> dict[str, dict[Any, Any]]:
    return {path.name: load(path) for path in sorted(WORKFLOWS.glob("*.y*ml"))}


def normalised_file(text: str) -> str:
    """A pinned file's text as it is hashed: line endings LF and exactly one final newline."""
    return text.replace("\r\n", "\n").rstrip("\n") + "\n"


def file_pin_breaches(texts: dict[str, str | None]) -> list[str]:
    """Every pinned control file (`CONTROL_FILE_PINS`) that is missing or whose normalised text changed."""
    found: list[str] = []
    for path, want in sorted(CONTROL_FILE_PINS.items()):
        text = texts.get(path)
        if text is None:
            found.append(f"{path}: the pinned control file is missing")
            continue
        got = hashlib.sha256(normalised_file(text).encode("utf-8")).hexdigest()
        if got != want:
            found.append(f"{path}: the pinned control file changed (its pin is now {got}); update CONTROL_FILE_PINS")
    return found


def committed_texts() -> dict[str, str | None]:
    return {path: (ROOT / path).read_text(encoding="utf-8") for path in CONTROL_FILE_PINS}


def test_the_light_workflows_are_not_pinned_whole() -> None:
    assert not {f".github/workflows/{name}" for name in LIGHT_FILES} & set(CONTROL_FILE_PINS)


FILE_PIN_RULE = (
    "Since phase 3 of ADR-871 this repository has no guard workflow and no `a38 pr event`: the stable control workflow "
    "files pinned whole are the gate, the canceller and the workflow it calls, `release source branch` and the two "
    "consumer examples of the guard (`CONTROL_FILE_PINS`)."
)
"""ADR-902's addendum for ADR-871 phase 3 (taken over from #978, with the one canceller of ADR-957); the decision's own
sentence of the pins stays its record of the state before."""


def test_the_adr_states_the_file_pins() -> None:
    assert normal(FILE_PIN_RULE) in _doc("docs/platform/adr/902-no-ci-before-review-1.md")


GUARD_SCOPE_RULE = (
    "Since phase 3 of [ADR-871](docs/platform/adr/871-agent-dfx-swiss-the-only-approval-authority.md) this repository "
    "has no guard workflow and no `a38 pr event`: the platform's approval gate judges A38, and every statement of this "
    "rule about the guard's job and the signal applies to the repositories of the rule that still install them."
)
"""CONTRIBUTING's CI start rule scopes its guard statements to the repositories that still run the guard (ADR-871
phase 3; the sentence taken over from #978)."""


def test_contributing_scopes_the_guard_statements_and_names_no_guard_ready_hold() -> None:
    text = _doc("CONTRIBUTING.md")
    rule = text[text.index("**CI start rule: no CI before Review 1**") :]
    assert rule.index(normal(GUARD_SCOPE_RULE)) < rule.index("(1) on a pull request no run that takes a runner")
    assert "the guard holds Ready" not in text
    assert "the guard workflow owns leaving draft" not in text


def test_exactly_the_stable_control_files_are_pinned_whole() -> None:
    """The gate, the canceller and the workflow it calls, `release source branch`, the release gate, the heavy results
    check and the two consumer examples: none
    may drop out of the pins. The guard and `a38 pr event` left with ADR-871 section 7 phase 3 (`GUARD_REMOVED`); the
    examples stay."""
    required = (
        {f"{WF}{GATE_FILE}"}
        | {f"{WF}{name}" for name in CANCELLERS}
        | {f"{WF}platform-release-source.yml", f"{WF}{RELEASE_GATE_FILE}", f"{WF}{HEAVY_CHECK_FILE}"}
        | {"examples/a38-guard.yml", "examples/a38-pr-event.yml"}
    )
    assert set(CONTROL_FILE_PINS) == required


def test_a_stray_canceller_is_named_as_one_and_judged_by_no_signal_rule() -> None:
    """A canceller file besides `CANCEL_FILE` is refused as such (ADR-957); no check of the removed release signal
    (`_event_breaches`, ADR-871 phase 3) runs on it."""
    workflows = committed()
    workflows["ci-cancel-extra.yml"] = workflows[CANCEL_NOTHING]
    found = [line for line in violations(workflows) if line.startswith("ci-cancel-extra.yml")]
    assert f"ci-cancel-extra.yml: a canceller outside {CANCEL_FILE} (one run per push, ADR-957)" in found
    assert not [line for line in found if "case-sensitive release check" in line]


def test_the_guard_workflows_are_removed_and_a_guard_added_again_is_a_breach() -> None:
    """ADR-871 section 7 phase 3: the approval gate of agent.dfx.swiss judges A38 for this repository, so neither the
    guard nor its signal is a workflow here any more; a copy of the consumer examples added again is refused, since it
    would start on comments, schedules and completed runs without being allowlisted."""
    assert not {name for name in GUARD_REMOVED if (WORKFLOWS / name).exists()}
    for name in GUARD_REMOVED:
        workflows = committed()
        workflows[name] = load(EXAMPLES / name)
        found = violations(workflows)
        assert f"{name}: the A38 guard workflows are removed (ADR-871 phase 3); the approval gate judges A38" in found
        assert any(line.startswith(f"{name}/") and "is not LIGHT, CONTROL, GATE or DEPLOY" in line for line in found)
        assert any(line == f"{name}: trigger set not allowlisted ({trigger_set(workflows[name])})" for line in found)


FILE_EDITS = (
    ("comment-appended", lambda text: text + "# changed\n"),
    ("last-line-dropped", lambda text: text.rstrip("\n").rsplit("\n", 1)[0] + "\n"),
    ("one-space-added", lambda text: text.replace(": ", ":  ", 1)),
    ("crlf-only", lambda text: text.replace("\n", "\r\n")),
)
"""Edits of a pinned file; all but the line-ending change are breaches (`normalised_file` keeps LF and CRLF equal)."""


@pytest.mark.parametrize("path", sorted(CONTROL_FILE_PINS))
@pytest.mark.parametrize(("label", "edit"), FILE_EDITS)
def test_a_change_of_a_pinned_control_file_is_a_breach(path: str, label: str, edit: Any) -> None:
    texts = committed_texts()
    texts[path] = edit(texts[path])
    found = file_pin_breaches(texts)
    if label == "crlf-only":
        assert found == []
    else:
        assert found, label
        assert all(line.startswith(f"{path}: the pinned control file changed") for line in found), found


def test_a_missing_pinned_control_file_is_a_breach() -> None:
    texts = committed_texts()
    path = f"{WF}platform-release-source.yml"
    texts[path] = None
    assert file_pin_breaches(texts) == [f"{path}: the pinned control file is missing"]


EXAMPLES = ROOT / "examples"
EXAMPLE_JOBS = (("a38-guard.yml", "guard"), ("a38-pr-event.yml", "event"))


def test_the_consumer_example_keeps_the_guard_condition() -> None:
    """The guard's exact job condition lives on in the consumer example the adopters copy (this repository removed its
    own copy, ADR-871 section 7 phase 3)."""
    job = load(EXAMPLES / "a38-guard.yml")["jobs"]["guard"]
    assert normal(str(job["if"])) == normal(GUARD_CONDITION)
    # and the release signal's exact condition (taken over from #978)
    assert normal(str(load(EXAMPLES / "a38-pr-event.yml")["jobs"]["event"]["if"])) == normal(RELEASE_GATE)


def test_the_consumer_examples_have_raw_conditions() -> None:
    for name, _job in EXAMPLE_JOBS:
        assert example_breaches(name, load(EXAMPLES / name)) == []


@pytest.mark.parametrize(("name", "job"), EXAMPLE_JOBS)
@pytest.mark.parametrize(("label", "how"), PADDINGS)
def test_a_padded_condition_in_a_consumer_example_is_a_breach(name: str, job: str, label: str, how: str) -> None:
    data = load(EXAMPLES / name)
    _pad_condition(data["jobs"][job], how)
    assert any("padded condition" in line for line in example_breaches(name, data)), label


@pytest.mark.parametrize(
    ("value", "ok"),
    [
        ("${{ success() }}", True),
        ("github.ref == 'x'", True),
        (False, True),
        (True, True),
        ("${{ a }} ", False),
        (" ${{ a }}", False),
        ("${{ a }}\n", False),
        ("x ${{ a }}", False),
        ("${{ a }} && ${{ b }}", False),
        ("${{ a == '}}' }}", False),
        (1, False),
        (None, False),
    ],
)
def test_the_raw_condition_check(value: Any, ok: bool) -> None:
    assert raw_condition_ok(value) is ok


REVIEW_EXCEPTION_RULE = (
    "Apart from the release pull requests, the only runs before Review 1 are the jobs of the gate and of the guard "
    "for A38 review and local-report "
    "comments (`<!-- A38-REVIEW:v1 -->`, `<!-- DFX-LOCAL-CI:v1 -->`): they are part of the review process, read the "
    "comment and the pull request through the API, check out no code of it and build or test nothing."
)
"""Point 1 of CONTRIBUTING and the owner's rule in ADR-902 name the guard's review-process exception."""


def test_contributing_point_1_names_the_review_process_exception() -> None:
    text = _doc("CONTRIBUTING.md")
    point_1 = text[text.index("(1) on a pull request no run that takes a runner") :].split("(2) the label", 1)[0]
    assert normal(REVIEW_EXCEPTION_RULE) in point_1


def test_the_adr_s_rule_names_the_review_process_exception() -> None:
    text = _doc("docs/platform/adr/902-no-ci-before-review-1.md")
    context = text.split("## Context", 1)[1].split("## Decision")[0]
    assert normal(REVIEW_EXCEPTION_RULE) in context
    section_1 = text.split("### 1. GitHub Actions of this repository", 1)[1].split("1. **Light workflows**")[0]
    assert normal(REVIEW_EXCEPTION_RULE) in section_1


def test_every_allowlisted_workflow_exists() -> None:
    names = set(committed())
    allowlisted = LIGHT_FILES | HEAVY_SUITES | CONTROL | DEPLOY | set(SERIALIZED_GROUPS) | CANCELLERS | {GATE_FILE}
    assert allowlisted | BY_ORDER | {HEAVY_CHECK_FILE} <= names


def test_only_an_order_of_a_person_starts_a_heavy_suite() -> None:
    """ADR-2559: by hand, or called by `heavy-results.yml`, which starts only by hand as well. No other workflow calls
    one, and no step of any workflow dispatches one."""
    workflows = committed()
    for name in sorted(BY_ORDER):
        assert set(triggers(workflows[name])) <= MANUAL, name
    called: dict[str, set[str]] = {}
    for name, data in workflows.items():
        for job_name, job in data["jobs"].items():
            file = _workflow_file(str(job.get("uses") or ""))
            if file in CALLED_SUITES:
                called.setdefault(name, set()).add(file)
            for step in job.get("steps") or []:
                run = str(step.get("run") or "")
                named = [file for file in BY_ORDER if file in run]
                assert not (named and STARTS.search(run)), (name, job_name)
    assert called == {
        HEAVY_RESULTS_FILE: CALLED_SUITES - {"platform-guest-linux.yml"},
        "platform-runner.yml": {"platform-guest-linux.yml"},
    }


@pytest.mark.parametrize("suite", sorted(CALLED_SUITES))
@pytest.mark.parametrize("name", sorted(CONTROL | LIGHT_FILES | {GATE_FILE}))
def test_an_automatic_workflow_that_starts_a_heavy_suite_is_a_breach(name: str, suite: str) -> None:
    """A call and a dispatch alike, in every workflow that an event starts."""
    workflows = committed()
    workflows[name]["jobs"]["more"] = {"uses": f"./.github/workflows/{suite}"}
    assert f"{name}/more: an automatic job calls the workflow ./.github/workflows/{suite}" in violations(workflows)
    if name != GATE_FILE:  # the gate's one dispatch is its purpose; its whole script is pinned
        command = f'gh api -X POST "repos/$REPO/actions/workflows/{suite}/dispatches" -f ref=staging'
        workflows[name]["jobs"]["more"] = {"runs-on": "ubuntu-latest", "steps": [{"run": command}]}
        assert f"{name}/more: a step starts another workflow run" in violations(workflows)


def test_the_guard_ignores_the_runs_of_the_gate_and_the_cancellers() -> None:
    """Their skipped runs land on a pull request's head (the canceller) or the default branch's tip (the gate): the
    lifecycle must not count them as the pull request's CI."""
    config = json.loads((ROOT / ".github" / "pr-guard.json").read_text(encoding="utf-8"))
    ignored = set(config["lifecycle"]["ignored_workflows"])
    # the six cancellers of a branch created before ADR-957 still run on its heads until it takes develop
    old = [f"ci-cancel-{target}" for target in sorted(CANCEL_TARGETS)]
    for name in [GATE_FILE, *sorted(CANCELLERS), *old]:
        assert f".github/workflows/{name}" in ignored, name


# --- each rule fails on a breach (the mutations of the committed workflows) --------------------------------------


def _step(job: dict[str, Any], step: dict[str, Any]) -> None:
    job.setdefault("steps", []).append(step)


def _rename_trigger(data: dict[Any, Any], old: str, new: str) -> None:
    data[True] = {new if key == old else key: value for key, value in data[True].items()}


def _gate_script(data: dict[Any, Any], old: str, new: str) -> None:
    step = data["jobs"][GATE_JOB]["steps"][0]
    step["run"] = step["run"].replace(old, new)


OLD_GATE = (
    "github.event_name != 'pull_request' || !github.event.pull_request.draft || "
    "contains(github.event.pull_request.labels.*.name, 'ci')"
)
"""The light condition of ADR-889, which let every pull request that is no draft start before Review 1."""

CHECKOUT_ACTION = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
SETUP_PYTHON_ACTION = "actions/setup-python@6d4fd22b20465ccc0f7354476588e8df7c9ca0e0"
SETUP_NODE_ACTION = "actions/setup-node@8fccf151e3ba8038c300f83b40c8fd1e94f9c5ce"
CACHE_RESTORE_ACTION = "actions/cache/restore@55cc8345863c7cc4c66a329aec7e433d2d1c52a9"
CACHE_SAVE_ACTION = "actions/cache/save@55cc8345863c7cc4c66a329aec7e433d2d1c52a9"
"""The restore and the save half of actions/cache v6.1.0, the commit the heavy workflows pin: each one's `runs` is
`main` alone, no `pre` and no `post` (ADR-2775)."""
LIGHT_ACTIONS: dict[str, frozenset[str]] = {
    # ADR-2775: the static checks run in the part `platform` of platform-pr-check; the job `static` checks out nothing
    # and uses no action
    "platform-static.yml/static": frozenset(),
    # setup-python v7.1.0 for the static checks and the fast consistency tests of the platform, setup-node v7.2.0 for
    # those of the web client and the release build checks of the web client (each one's `runs`: `main` and `post`, no
    # `pre`); each part runs on a runner of its own, and the job `check` after them checks out nothing (ADR-1998,
    # amendment on runners of their own). ADR-2775: the part `platform` restores and saves its Python environment and
    # mypy's cache, the part `web` only restores the environment.
    "platform-pr-check.yml/platform": frozenset(
        {CHECKOUT_ACTION, SETUP_PYTHON_ACTION, CACHE_RESTORE_ACTION, CACHE_SAVE_ACTION}
    ),
    "platform-pr-check.yml/web": frozenset(
        {CHECKOUT_ACTION, SETUP_PYTHON_ACTION, SETUP_NODE_ACTION, CACHE_RESTORE_ACTION}
    ),
    "platform-pr-check.yml/check": frozenset(),
    # it holds a token that writes, so it checks out nothing and uses no action
    "platform-pr-check.yml/begin": frozenset(),
}
"""The only actions each light job may use, by exact name and commit: the ones it uses today. None has a `pre`
hook (their `runs` are `main` and `post`); any other `uses:` - another action or ref, a local `./` action, a
`docker://` image - is refused, since its `pre` hook would run before the fail-closed first step. A change here needs
the owner's decision and a check of the new action's `runs`."""
ACTION_BREACHES = (
    ("other-action", "actions/github-script@60a0d83039c74a4aee543508d2ffcb1c3799cdea"),
    ("checkout-by-tag", "actions/checkout@v4"),
    ("checkout-other-commit", "actions/checkout@11bd71901bbe5b1630ceea73d27597364c9af683"),
    ("local-action", "./.github/actions/setup"),
    ("docker-image", "docker://alpine:3.20"),
    ("checkout-case", "Actions/Checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"),
)
"""`uses:` values a light job may not take; each would be inserted before and after the first step."""

GATE_BYPASSES = (
    ("append-to-the-light-list", "\n\ndef strict(pairs):", '\nLIGHT["test.yml"] = None\n\n\ndef strict(pairs):'),
    (
        "rerun-with-a-field",
        '    files = lines(f"repos/{repo}/pulls/{number}/files',
        '    gh("api", f"repos/{repo}/actions/runs/1/rerun", "-f", "x=1")\n'
        '    files = lines(f"repos/{repo}/pulls/{number}/files',
    ),
    (
        "api-xpost",
        '    files = lines(f"repos/{repo}/pulls/{number}/files',
        '    gh("api", "-XPOST", f"repos/{repo}/actions/workflows/test.yml/dispatches")\n'
        '    files = lines(f"repos/{repo}/pulls/{number}/files',
    ),
    (
        "quoted-subcommand",
        '    files = lines(f"repos/{repo}/pulls/{number}/files',
        '    gh("work" "flow", "ru" "n", "test.yml", "--repo", repo, "--ref", branch)\n'
        '    files = lines(f"repos/{repo}/pulls/{number}/files',
    ),
    ("override-draft", '    if pull.get("draft")', '    pull["draft"] = False\n    if pull.get("draft")'),
    ("base-check-dropped", '    if base != "develop":', "    if False:"),
    ("base-check-widened", '    if base != "develop":', '    if base not in ("develop", "main"):'),
    ("long-lived-head-check-dropped", "    if branch.lower() in LONG_LIVED:", "    if False:"),
    ("long-lived-head-with-case", "    if branch.lower() in LONG_LIVED:", "    if branch in LONG_LIVED:"),
    ("long-lived-head-list-shrunk", 'LONG_LIVED = {"develop", "staging", "main"}', 'LONG_LIVED = {"main"}'),
    (
        "override-state",
        '    if pull.get("state") != "open":',
        '    pull["state"] = "open"\n    if pull.get("state") != "open":',
    ),
    ("override-reviews", "    if not reviews:", "    reviews = comments\n    if not reviews:"),
    ("override-head", "    reviews = [", "    head = review1_head(comments[0]) or head\n    reviews = ["),
    ("whitespace-only", "        return None\n", "        return  None\n"),
)
"""Changes of the gate's script that partial checks of it let pass; the exact pin refuses each."""


def _gate_script_must(data: dict[Any, Any], old: str, new: str) -> None:
    """Replace `old` by `new` in the gate's script; `old` must be there."""
    step = data["jobs"][GATE_JOB]["steps"][0]
    assert old in step["run"], old
    step["run"] = step["run"].replace(old, new, 1)


GATE_START_BREACHES = (
    (
        "second-workflow-run",
        'def more(w, b):\n    gh("workflow", "run", w, "--ref", b)',
        GATE_SCRIPT_CHANGED,
    ),
    (
        "api-post-dispatches",
        'def more(repo):\n    gh("api", "-X", "POST", f"repos/{repo}/actions/workflows/test.yml/dispatches")',
        GATE_SCRIPT_CHANGED,
    ),
    (
        "api-method-post",
        'def more(repo):\n    gh("api", "--method=POST", f"repos/{repo}/actions/workflows/test.yml/dispatches")',
        GATE_SCRIPT_CHANGED,
    ),
    (
        "api-field-implies-post",
        'def more(repo):\n    gh("api", f"repos/{repo}/actions/workflows/x/dispatches", "-f", "ref=main")',
        GATE_SCRIPT_CHANGED,
    ),
    (
        "api-field-only",
        'def more(repo):\n    gh("api", f"repos/{repo}/actions/workflows/9/enable", "-f", "x=1")',
        GATE_SCRIPT_CHANGED,
    ),
    (
        "api-raw-field",
        'def more(repo):\n    gh("api", f"repos/{repo}/actions/runs/1/rerun", "--raw-field", "x=1")',
        GATE_SCRIPT_CHANGED,
    ),
    (
        "repository-dispatch",
        'def more(repo):\n    gh("api", f"repos/{repo}/dispatches", "-F", "event_type=repository_dispatch")',
        GATE_SCRIPT_CHANGED,
    ),
    (
        "curl",
        'def more(url):\n    subprocess.run(["curl", "-d", "{}", url], check=True)',
        GATE_SCRIPT_CHANGED,
    ),
    (
        "urllib",
        "def more(url):\n    import urllib.request\n    urllib.request.urlopen(url, data=b'{}')",
        GATE_SCRIPT_CHANGED,
    ),
    (
        "popen",
        'def more():\n    subprocess.Popen(["gh", "run", "rerun", "1"])',
        GATE_SCRIPT_CHANGED,
    ),
    (
        "gh-run-rerun",
        'def more():\n    gh("run", "rerun", "1")',
        GATE_SCRIPT_CHANGED,
    ),
    (
        "second-light-list",
        'EXTRA = {"test.yml": None}',
        GATE_SCRIPT_CHANGED,
    ),
    (
        "second-light-dict",
        "LIGHT = {}",
        GATE_SCRIPT_CHANGED,
    ),
)
"""Ways to start a workflow from the gate's script besides its one pinned dispatch; each must be a breach."""

RUN_EDITS: tuple[tuple[str, Any], ...] = (
    ("exit-0-on-github", lambda run: '[ -n "${GITHUB_ACTIONS:-}" ] && exit 0\n' + run),
    ("exit-1-replaced", lambda run: run.replace("exit 1", "exit 0")),
    ("exit-1-or-true", lambda run: run.replace("exit 1", "exit 1 || true")),
    ("exit-1-removed", lambda run: run.replace("exit 1\n", "")),
    ("trap-exit-0", lambda run: "trap 'exit 0' EXIT\n" + run),
    ("line-appended", lambda run: run + "true\n"),
    ("trailing-newline-dropped", lambda run: run.rstrip("\n")),
    ("nocasematch", lambda run: "shopt -s nocasematch\n" + run),
    (
        "lowercased-ref",
        lambda run: run.replace('[ "$REF" != "refs/heads/develop" ]', '[ "${REF,,}" != "refs/heads/develop" ]'),
    ),
    ("push-any-ref", lambda run: run.replace('[ "$REF" != "refs/heads/main" ]', "false")),
    ("pull-request-passes", lambda run: run.replace("  push)\n", "  push|pull_request)\n")),
    (
        "unknown-event-passes",
        lambda run: run.replace('unexpected event ${EVENT}"\n    exit 1', 'unexpected"\n    exit 0'),
    ),
)
"""Edits of the first step's `run` text; each must be a breach, since the step is compared whole."""
RUNS_ON_BREACHES: tuple[tuple[str, Any], ...] = (
    ("self-hosted", "self-hosted"),
    ("label-list", ["ubuntu-latest"]),
    ("self-hosted-labels", ["self-hosted", "linux"]),
    ("group", {"group": "larger-runners"}),
    ("expression", "${{ inputs.runner }}"),
    ("other-image", "ubuntu-24.04"),
    ("case", "Ubuntu-Latest"),
)
"""`runs-on` values a light job may not take."""

DEFAULTS_BREACHES = (("shell", "true {0}"), ("working-directory", "/tmp/elsewhere"))
"""`defaults.run` keys that would neutralise the first step: a default shell replaces bash, a default working directory
runs it elsewhere (or fails it before `run`); every `defaults` at the workflow or job level is refused."""

BREACHES: list[tuple[str, str, Any, str]] = [
    # D) the complete trigger set of every workflow, and the refused events
    *[
        (f"D-{event}-{name}", name, lambda d, event=event: d[True].update({event: None}), f"event {event} refused")
        for event, name in (
            ("status", "platform-pr-check.yml"),
            ("check_suite", "platform-release-source.yml"),
            ("check_run", "agent-core-dev.yaml"),
            ("merge_group", "test.yml"),  # only the two light workflows of QUEUE_FILES run on the queue (ADR-1921)
            ("repository_dispatch", "auto-release-pr.yaml"),
            ("deployment_status", "ci-after-review-1.yml"),
        )
    ],
    (
        "D-workflow-run-in-a-light-workflow",
        "platform-pr-check.yml",
        lambda d: d[True].update({"workflow_run": {"workflows": ["platform-static"], "types": ["completed"]}}),
        "trigger set changed",
    ),
    (
        "D-deploy-push-branch",
        "agent-core-prd.yaml",
        lambda d: d[True]["push"].update({"branches": ["main", "staging"]}),
        "trigger set changed",
    ),
    (
        "D-release-step-push-branch",
        "auto-release-pr.yaml",
        lambda d: d[True]["push"].update({"branches": ["develop", "staging", "feature"]}),
        "trigger set changed",
    ),
    (
        "D-schedule-in-a-control-workflow",
        "auto-release-pr.yaml",
        lambda d: d[True].update({"schedule": [{"cron": "*/5 * * * *"}]}),
        "trigger set changed",
    ),
    (
        "D-canceller-not-on-main",
        CANCEL_FILE,
        lambda d: d[True].update({"push": {"branches-ignore": ["main"]}}),
        "trigger set changed",
    ),
    # a release pull request's newer commit starts a newer run of every workflow that ran for the older one, which
    # judges the new head; nothing is cancelled: no paths filter, and the type synchronize (a review of another
    # repository)
    *[
        (
            f"R-release-{how}-{name}",
            name,
            lambda d, change=change: change(d[True]["pull_request"]),
            RELEASE_NEWER_COMMIT,
        )
        for name in RELEASE_WORKFLOWS
        for how, change in (
            ("paths", lambda trigger: trigger.update({"paths": ["src/**"]})),
            ("paths-ignore", lambda trigger: trigger.update({"paths-ignore": ["docs/**"]})),
            ("no-synchronize", lambda trigger: trigger.update({"types": ["opened", "reopened"]})),
        )
    ],
    (
        "D-gate-new-input",
        GATE_FILE,
        lambda d: d[True]["workflow_dispatch"]["inputs"].update({"head": {"type": "string"}}),
        "trigger set changed",
    ),
    (
        "D-release-source-labeled",
        "platform-release-source.yml",
        lambda d: d[True]["pull_request"].update({"types": [*RELEASE_SOURCE_TYPES, "labeled"]}),
        "trigger set changed",
    ),
    (
        "D-heavy-suite-pushed",
        "platform-web.yml",
        lambda d: d[True].update({"push": {"branches": ["staging"]}}),
        "trigger set changed",
    ),
    (
        "D-heavy-results-on-a-schedule",
        HEAVY_RESULTS_FILE,
        lambda d: d[True].update({"schedule": [{"cron": "0 3 * * *"}]}),
        "trigger set changed",
    ),
    (
        "D-heavy-results-on-develop",
        HEAVY_RESULTS_FILE,
        lambda d: d[True].update({"push": {"branches": ["develop"]}}),
        "trigger set changed",
    ),
    (
        "D-heavy-results-on-pull-request",
        HEAVY_RESULTS_FILE,
        lambda d: d[True].update({"pull_request": {"branches": ["main"]}}),
        "trigger set changed",
    ),
    (
        "D-heavy-check-on-pull-request",
        HEAVY_CHECK_FILE,
        lambda d: d[True].update({"pull_request": {"branches": ["staging"]}}),
        "trigger set changed",
    ),
    (
        "D-heavy-check-on-a-schedule",
        HEAVY_CHECK_FILE,
        lambda d: d[True].update({"schedule": [{"cron": "0 3 * * *"}]}),
        "trigger set changed",
    ),
    (
        "D-gate-follows-a-heavy-suite",
        RELEASE_GATE_FILE,
        lambda d: d[True].update({"workflow_run": {"workflows": ["test"], "types": ["completed"]}}),
        "trigger set changed",
    ),
    (
        "D-gate-on-a-schedule",
        RELEASE_GATE_FILE,
        lambda d: d[True].update({"schedule": [{"cron": "*/15 * * * *"}]}),
        "trigger set changed",
    ),
    (
        "K-heavy-group-of-the-caller",
        "test.yml",
        lambda d: d["concurrency"].update({"group": REF_GROUP}),
        "concurrency group is not",
    ),
    (
        "D-release-source-into-develop-too",
        "platform-release-source.yml",
        lambda d: d[True]["pull_request"].update({"branches": ["staging", "main", "release/*"]}),
        "trigger set changed",
    ),
    # e) the gate requires "defects":0
    (
        "G1-condition-no-defects",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update(
            {"if": GATE_CONDITION.replace(" && contains(github.event.comment.body, '\"defects\":0')", "")}
        ),
        "the gate condition changed",
    ),
    # R) the owner rule: no runner on an event of an ordinary pull request
    (
        "R-light-pr-into-develop",
        "platform-static.yml",
        lambda d: d[True].update({"pull_request": {"branches": ["develop", "staging", "main"]}}),
        "reaches an ordinary pull request",
    ),
    (
        "R-light-pr-without-branches",
        "platform-pr-check.yml",
        lambda d: d[True].update({"pull_request": {"types": RELEASE_TYPES}}),
        "reaches an ordinary pull request",
    ),
    (
        "R-light-old-draft-gate",
        "platform-pr-check.yml",
        lambda d: d["jobs"]["check"].update({"if": OLD_GATE}),
        "lacks the light gate",
    ),
    # ADR-957: a light workflow has no run of its own on a release pull request; the push run of the head is its result
    *[
        (
            f"R-light-release-pull-request-back-{name}",
            name,
            lambda d: d[True].update({"pull_request": {"branches": ["staging", "main"], "types": RELEASE_TYPES}}),
            "trigger pull_request not allowed in a light workflow",
        )
        for name in sorted(LIGHT_FILES)
    ],
    (
        "R-release-source-into-develop",
        "platform-release-source.yml",
        lambda d: d[True]["pull_request"].update({"branches": ["develop", "staging", "main"]}),
        "reaches an ordinary pull request",
    ),
    (
        "R-review-trigger",
        "platform-static.yml",
        lambda d: d[True].update({"pull_request_review": {"types": ["submitted"]}}),
        "pull_request_review starts a run",
    ),
    (
        "R-review-comment-trigger",
        "platform-release-source.yml",
        lambda d: d[True].update({"pull_request_review_comment": None}),
        "pull_request_review_comment starts a run",
    ),
    (
        "R-pull-request-target",
        "platform-release-source.yml",
        lambda d: _rename_trigger(d, "pull_request", "pull_request_target"),
        "pull_request_target starts a run",
    ),
    ("R-issue-comment-light", "platform-pr-check.yml", lambda d: d[True].update({"issue_comment": None}), "comment"),
    (
        "R-push-every-branch",
        "platform-static.yml",
        lambda d: d[True].update({"push": None}),
        "a push of a feature branch takes a runner",
    ),
    (
        "R-push-branches-ignore",
        "platform-pr-check.yml",
        lambda d: d[True].update({"push": {"branches-ignore": ["main"]}}),
        "a push of a feature branch takes a runner",
    ),
    # L) the light gate and the light triggers
    ("L-gate-removed", "platform-static.yml", lambda d: d["jobs"]["static"].pop("if"), "lacks the light gate"),
    (
        "L-dispatch-without-head-check",
        "platform-static.yml",
        lambda d: d["jobs"]["static"]["steps"][0].update({"if": "github.event_name == 'workflow_dispatch'"}),
        "fail-closed head check",
    ),
    (
        "L-dispatch-any-head",
        "platform-pr-check.yml",
        lambda d: d["jobs"]["check"]["steps"][0].update({"if": "false"}),
        "fail-closed head check",
    ),
    (
        "L-release-pull-request-in-the-gate",
        "platform-pr-check.yml",
        lambda d: d["jobs"]["check"].update(
            {
                "if": LIGHT_GATE.replace(
                    " || github.event_name == 'workflow_dispatch'",
                    " || (github.event_name == 'pull_request' && github.head_ref == 'develop') || "
                    "github.event_name == 'workflow_dispatch'",
                )
            }
        ),
        "lacks the light gate",
    ),
    (
        "L-labeled-back",
        "platform-static.yml",
        lambda d: d[True].update({"pull_request": {"branches": ["main"], "types": [*RELEASE_TYPES, "labeled"]}}),
        "not allowed in a light workflow",
    ),
    (
        "L-ready_for_review",
        "platform-pr-check.yml",
        lambda d: d[True].update({"pull_request": {"branches": ["main"], "types": ["ready_for_review"]}}),
        "not allowed in a light workflow",
    ),
    (
        "L-first-step-for-pull-request",
        "platform-static.yml",
        lambda d: d["jobs"]["static"]["steps"][0].update(
            {
                "if": "github.event_name == 'workflow_dispatch' || github.event_name == 'pull_request' || "
                "github.event_name == 'push'"
            }
        ),
        "fail-closed head check",
    ),
    (
        "L-dispatch-without-head-input",
        "platform-pr-check.yml",
        lambda d: d[True]["workflow_dispatch"]["inputs"].pop("head"),
        "without the input head",
    ),
    (
        "L-head-input-optional",
        "platform-static.yml",
        lambda d: d[True]["workflow_dispatch"]["inputs"]["head"].update({"required": False}),
        "without the input head",
    ),
    ("L-no-dispatch", "platform-static.yml", lambda d: d[True].pop("workflow_dispatch"), "without workflow_dispatch"),
    ("L-no-push", "platform-pr-check.yml", lambda d: d[True].pop("push"), "without push"),
    (
        "L-push-main-only",
        "platform-static.yml",
        lambda d: d[True].update({"push": {"branches": ["main"]}}),
        "must name exactly the branches",
    ),
    # G1) the gate
    (
        "G1-condition-any-author",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update(
            {
                "if": GATE_CONDITION.replace(
                    " && " + TRUSTED_POSTER,
                    "",
                )
            }
        ),
        "the gate condition changed",
    ),
    (
        "G1-condition-no-marker",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update(
            {"if": GATE_CONDITION.replace(" && contains(github.event.comment.body, '<!-- A38-REVIEW:v1 -->')", "")}
        ),
        "the gate condition changed",
    ),
    (
        "G1-condition-any-review",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update({"if": GATE_CONDITION.replace("First review", "review")}),
        "the gate condition changed",
    ),
    (
        "G1-condition-platform-reviews-only",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update(
            {"if": GATE_CONDITION.replace("'First review with '", "'First review with Review session'")}
        ),
        "the gate condition changed",
    ),
    (
        "G1-edited-comments",
        GATE_FILE,
        lambda d: d[True]["issue_comment"].update({"types": ["created", "edited"]}),
        "created comments only",
    ),
    (
        "G1-checks-out",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB]["steps"].insert(0, {"uses": "actions/checkout@v7"}),
        "checks out or uses",
    ),
    # a bot's association never counts: dropping the type check lets github-actions[bot], renovate[bot] or
    # dependabot[bot] (CONTRIBUTOR once one of their commits is on the default branch) start the gate
    (
        "A-bot-type-check-dropped-gate",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update(
            {"if": d["jobs"][GATE_JOB]["if"].replace("github.event.comment.user.type != 'Bot' && ", "")}
        ),
        "the gate condition changed",
    ),
    (
        "A-bot-type-check-inverted-gate",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update(
            {"if": d["jobs"][GATE_JOB]["if"].replace("user.type != 'Bot' &&", "user.type != 'User' &&")}
        ),
        "the gate condition changed",
    ),
    (
        "G1-write-token",
        GATE_FILE,
        lambda d: d["permissions"].update({"contents": "write"}),
        "gate permissions",
    ),
    (
        "G1-dispatch-without-head",
        GATE_FILE,
        lambda d: _gate_script(d, '("head", head))', '("head", ""))'),
        GATE_SCRIPT_CHANGED,
    ),
    # no expression in the gate's script: the event's values come through env only (no script injection)
    *[
        (
            f"G1-expression-in-script-{label}",
            GATE_FILE,
            lambda d, old=old, new=new: _gate_script_must(d, old, new),
            GATE_SCRIPT_EXPRESSION,
        )
        for label, old, new in (
            (
                "comment-body",
                'os.environ.get("COMMENT_ID", "")',
                'os.environ.get("COMMENT_ID", "") or """${{ github.event.comment.body }}"""',
            ),
            ("pr-number", 'os.environ["PR"]', '"${{ github.event.issue.number }}"'),
            ("in-a-comment", "import json, os, re, subprocess, sys", "import json, os, re, subprocess, sys  # ${{1}}"),
        )
    ],
    # only a file that declares the input head is dispatched; no dispatch without inputs, no 422 fallback
    (
        "G2-dispatches-a-file-without-head",
        GATE_FILE,
        lambda d: _gate_script(d, 'if inputs is None or "head" not in inputs:', "if inputs is None:"),
        GATE_SCRIPT_CHANGED,
    ),
    (
        "G2-remedy-dropped",
        GATE_FILE,
        lambda d: _gate_script(d, 'REMEDY = "take develop once; the new head needs its own dispatch"', 'REMEDY = ""'),
        GATE_SCRIPT_CHANGED,
    ),
    (
        "G2-second-dispatch-without-inputs",
        GATE_FILE,
        lambda d: _gate_script(
            d,
            "def notice(text):",
            'def again(repo, workflow, branch):\n    gh("workflow", "run", workflow, "--repo", repo, "--ref", branch)'
            "\n\n\ndef notice(text):",
        ),
        GATE_SCRIPT_CHANGED,
    ),
    (
        "G2-422-fallback",
        GATE_FILE,
        lambda d: _gate_script(d, "def notice(text):", '# "Unexpected inputs": try once more\ndef notice(text):'),
        GATE_SCRIPT_CHANGED,
    ),
    (
        "G2-base-call-without-fields",
        GATE_FILE,
        lambda d: _gate_script(d, "def notice(text):", "def plain(base):\n    gh(*base)\n\n\ndef notice(text):"),
        GATE_SCRIPT_CHANGED,
    ),
    (
        "G1-no-review-check",
        GATE_FILE,
        lambda d: _gate_script(d, "if review1_head(comment) == head]", "if review1_head(comment)]"),
        GATE_SCRIPT_CHANGED,
    ),
    (
        "G1-misses-a-light-workflow",
        GATE_FILE,
        lambda d: _gate_script(d, '"platform-static.yml": None', '"platform-lint.yml": None'),
        GATE_SCRIPT_CHANGED,
    ),
    (
        "G1-required-name",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update({"name": "check"}),
        "carries the required check name",
    ),
    (
        "G1-cancelled-by-a-group",
        GATE_FILE,
        lambda d: d.update({"concurrency": {"group": "gate", "cancel-in-progress": True}}),
        "serialized workflow got a concurrency group",
    ),
    # X) the canceller (ADR-957): one run per push, one chain of links, each link in exactly its target's group
    (
        "X-group-differs",
        link("platform-static.yml"),
        lambda d: d["jobs"][CANCEL_JOB]["concurrency"].update({"group": "platform-static-${{ github.sha }}"}),
        "canceller group",
    ),
    (
        "X-heavy-group-differs",
        link("test.yml"),
        lambda d: d["jobs"][CANCEL_JOB]["concurrency"].update({"group": "tests-${{ github.ref }}"}),
        "canceller group",
    ),
    # the push-only guard of the former key is redundant since the trigger leaves those pushes out: one key for all
    *[
        (
            f"X-keeps-the-push-guard-{job}",
            link(f"{job}.yml"),
            lambda d, job=job: d["jobs"][CANCEL_JOB]["concurrency"].update({"group": f"{job}-" + PUSH_GUARD_KEY}),
            "canceller group",
        )
        for job in (
            "platform-static",
            "platform-pr-check",
            "test",
            "platform-runner",
            "platform-web",
            "platform-web-e2e",
        )
    ],
    (
        "X-two-targets-share-a-group",
        link("platform-web-e2e.yml"),
        lambda d: d["jobs"][CANCEL_JOB]["concurrency"].update(
            {"group": d["jobs"][CANCEL_JOB]["concurrency"]["group"].replace("platform-web-e2e-", "platform-web-", 1)}
        ),
        "canceller group",
    ),
    (
        "X-no-cancel",
        link("platform-pr-check.yml"),
        lambda d: d["jobs"][CANCEL_JOB]["concurrency"].update({"cancel-in-progress": False}),
        "without cancel-in-progress",
    ),
    (
        "X-no-group",
        link("platform-runner.yml"),
        lambda d: d["jobs"][CANCEL_JOB].pop("concurrency"),
        "without cancel-in-progress",
    ),
    (
        "X-workflow-group",
        CANCEL_FILE,
        lambda d: d.update({"concurrency": {"group": "ci-cancel-${{ github.ref }}", "cancel-in-progress": True}}),
        "workflow-level group",
    ),
    (
        "X-target-missing",
        link("platform-web.yml"),
        lambda d: d["jobs"][CANCEL_JOB].update({"uses": f"./.github/workflows/{link('platform-static.yml')}"}),
        "canceller job runs",
    ),
    (
        "X-link-without-its-job",
        link("platform-web-e2e.yml"),
        lambda d: d["jobs"].pop(CANCEL_JOB),
        "has no canceller job",
    ),
    (
        "X-start-holds-a-group",
        CANCEL_FILE,
        lambda d: d["jobs"][CANCEL_JOB].update({"concurrency": {"group": "x", "cancel-in-progress": True}}),
        "canceller job runs",
    ),
    (
        "X-start-skips-the-chain",
        CANCEL_FILE,
        lambda d: d["jobs"][CANCEL_JOB].update({"uses": CANCEL_USES}),
        "canceller job runs",
    ),
    (
        "X-link-on-push",
        link("test.yml"),
        lambda d: d[True].update({"push": None}),
        "is not workflow_call alone",
    ),
    (
        "X-unknown-target",
        CANCEL_FILE,
        lambda d: d["jobs"].update({"lint": dict(d["jobs"][CANCEL_JOB])}),
        "which is no light workflow or heavy suite",
    ),
    (
        "X-job-runs-on-a-runner",
        link("test.yml"),
        lambda d: d["jobs"][CANCEL_JOB].update({"runs-on": "ubuntu-latest", "steps": [{"run": "true"}]}),
        "canceller job runs",
    ),
    (
        "X-job-calls-another-workflow",
        link("platform-runner.yml"),
        lambda d: d["jobs"][CANCEL_JOB].update({"uses": "./.github/workflows/platform-runner.yml"}),
        "canceller job runs",
    ),
    (
        "X-job-with-a-condition",
        link("platform-static.yml"),
        lambda d: d["jobs"][CANCEL_JOB].update({"if": "github.event_name == 'push'"}),
        "canceller job runs",
    ),
    (
        "X-nothing-runs",
        CANCEL_NOTHING,
        lambda d: d["jobs"]["nothing"].update({"if": True}),
        "canceller job runs",
    ),
    (
        "X-nothing-condition-string",
        CANCEL_NOTHING,
        lambda d: d["jobs"]["nothing"].update({"if": "false"}),
        "canceller job runs",
    ),
    (
        "X-nothing-on-push",
        CANCEL_NOTHING,
        lambda d: d[True].update({"push": None}),
        "is not workflow_call alone",
    ),
    (
        "X-nothing-with-permissions",
        CANCEL_NOTHING,
        lambda d: d.update({"permissions": {"actions": "write"}}),
        "with permissions",
    ),
    (
        "X-required-name",
        link("platform-static.yml"),
        lambda d: d["jobs"][CANCEL_JOB].update({"name": "static"}),
        "carries the required check name",
    ),
    (
        "X-required-name-of-the-called-job",
        CANCEL_NOTHING,
        lambda d: d["jobs"]["nothing"].update({"name": "check"}),
        "carries the required check name",
    ),
    (
        "X-other-name",
        link("platform-web.yml"),
        lambda d: d["jobs"][CANCEL_JOB].update({"name": "test"}),
        "canceller job name",
    ),
    (
        "X-on-pull-request",
        CANCEL_FILE,
        lambda d: d[True].update({"pull_request": None}),
        "canceller trigger",
    ),
    (
        "X-with-permissions",
        CANCEL_FILE,
        lambda d: d.update({"permissions": {"actions": "write"}}),
        "canceller with permissions",
    ),
    # the canceller's trigger is every branch but exactly develop, staging, main and the merge queue's
    # `gh-readonly-queue/**` (ADR-957 addendum, ADR-1458): a push of a long-lived branch would show cancel checks and,
    # with the simplified key, cancel the light push run or a heavy suite there; a queue push would cancel the queue's
    # check; a tag or a narrower filter would change which feature pushes cancel
    *[
        (
            f"X-canceller-push-{label}",
            CANCEL_FILE,
            # the path filter stays, so only the branch filter of the mutant differs
            lambda d, push=push: d[True].update({"push": push if push is None else {**push, "paths": CANCEL_PATHS}}),
            "canceller trigger",
        )
        for label, push in (
            ("takes-the-long-lived-branches", {"branches": ["**", "!gh-readonly-queue/**"]}),
            ("takes-develop", {"branches": ["**", "!staging", "!main", "!gh-readonly-queue/**"]}),
            ("takes-staging", {"branches": ["**", "!develop", "!main", "!gh-readonly-queue/**"]}),
            ("takes-main", {"branches": ["**", "!develop", "!staging", "!gh-readonly-queue/**"]}),
            ("takes-the-queue", {"branches": ["**", "!develop", "!staging", "!main"]}),
            (
                "re-includes-main",
                {"branches": ["**", "!develop", "!staging", "!main", "!gh-readonly-queue/**", "main"]},
            ),
            (
                "excludes-nested-release-names",
                {"branches": ["**", "!develop*", "!staging", "!main", "!gh-readonly-queue/**"]},
            ),
            ("one-level-only", {"branches": ["*", "!develop", "!staging", "!main", "!gh-readonly-queue/**"]}),
            (
                "ignores-the-long-lived-branches",
                {"branches-ignore": ["develop", "staging", "main", "gh-readonly-queue/**"]},
            ),
            ("feature-branches-only", {"branches": ["feature/**"]}),
            ("no-filter-with-tags", None),
            (
                "with-tags",
                {"branches": ["**", "!develop", "!staging", "!main", "!gh-readonly-queue/**"], "tags": ["**"]},
            ),
        )
    ],
    # ADR-957 addendum "No canceller run on a release commit": without the path filter the creation of a branch at the
    # tip of develop runs the canceller on the release pull request's head; a narrower filter or `paths-ignore` would
    # let a push with a change outside it cancel nothing; the close of a release pull request would run on its head
    *[
        (
            f"X-canceller-paths-{label}",
            CANCEL_FILE,
            lambda d, change=change: change(d[True]["push"]),
            "canceller trigger",
        )
        for label, change in (
            ("removed", lambda push: push.pop("paths")),
            ("narrowed", lambda push: push.update({"paths": ["src/**", "tests/**"]})),
            ("no-dot-files", lambda push: push.update({"paths": ["**"]})),
            ("ignore-instead", lambda push: (push.pop("paths"), push.update({"paths-ignore": ["docs/**"]}))),
        )
    ],
    *[
        (
            f"X-canceller-close-{label}",
            CANCEL_FILE,
            lambda d, change=change: change(d[True]["pull_request"]),
            "canceller trigger",
        )
        for label, change in (
            ("takes-the-release-bases", lambda close: close.pop("branches-ignore")),
            ("takes-main", lambda close: close.update({"branches-ignore": ["staging"]})),
            ("takes-staging", lambda close: close.update({"branches-ignore": ["main"]})),
            ("leaves-out-develop", lambda close: close.update({"branches-ignore": ["develop", "staging", "main"]})),
        )
    ],
    # the close of a release pull request cancels its own runs, never a long-lived branch's push runs
    *[
        (
            f"X-release-close-cancels-nothing-{job}",
            link(f"{job}.yml"),
            lambda d: d["jobs"][CANCEL_JOB]["concurrency"].update(
                {
                    "group": d["jobs"][CANCEL_JOB]["concurrency"]["group"].replace(
                        "github.head_ref) || format('refs/pull/{0}/merge', github.event.pull_request.number)) ||",
                        "github.head_ref) || format('closed-{0}', github.run_id)) ||",
                    )
                }
            ),
            "canceller group",
        )
        for job in ("platform-pr-check", "test")
    ],
    *[
        (
            f"X-release-close-cancels-develop-{job}",
            link(f"{job}.yml"),
            lambda d: d["jobs"][CANCEL_JOB]["concurrency"].update(
                {
                    "group": d["jobs"][CANCEL_JOB]["concurrency"]["group"].replace(
                        "github.head_ref != 'develop' && github.head_ref != 'staging' && github.head_ref != 'main' && ",
                        "",
                    )
                }
            ),
            "canceller group",
        )
        for job in ("platform-static", "platform-runner")
    ],
    # D3) the race of a moved head fails closed
    (
        "R3-race-step-removed",
        "platform-pr-check.yml",
        lambda d: d["jobs"]["check"]["steps"].pop(0),
        "fail-closed head check",
    ),
    (
        "R3-race-step-after-checkout",
        "platform-static.yml",
        lambda d: d["jobs"]["static"]["steps"].insert(0, d["jobs"]["static"]["steps"].pop(1)),
        "fail-closed head check",
    ),
    (
        "R3-race-step-passes",
        "platform-static.yml",
        lambda d: d["jobs"]["static"]["steps"][0].update({"run": "echo moved"}),
        "fail-closed head check",
    ),
    (
        "R3-race-step-wrong-condition",
        "platform-pr-check.yml",
        lambda d: d["jobs"]["check"]["steps"][0].update(
            {"if": "github.event_name == 'workflow_dispatch' && inputs.head == github.sha"}
        ),
        "fail-closed head check",
    ),
    (
        "R3-job-skipped-on-a-moved-head",
        "platform-pr-check.yml",
        lambda d: d["jobs"]["check"].update(
            {
                "if": LIGHT_GATE.replace(
                    "github.event_name == 'workflow_dispatch'",
                    "(github.event_name == 'workflow_dispatch' && inputs.head == github.sha)",
                )
            }
        ),
        "lacks the light gate",
    ),
    # the fail-closed step cannot be bypassed: its key set is exact, and the light job has no continue-on-error
    *[
        (
            f"R3-first-step-{key}-{name}",
            name,
            lambda d, job=job, key=key, value=value: d["jobs"][job]["steps"][0].update({key: value}),
            "the fail-closed head check has the keys",
        )
        for name, job in sorted(LIGHT_JOBS)
        for key, value in (
            ("continue-on-error", True),
            ("continue-on-error", "${{ true }}"),
            ("shell", "true {0}"),
            ("timeout-minutes", 0),
            ("working-directory", "/tmp"),
        )
    ],
    *[
        (
            f"R3-job-continue-on-error-{label}-{name}",
            name,
            lambda d, job=job, value=value: d["jobs"][job].update({"continue-on-error": value}),
            "continue-on-error on a light job",
        )
        for name, job in sorted(LIGHT_JOBS)
        for label, value in (("true", True), ("expression", "${{ inputs.head != github.sha }}"))
    ],
    # no later step of a light job runs after the fail-closed first step failed
    *[
        (
            f"R4-later-step-{label}-{name}",
            name,
            lambda d, job=job, condition=condition: d["jobs"][job]["steps"][-1].update({"if": condition}),
            "runs after a failure",
        )
        for name, job in sorted(LIGHT_JOBS)
        for label, condition in (
            ("always", "always()"),
            ("expression-always", "${{ always() }}"),
            ("failure", "failure()"),
            ("not-cancelled", "!cancelled()"),
            ("spaced", "success() || failure ()"),
            ("not-success", "!success()"),
            ("success-or-true", "success() || true"),
            ("capital-always", "Always()"),
            ("upper-failure", "FAILURE()"),
            ("expression-not-cancelled-case", "${{ !Cancelled() }}"),
            ("success-or-context", "success() || github.event_name == 'workflow_dispatch'"),
            ("coerced-number-string", "always() && 1 == '1'"),
            ("coerced-null", "always() && null == 0"),
            ("coerced-false", "always() && false == 0"),
            ("coerced-empty-string", "always() && '' == 0"),
            ("from-json", "always() && fromJSON('true') == 1"),
            ("contains", "always() && contains(fromJSON('[1]'), '1')"),
            ("format", "always() && format('{{0}}', 'x') == '{0}'"),
            ("always-equals-one", "always() == 1"),
            ("failure-equals-string-one", "failure() == '1'"),
            ("always-and-ref-main", "always() && github.ref == 'refs/heads/main'"),
            ("not-always", "!always()"),
            ("cancelled-and-context", "cancelled() && github.ref != ''"),
            ("cancelled-exactly", "cancelled()"),
            ("cancelled-expression", "${{ Cancelled() }}"),
            ("embedded-template-after-success", "success() && '${{ always() }}'"),
            ("embedded-template-only", "'${{ success() }}'"),
            ("embedded-template-in-comparison", "github.ref != '${{ always() }}'"),
            ("embedded-template-in-text", "'x${{ failure() }}y'"),
            # text around the template: GitHub makes it format(...) with success(), truthy, without success() &&
            ("template-trailing-space", "${{ success() }} "),
            ("template-leading-space", " ${{ success() }}"),
            ("template-block-scalar-newline", "${{ success() }}\n"),
            ("template-conjunction-trailing-newline", "${{ success() && github.ref != '' }}\n"),
            ("unbalanced-open", "success() && (github.ref != ''"),
            ("unbalanced-close-no-status", "github.ref != '')"),
            ("unbalanced-in-template-no-status", "${{ (github.ref == 'a' }}"),
        )
    ],
    *[
        (
            f"R4-always-before-the-checkout-{name}",
            name,
            lambda d, job=job: d["jobs"][job]["steps"].insert(1, {"if": "Always()", "run": "echo after a failure"}),
            "runs after a failure",
        )
        for name, job in sorted(LIGHT_JOBS)
    ],
    (
        "R4-inserted-cleanup-step",
        "platform-static.yml",
        lambda d: d["jobs"]["static"]["steps"].insert(1, {"if": "${{ !cancelled() }}", "run": "echo cleanup"}),
        "runs after a failure",
    ),
    # the gate decides on the base permission, not on the role name
    (
        "P8-gate-decides-on-role-name",
        GATE_FILE,
        lambda d: _gate_script(
            d, 'return answer.get("permission") in WRITERS', 'return answer.get("role_name") in WRITERS'
        ),
        GATE_SCRIPT_CHANGED,
    ),
    # the platform Apps' Review 1 comments count; any other bot does not
    (
        "A1-gate-without-platform-apps",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update(
            {"if": GATE_CONDITION.replace(TRUSTED_POSTER, f"({TRUSTED_ASSOCIATION})")}
        ),
        "the gate condition changed",
    ),
    (
        "A2-gate-any-bot",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update(
            {"if": GATE_CONDITION.replace(PLATFORM_APP_CLAUSE, "(github.event.comment.user.type == 'Bot')")}
        ),
        "the gate condition changed",
    ),
    (
        "A3-gate-login-without-type",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update(
            {"if": GATE_CONDITION.replace("github.event.comment.user.type == 'Bot' && ", "")}
        ),
        "the gate condition changed",
    ),
    # nothing outside the first step may neutralise it: no defaults, and exactly the pinned workflow and job env
    *[
        (
            f"S1-workflow-defaults-{key}-{name}",
            name,
            lambda d, key=key, value=value: d.update({"defaults": {"run": {key: value}}}),
            "workflow-level defaults",
        )
        for name in sorted(LIGHT_FILES)
        for key, value in DEFAULTS_BREACHES
    ],
    *[
        (
            f"S2-job-defaults-{key}-{name}",
            name,
            lambda d, job=job, key=key, value=value: d["jobs"][job].update({"defaults": {"run": {key: value}}}),
            "job-level defaults",
        )
        for name, job in sorted(LIGHT_JOBS)
        for key, value in DEFAULTS_BREACHES
    ],
    *[
        (
            f"S3-workflow-env-{variable}-{name}",
            name,
            lambda d, variable=variable, value=value: d.update({"env": {variable: value}}),
            "workflow env",
        )
        for name in sorted(LIGHT_FILES)
        for variable, value in (
            ("BASH_ENV", "/tmp/x"),
            ("ENV", "/tmp/x"),
            ("SHELLOPTS", "xtrace"),
            ("BASHOPTS", "extdebug"),
            ("BASH_FUNC_exit%%", "() { :; }"),
            ("PATH", "/tmp:/usr/bin"),
            ("HARMLESS", "1"),
        )
    ],
    *[
        (
            f"S4-job-env-{variable}-{name}",
            name,
            lambda d, job=job, variable=variable, value=value: d["jobs"][job].update({"env": {variable: value}}),
            "job env",
        )
        for name, job in sorted(LIGHT_JOBS)
        for variable, value in (
            ("BASH_ENV", "/tmp/x"),
            ("ENV", "/tmp/x"),
            ("SHELLOPTS", "xtrace"),
            ("BASHOPTS", "extdebug"),
            ("BASH_FUNC_exit%%", "() { :; }"),
            ("PATH", "/tmp:/usr/bin"),
            ("HARMLESS", "1"),
        )
    ],
    # no action outside the pinned ones: its pre hook would run before the first step
    *[
        (
            f"S5-action-{label}-{where}-{name}",
            name,
            lambda d, job=job, uses=uses, at=at: d["jobs"][job]["steps"].insert(
                at if at >= 0 else len(d["jobs"][job]["steps"]), {"uses": uses}
            ),
            "not a pinned action",
        )
        for name, job in sorted(LIGHT_JOBS)
        for label, uses in ACTION_BREACHES
        for where, at in (("after-first-step", 1), ("last", -1))
    ],
    *[
        (
            f"S6-checkout-ref-swapped-{name}",
            name,
            lambda d, job=job: next(s for s in d["jobs"][job]["steps"] if "uses" in s).update(
                {"uses": "actions/checkout@v4"}
            ),
            "not a pinned action",
        )
        for name, job in sorted(LIGHT_JOBS)
        if LIGHT_ACTIONS[f"{name}/{job}"]
    ],
    (
        "S7-unpinned-setup-node-in-the-static-check",
        "platform-static.yml",
        lambda d: d["jobs"]["static"]["steps"].insert(1, {"uses": "actions/setup-node@v7"}),
        "not a pinned action",
    ),
    *[
        (
            f"S8-job-calls-a-workflow-{name}",
            name,
            lambda d, job=job: d["jobs"][job].update({"uses": "./.github/workflows/test.yml"}),
            "a light job calls the workflow",
        )
        for name, job in sorted(LIGHT_JOBS)
    ],
    # the whole run text of the first step is pinned: no line may make it green on GitHub
    *[
        (
            f"S9-first-step-run-{label}-{name}",
            name,
            lambda d, job=job, edit=edit: d["jobs"][job]["steps"][0].update(
                {"run": edit(d["jobs"][job]["steps"][0]["run"])}
            ),
            "fail-closed head check",
        )
        for name, job in sorted(LIGHT_JOBS)
        for label, edit in RUN_EDITS
    ],
    # P1) a padded or block-scalar template in a pinned job condition is always true on GitHub
    *[
        (
            f"P1-padded-job-condition-{label}-{name}-{job or 'canceller'}",
            name,
            lambda d, job=job, how=how: _pad_condition(d["jobs"][job or next(iter(d["jobs"]))], how),
            "padded condition",
        )
        for name, job in PADDED_TARGETS
        for label, how in PADDINGS
    ],
    # P2) the same on the first step's own condition
    *[
        (
            f"P2-padded-first-step-condition-{label}-{name}",
            name,
            lambda d, job=job, how=how: _pad_condition(d["jobs"][job]["steps"][0], how),
            "padded condition of the fail-closed head check",
        )
        for name, job in sorted(LIGHT_JOBS)
        for label, how in PADDINGS
    ],
    # P3) no job dependency on a light job unless pinned
    *[
        (
            f"P3-needs-{label}-{name}",
            name,
            lambda d, job=job, needs=needs: d["jobs"][job].update({"needs": needs}),
            "needs",
        )
        for name, job in sorted(LIGHT_JOBS)
        for label, needs in (("name", "prepare"), ("list", ["prepare"]), ("empty-list", []))
    ],
    # P5) the whole script is pinned: the bypasses that partial checks missed
    *[
        (
            f"P5-gate-{label}",
            GATE_FILE,
            lambda d, old=old, new=new: _gate_script_must(d, old, new),
            GATE_SCRIPT_CHANGED,
        )
        for label, old, new in GATE_BYPASSES
    ],
    *[
        (
            f"P5-gate-step-{label}",
            GATE_FILE,
            lambda d, key=key, value=value: d["jobs"][GATE_JOB]["steps"][0].update({key: value}),
            GATE_SCRIPT_CHANGED,
        )
        for label, key, value in (
            ("shell", "shell", "python3 {0}"),
            ("env-pr", "env", {**GATE_STEP["env"], "PR": "${{ inputs.pr }}"}),  # type: ignore[dict-item]
            ("env-extra", "env", {**GATE_STEP["env"], "PYTHONPATH": "/tmp"}),  # type: ignore[dict-item]
            ("continue-on-error", "continue-on-error", True),
        )
    ],
    (
        "P5-gate-second-step",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB]["steps"].append({"run": "gh workflow run test.yml"}),
        GATE_SCRIPT_CHANGED,
    ),
    (
        "P5-gate-trailing-whitespace",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB]["steps"][0].update({"run": d["jobs"][GATE_JOB]["steps"][0]["run"] + " "}),
        GATE_SCRIPT_CHANGED,
    ),
    # P4) the gate starts workflows only through its one pinned dispatch
    *[
        (
            f"P4-gate-{label}",
            GATE_FILE,
            lambda d, code=code: _gate_script(d, "def notice(text):", code + "\n\n\ndef notice(text):"),
            expected,
        )
        for label, code, expected in GATE_START_BREACHES
    ],
    # the first step runs for every event the job runs for, so its case-sensitive compare is never skipped
    *[
        (
            f"S11-first-step-dispatch-only-{name}",
            name,
            lambda d, job=job: d["jobs"][job]["steps"][0].update(
                {"if": "github.event_name == 'workflow_dispatch' && inputs.head != github.sha"}
            ),
            "fail-closed head check",
        )
        for name, job in sorted(LIGHT_JOBS)
    ],
    # the runner is pinned exactly
    *[
        (
            f"S10-runs-on-{label}-{name}",
            name,
            lambda d, job=job, runner=runner: d["jobs"][job].update({"runs-on": runner}),
            "runs-on",
        )
        for name, job in sorted(LIGHT_JOBS)
        for label, runner in RUNS_ON_BREACHES
    ],
    # the former login dfx-agent-ci[bot] is no account any more: re-adding it to an allowlist is a breach
    (
        "A7-gate-condition-readds-the-former-login",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update(
            {"if": GATE_CONDITION.replace('["dfx-agent[bot]"]', '["dfx-agent[bot]","dfx-agent-ci[bot]"]')}
        ),
        "the gate condition changed",
    ),
    (
        "A9-gate-script-readds-the-former-login",
        GATE_FILE,
        lambda d: _gate_script(
            d, 'PLATFORM_APPS = {"dfx-agent[bot]"}', 'PLATFORM_APPS = {"dfx-agent[bot]", "dfx-agent-ci[bot]"}'
        ),
        GATE_SCRIPT_CHANGED,
    ),
    (
        "A6-gate-script-without-the-allowlist",
        GATE_FILE,
        lambda d: _gate_script(d, 'PLATFORM_APPS = {"dfx-agent[bot]"}', "PLATFORM_APPS = set()"),
        GATE_SCRIPT_CHANGED,
    ),
    # D2) private members (CONTRIBUTOR) pass the conditions; the gate checks write access itself
    (
        "D2-gate-without-contributor",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update({"if": GATE_CONDITION.replace(',"CONTRIBUTOR"', "")}),
        "the gate condition changed",
    ),
    (
        "D2-gate-any-association",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update({"if": GATE_CONDITION.replace(',"CONTRIBUTOR"', ',"CONTRIBUTOR","NONE"')}),
        "the gate condition changed",
    ),
    # X) a closed pull request ends its runs the same way
    (
        "X-no-closed-trigger",
        CANCEL_FILE,
        lambda d: d[True].pop("pull_request"),
        "canceller trigger",
    ),
    (
        "X-closed-and-opened",
        CANCEL_FILE,
        lambda d: d[True]["pull_request"].update({"types": ["closed", "opened"]}),
        "canceller trigger",
    ),
    (
        "X-closed-key-is-the-merge-ref",
        link("platform-static.yml"),
        lambda d: d["jobs"][CANCEL_JOB]["concurrency"].update({"group": "platform-static-${{ github.ref }}"}),
        "canceller group",
    ),
    (
        "X-closed-fork-joins-a-branch",
        link("platform-runner.yml"),
        lambda d: d["jobs"][CANCEL_JOB]["concurrency"].update(
            {
                "group": d["jobs"][CANCEL_JOB]["concurrency"]["group"].replace(
                    "github.event.pull_request.head.repo.full_name == github.repository && ", ""
                )
            }
        ),
        "canceller group",
    ),
    (
        "X-closed-release-pr-cancels-develop",
        link("platform-pr-check.yml"),
        lambda d: d["jobs"][CANCEL_JOB]["concurrency"].update(
            {"group": d["jobs"][CANCEL_JOB]["concurrency"]["group"].replace("github.head_ref != 'develop' && ", "")}
        ),
        "canceller group",
    ),
    (
        "X-closed-job-runs",
        CANCEL_NOTHING,
        lambda d: d["jobs"]["nothing"].update({"if": "github.event_name == 'pull_request'"}),
        "canceller job runs",
    ),
    # the gate has no concurrency group, at the workflow or the job level
    (
        "G1-job-concurrency",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update({"concurrency": {"group": "gate", "cancel-in-progress": False}}),
        "job-level concurrency",
    ),
    # E) serialized workflows keep their group and cancel no run in progress
    (
        "E-release-group",
        "auto-release-pr.yaml",
        lambda d: d["concurrency"].update({"group": "one-group-for-both-branches"}),
        "serialized workflow's group changed",
    ),
    (
        "E-release-cancels",
        "auto-release-pr.yaml",
        lambda d: d["concurrency"].update({"cancel-in-progress": True}),
        "cancel-in-progress: false",
    ),
    (
        "E-deploy-group",
        "agent-core-dev.yaml",
        lambda d: d.update({"concurrency": {"group": REF_GROUP, "cancel-in-progress": True}}),
        "got a concurrency group",
    ),
    # a) a heavy job on a pull request or a push
    (
        "a-heavy-on-pr",
        "test.yml",
        lambda d: d.update({True: {"pull_request": {"branches": ["main"], "types": RELEASE_TYPES}}}),
        "is not LIGHT",
    ),
    ("a-heavy-on-push", "platform-runner.yml", lambda d: d.update({True: {"push": None}}), "is not LIGHT"),
    # b) a service, a Docker build or a browser in a light job
    ("b-service", "platform-static.yml", lambda d: d["jobs"]["static"].update({"services": {"db": {}}}), "services"),
    ("b-docker", "platform-static.yml", lambda d: _step(d["jobs"]["static"], {"run": "docker build ."}), "Docker"),
    (
        "b-playwright",
        "platform-static.yml",
        lambda d: _step(d["jobs"]["static"], {"run": "npx playwright install --with-deps chromium"}),
        "browser",
    ),
    (
        "b-docker-image-step",
        "platform-static.yml",
        lambda d: _step(d["jobs"]["static"], {"uses": "docker://postgres:16"}),
        "Docker",
    ),
    (
        "b-systemctl-start",
        "platform-pr-check.yml",
        lambda d: _step(d["jobs"]["check"], {"run": "sudo systemctl start postgresql"}),
        "starts a service",
    ),
    (
        "b-initdb",
        "platform-static.yml",
        lambda d: _step(d["jobs"]["static"], {"run": "initdb -D /tmp/pg && pg_ctl -D /tmp/pg start"}),
        "starts a service",
    ),
    (
        "b-gate-docker",
        GATE_FILE,
        lambda d: _step(d["jobs"][GATE_JOB], {"run": "docker run alpine"}),
        "Docker",
    ),
    # G) control jobs run no build, test or container
    (
        "G-pytest-in-release-source",
        "platform-release-source.yml",
        lambda d: _step(d["jobs"]["source"], {"run": "python -m pytest tests"}),
        "control job calls",
    ),
    (
        "G-docker-in-release-source",
        "platform-release-source.yml",
        lambda d: _step(d["jobs"]["source"], {"run": "docker build ."}),
        "Docker",
    ),
    (
        "G-postgres-in-release-source",
        "platform-release-source.yml",
        lambda d: d["jobs"]["source"].update({"services": {"postgres": {"image": "postgres:16"}}}),
        "services",
    ),
    (
        "G-foreign-action",
        "platform-release-source.yml",
        lambda d: _step(d["jobs"]["source"], {"uses": "actions/setup-node@v4"}),
        "control job uses",
    ),
    # J) no automatic job but the gate starts a workflow or a heavy suite
    (
        "J-release-step-dispatches",
        "auto-release-pr.yaml",
        lambda d: _step(d["jobs"]["create-release-pr"], {"run": "gh workflow run platform-runner.yml"}),
        "starts another workflow run",
    ),
    (
        "J-release-step-dispatches-another-workflow-in-its-step",
        "auto-release-pr.yaml",
        lambda d: d["jobs"]["create-release-pr"]["steps"][0].update(
            {
                "run": d["jobs"]["create-release-pr"]["steps"][0]["run"].replace(
                    SOURCE_DISPATCH, SOURCE_DISPATCH + "\n            gh workflow run platform-runner.yml --ref develop"
                )
            }
        ),
        "starts another workflow run",
    ),
    (
        "D-release-source-ready-for-review-again",
        "platform-release-source.yml",
        lambda d: d[True]["pull_request"].update({"types": [*RELEASE_SOURCE_TYPES, "ready_for_review"]}),
        "trigger set changed",
    ),
    (
        "D-release-source-dispatch-input",
        "platform-release-source.yml",
        lambda d: d[True]["workflow_dispatch"]["inputs"].update({"head": {"type": "string"}}),
        "trigger set changed",
    ),
    (
        "J-release-source-dispatches",
        "platform-release-source.yml",
        lambda d: _step(d["jobs"]["source"], {"run": "gh workflow run platform-runner.yml --ref develop"}),
        "starts another workflow run",
    ),
    (
        "J-rerun",
        "auto-release-pr.yaml",
        lambda d: _step(d["jobs"]["create-release-pr"], {"run": "gh run rerun 1"}),
        "starts another workflow run",
    ),
    (
        "J-light-dispatches",
        "platform-static.yml",
        lambda d: _step(d["jobs"]["static"], {"run": "gh workflow run test.yml"}),
        "starts another workflow run",
    ),
    (
        "J-gate-runs-pytest",
        GATE_FILE,
        lambda d: _step(d["jobs"][GATE_JOB], {"run": "python3 -m pytest"}),
        "heavy suite's command",
    ),
    (
        "J-full-pytest-in-light",
        "platform-static.yml",
        lambda d: _step(d["jobs"]["static"], {"run": "python3 -m pytest tests/platform"}),
        "heavy suite's command",
    ),
    *[
        (
            f"J-{command.replace(' ', '-')}",
            "platform-static.yml",
            lambda d, command=command: _step(d["jobs"]["static"], {"run": command}),
            "heavy suite's command",
        )
        for command in (
            "make PYTHON=python3 platform-test",
            "make platform-ci",
            "make platform-test-runner",
            "make platform-e2e",
            "npm test",
            "npm run test",
            "npx vitest run",
        )
    ],
    (
        "J-agent-ci-check-platform",
        "platform-pr-check.yml",
        lambda d: _step(d["jobs"]["check"], {"run": "python3 -I scripts/agent_ci_check.py platform"}),
        "heavy suite's command",
    ),
    (
        "J-calls-heavy-workflow",
        "platform-pr-check.yml",
        lambda d: d["jobs"].update(
            {"guest": {"if": LIGHT_GATE, "uses": "./.github/workflows/platform-guest-linux.yml"}}
        ),
        "calls the workflow",
    ),
    # K) exact groups
    (
        "K-release-source-gets-a-group",
        "platform-release-source.yml",
        lambda d: d.update({"concurrency": {"group": GROUP, "cancel-in-progress": True}}),
        "serialized workflow got a concurrency group",
    ),
    (
        "K-release-source-gets-a-group-per-head",
        "platform-release-source.yml",
        lambda d: d.update(
            {"concurrency": {"group": GROUP + "-${{ github.event.pull_request.head.sha }}", "cancel-in-progress": True}}
        ),
        "serialized workflow got a concurrency group",
    ),
    (
        "K-light-workflow-group",
        "platform-static.yml",
        lambda d: d["concurrency"].update({"group": REF_GROUP}),
        "concurrency group is not",
    ),
    (
        "K-light-pr-group",
        "platform-pr-check.yml",
        lambda d: d["concurrency"].update({"group": GROUP}),
        "concurrency group is not",
    ),
    (
        "K-heavy-group",
        "platform-web.yml",
        lambda d: d["concurrency"].update({"group": "platform-web-${{ github.sha }}"}),
        "concurrency group is not",
    ),
    ("K-no-cancel", "platform-static.yml", lambda d: d["concurrency"].update({"cancel-in-progress": False}), "cancel"),
    (
        "K-develop-keeps-a-running-light-check",
        "platform-pr-check.yml",
        lambda d: d["concurrency"].update({"cancel-in-progress": "${{ github.ref != 'refs/heads/develop' }}"}),
        "without cancel-in-progress",
    ),
    (
        "K-light-group-per-head-of-develop",
        "platform-pr-check.yml",
        lambda d: d["concurrency"].update({"group": "platform-pr-check-" + PER_HEAD_KEY}),
        "concurrency group is not",
    ),
    (
        "K-light-with-workflow-call",
        "platform-static.yml",
        lambda d: (d[True].update({"workflow_call": None}), d["concurrency"].update({"group": "static"})),
        "concurrency group is not",
    ),
    (
        "K-job-concurrency",
        "platform-static.yml",
        lambda d: d["jobs"]["static"].update({"concurrency": {"group": "static", "cancel-in-progress": False}}),
        "job-level concurrency",
    ),
    (
        "K-light-job-in-the-heavy-queue",
        "platform-static.yml",
        lambda d: d["jobs"]["static"].update({"concurrency": dict(HEAVY_RUNNER)}),
        "job-level concurrency",
    ),
    (
        "K-heavy-job-without-the-group",
        "platform-guest-linux.yml",
        lambda d: d["jobs"]["linux-root"].pop("concurrency"),
        "not in the group of the one heavy runner",
    ),
    (
        "K-due-tests-without-the-group",
        DUE_TESTS_FILE,
        lambda d: d["jobs"]["due-tests"].pop("concurrency"),
        "not in the group of the one heavy runner",
    ),
    (
        "K-due-tests-beside-an-older-run-of-the-branch",
        DUE_TESTS_FILE,
        lambda d: d["concurrency"].update({"cancel-in-progress": False}),
        "without cancel-in-progress",
    ),
    (
        "D-due-tests-on-pull-request",
        DUE_TESTS_FILE,
        lambda d: d[True].update({"pull_request": {"branches": ["develop"]}}),
        "trigger set changed",
    ),
    (
        "K-heavy-job-that-cancels-a-waiting-one",
        HEAVY_RESULTS_FILE,
        lambda d: d["jobs"]["enter"]["concurrency"].pop("queue"),
        "not in the group of the one heavy runner",
    ),
    (
        "K-heavy-job-in-a-group-of-its-own",
        "platform-hub-volume.yml",
        lambda d: next(iter(d["jobs"].values()))["concurrency"].update({"group": "heavy-runner-${{ inputs.ref }}"}),
        "not in the group of the one heavy runner",
    ),
    (
        "K-calling-job-in-the-group-of-its-jobs",
        HEAVY_RESULTS_FILE,
        lambda d: d["jobs"]["test"].update({"concurrency": dict(HEAVY_RUNNER)}),
        "waits for itself",
    ),
    (
        "K-status-of-a-cancelled-run-in-the-heavy-queue",
        "test.yml",
        lambda d: d["jobs"]["cancelled"].update({"concurrency": dict(HEAVY_RUNNER)}),
        "waits in a group",
    ),
    (
        "K-heavy-matrix-side-by-side",
        "test.yml",
        lambda d: next(job for job in d["jobs"].values() if "strategy" in job)["strategy"].update({"max-parallel": 2}),
        "a matrix without max-parallel 1",
    ),
    # P) the control workflows are pinned
    (
        "P-release-step-new-trigger",
        "auto-release-pr.yaml",
        lambda d: d[True].update({"pull_request": {"branches": ["main"], "types": ["ready_for_review"]}}),
        "control workflow changed",
    ),
    (
        "P-tool-outside-the-list",
        "platform-release-source.yml",
        lambda d: _step(d["jobs"]["source"], {"run": "cargo test --workspace"}),
        "control workflow changed",
    ),
    (
        "P-script-in-release-source",
        "platform-release-source.yml",
        lambda d: _step(d["jobs"]["source"], {"run": "bash scripts/ci.sh"}),
        "control workflow changed",
    ),
    # - a remote reusable workflow is no light workflow, whatever its file name
    (
        "J-remote-reusable-job",
        "platform-pr-check.yml",
        lambda d: d["jobs"].update(
            {"remote": {"if": LIGHT_GATE, "uses": "example-org/other/.github/workflows/platform-static.yml@main"}}
        ),
        "calls the workflow",
    ),
    (
        "J-remote-reusable-step",
        "platform-static.yml",
        lambda d: _step(d["jobs"]["static"], {"uses": "example-org/other/.github/workflows/platform-static.yml@v1"}),
        "a step uses the workflow",
    ),
    # M) one standard runner: no matrix, no larger runner
    (
        "M-matrix",
        "platform-static.yml",
        lambda d: d["jobs"]["static"].update({"strategy": {"matrix": {"python": ["3.12", "3.13"]}}}),
        "strategy (matrix)",
    ),
    (
        "M-larger-runner",
        "platform-pr-check.yml",
        lambda d: d["jobs"]["check"].update({"runs-on": "ubuntu-latest-16-cores"}),
        "runs on",
    ),
    (
        "M-larger-runner-gate",
        GATE_FILE,
        lambda d: d["jobs"][GATE_JOB].update({"runs-on": "ubuntu-latest-16-cores"}),
        "runs on",
    ),
    (
        "M-larger-runner-control",
        "platform-release-source.yml",
        lambda d: d["jobs"]["source"].update({"runs-on": "ubuntu-latest-16-cores"}),
        "runs on",
    ),
    # e) schedule outside control; another label in a job condition
    ("e-schedule", "platform-static.yml", lambda d: d[True].update({"schedule": [{"cron": "0 * * * *"}]}), "schedule"),
    (
        "e-other-label",
        "platform-static.yml",
        lambda d: d["jobs"]["static"].update({"if": "github.event.label.name == 'CI-heavy'"}),
        "names the label",
    ),
]


@pytest.mark.parametrize(("case", "name", "change", "expected"), BREACHES, ids=[case for case, *_ in BREACHES])
def test_a_breach_is_found(case: str, name: str, change: Any, expected: str) -> None:
    workflows = committed()
    change(workflows[name])
    found = violations(workflows)
    assert any(expected in line and line.startswith(name) for line in found), (case, found)


def test_a_changed_control_script_is_found() -> None:
    """Review 2 of #895, finding 4: a heavy command appended to the script `platform-release-source.yml` runs from the
    pull request's head fails the rule, so does a script that script names, and a script the pin does not know."""
    workflows = committed()

    def appended(path: str) -> bytes:
        return read_script(path) + (b"\nmake platform-test\n" if path == "scripts/release-ancestry.sh" else b"")

    changed = violations(workflows, appended)
    assert any("control script scripts/release-ancestry.sh changed" in line for line in changed), changed
    assert any(line.startswith("platform-release-source.yml") for line in changed)
    assert any(line.startswith("auto-release-pr.yaml") for line in changed)

    def naming(path: str) -> bytes:
        extra = b"\nbash scripts/other-check.sh\n" if path == "scripts/release-ancestry.sh" else b""
        return read_script(path) + extra

    assert any("unpinned script scripts/other-check.sh" in line for line in violations(committed(), naming))
    workflows = committed()
    _step(workflows["auto-release-pr.yaml"]["jobs"]["create-release-pr"], {"run": "bash ./scripts/heavy.sh"})
    unpinned = "auto-release-pr.yaml: control job runs the unpinned script scripts/heavy.sh"
    assert unpinned in violations(workflows)


@pytest.mark.parametrize("name", sorted([GATE_FILE, *CANCELLERS]))
def test_a_missing_gate_or_canceller_is_a_breach(name: str) -> None:
    workflows = committed()
    del workflows[name]
    assert any("is missing" in line or "has no canceller" in line for line in violations(workflows))


def test_a_new_workflow_on_any_pull_request_event_is_a_breach() -> None:
    job = {"runs-on": "ubuntu-latest", "steps": [{"run": "echo hi"}]}
    for on in (
        {"pull_request": {"types": RELEASE_TYPES}},
        {"pull_request": {"branches": ["main"]}},
        {"issue_comment": {"types": ["created"]}},
        {"workflow_run": {"workflows": ["platform-static"], "types": ["completed"]}},
        {"pull_request_review": None},
        {"push": {"branches-ignore": ["develop"]}},
    ):
        found = violations({**committed(), "new.yml": {True: on, "jobs": {"build": dict(job)}}})
        assert any(line.startswith("new.yml") and "ordinary pull request" in line for line in found) or any(
            line.startswith("new.yml/build") and "feature branch" in line for line in found
        ), (on, found)


@pytest.mark.parametrize(
    "on",
    [{"workflow_dispatch": None}, {"push": {"branches": ["develop"]}}, {"schedule": [{"cron": "0 0 * * *"}]}],
    ids=["dispatch-only", "push-develop", "schedule"],
)
def test_a_workflow_outside_the_trigger_allowlist_is_a_breach(on: dict[str, Any]) -> None:
    """Even a manual-only or develop-only workflow needs its complete trigger set named in `TRIGGER_SETS`."""
    workflows = {**committed(), "new.yml": {True: on, "jobs": {}}}
    assert any(line.startswith("new.yml: trigger set not allowlisted") for line in violations(workflows))


def test_every_committed_workflow_has_its_trigger_set_named() -> None:
    assert set(committed()) == set(TRIGGER_SETS)


def test_a_push_only_workflow_takes_the_ref_group() -> None:
    """K for a push-only workflow that is not serialized: exactly `${{ github.workflow }}-${{ github.ref }}`."""
    job = {"runs-on": "ubuntu-latest", "steps": [{"run": "true"}]}
    base = {True: {"push": {"branches": ["develop"]}}, "jobs": {"build": job}}
    good = {**base, "concurrency": {"group": REF_GROUP, "cancel-in-progress": True}}
    bad = {**base, "concurrency": {"group": REF_GROUP + "-${{ github.sha }}", "cancel-in-progress": True}}
    assert not any("concurrency" in line for line in violations({"push-only.yml": good}))
    assert any("concurrency group is not" in line for line in violations({"push-only.yml": bad}))


def test_a_deploy_dispatch_only_on_a_manual_run_is_allowed() -> None:
    """The deploy workflow's notification of another repository runs only on a manual run (`github.event_name !=
    'push'` in a push-and-dispatch workflow); the same step without that condition fails."""
    workflows = committed()
    assert not violations(workflows)
    job = workflows["agent-core-dev.yaml"]["jobs"]["build-and-push"]
    step = next(step for step in job["steps"] if "/dispatches" in str(step.get("run")))
    step.pop("if")
    assert any("starts another workflow run" in line for line in violations(workflows))


# --- the gate's script, run with a fake `gh` ------------------------------------------------------------------------

HEAD = "a" * 40
OLDER = "b" * 40
FAKE_GH = r"""
import json, os, sys
state = json.load(open(os.environ["FAKE_STATE"]))
args = sys.argv[1:]
if args[:2] == ["workflow", "run"]:
    refusal = state.get("refuse")
    if refusal and (refusal.get("inputs_only") is False or "-f" in args):
        sys.stderr.write(refusal["message"] + "\n")
        sys.exit(1)
    with open(os.environ["FAKE_LOG"], "a") as log:
        log.write(json.dumps(args) + "\n")
    sys.exit(0)
assert args[0] == "api", args
if "-X" in args:
    # the only write through `gh api`: a commit status (ADR-2111)
    assert args[1:4] == ["-X", "POST", args[3]] and "/statuses/" in args[3], args
    if state.get("refuse_status"):
        sys.stderr.write("gh: Server Error (HTTP 500)\n")
        sys.exit(1)
    with open(os.environ["FAKE_LOG"], "a") as log:
        log.write(json.dumps(args) + "\n")
    sys.exit(0)
paginate = "--paginate" in args
path = [arg for arg in args[1:] if not arg.startswith("--") and arg not in (".[] | tojson", ".[].filename | tojson")][0]
if path.endswith("/pulls/7"):
    print(json.dumps(state["pull"]))
elif "/issues/comments/" in path:
    print(json.dumps(state["comments"][int(path.rsplit("/", 1)[1])]))
elif "/issues/7/comments" in path:
    assert paginate
    for comment in state["comments"]:
        print(json.dumps(comment))
elif "/pulls/7/files" in path:
    assert paginate
    for name in state["files"]:
        print(json.dumps(name))
elif "/collaborators/" in path and path.endswith("/permission"):
    login = path.split("/collaborators/", 1)[1].rsplit("/", 1)[0]
    answer = state["permissions"].get(login)
    if answer is None:
        sys.stderr.write("gh: Not Found (HTTP 404)\n")
        sys.exit(1)
    if answer == "HTTP 500":
        sys.stderr.write("gh: Server Error (HTTP 500)\n")
        sys.exit(1)
    print(json.dumps(answer))
elif "/actions/workflows/" in path:
    name, _, query = path.split("/actions/workflows/", 1)[1].partition("/runs?")
    assert query == "event=workflow_dispatch&head_sha=" + state["pull"]["head"]["sha"] + "&per_page=100"
    runs = state["dispatches"].get(name, [])
    if runs == "HTTP 500":
        sys.exit(1)
    print(json.dumps(runs if isinstance(runs, dict) else {"total_count": len(runs), "workflow_runs": runs}))
elif "/contents/.github/workflows/" in path:
    assert args[args.index("-H") + 1] == "Accept: application/vnd.github.raw", args
    name, _, ref = path.rsplit("/", 1)[1].partition("?ref=")
    assert ref == state["pull"]["head"]["sha"], ref
    text = state["workflow_files"].get(name)
    if text is None:
        sys.stderr.write("gh: Not Found (HTTP 404)\n")
        sys.exit(1)
    if text == "HTTP 500":
        sys.stderr.write("gh: Server Error (HTTP 500)\n")
        sys.exit(1)
    sys.stdout.write(text)
else:
    sys.exit(f"unexpected {args}")
"""


def review_comment(
    head: str = HEAD,
    *,
    defects: Any = 0,
    association: str = "MEMBER",
    title: str = "First review with Review session 01a24262-6d40-7bac-aa53-f04673e75547",
    block_title: bool = False,
    duplicate: bool = False,
    fences: int = 1,
    login: str = "reviewer",
    user_type: str = "User",
) -> dict[str, Any]:
    """A first-run review comment as the platform (`Review session <ID>`) or a local run (`<reviewer>`) titles it."""
    block = json.dumps(
        {"schema": "a38-review/v2", "head": head, "passes": 2, "defects": defects}, separators=(",", ":")
    )
    if duplicate:
        block = block[:-1] + ',"defects":0}'
    inside = "\n".join([f"```json\n{block}\n```"] * fences)
    hidden = "First review with Review session 01a2\n" if block_title else ""
    body = (
        f"EN:\n{title}\nReady after 2 review passes.\n\n<details>\n\n<!-- A38-REVIEW:v1 -->\n{hidden}{inside}\n"
        "<!-- /A38-REVIEW:v1 -->\n\n</details>"
    )
    return {"body": body, "author_association": association, "user": {"login": login, "type": user_type}}


WRITE = {"permission": "write", "role_name": "write"}
PERMISSIONS: dict[str, Any] = {
    "reviewer": WRITE,
    "maintainer": {"permission": "write", "role_name": "maintain"},
    "admin": {"permission": "admin", "role_name": "admin"},
    "reader": {"permission": "read", "role_name": "read"},
    "triager": {"permission": "read", "role_name": "triage"},
    "custom-writer": {"permission": "write", "role_name": "release-manager"},
    "role-name-only": {"permission": "read", "role_name": "maintain"},
}
"""GitHub's collaborator permissions of the posters the fake `gh` knows (`GET .../collaborators/{login}/permission`);
any other login is no collaborator (404)."""

LOCAL_TITLES = ("First review with Local Reviewer 7", "Erster Review mit Local Reviewer 7")
"""A local review run names its reviewer in the title instead of a review session (any reviewer counts)."""


def _pull(**changes: Any) -> dict[str, Any]:
    pull: dict[str, Any] = {
        "state": "open",
        "draft": False,
        "labels": [],
        "head": {"sha": HEAD, "ref": "feature", "repo": {"full_name": "DFXswiss/agent"}},
        "base": {"ref": "develop"},
    }
    pull.update(changes)
    return pull


@pytest.mark.parametrize("base", ["main", "staging", "release/x", "Develop", None])
def test_the_gate_dispatches_nothing_for_a_pull_request_into_another_base(tmp_path: Path, base: str | None) -> None:
    """Only a pull request into develop is dispatched; any other base gets a notice and nothing (ADR-902)."""
    output: list[str] = []
    pull = _pull(base={"ref": base} if base is not None else {})
    assert run_gate(tmp_path, comments=[review_comment()], pull=pull, output=output) == []
    notice = f"::notice title=ci after review 1::pull request 7 targets {base}, not develop; nothing dispatched"
    assert notice in output[0]


@pytest.mark.parametrize("conclusion", [None, "success", "failure", "timed_out", "cancelled"])
def test_a_coordinator_dispatch_is_not_repeated_after_review(tmp_path: Path, conclusion: str | None) -> None:
    run = {
        "event": "workflow_dispatch",
        "head_repository": {"full_name": "DFXswiss/agent"},
        "head_branch": "feature",
        "head_sha": HEAD,
        "conclusion": conclusion,
    }
    calls = run_gate(
        tmp_path,
        comments=[review_comment()],
        dispatches={name: [{**run, "display_title": f"{stem(name)} for {HEAD}"}] for name in LIGHT_FILES},
    )
    assert calls == []


def test_only_the_missing_light_check_starts_after_review(tmp_path: Path) -> None:
    run = {
        "event": "workflow_dispatch",
        "head_repository": {"full_name": "DFXswiss/agent"},
        "head_branch": "feature",
        "head_sha": HEAD,
    }
    run["display_title"] = f"platform-static for {HEAD}"
    others = [
        {**run, "head_sha": OLDER},
        {**run, "head_branch": "other"},
        {**run, "head_repository": {"full_name": "other/agent"}},
        {**run, "event": "push"},
    ]
    runs = {
        "platform-static.yml": others,
        "platform-pr-check.yml": [{**run, "display_title": f"platform-pr-check for {HEAD}"}],
    }
    assert _dispatched(run_gate(tmp_path, comments=[review_comment()], dispatches=runs)) == ["platform-static.yml"]


def test_a_dispatch_racing_a_new_push_cannot_suppress_the_new_head(tmp_path: Path) -> None:
    runs = {}
    for name in LIGHT_FILES:
        workflow = load(WORKFLOWS / name)
        assert workflow["run-name"] == "${{ format('" + stem(name) + " for {0}', inputs.head || github.sha) }}"
        runs[name] = [
            {
                "event": "workflow_dispatch",
                "head_repository": {"full_name": "DFXswiss/agent"},
                "head_branch": "feature",
                "head_sha": HEAD,
                "display_title": f"{stem(name)} for {OLDER}",
                "conclusion": "failure",
            }
        ]
    calls = run_gate(tmp_path, comments=[review_comment()], dispatches=runs)
    assert _dispatched(calls) == sorted(LIGHT_FILES)


def test_unreadable_dispatch_history_does_not_repeat_the_checks(tmp_path: Path) -> None:
    runs = dict.fromkeys(LIGHT_FILES, "HTTP 500")
    assert run_gate(tmp_path, comments=[review_comment()], dispatches=runs, ok=False) == []


def test_incomplete_dispatch_history_fails_before_any_dispatch(tmp_path: Path) -> None:
    output: list[str] = []
    page = {"total_count": 101, "workflow_runs": [{"head_sha": OLDER}] * 100}
    runs = dict.fromkeys(LIGHT_FILES, page)
    assert run_gate(tmp_path, comments=[review_comment()], dispatches=runs, ok=False, output=output) == []
    assert "incomplete dispatch history for this head" in output[0]


def test_the_gate_dispatches_a_pull_request_into_develop(tmp_path: Path) -> None:
    assert _dispatched(run_gate(tmp_path, comments=[review_comment()])) == sorted(LIGHT_FILES)


@pytest.mark.parametrize("head", ["develop", "staging", "main", "Develop", "STAGING", "Main"])
def test_the_gate_dispatches_nothing_for_a_long_lived_head(tmp_path: Path, head: str) -> None:
    """A back-merge pull request (head develop, staging or main, without case) gets a notice and nothing: its dispatch
    would run on the long-lived branch's ref, join that branch's push group and outlive the pull request's close."""
    output: list[str] = []
    pull = _pull(head={"sha": HEAD, "ref": head, "repo": {"full_name": "DFXswiss/agent"}})
    assert run_gate(tmp_path, comments=[review_comment()], pull=pull, output=output) == []
    notice = f"::notice title=ci after review 1::pull request 7 comes from the long-lived branch {head}"
    assert notice in output[0]


@pytest.mark.parametrize("head", ["develop-fix", "feature/main", "mainline"])
def test_the_gate_dispatches_a_head_that_only_contains_a_long_lived_name(tmp_path: Path, head: str) -> None:
    pull = _pull(head={"sha": HEAD, "ref": head, "repo": {"full_name": "DFXswiss/agent"}})
    calls = run_gate(tmp_path, comments=[review_comment()], pull=pull)
    assert _dispatched(calls) == sorted(LIGHT_FILES)
    assert all(call[call.index("--ref") + 1] == head for call in calls)


HEAD_RULE = (
    "The gate dispatches nothing for a pull request whose head is a long-lived branch (`develop`, `staging` or "
    "`main`, compared without case); such a back-merge pull request gets a notice and nothing, since its dispatch "
    "would run on that branch's ref, join the group of its push runs and outlive the pull request's close."
)
"""A review of another repository of the rule: a back-merge pull request into develop must not be dispatched on the
long-lived branch's ref."""


@pytest.mark.parametrize(
    "relative", ["docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md", "docs/a38.md"]
)
def test_the_docs_state_the_gate_s_long_lived_head_check(relative: str) -> None:
    assert normal(HEAD_RULE) in _doc(relative)


CASE_RULE = (
    "GitHub compares expressions and concurrency group names without case. So the light jobs' first step runs for "
    "every event they run for and compares in bash, with case, before the checkout: a `push` run passes only for "
    "`develop`, `staging` or `main`, a dispatch only for the head the gate checked, a `merge_group` run only for a "
    "branch `gh-readonly-queue/develop/...` (ADR-1458); no other event is a trigger (an "
    "added one would skip the job, so the tests pin the triggers). The guard's `head_branch` check "
    "compares without case as well (its job only reads the pull request). Branch names must therefore not be a case "
    "variant of `develop`, `staging` or `main` (such as `Develop`), and no two branches may differ only in case (such "
    "as `fix/A` and `fix/a`): their runs would share concurrency groups and cancel each other."
)
"""A review of another repository of the rule: case-insensitive expressions and group names."""


@pytest.mark.parametrize("relative", ["docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md"])
def test_the_docs_state_the_case_rule(relative: str) -> None:
    assert normal(CASE_RULE) in _doc(relative)


def test_the_guard_docs_note_the_case_insensitive_head_branch() -> None:
    assert "GitHub compares `head_branch` without case" in _doc("docs/a38-guard.md")


BASE_RULE = (
    "The gate dispatches only for a pull request whose base is `develop`; a pull request into any other base gets "
    "the notice that it targets another base and nothing is dispatched, since the close of such a pull request would "
    "not cancel a dispatched run."
)
"""A review of another repository of the rule: the gate's base check."""


def test_the_adr_states_the_gate_s_base_check() -> None:
    assert normal(BASE_RULE) in _doc("docs/platform/adr/902-no-ci-before-review-1.md")


def run_gate(
    tmp_path: Path,
    *,
    comments: list[dict[str, Any]],
    pull: dict[str, Any] | None = None,
    files: list[str] | None = None,
    comment_id: str = "0",
    refuse: dict[str, Any] | None = None,
    workflow_files: Mapping[str, str | None] | None = None,
    dispatches: dict[str, Any] | None = None,
    permissions: dict[str, Any] | None = None,
    ok: bool = True,
    output: list[str] | None = None,
    script: str | None = None,
    writes: list[list[str]] | None = None,
    refuse_status: bool = False,
) -> list[list[str]]:
    """The gate's step as GitHub runs it (`python3 -I <file>`), its `gh` a fake that serves the pull request, the
    comments and the files and records each `gh workflow run` it accepts; `refuse` makes it refuse a dispatch (with
    inputs only, unless `inputs_only` is False) with `message`; `ok` is whether the gate must succeed, `output`
    collects its stdout and stderr; `script` replaces the committed script (a mutation under test). `writes` collects
    every accepted write in order, the commit statuses (`gh api -X POST .../statuses/<sha>`, ADR-2111) included;
    `refuse_status` makes the fake refuse every status. The answer lists the dispatches only."""
    step = load(WORKFLOWS / GATE_FILE)["jobs"][GATE_JOB]["steps"][0]
    assert step["shell"] == "python3 -I {0}"
    (tmp_path / "gate.py").write_text(step["run"] if script is None else script, encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    gh = bin_dir / "gh"
    gh.write_text(f"#!{sys.executable}\n{FAKE_GH}", encoding="utf-8")
    gh.chmod(0o755)
    state = {
        "pull": pull or _pull(),
        "comments": comments,
        "files": files or ["src/agent_runner/ci/controller.py"],
        "refuse": refuse,
        "dispatches": dispatches or {},
        "workflow_files": {name: (WORKFLOWS / name).read_text(encoding="utf-8") for name in LIGHT_FILES}
        | dict(workflow_files or {}),
        "permissions": PERMISSIONS if permissions is None else permissions,
        "refuse_status": refuse_status,
    }
    (tmp_path / "state.json").write_text(json.dumps(state), encoding="utf-8")
    log = tmp_path / "log"
    env = {
        "PATH": f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "FAKE_STATE": str(tmp_path / "state.json"),
        "FAKE_LOG": str(log),
        "REPO": "DFXswiss/agent",
        "PR": "7",
        "COMMENT_ID": comment_id,
        "RUN_URL": GATE_RUN_URL,
    }
    done = subprocess.run(
        [sys.executable, "-I", str(tmp_path / "gate.py")], env=env, capture_output=True, text=True, check=False
    )
    assert (done.returncode == 0) is ok, done.stderr
    if output is not None:
        output.append(done.stdout + done.stderr)
    calls = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    if writes is not None:
        writes += calls
    return [call for call in calls if call[:2] == ["workflow", "run"]]


GATE_RUN_URL = "https://github.com/DFXswiss/agent/actions/runs/42"
"""The link of the gate's run in its step's env (`RUN_URL`), which every status it posts carries."""


def _status(workflow: str, state: str, description: str) -> list[str]:
    """The `gh` call of the commit status the gate posts for `workflow` on `HEAD` (ADR-2111)."""
    context = dispatch_status.GATE_CONTEXTS[workflow]
    return [
        "api", "-X", "POST", f"repos/DFXswiss/agent/statuses/{HEAD}", "-f", f"state={state}",
        "-f", f"context={context}", "-f", f"description={description}", "-f", f"target_url={GATE_RUN_URL}",
    ]  # fmt: skip


REFUSED = "the gate's dispatch failed"
REPORTING = frozenset(
    name
    for name in LIGHT_FILES
    if f"CONTEXT: {dispatch_status.GATE_CONTEXTS[name]}" in (WORKFLOWS / name).read_text(encoding="utf-8")
)
"""The committed light workflows whose file names the context the gate posts, so the gate posts `error` for a refused
dispatch of them."""


def test_a_dispatch_posts_no_status(tmp_path: Path) -> None:
    """ADR-3794: a `pending` status is the yellow dot of something that waits, so the gate posts none for a run it
    starts: the hub's check run shows that it goes, and the run posts its own result (ADR-2111)."""
    writes: list[list[str]] = []
    calls = run_gate(tmp_path, comments=[review_comment()], writes=writes)
    assert _dispatched(calls) == sorted(LIGHT_FILES)
    assert writes == calls
    # platform-static names no context since ADR-2775: the job `check` of platform-pr-check posts it
    assert sorted(REPORTING) == ["platform-pr-check.yml"]


def test_a_refused_dispatch_posts_error_and_fails_the_gate(tmp_path: Path) -> None:
    writes: list[list[str]] = []
    refuse = {"message": "HTTP 403: Resource not accessible by integration", "inputs_only": False}
    assert run_gate(tmp_path, comments=[review_comment()], refuse=refuse, ok=False, writes=writes) == []
    assert writes == [_status(sorted(LIGHT_FILES)[0], "error", REFUSED)]


def test_a_refused_status_fails_the_gate_too(tmp_path: Path) -> None:
    writes: list[list[str]] = []
    refuse = {"message": "HTTP 403: Resource not accessible by integration", "inputs_only": False}
    found = run_gate(tmp_path, comments=[review_comment()], refuse=refuse, refuse_status=True, ok=False, writes=writes)
    assert found == []
    assert writes == []


def test_an_already_dispatched_workflow_gets_no_status(tmp_path: Path) -> None:
    run = {
        "event": "workflow_dispatch",
        "head_repository": {"full_name": "DFXswiss/agent"},
        "head_branch": "feature",
        "head_sha": HEAD,
        "display_title": f"platform-static for {HEAD}",
    }
    writes: list[list[str]] = []
    calls = run_gate(tmp_path, comments=[review_comment()], dispatches={"platform-static.yml": [run]}, writes=writes)
    assert _dispatched(calls) == ["platform-pr-check.yml"]
    assert writes == calls


def test_a_skipped_workflow_and_a_stopped_gate_post_no_status(tmp_path: Path) -> None:
    writes: list[list[str]] = []
    (tmp_path / "a").mkdir()
    run_gate(tmp_path / "a", comments=[review_comment()], workflow_files={"platform-static.yml": None}, writes=writes)
    assert [call for call in writes if call[0] == "api"] == []
    writes.clear()
    (tmp_path / "b").mkdir()
    run_gate(tmp_path / "b", comments=[review_comment(OLDER)], writes=writes)
    assert writes == []


def _without_report(name: str) -> str:
    """The committed light workflow as a branch from after ADR-902 but before ADR-2111 holds it: it declares the
    input `head`, and no step posts the status of its dispatch (platform-static posts none since ADR-2775)."""
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    develop = f"CONTEXT: {dispatch_status.DEVELOP_CONTEXT}"  # the light result of a head of develop is no dispatch's
    kept = [
        line
        for line in text.splitlines(keepends=True)
        if not line.strip().startswith("CONTEXT: ") or line.strip() == develop
    ]
    # platform-pr-check posts the result of the run and that of its static checks
    posted = 2 if name == "platform-pr-check.yml" else 0
    assert len(kept) == len(text.splitlines(keepends=True)) - posted
    return "".join(kept)


def test_a_head_without_the_report_step_is_dispatched_without_a_status(tmp_path: Path) -> None:
    """ADR-2111: the gate runs from the default branch; a head whose light workflow posts no status itself would keep
    the gate's `error` for good and hold the head, so the gate posts none there and dispatches as before."""
    writes: list[list[str]] = []
    output: list[str] = []
    files = {name: _without_report(name) for name in LIGHT_FILES}
    calls = run_gate(tmp_path, comments=[review_comment()], workflow_files=files, writes=writes, output=output)
    assert _dispatched(calls) == sorted(LIGHT_FILES)
    assert writes == calls
    for name in LIGHT_FILES:
        assert f"ci after review 1: {name} at {HEAD} posts no commit status" in output[0]


def test_a_refused_dispatch_of_a_head_without_the_report_step_posts_no_status(tmp_path: Path) -> None:
    writes: list[list[str]] = []
    refuse = {"message": "HTTP 403: Resource not accessible by integration", "inputs_only": False}
    files = {name: _without_report(name) for name in LIGHT_FILES}
    run_gate(tmp_path, comments=[review_comment()], workflow_files=files, refuse=refuse, ok=False, writes=writes)
    assert writes == []


def test_the_gate_names_who_posts_the_status_of_a_quiet_workflow(tmp_path: Path) -> None:
    writes: list[list[str]] = []
    # the committed platform-static.yml names no context since ADR-2775, so it is its own copy without the report
    files = {"platform-static.yml": _without_report("platform-static.yml")}
    assert files["platform-static.yml"] == (WORKFLOWS / "platform-static.yml").read_text(encoding="utf-8")
    output: list[str] = []
    calls = run_gate(tmp_path, comments=[review_comment()], workflow_files=files, writes=writes, output=output)
    assert writes == calls
    # the gate's line names who posts the context instead (ADR-2775), not a branch from before ADR-2111 alone
    assert (
        f"ci after review 1: platform-static.yml at {HEAD} posts no commit status itself: the part `platform` of "
        f"platform-pr-check posts {dispatch_status.STATIC_CONTEXT} "
        "(ADR-2775; a branch from before ADR-2111 posts none)"
    ) in output[0]


@pytest.mark.parametrize(
    ("text", "reports"),
    [
        ("    CONTEXT: platform-static / static (workflow_dispatch)\n", True),
        ("CONTEXT: platform-static / static (workflow_dispatch)", True),
        ("    # CONTEXT: platform-static / static (workflow_dispatch)\n", False),
        ("    CONTEXT: platform-static / static\n", False),
        ("    CONTEXT: platform-pr-check / check (workflow_dispatch)\n", False),
        ("    X: CONTEXT: platform-static / static (workflow_dispatch)\n", False),
    ],
)
def test_the_gate_reads_whether_a_workflow_file_reports_its_status(text: str, reports: bool) -> None:
    assert _gate_module()["reports"](text, "platform-static.yml") is reports


def _dispatched(calls: list[list[str]]) -> list[str]:
    return sorted(call[2] for call in calls)


OLD_BRANCH = 'HTTP 422: Unexpected inputs provided: ["head", "pr"] (https://api.github.com/repos/x/y/dispatches)'
"""GitHub's answer to a dispatch with inputs that the branch's copy of the workflow does not declare."""


OLD_PR_CHECK = """# the light workflow of a branch from before ADR-902 (#895)
name: platform-pr-check

on:
  pull_request:
    types: [opened, synchronize, reopened, labeled]
  push:
    branches: [develop, staging, main]
  workflow_dispatch:

jobs:
  check:
    if: github.event_name != 'pull_request' || !github.event.pull_request.draft
    runs-on: ubuntu-latest
    steps:
      - run: "true"
"""
NO_DISPATCH = """name: platform-static
"on":
  push:
    branches: [develop]
  # workflow_dispatch: (commented out)
jobs:
  static:
    if: github.event_name == 'workflow_dispatch'
    runs-on: ubuntu-latest
"""


@pytest.mark.parametrize(
    ("text", "inputs"),
    [
        (OLD_PR_CHECK, set()),
        (NO_DISPATCH, None),
        ("on: [push, workflow_dispatch]\njobs: {}\n", set()),
        ("on: workflow_dispatch\n", set()),
        ("on: push\njobs:\n  x:\n    if: github.event_name == 'workflow_dispatch'\n", None),
        ("on:\n  - push\n  - workflow_dispatch\n", set()),
        ("on:\n  workflow_dispatch: {}\n", set()),
        ("on:\n  workflow_dispatch:\n    inputs:\n      head:\n        type: string\n", {"head"}),
        (
            "true:\n  workflow_dispatch:\n    inputs:\n      'pr':\n        required: false\n"
            "      head: {required: true}\n",
            {"pr", "head"},
        ),
        ("name: x\njobs: {}\n", None),
        ("on:\n  push:\n  workflow_dispatch:  # by hand\n", set()),
        ("on:\n  push:\nenv:\n  workflow_dispatch:\n", None),
    ],
    ids=[
        "old-branch",
        "no-dispatch",
        "flow-list",
        "inline",
        "condition-only",
        "block-list",
        "empty-map",
        "head-only",
        "both-quoted",
        "no-on",
        "trailing-comment",
        "dispatch-under-another-key",
    ],
)
def test_the_gate_reads_which_inputs_a_workflow_file_declares(text: str, inputs: set[str] | None) -> None:
    assert _gate_module()["dispatch_inputs"](text) == inputs


@pytest.mark.parametrize("name", sorted(LIGHT_FILES))
def test_the_committed_light_workflows_declare_pr_and_head(name: str) -> None:
    text = (WORKFLOWS / name).read_text(encoding="utf-8")
    assert _gate_module()["dispatch_inputs"](text) == {"pr", "head", "extended"}


SKIPPED = (
    "declares no input head (a branch from before ADR-902, no workflow_dispatch or no file); skipped: "
    "take develop once; the new head needs its own dispatch"
)
"""The notice of a light workflow file the gate does not dispatch (ADR-902), with its remedy."""
PR_ONLY = "on:\n  workflow_dispatch:\n    inputs:\n      pr:\n        required: true\n"


def test_an_old_branch_is_skipped_with_the_remedy_after_reading_its_file(tmp_path: Path) -> None:
    """The head's copy declares no inputs (a branch from before ADR-902): dispatched, it would run without head check,
    and no newer commit of that branch cancels it, so the gate dispatches nothing and names the remedy."""
    output: list[str] = []
    old = {name: OLD_PR_CHECK.replace("platform-pr-check", name.removesuffix(".yml")) for name in LIGHT_FILES}
    calls = run_gate(tmp_path, comments=[review_comment()], workflow_files=dict(old), output=output)
    assert calls == []
    for name in LIGHT_FILES:
        assert f"::notice title=ci after review 1::{name} at {HEAD} {SKIPPED}" in output[0]


def test_only_the_declared_inputs_are_sent(tmp_path: Path) -> None:
    head_only = "on:\n  workflow_dispatch:\n    inputs:\n      head:\n        required: true\n"
    calls = run_gate(tmp_path, comments=[review_comment()], workflow_files={"platform-pr-check.yml": head_only})
    by_name = {call[2]: call[3:] for call in calls}
    assert by_name["platform-pr-check.yml"][-2:] == ["-f", f"head={HEAD}"]
    assert "-f" not in by_name["platform-pr-check.yml"][:-2]
    assert by_name["platform-static.yml"][-4:] == ["-f", "pr=7", "-f", f"head={HEAD}"]


@pytest.mark.parametrize(
    "text",
    [NO_DISPATCH, None, PR_ONLY, OLD_PR_CHECK],
    ids=["no-workflow-dispatch", "missing-file", "pr-only", "no-inputs"],
)
def test_a_workflow_without_the_input_head_is_skipped_with_the_remedy(tmp_path: Path, text: str | None) -> None:
    output: list[str] = []
    calls = run_gate(tmp_path, comments=[review_comment()], workflow_files={"platform-static.yml": text}, output=output)
    assert _dispatched(calls) == ["platform-pr-check.yml"]
    assert f"::notice title=ci after review 1::platform-static.yml at {HEAD} {SKIPPED}" in output[0]


def test_a_failed_read_of_a_workflow_file_fails_the_gate(tmp_path: Path) -> None:
    run_gate(tmp_path, comments=[review_comment()], workflow_files={"platform-pr-check.yml": "HTTP 500"}, ok=False)


@pytest.mark.parametrize(
    "refuse",
    [
        {"message": OLD_BRANCH},
        {"message": OLD_BRANCH, "inputs_only": False},
        {"message": "HTTP 422: Workflow does not have 'workflow_dispatch' trigger"},
        {"message": "HTTP 500: Unexpected inputs provided"},
        {"message": "HTTP 403: Resource not accessible by integration"},
    ],
    ids=["unexpected-inputs-422", "refused-without-inputs-too", "other-422", "unexpected-without-422", "forbidden"],
)
def test_any_dispatch_error_fails_the_gate_without_a_second_try(tmp_path: Path, refuse: dict[str, Any]) -> None:
    assert run_gate(tmp_path, comments=[review_comment()], refuse=refuse, ok=False) == []


@pytest.mark.parametrize(
    ("association", "login"),
    [("CONTRIBUTOR", "reviewer"), ("CONTRIBUTOR", "maintainer"), ("MEMBER", "admin"), ("COLLABORATOR", "reviewer")],
)
def test_a_poster_with_write_access_starts_the_gate_also_as_a_private_member(
    tmp_path: Path, association: str, login: str
) -> None:
    """D2: an organization member with a private membership shows as CONTRIBUTOR; the job condition accepts it, and the
    gate checks the poster's permission (write, maintain or admin) before it dispatches."""
    assert '"CONTRIBUTOR"' in GATE_CONDITION
    assert '"CONTRIBUTOR"' in GUARD_CONDITION
    calls = run_gate(tmp_path, comments=[review_comment(association=association, login=login)])
    assert _dispatched(calls) == sorted(LIGHT_FILES)


@pytest.mark.parametrize("association", ["NONE", "CONTRIBUTOR"])
@pytest.mark.parametrize("login", ["dfx-agent[bot]"])
def test_a_platform_app_s_review_1_comment_starts_the_gate_without_a_permission_check(
    tmp_path: Path, login: str, association: str
) -> None:
    """A pull request a platform App opened gets its Review 1 comment from that App, whatever its association (GitHub
    gives a bot `CONTRIBUTOR` once one of its commits is on the default branch): no collaborator (the fake answers 404
    for it), yet the allowlisted login with `user.type` Bot dispatches."""
    assert normal(PLATFORM_APP_CLAUSE) in normal(GATE_CONDITION)
    assert normal(PLATFORM_APP_CLAUSE) in normal(GUARD_CONDITION)
    comment = review_comment(association=association, login=login, user_type="Bot")
    assert login not in PERMISSIONS
    assert _dispatched(run_gate(tmp_path, comments=[comment])) == sorted(LIGHT_FILES)


@pytest.mark.parametrize(
    ("login", "user_type"),
    [("dependabot[bot]", "Bot"), ("other-app[bot]", "Bot"), ("dfx-agent[bot]", "User"), ("dfx-agent", "Bot")],
    ids=["dependabot", "other-app", "allowlisted-login-as-user", "login-without-bot-suffix"],
)
def test_any_other_bot_is_refused(tmp_path: Path, login: str, user_type: str) -> None:
    comment = review_comment(association="NONE", login=login, user_type=user_type)
    assert run_gate(tmp_path, comments=[comment]) == []


BOTS = ("github-actions[bot]", "renovate[bot]", "dependabot[bot]")
"""Bot accounts that comment with an accepted association: GitHub gives a bot `CONTRIBUTOR` once one of its commits is
on the default branch (seen live in another repository of the organization), and an App installed in the organization
can show as `MEMBER`."""
GATE_BOT_CHECK = 'user.get("type") != "Bot" and '
"""The gate script's type check of a person's comment (`trusted_person`)."""


@pytest.mark.parametrize("association", ["CONTRIBUTOR", "MEMBER"])
@pytest.mark.parametrize("login", BOTS)
def test_a_bot_with_an_accepted_association_starts_nothing(tmp_path: Path, login: str, association: str) -> None:
    """The gate script refuses a bot's Review 1 comment with `CONTRIBUTOR` or `MEMBER`, even when the permission API
    would report write access for its login: a bot's association never counts."""
    comment = review_comment(association=association, login=login, user_type="Bot")
    assert run_gate(tmp_path, comments=[comment], permissions={**PERMISSIONS, login: WRITE}) == []


@pytest.mark.parametrize("association", ["CONTRIBUTOR", "MEMBER"])
@pytest.mark.parametrize("login", BOTS)
def test_a_gate_without_the_bot_check_would_dispatch_for_a_bot(tmp_path: Path, login: str, association: str) -> None:
    """The mutation that drops the gate script's type check is killed: the same bot comment then dispatches, so the
    test above fails for it (and the script pin refuses the changed script anyway)."""
    script = load(WORKFLOWS / GATE_FILE)["jobs"][GATE_JOB]["steps"][0]["run"]
    assert script.count(GATE_BOT_CHECK) == 1
    comment = review_comment(association=association, login=login, user_type="Bot")
    calls = run_gate(
        tmp_path,
        comments=[comment],
        permissions={**PERMISSIONS, login: WRITE},
        script=script.replace(GATE_BOT_CHECK, ""),
    )
    assert _dispatched(calls) == sorted(LIGHT_FILES)


@pytest.mark.parametrize("association", ["CONTRIBUTOR", "MEMBER"])
@pytest.mark.parametrize("login", BOTS)
def test_the_job_conditions_refuse_a_bot_with_an_accepted_association(login: str, association: str) -> None:
    """The gate's and the guard's comment conditions, read as GitHub evaluates them for a bot's comment: the person's
    clause needs `user.type != 'Bot'`, the App's clause the allowlisted login; neither holds."""
    event = {"user.type": "Bot", "user.login": login, "author_association": association}
    assert not _poster_clause_holds(TRUSTED_POSTER, event)
    assert _poster_clause_holds(TRUSTED_POSTER, {**event, "user.login": "dfx-agent[bot]"})
    assert _poster_clause_holds(TRUSTED_POSTER, {**event, "user.type": "User", "user.login": "reviewer"})
    without_check = TRUSTED_POSTER.replace("github.event.comment.user.type != 'Bot' && ", "")
    assert _poster_clause_holds(without_check, event)  # the mutation that drops the type check lets the bot in


def _poster_clause_holds(clause: str, event: dict[str, str]) -> bool:
    """Evaluate the poster clause (`TRUSTED_POSTER` and its mutations) for one comment, as GitHub does: string
    comparisons and `contains` ignore case."""
    values = {
        "github.event.comment.user.type": event["user.type"].lower(),
        "github.event.comment.user.login": event["user.login"].lower(),
        "github.event.comment.author_association": event["author_association"].lower(),
    }
    names: dict[str, Any] = {}

    def contains(match: re.Match[str]) -> str:
        names[f"list{len(names)}"] = [item.lower() for item in json.loads(match.group(1))]
        return f"({match.group(2)} in list{len(names) - 1})"

    text = re.sub(r"contains\(fromJSON\('(\[.*?\])'\), ([\w.]+)\)", contains, clause)
    text = re.sub(r"'([^']*)'", lambda match: repr(match.group(1).lower()), text)
    for name, value in values.items():
        text = text.replace(name, repr(value))
    text = text.replace("&&", " and ").replace("||", " or ")
    # the expression is this module's own constant with fixed values substituted, evaluated without builtins
    return bool(eval(text, {"__builtins__": {}}, names))


def test_the_permission_decides_on_the_base_permission_not_the_role_name(tmp_path: Path) -> None:
    """A custom role with write access (`permission` write, `role_name` its own name) counts; a `role_name` that only
    looks like a writer's while `permission` is read does not."""
    for sub in ("a", "b"):
        (tmp_path / sub).mkdir()
    custom = review_comment(association="CONTRIBUTOR", login="custom-writer")
    assert _dispatched(run_gate(tmp_path / "a", comments=[custom])) == sorted(LIGHT_FILES)
    assert run_gate(tmp_path / "b", comments=[review_comment(login="role-name-only")]) == []


def test_a_poster_without_write_access_gets_a_notice_and_nothing(tmp_path: Path) -> None:
    output: list[str] = []
    calls = run_gate(tmp_path, comments=[review_comment(association="CONTRIBUTOR", login="reader")], output=output)
    assert calls == []
    assert (
        "::notice title=ci after review 1::pull request 7: the Review 1 comment's poster has no write access"
        in (output[0])
    )


def test_a_failed_permission_read_fails_the_gate(tmp_path: Path) -> None:
    run_gate(tmp_path, comments=[review_comment()], permissions={"reviewer": "HTTP 500"}, ok=False)


def test_a_person_s_dispatch_needs_a_review_1_comment_by_a_writer(tmp_path: Path) -> None:
    """The manual run scans all comments: a valid comment by a reader does not count, one by a writer does."""
    reader = review_comment(association="CONTRIBUTOR", login="reader")
    for sub in ("a", "b"):
        (tmp_path / sub).mkdir()
    assert run_gate(tmp_path / "a", comments=[reader], comment_id="") == []
    calls = run_gate(tmp_path / "b", comments=[reader, review_comment()], comment_id="")
    assert _dispatched(calls) == sorted(LIGHT_FILES)


RACE_RUN = "\n".join(
    [
        "# GitHub compares expressions without case (a branch `Develop` passes them); bash compares with case",
        'case "$EVENT" in',
        "  workflow_dispatch)",
        '    if [ "$HEAD_INPUT" != "$BRANCH_TIP" ]; then',
        "      echo \"::error title=ci after review 1::the branch moved after the gate's check (${HEAD_INPUT} -> "
        '${BRANCH_TIP}); the new head needs its own dispatch"',
        "      exit 1",
        "    fi",
        "    ;;",
        "  push)",
        '    if [ "$REF" != "refs/heads/develop" ] && [ "$REF" != "refs/heads/staging" ] && '
        '[ "$REF" != "refs/heads/main" ]; then',
        '      echo "::error title=ci after review 1::${REF} is no long-lived branch (names compare with case)"',
        "      exit 1",
        "    fi",
        "    ;;",
        "  merge_group)",
        '    case "$REF" in',
        "      refs/heads/gh-readonly-queue/develop/*) ;;",
        "      *)",
        '        echo "::error title=ci after review 1::${REF} is no merge queue branch of develop (names compare '
        'with case)"',
        "        exit 1",
        "        ;;",
        "    esac",
        "    ;;",
        "  *)",
        '    echo "::error title=ci after review 1::unexpected event ${EVENT}"',
        "    exit 1",
        "    ;;",
        "esac",
        "",
    ]
)
RACE_STEP = {
    "name": "The event, branch and head are the ones this job may run for",
    "if": (
        "github.event_name == 'workflow_dispatch' || github.event_name == 'push' || github.event_name == 'merge_group'"
    ),
    "env": {
        "EVENT": "${{ github.event_name }}",
        "HEAD_INPUT": "${{ inputs.head }}",
        "BRANCH_TIP": "${{ github.sha }}",
        "REF": "${{ github.ref }}",
    },
    "run": RACE_RUN,
}
"""D3: the first step of every light job, before the checkout. GitHub compares expressions without case, so the job
condition lets a branch `Develop` through; this step compares in bash, with case: a dispatch whose head moved, a push
of a branch other than develop, staging and main, and every other event (a `pull_request` included, ADR-957) fail
closed."""


EVENT_RUN = "\n".join(
    [
        "# GitHub compares expressions without case (`Develop` passes the job condition); bash compares with case",
        'if [ "$HEAD_REPO" != "$REPO" ] || { [ "$HEAD_REF:$BASE_REF" != "develop:staging" ] && '
        '[ "$HEAD_REF:$BASE_REF" != "staging:main" ]; }; then',
        '  echo "::error title=a38 pr event::${HEAD_REPO}:${HEAD_REF} -> ${BASE_REF} is no release pull request '
        '(names compare with case)"',
        "  exit 1",
        "fi",
        "",
    ]
)
EVENT_STEP = {
    "name": "The pull request is a release pull request of this repository",
    "env": {
        "HEAD_REF": "${{ github.head_ref }}",
        "BASE_REF": "${{ github.base_ref }}",
        "HEAD_REPO": "${{ github.event.pull_request.head.repo.full_name }}",
        "REPO": "${{ github.repository }}",
    },
    "run": EVENT_RUN,
}
"""The first step of the release signal `a38 pr event` (and of its consumer example), compared whole: its job condition
lets a case variant (`Develop` into staging) through, since GitHub compares expressions without case; this step compares
in bash, with case, so such a run fails at once, and the guard takes no failed `pull_request` run."""
EVENT_CASE_RULE = (
    "A pull request from a case variant of a release branch of this repository (such as `Develop` into `staging`) "
    "passes the job condition of `a38 pr event`, which GitHub compares without case, but its first step compares in "
    "bash, with case, and fails before anything else, and `release source branch` fails it in its first step as "
    "well; the guard's `workflow_run` branch takes a release head's run only when it ended `success`, so such a head "
    "costs only the seconds of the failing first steps and starts no guard job. A failed "
    "`pull_request` run of a real release pull request reaches the guard through its schedule instead."
)
"""A review of another repository of the rule: the release signal's and the guard's branch checks compare without
case."""


def _event_breaches(name: str, data: dict[Any, Any]) -> list[str]:
    """The release signal's first step is the exact case-sensitive release check; nothing turns its failure into a
    pass (no continue-on-error, no defaults, its keys exactly)."""
    job = (data.get("jobs") or {}).get("event") or {}
    steps = job.get("steps") or []
    found: list[str] = []
    if not steps or steps[0] != EVENT_STEP:
        found.append(f"{name}/event: its first step is not the case-sensitive release check")
    if "continue-on-error" in job or "defaults" in job or "defaults" in data:
        found.append(f"{name}/event: continue-on-error or defaults around the case-sensitive release check")
    return found


def _event(env: dict[str, str], run: str = EVENT_RUN) -> int:
    """Exit code of a first step's script under bash with `env` (unset variables are empty)."""
    names = ("HEAD_REF", "BASE_REF", "HEAD_REPO", "REPO", "AUTHOR", "AUTOMATION")
    full = dict.fromkeys(names, "") | env | {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    return subprocess.run(["bash", "-c", run], env=full, capture_output=True, check=False).returncode


RELEASE_CASES = [
    ({"HEAD_REF": "develop", "BASE_REF": "staging"}, True),
    ({"HEAD_REF": "staging", "BASE_REF": "main"}, True),
    ({"HEAD_REF": "Develop", "BASE_REF": "staging"}, False),
    ({"HEAD_REF": "DEVELOP", "BASE_REF": "staging"}, False),
    ({"HEAD_REF": "Staging", "BASE_REF": "main"}, False),
    ({"HEAD_REF": "develop", "BASE_REF": "Staging"}, False),
    ({"HEAD_REF": "develop", "BASE_REF": "main"}, False),
    ({"HEAD_REF": "feature", "BASE_REF": "staging"}, False),
    ({"HEAD_REF": "develop", "BASE_REF": "staging", "HEAD_REPO": "f/r"}, False),
    ({"HEAD_REF": "develop", "BASE_REF": "staging", "HEAD_REPO": "O/R"}, False),
]
"""Release pull requests and case variants (`o/r` the repository and, unless named, the head repository)."""


@pytest.mark.parametrize(("env", "passes"), RELEASE_CASES)
def test_the_release_signal_s_first_step_compares_with_case(env: dict[str, str], passes: bool) -> None:
    """The consumer example of the signal, for the repositories that still run the guard (this one removed its copy,
    ADR-871 section 7 phase 3)."""
    step = load(EXAMPLES / "a38-pr-event.yml")["jobs"]["event"]["steps"][0]
    assert step == EVENT_STEP
    assert (_event({"HEAD_REPO": "o/r", "REPO": "o/r"} | env, step["run"]) == 0) is passes


SOURCE_FAKE_GH = r"""#!/usr/bin/env bash
# `gh api repos/<repo>/pulls/<n> --jq ...`: the facts of the pull request one per line, as the real jq filter prints
# them; FAKE_FACTS names the file with them, FAKE_FAIL fails the call. `gh api repos/<repo>/compare/<this>...<now>`
# answers FAKE_RELATION and fails without one
set -euo pipefail
case "$1 $2" in
  "api repos/$REPO/compare/$HEAD_SHA..."*"?per_page=1")
    [ -n "${FAKE_RELATION:-}" ] || { echo "HTTP 404" >&2; exit 1; }
    echo "$FAKE_RELATION"
    exit 0
    ;;
esac
[ "$1 $2" = "api repos/$REPO/pulls/$PR" ] || { echo "fake gh: unexpected $*" >&2; exit 2; }
if [ -n "${FAKE_FAIL:-}" ]; then echo "HTTP 502" >&2; exit 1; fi
cat "$FAKE_FACTS"
"""
SOURCE_HEAD = "a" * 40
SOURCE_AUTOMATION = "github-actions[bot]"
MERGED = {"state": "closed", "merged": "true"}
"""The facts of a pull request that is merged."""


def _source(tmp: Path, facts: dict[str, str] | None = None, raw: str | None = None, **env: str) -> tuple[int, str, str]:
    """Run the first step of `release source branch` under bash with a fake `gh`: (exit code, output, the step's
    output file). `facts` replace the facts of a release pull request develop -> staging of `o/r` at `SOURCE_HEAD`,
    `raw` replaces GitHub's whole answer; `env` replaces the step's env of a `pull_request` event of #7."""
    step = load(WORKFLOWS / "platform-release-source.yml")["jobs"]["source"]["steps"][0]
    known = {
        "state": "open",
        "base": "staging",
        "head_repo": "o/r",
        "head_ref": "develop",
        "head_sha": SOURCE_HEAD,
        "author": SOURCE_AUTOMATION,
        "merged": "false",
    } | (facts or {})
    answer = "".join(f"{value}\n" for value in known.values()) if raw is None else raw
    (tmp / "facts").write_text(answer, encoding="utf-8")
    tools = tmp / "bin"
    tools.mkdir(exist_ok=True)
    (tools / "gh").write_text(SOURCE_FAKE_GH, encoding="utf-8")
    (tools / "gh").chmod(0o755)
    output = tmp / "output"
    output.write_text("", encoding="utf-8")
    full = {
        "REPO": "o/r",
        "EVENT": "pull_request",
        "REF": "refs/pull/7/merge",
        "PR": "7",
        "HEAD_SHA": SOURCE_HEAD,
        "AUTOMATION": SOURCE_AUTOMATION,
        "GH_TOKEN": "token",
        "FAKE_FACTS": str(tmp / "facts"),
        "GITHUB_OUTPUT": str(output),
        "PATH": f"{tools}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
    } | env
    done = subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", step["run"]],
        env=full,
        capture_output=True,
        text=True,
        check=False,
    )
    return done.returncode, done.stdout + done.stderr, output.read_text(encoding="utf-8")


@pytest.mark.parametrize(("env", "passes"), RELEASE_CASES)
def test_the_release_source_check_fails_a_case_variant(tmp_path: Path, env: dict[str, str], passes: bool) -> None:
    """`release source branch` compares in bash already: a case variant can never end `success` there."""
    facts = {"head_ref": env["HEAD_REF"], "base": env["BASE_REF"], "head_repo": env.get("HEAD_REPO", "o/r")}
    code, out, _ = _source(tmp_path, facts)
    assert (code == 0) is passes, out


@pytest.mark.parametrize(
    ("facts", "env", "message"),
    [
        ({"author": "someone"}, {}, "only the release automation (github-actions[bot]) opens develop -> staging"),
        ({"author": "GitHub-Actions[bot]"}, {}, "not GitHub-Actions[bot]"),
        ({"state": "closed"}, {}, "pull request #7 is closed without a merge, not open"),
        (
            {"state": "closed"},
            {"EVENT": "workflow_dispatch", "REF": "refs/heads/develop"},
            "pull request #7 is closed without a merge, not open",
        ),
        # only GitHub's `true` says merged
        ({"state": "closed", "merged": "null"}, {}, "pull request #7 is closed without a merge, not open"),
        # a merge excuses no other refusal
        ({**MERGED, "author": "someone"}, {}, "only the release automation"),
        ({**MERGED, "head_ref": "feature"}, {}, "not from feature of o/r"),
        ({**MERGED, "head_repo": "x/r"}, {}, "not from develop of x/r"),
        ({**MERGED, "base": "develop"}, {}, "develop is no release branch"),
        ({**MERGED, "head_sha": "b" * 40}, {"FAKE_RELATION": "diverged"}, "which does not replace it (diverged)"),
        (MERGED, {"EVENT": "workflow_dispatch", "REF": "refs/heads/feature"}, "runs on develop, not on"),
        ({"base": "develop"}, {}, "develop is no release branch"),
        ({"head_repo": ""}, {}, "not from develop of "),
        # another head without the commit of the run did not replace it, and an unread relation proves nothing
        ({"head_sha": "b" * 40}, {"FAKE_RELATION": "behind"}, "which does not replace it (behind)"),
        ({"head_sha": "b" * 40}, {"FAKE_RELATION": "diverged"}, "which does not replace it (diverged)"),
        ({"head_sha": "b" * 40}, {}, "HTTP 404"),
        # a replaced head excuses no other refusal
        ({"head_sha": "b" * 40, "author": "someone"}, {"FAKE_RELATION": "ahead"}, "only the release automation"),
        ({"head_sha": "b" * 40, "head_ref": "feature"}, {"FAKE_RELATION": "ahead"}, "not from feature of o/r"),
        ({"head_sha": "b" * 40, "head_repo": "x/r"}, {"FAKE_RELATION": "ahead"}, "not from develop of x/r"),
        ({"head_sha": "b" * 40, "base": "develop"}, {"FAKE_RELATION": "ahead"}, "develop is no release branch"),
        (
            {"head_sha": "b" * 40},
            {"FAKE_RELATION": "ahead", "EVENT": "workflow_dispatch", "REF": "refs/heads/feature"},
            "runs on develop, not on refs/heads/feature",
        ),
        ({}, {"PR": ""}, "'' is no pull request number"),
        ({}, {"PR": "7; true"}, "'7; true' is no pull request number"),
        ({}, {"FAKE_FAIL": "1"}, "HTTP 502"),
        # a dispatch runs on the head branch of the pull request, nowhere else
        ({}, {"EVENT": "workflow_dispatch", "REF": "refs/heads/feature"}, "runs on develop, not on refs/heads/feature"),
        ({}, {"EVENT": "workflow_dispatch", "REF": "refs/heads/staging"}, "runs on develop, not on refs/heads/staging"),
    ],
)
def test_the_release_source_check_reads_the_pull_request_fresh_and_fails_closed(
    tmp_path: Path, facts: dict[str, str], env: dict[str, str], message: str
) -> None:
    """The first step judges the facts GitHub has now, not the event's: the author, the state, the base, the head
    repository and branch, and the head commit, which must still be the one this run checks; a dispatch must run on the
    head branch. Each case fails before anything is checked out, and writes nothing for the next steps."""
    code, out, output = _source(tmp_path, facts, **env)
    assert code != 0, out
    assert message in out, out
    assert output == ""


@pytest.mark.parametrize("state", [{}, {"state": "closed"}, MERGED], ids=["open", "closed", "merged"])
@pytest.mark.parametrize(
    "env", [{}, {"EVENT": "workflow_dispatch", "REF": "refs/heads/develop"}], ids=["pull-request", "dispatch"]
)
def test_a_run_for_a_replaced_head_is_outdated_and_not_failed(
    tmp_path: Path, state: dict[str, str], env: dict[str, str]
) -> None:
    """ADR-943, addendum of 2026-12-29: a newer merge replaced the head before its run started, so the first step ends
    without a failure, also when the pull request is merged by then. It hands on no base, only that the head is
    outdated, so nothing judges it."""
    facts = {"head_sha": "b" * 40, **state}
    code, out, output = _source(tmp_path, facts, FAKE_RELATION="ahead", **env)
    assert code == 0, out
    assert f"this run checks {SOURCE_HEAD}, but the head of #7 is {'b' * 40} now; the run of that head decides" in out
    assert output == "outdated=yes\n"


@pytest.mark.parametrize(
    ("facts", "env"),
    [
        ({}, {}),
        ({"base": "main", "head_ref": "staging"}, {}),
        ({}, {"EVENT": "workflow_dispatch", "REF": "refs/heads/develop"}),
        ({"base": "main", "head_ref": "staging"}, {"EVENT": "workflow_dispatch", "REF": "refs/heads/staging"}),
    ],
)
def test_a_run_for_a_merged_pull_request_judges_nothing_and_is_not_failed(
    tmp_path: Path, facts: dict[str, str], env: dict[str, str]
) -> None:
    """ADR-943, addendum of 2026-12-30: the release pull request was merged at the head of the run before the run read
    its facts, so the first step ends without a failure on either event. It hands on no base, only that the pull
    request is merged, so nothing judges the head."""
    code, out, output = _source(tmp_path, {**MERGED, **facts}, **env)
    assert code == 0, out
    assert f"pull request #7 is merged at {SOURCE_HEAD} already; this run judges nothing" in out
    assert output == "merged=yes\n"


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize(
    ("merged", "description"),
    [
        ("", "outdated: a newer head replaced this one"),
        ("yes", "not judged: the pull request was merged already"),
    ],
    ids=["replaced", "merged"],
)
def test_a_head_that_is_not_judged_shows_pending_under_the_required_name(
    tmp_path: Path, merged: str, description: str, fails: bool
) -> None:
    """The green end of a run that judged nothing is no result: the required name stands `pending` on its head, never
    `success`, and a post that fails three times fails the job."""
    step = load(WORKFLOWS / "platform-release-source.yml")["jobs"]["source"]["steps"][1]
    assert step == dispatch_status.release_source_not_judged()
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "gh").write_text(f'#!/usr/bin/env bash\necho "$*" >> "$LOG"\nexit {int(fails)}\n', encoding="utf-8")
    (tools / "sleep").write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    for tool in tools.iterdir():
        tool.chmod(0o755)
    env = {
        "PATH": f"{tools}{os.pathsep}{os.environ.get('PATH', '/usr/bin:/bin')}",
        "LOG": str(tmp_path / "log"),
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "o/r",
        "GITHUB_RUN_ID": "42",
        "CONTEXT": step["env"]["CONTEXT"],
        "COMMIT": SOURCE_HEAD,
        "MERGED": merged,
    }
    done = subprocess.run(["bash", "-e", "-c", step["run"]], env=env, capture_output=True, text=True, check=False)
    call = (
        f"api -X POST repos/o/r/statuses/{SOURCE_HEAD} -f state=pending -f context=release source branch "
        f"-f description={description} -f target_url=https://github.com/o/r/actions/runs/42"
    )
    assert (tmp_path / "log").read_text(encoding="utf-8").splitlines() == [call] * (3 if fails else 1)
    assert (done.returncode != 0) is fails, done.stdout + done.stderr


@pytest.mark.parametrize(
    "raw",
    [
        "open\nstaging\n",
        "",
        "closed\nstaging\no/r\ndevelop\nsha\nbot\n",
        "open\nstaging\no/r\ndevelop\nsha\nbot\nfalse\nextra\n",
    ],
)
def test_an_incomplete_answer_of_github_fails_the_release_source_check(tmp_path: Path, raw: str) -> None:
    code, out, output = _source(tmp_path, raw=raw)
    assert code != 0, out
    assert "GitHub answered no complete pull request #7" in out, out
    assert output == ""


@pytest.mark.parametrize(
    ("facts", "env"),
    [
        ({}, {}),
        ({"base": "main", "head_ref": "staging"}, {}),
        ({}, {"EVENT": "workflow_dispatch", "REF": "refs/heads/develop"}),
        ({"base": "main", "head_ref": "staging"}, {"EVENT": "workflow_dispatch", "REF": "refs/heads/staging"}),
    ],
)
def test_the_release_pull_request_of_the_automation_passes_on_either_event(
    tmp_path: Path, facts: dict[str, str], env: dict[str, str]
) -> None:
    """The bot-opened release pull request passes on a `pull_request` event and on the automation's dispatch on its
    head branch, and the step hands only the checked base to the ancestry step."""
    code, out, output = _source(tmp_path, facts, **env)
    assert code == 0, out
    assert output == f"base={facts.get('base', 'staging')}\n"


def test_the_release_source_check_runs_on_the_dispatched_head_and_not_on_ready() -> None:
    """The steps after the first one check out and judge the head the first step checked: the event's head, or the
    dispatched commit; `ready_for_review` starts no run, and the dispatch takes exactly the input `pr`."""
    data = load(WORKFLOWS / "platform-release-source.yml")
    on = triggers(data)
    assert on["pull_request"]["types"] == RELEASE_SOURCE_TYPES
    assert "ready_for_review" not in on["pull_request"]["types"]
    assert on["workflow_dispatch"]["inputs"]["pr"]["required"] is True
    assert data["permissions"] == {"contents": "read", "pull-requests": "read"}
    first, not_judged, checkout, ancestry, status = data["jobs"]["source"]["steps"]
    # a replaced or merged head is shown as not judged, on the commit the run checks, and nothing after it judges it
    assert not_judged == dispatch_status.release_source_not_judged()
    assert checkout["if"] == ancestry["if"] == dispatch_status.RELEASE_SOURCE_JUDGED
    # a dispatched run reports as the required status, since GitHub does not evaluate its check run for a required check
    assert status == dispatch_status.release_source_final()
    assert data["jobs"]["source"]["permissions"] == dispatch_status.RELEASE_SOURCE_PERMISSIONS
    head = "${{ github.event.pull_request.head.sha || github.sha }}"
    assert first["env"]["HEAD_SHA"] == head
    assert first["env"]["PR"] == "${{ github.event.pull_request.number || inputs.pr }}"
    assert "${{" not in first["run"]
    assert checkout["with"]["ref"] == head
    assert ancestry["env"] == {"BASE_REF": "${{ steps.source.outputs.base }}", "HEAD_SHA": head}
    assert first["id"] == "source"


def test_the_release_automation_dispatches_the_release_source_check_after_it_opened_a_pull_request() -> None:
    """GitHub holds the `pull_request` run of a pull request the workflow token opened, so the automation starts the
    check itself, only after `gh pr create` succeeded, with the `actions: write` the dispatch needs."""
    data = load(WORKFLOWS / "auto-release-pr.yaml")
    assert data["permissions"] == {"actions": "write", "contents": "read", "pull-requests": "write"}
    step, opened = data["jobs"]["create-release-pr"]["steps"]
    assert opened["name"] == dispatch_status.DEVELOP_OPEN_STEP
    assert data["jobs"]["create-release-pr"]["permissions"] == dispatch_status.DEVELOP_OPEN_PERMISSIONS
    run: str = step["run"]
    assert run.count(SOURCE_DISPATCH) == 1
    assert run.index("gh pr create") < run.index(SOURCE_DISPATCH)
    assert run.index("(opened by a parallel run)") < run.index(SOURCE_DISPATCH)
    # the release gate the same way, for staging -> main alone (ADR-1821, amendment of 2026-12-28)
    assert run.count(f'if [ "$base" = main ] && ! {GATE_DISPATCH}; then') == run.count(GATE_DISPATCH) == 1
    assert run.index(SOURCE_DISPATCH) < run.index(GATE_DISPATCH)


@pytest.mark.parametrize(
    ("label", "change"),
    [
        ("step-removed", lambda steps: steps.pop(0)),
        ("exit-0", lambda steps: steps[0].update({"run": steps[0]["run"].replace("exit 1", "exit 0")})),
        ("lowercased", lambda steps: steps[0].update({"run": steps[0]["run"].replace("$HEAD_REF:", "${HEAD_REF,,}:")})),
        (
            "fork-passes",
            lambda steps: steps[0].update({"run": steps[0]["run"].replace('"$HEAD_REPO" != "$REPO"', "false")}),
        ),
        ("continue-on-error", lambda steps: steps[0].update({"continue-on-error": True})),
        ("after-the-signal", lambda steps: steps.reverse()),
    ],
)
def test_a_weakened_release_signal_step_is_a_breach(label: str, change: Any) -> None:
    example = load(EXAMPLES / "a38-pr-event.yml")
    assert _event_breaches("a38-pr-event.yml", example) == []
    change(example["jobs"]["event"]["steps"])
    assert any("case-sensitive release check" in line for line in _event_breaches("a38-pr-event.yml", example)), label


EVENT_CASE_RULE_ADOPTERS = (
    "A pull request from a case variant of a release branch of this repository (such as `Develop` into `staging`) "
    "passes the job conditions of `a38 pr event` and the light workflows, which GitHub compares without case, but "
    "their first steps compare in bash, with case, and fail before anything else, and `release source branch` fails "
    "it in its first step as well; the guard's `workflow_run` branch takes a `pull_request` run only when it ended "
    "`success`, so such a head costs only the seconds of the failing first steps and starts no guard job. A failed "
    "`pull_request` run of a real release pull request reaches the guard through its schedule instead."
)
"""The adopters' guide describes the consumer example, whose light workflows still run on a release pull request; this
repository's own documents state `EVENT_CASE_RULE` (ADR-957)."""


@pytest.mark.parametrize(
    ("relative", "rule"),
    [
        ("docs/platform/adr/902-no-ci-before-review-1.md", EVENT_CASE_RULE),
        ("CONTRIBUTING.md", EVENT_CASE_RULE),
        ("docs/a38-guard.md", EVENT_CASE_RULE_ADOPTERS),
    ],
)
def test_the_docs_state_the_case_variant_cost(relative: str, rule: str) -> None:
    assert normal(rule) in _doc(relative)


def _pr(head: str, base: str, *, head_repo: str = "o/r") -> dict[str, str]:
    """The step's environment of a `pull_request` run of `o/r`."""
    return {"EVENT": "pull_request", "HEAD_REF": head, "BASE_REF": base, "HEAD_REPO": head_repo, "REPO": "o/r"}


def _race(env: dict[str, str]) -> int:
    """Exit code of the first step's script under bash with `env` (the step's variables; unset ones are empty)."""
    names = RACE_STEP["env"]
    assert isinstance(names, dict)
    full = dict.fromkeys(names, "") | env | {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
    return subprocess.run(["bash", "-c", RACE_RUN], env=full, capture_output=True, check=False).returncode


@pytest.mark.parametrize(
    ("env", "passes"),
    [
        ({"EVENT": "workflow_dispatch", "HEAD_INPUT": "a" * 40, "BRANCH_TIP": "a" * 40}, True),
        ({"EVENT": "workflow_dispatch", "HEAD_INPUT": "a" * 40, "BRANCH_TIP": "b" * 40}, False),
        ({"EVENT": "workflow_dispatch", "HEAD_INPUT": "", "BRANCH_TIP": "b" * 40}, False),
        ({"EVENT": "push", "REF": "refs/heads/develop"}, True),
        ({"EVENT": "push", "REF": "refs/heads/staging"}, True),
        ({"EVENT": "push", "REF": "refs/heads/main"}, True),
        ({"EVENT": "push", "REF": "refs/heads/Develop"}, False),
        ({"EVENT": "push", "REF": "refs/heads/MAIN"}, False),
        ({"EVENT": "push", "REF": "refs/heads/feature"}, False),
        # the merge queue of develop only (ADR-1458), its branch compared with case
        ({"EVENT": "merge_group", "REF": "refs/heads/gh-readonly-queue/develop/pr-7-" + "a" * 40}, True),
        ({"EVENT": "merge_group", "REF": "refs/heads/gh-readonly-queue/Develop/pr-7-" + "a" * 40}, False),
        ({"EVENT": "merge_group", "REF": "refs/heads/GH-READONLY-QUEUE/develop/pr-7-" + "a" * 40}, False),
        ({"EVENT": "merge_group", "REF": "refs/heads/gh-readonly-queue/staging/pr-7-" + "a" * 40}, False),
        ({"EVENT": "merge_group", "REF": "refs/heads/gh-readonly-queue/main/pr-7-" + "a" * 40}, False),
        ({"EVENT": "merge_group", "REF": "refs/heads/develop"}, False),
        ({"EVENT": "merge_group", "REF": "refs/heads/feature"}, False),
        ({"EVENT": "merge_group", "REF": ""}, False),
        ({"EVENT": "push", "REF": "refs/heads/gh-readonly-queue/develop/pr-7-" + "a" * 40}, False),
        # no light run on a pull request at all, a release pull request's included (ADR-957)
        (_pr("develop", "staging"), False),
        (_pr("staging", "main"), False),
        (_pr("Develop", "staging"), False),
        (_pr("Staging", "main"), False),
        (_pr("develop", "Staging"), False),
        (_pr("develop", "main"), False),
        (_pr("feature", "develop"), False),
        (_pr("develop", "staging", head_repo="f/r"), False),
        (_pr("develop", "staging", head_repo="O/R"), False),
        ({"EVENT": "schedule"}, False),
        ({"EVENT": ""}, False),
    ],
)
def test_the_first_step_compares_event_branch_and_head_with_case(env: dict[str, str], passes: bool) -> None:
    assert (_race(env) == 0) is passes


STATUS_FUNCTION = re.compile(r"\b(?:success|failure|always|cancelled)\s*\(", re.IGNORECASE)
"""A status function in any case (GitHub's function names are case-insensitive)."""
_TOKEN = re.compile(
    r"\s*(?:(?P<op>&&|\|\||==|!=|<=|>=|<|>|!|\(|\)|,)|(?P<str>'(?:[^']|'')*')|(?P<num>-?\d+(?:\.\d+)?)"
    r"|(?P<name>[A-Za-z_][A-Za-z0-9_\-]*(?:\.[A-Za-z_*][A-Za-z0-9_\-]*|\[[^\]]*\])*))"
)


class _Unparsed(ValueError):
    """The condition is not an expression the checker reads; it is refused (fail closed)."""


def _tokens(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    position = 0
    text = text.strip()
    while position < len(text):
        match = _TOKEN.match(text, position)
        if match is None or match.end() == position:
            raise _Unparsed(text[position:])
        kind = match.lastgroup or ""
        found.append((kind, match.group(kind)))
        position = match.end()
    return found


def _unwrapped(text: Any) -> str:
    """A step's `if:` without one `${{ }}` that wraps the whole value exactly - nothing is trimmed first: a space or a
    newline (a `|` block scalar) before or after the template makes GitHub read the value as `format(...)` text, so
    such a value keeps its `${{` and is refused."""
    raw = str(text)
    if raw.startswith("${{") and raw.endswith("}}"):
        raw = raw[3:-2]
    return raw


_STRING = re.compile(r"'(?:[^']|'')*'")


def _balanced(raw: str) -> bool:
    """Whether the parentheses outside string literals are balanced (an unterminated string counts as unbalanced)."""
    text = _STRING.sub("''", raw)
    if "'" in text.replace("''", ""):
        return False
    depth = 0
    for char in text:
        depth += {"(": 1, ")": -1}.get(char, 0)
        if depth < 0:
            return False
    return depth == 0


def _status_call(tokens: list[tuple[str, str]], index: int, name: str) -> bool:
    """`tokens[index:index + 3]` is exactly the call `name()` (function names are case-insensitive)."""
    window = tokens[index : index + 3]
    return (
        len(window) == 3
        and window[0][0] == "name"
        and window[0][1].lower() == name
        and window[1:] == [("op", "("), ("op", ")")]
    )


def _top_level_or(tokens: list[tuple[str, str]]) -> bool:
    """Whether `||` occurs outside every parenthesis (it would end the conjunction)."""
    depth = 0
    for token in tokens:
        if token == ("op", "("):
            depth += 1
        elif token == ("op", ")"):
            depth -= 1
            if depth < 0:
                raise _Unparsed("unbalanced )")
        elif token == ("op", "||") and depth == 0:
            return True
    if depth:
        raise _Unparsed("unbalanced (")
    return False


def runs_after_failure(condition: Any) -> bool:
    """Whether a later step with this `if:` may run after the fail-closed first step failed - decided by its form
    alone, independent of the event (ADR-902). A condition without a status function (`success`, `failure`, `always`,
    `cancelled`, in any case, inside `${{ }}` or not) gets GitHub's implicit `success() &&` and is allowed. With a
    status function only two forms are allowed: exactly `success()`, or a top-level conjunction that starts with
    `success() &&` (no `||` outside parentheses; `success() && (...)` included). Not `cancelled()`: it is true when
    the run is cancelled after the first step failed, and the step would run.
    Everything else - and a condition the checker cannot read - is refused. Nothing is trimmed: a condition that, after
    removing one `${{ }}` that is exactly the whole value (nothing before or after it, not even a space or a
    newline), still contains `${{` or `}}` anywhere - also inside a string - is refused first: GitHub splits such a
    template into `format(...)` with the embedded expression (`'${{ always() }}'`, `${{ success() }} `) and drops the
    implicit `success() &&`. A condition with unbalanced parentheses is refused as well."""
    raw = _unwrapped(condition)
    if "${{" in raw or "}}" in raw or not _balanced(raw):
        return True
    if not STATUS_FUNCTION.search(raw):
        return False
    try:
        tokens = _tokens(raw)
        if len(tokens) == 3 and _status_call(tokens, 0, "success"):
            return False
        if len(tokens) > 4 and _status_call(tokens, 0, "success") and tokens[3] == ("op", "&&"):
            return _top_level_or(tokens)
    except _Unparsed:
        return True
    return True


LIGHT_WORKFLOW_ENV: dict[str, str] = {}
LIGHT_JOB_ENV: dict[str, str] = {}
"""The exact workflow- and job-level `env` of the light workflows (names and values; today none). The first step
inherits them, and BASH_ENV, ENV, SHELLOPTS, BASHOPTS, BASH_FUNC_*, PATH or any other variable could change what its
bash runs; a change here needs the owner's decision."""
RACE_STEP_KEYS = frozenset({"name", "if", "env", "run"})
"""The exact keys of that step: `continue-on-error`, `shell`, `timeout-minutes` and `working-directory` could each turn
its failure into a pass or a skip."""


@pytest.mark.parametrize(
    ("condition", "runs"),
    [
        # refused: can be true after the failed first step
        ("always()", True),
        ("Always()", True),
        ("FAILURE()", True),
        ("failure()", True),
        ("!cancelled()", True),
        ("${{ !Cancelled() }}", True),
        ("!success()", True),
        ("success() || true", True),
        ("success() || github.event_name == 'push'", True),
        ("${{ always() && github.ref == 'refs/heads/develop' }}", True),
        ("failure() || success()", True),
        ("!(success())", True),
        ("success() || inputs.head", True),
        ("contains(github.ref, 'x') || always()", True),
        ("failure() == true", True),  # a comparison with a status function: unknown, refused
        # GitHub coerces types in comparisons and runs all of these; a comparison or a function call is an unknown
        ("always() && 1 == '1'", True),
        ("always() && null == 0", True),
        ("always() && false == 0", True),
        ("always() && '' == 0", True),
        ("always() && fromJSON('true') == 1", True),
        ("always() && contains(fromJSON('[1]'), '1')", True),
        ("always() && format('{{0}}', 'x') == '{0}'", True),
        ("Always() && NULL == 0", True),
        ("always() && !(1 != '1')", True),
        ("success() ||", True),  # unreadable: refused
        # the decided breach cases: with a status function only the two allowed forms pass
        ("always() == 1", True),
        ("failure() == '1'", True),
        ("always() && github.ref == 'refs/heads/main'", True),
        # forms that cannot run after a failure but are outside the two allowed ones: refused all the same
        ("failure() && false", True),
        ("!always()", True),
        ("cancelled() && github.ref != ''", True),
        ("success() == true", True),
        ("success() && github.ref != '' || always()", True),  # a top-level || ends the conjunction
        ("success() &&", True),
        ("success() && (github.ref != ''", True),  # unbalanced: unreadable
        ("success() && github.ref != '')", True),
        ("(success() && github.ref != '')", True),  # the conjunction must start with success() at the top
        ("success ( ) && github.ref != ''", False),  # whitespace inside the call is the same call
        # an embedded template inside the condition, also inside a string: GitHub turns it into format(...) with the
        # embedded expression and drops the implicit success() && - refused
        ("success() && '${{ always() }}'", True),
        ("'${{ success() }}'", True),
        ("github.ref != '${{ always() }}'", True),
        ("'x${{ failure() }}y'", True),
        ("${{ success() && '${{ always() }}' }}", True),
        ("github.ref != '}}'", True),
        ("${{ github.ref }} == 'x'", True),
        # nothing is trimmed: text before or after the template (a space, a block scalar's newline) makes it
        # format(...) with the status function, truthy and without the implicit success() && - refused
        ("${{ success() }} ", True),
        (" ${{ success() }}", True),
        ("${{ success() }}\n", True),
        ("\t${{ success() && github.ref != '' }}", True),
        ("${{ github.ref == 'x' }}\n", True),
        # unbalanced parentheses or an unterminated string: refused, with or without a status function
        ("(github.ref != ''", True),
        ("github.ref != '')", True),
        ("${{ (github.ref == 'a' }}", True),
        ("github.ref != 'x", True),
        ("success() && github.ref != ')'", False),  # a parenthesis inside a string counts for nothing
        ("github.ref != 'it''s ('", False),
        # allowed: no status function (implicit success() &&), exactly success(), or a top-level conjunction
        # starting with success() && - never cancelled(), which is true when the run is cancelled after the failure
        ("github.event_name == 'push'", False),
        ("inputs.head != github.sha", False),
        ("${{ github.ref == 'refs/heads/develop' }}", False),
        ("success()", False),
        ("SUCCESS()", False),
        ("${{ success() }}", False),
        ("cancelled()", True),  # true when the run is cancelled after the first step failed
        ("${{ Cancelled() }}", True),
        ("success() && github.event_name == 'push'", False),
        ("Success() && (github.ref == 'a' || github.ref == 'b')", False),
        ("success() && always()", False),
        ("${{ success() && (inputs.head != '' || github.sha != '') }}", False),
    ],
)
def test_a_later_step_condition_is_allowed_only_in_its_certain_forms(condition: str, runs: bool) -> None:
    assert runs_after_failure(condition) is runs


LATER_RULE = (
    "The first step's failure cannot be bypassed: it has exactly the keys `name`, `if`, `env` and `run`, the light "
    "jobs carry no `continue-on-error`, the light workflows and jobs carry no `defaults` (no default `shell` or "
    "`working-directory`) and exactly the pinned `env`, and the `if:` of a later step either names no status "
    "function (GitHub's implicit `success() &&` then holds) or is exactly `success()` or a top-level conjunction "
    "starting with `success() &&` (function names compared without case, one `${{ }}` unwrapped only when it is "
    "exactly the whole value, nothing trimmed); a condition that then still contains `${{` or `}}` anywhere, also "
    "inside a string or because a space or a block scalar's newline stands before or after the template, is "
    "refused, since GitHub splits such a template into `format(...)` and drops the implicit `success() &&`, a "
    "condition with unbalanced parentheses is refused, and so is every other condition, whatever the event."
)


def test_the_adr_states_the_later_step_rule() -> None:
    assert normal(LATER_RULE) in _doc("docs/platform/adr/902-no-ci-before-review-1.md")
    assert normal(SURROUNDING_RULE) in _doc("docs/platform/adr/902-no-ci-before-review-1.md")


SURROUNDING_RULE = (
    "Nothing around the first step may neutralise it either: the light workflows have no `defaults` at the workflow "
    "or job level (a default shell such as `true {0}` would replace bash, a default `working-directory` would move or "
    "fail it before its `run`), and their workflow- and job-level `env` is "
    "exactly a pinned map, today empty (`BASH_ENV`, `ENV`, `SHELLOPTS`, `BASHOPTS`, `BASH_FUNC_*` or `PATH` would "
    "change what its bash runs)."
)


ACTIONS_RULE = (
    "No action may run before it either: an action's `pre` hook (`runs.pre` of a JavaScript action, "
    "`pre-entrypoint` of a container action) runs before the first step and could write `BASH_ENV` or `PATH` "
    "through `$GITHUB_ENV` and `$GITHUB_PATH` or start a container, so each light job may use only the actions it "
    "uses today, pinned by exact name and commit (`actions/checkout` and `actions/setup-python` in the parts of "
    "platform-pr-check, `actions/setup-node` in its part for web checks, and `actions/cache/restore` and "
    "`actions/cache/save` for the caches of ADR-2775, while the job `static` of platform-static uses none since "
    "ADR-2775; none has a `pre` hook), and every other `uses:` - another "
    "action or ref, a local `./` "
    "action, a `docker://` image or a called workflow - is refused."
)


WHOLE_STEP_RULE = (
    "The first step is compared whole, its `run` text included, so no line may be added, removed or changed (an "
    "early `exit 0` on GitHub or a replaced `exit 1` would make it green), and each light job runs on exactly "
    "`runs-on: ubuntu-latest` (no self-hosted runner, label list, group or expression)."
)


def test_the_adr_states_the_action_pin() -> None:
    assert normal(ACTIONS_RULE) in _doc("docs/platform/adr/902-no-ci-before-review-1.md")
    assert normal(WHOLE_STEP_RULE) in _doc("docs/platform/adr/902-no-ci-before-review-1.md")


def test_the_action_pin_is_what_the_light_jobs_use_today() -> None:
    workflows = committed()
    for name, job in LIGHT_JOBS:
        steps = workflows[name]["jobs"][job]["steps"]
        assert {step["uses"] for step in steps if "uses" in step} == LIGHT_ACTIONS[f"{name}/{job}"]


CANCELLED_RUN_RULE = (
    "A cancelled run starts no guard job: a dispatched light run that a new commit or the close of its pull request "
    "cancelled ends `cancelled`, and the guard's `workflow_run` branch requires a conclusion other than `cancelled` "
    "(and `skipped`), in its job condition and in its concurrency expression alike, so the new head, which has no "
    "Review 1 comment yet, starts nothing."
)


def test_the_adr_states_that_a_cancelled_run_starts_no_guard_job() -> None:
    assert normal(CANCELLED_RUN_RULE) in _doc("docs/platform/adr/902-no-ci-before-review-1.md")
    guard = _doc("docs/a38-guard.md")
    assert "a light run that a new commit or the close of its pull request cancelled starts no guard job" in guard


def test_a_plain_success_condition_on_a_later_step_is_allowed() -> None:
    workflows = committed()
    workflows["platform-static.yml"]["jobs"]["static"]["steps"][-1]["if"] = "success()"
    workflows["platform-pr-check.yml"]["jobs"]["check"]["steps"][-1]["if"] = "${{ success() && github.ref != '' }}"
    assert violations(workflows) == []


@pytest.mark.parametrize("name", sorted(LIGHT_FILES))
def test_a_dispatch_whose_head_moved_fails_in_its_first_step(name: str) -> None:
    """A skipped job counts as passed: the job runs on every dispatch, and its first step fails before any checkout
    when the head is no longer the branch's tip (seconds of a runner, only in that race). Each job of the workflow - in
    platform-pr-check every part and the job `check` - starts with that step."""
    for job in load(WORKFLOWS / name)["jobs"].values():
        assert "inputs.head" not in str(job["if"])
        assert job["steps"][0] == RACE_STEP
        assert not any("uses" in step for step in job["steps"][:1])


def test_the_gate_dispatches_every_light_workflow_with_the_verified_head(tmp_path: Path) -> None:
    calls = run_gate(tmp_path, comments=[review_comment()])
    assert _dispatched(calls) == sorted(LIGHT_FILES)
    for call in calls:
        assert call[3:] == ["--repo", "DFXswiss/agent", "--ref", "feature", "-f", "pr=7", "-f", f"head={HEAD}"]


def test_the_gate_dispatches_platform_static_for_every_change(tmp_path: Path) -> None:
    """ADR-1921: `static` is a required check of the develop merge gate, so the gate starts it whatever the change
    touches; before, a change outside its paths merged without it."""
    calls = run_gate(tmp_path, comments=[review_comment()], files=["docs/a38.md", "web/src/x.ts"])
    assert _dispatched(calls) == sorted(LIGHT_FILES)


def test_concept_only_changes_get_the_current_head_check(tmp_path: Path) -> None:
    files = ["docs/platform/KONZEPT.md", "docs/platform/spec/01-requirements.md", "CONTRIBUTING.md", "REVIEW.md"]
    calls = run_gate(tmp_path, comments=[review_comment()], files=files)
    assert _dispatched(calls) == sorted(LIGHT_FILES)
    assert all("extended" not in " ".join(call) for call in calls)
    tests = json.loads((ROOT / "tests/platform/light-consistency.json").read_text("utf-8"))
    assert "tests/platform/test_key_model.py" in tests["platform"]


@pytest.mark.parametrize(
    ("case", "comment", "pull"),
    [
        ("older-head", review_comment(OLDER), None),
        ("defects", review_comment(defects=1), None),
        ("defects-false", review_comment(defects=False), None),
        ("defects-missing", review_comment(defects=None), None),
        ("contributor-reader", review_comment(association="CONTRIBUTOR", login="reader"), None),
        ("member-triager", review_comment(login="triager"), None),
        ("contributor-no-collaborator", review_comment(association="CONTRIBUTOR", login="stranger"), None),
        ("first-timer", review_comment(association="FIRST_TIME_CONTRIBUTOR"), None),
        ("none", review_comment(association="NONE"), None),
        ("second-review", review_comment(title="Second review with Review session 01a2"), None),
        ("second-review-de", review_comment(title="Zweiter Review mit Local Reviewer 7"), None),
        ("no-marker", {"body": "First review with Review session x", "author_association": "OWNER"}, None),
        ("title-without-reviewer", review_comment(title="First review with "), None),
        ("title-only-in-the-block", review_comment(title="EN: no title", block_title=True), None),
        ("duplicate-key", review_comment(duplicate=True), None),
        ("two-fences", review_comment(fences=2), None),
        ("short-head", review_comment(HEAD[:12]), None),
        ("draft-without-ci", review_comment(), _pull(draft=True, labels=[{"name": "bug"}])),
        ("closed", review_comment(), _pull(state="closed")),
        (
            "fork",
            review_comment(),
            _pull(head={"sha": HEAD, "ref": "feature", "repo": {"full_name": "someone/agent"}}),
        ),
        ("fork-deleted", review_comment(), _pull(head={"sha": HEAD, "ref": "feature", "repo": None})),
    ],
    ids=lambda value: value if isinstance(value, str) else None,
)
def test_the_gate_dispatches_nothing_without_a_valid_review_1_of_the_current_head(
    tmp_path: Path, case: str, comment: dict[str, Any], pull: dict[str, Any] | None
) -> None:
    assert run_gate(tmp_path, comments=[comment], pull=pull) == [], case


def test_a_draft_with_the_label_ci_is_dispatched_compared_without_case(tmp_path: Path) -> None:
    calls = run_gate(tmp_path, comments=[review_comment()], pull=_pull(draft=True, labels=[{"name": "CI"}]))
    assert _dispatched(calls) == sorted(LIGHT_FILES)


def test_a_person_s_dispatch_looks_for_the_review_1_comment_among_all_comments(tmp_path: Path) -> None:
    comments = [review_comment(OLDER), {"body": "hi", "author_association": "NONE"}, review_comment()]
    for sub in ("a", "b"):
        (tmp_path / sub).mkdir()
    assert _dispatched(run_gate(tmp_path / "a", comments=comments, comment_id="")) == sorted(LIGHT_FILES)
    assert run_gate(tmp_path / "b", comments=comments[:2], comment_id="") == []


@pytest.mark.parametrize("title", LOCAL_TITLES)
def test_the_gate_accepts_a_local_review_run_s_title(tmp_path: Path, title: str) -> None:
    """Every Review 1 comment the A38 guard counts: `First review with ` / `Erster Review mit ` and any reviewer."""
    assert normal(GATE_CONDITION).count("'First review with ')") == 1
    assert "'Erster Review mit ')" in GATE_CONDITION
    assert "Review session" not in GATE_CONDITION
    calls = run_gate(tmp_path, comments=[review_comment(title=title)])
    assert _dispatched(calls) == sorted(LIGHT_FILES)


def _gate_module() -> dict[str, Any]:
    """The gate's script loaded without running it (`main` runs only as `__main__`)."""
    script = load(WORKFLOWS / GATE_FILE)["jobs"][GATE_JOB]["steps"][0]["run"]
    namespace: dict[str, Any] = {"__name__": "gate"}
    exec(compile(script, GATE_FILE, "exec"), namespace)  # the committed gate script of this repository
    return namespace


GUARD_CASES = [
    review_comment(),
    review_comment(title=LOCAL_TITLES[0]),
    review_comment(title=LOCAL_TITLES[1]),
    review_comment(OLDER),
    review_comment(defects=1),
    review_comment(defects=False),
    review_comment(defects=None),
    review_comment(duplicate=True),
    review_comment(fences=2),
    review_comment(fences=0),
    review_comment(HEAD[:12]),
    {"body": "<!-- A38-REVIEW:v1 --> First review with x <!-- /A38-REVIEW:v1 -->", "author_association": "OWNER"},
    {"body": "<!-- /A38-REVIEW:v1 --> <!-- A38-REVIEW:v1 -->", "author_association": "OWNER"},
    {"body": review_comment()["body"] * 2, "author_association": "OWNER"},
    {"body": review_comment()["body"].replace("```json\n", "```json\n[").replace("}\n```", "}]\n```")},
]


@pytest.mark.parametrize("comment", GUARD_CASES, ids=[str(index) for index in range(len(GUARD_CASES))])
def test_the_gate_reads_the_review_block_as_the_guard_does(comment: dict[str, Any]) -> None:
    """The gate checks out nothing, so its parser is inline; it reads every block exactly as the guard's
    `a38_review.parse_review_block` does, and finds a head only where the guard's block names it with `defects` 0."""
    from agent_cli.a38_review import ReviewError, parse_review_block  # noqa: PLC0415

    gate = _gate_module()
    try:
        expected: dict[str, Any] | None = parse_review_block(comment["body"])
    except ReviewError:
        expected = None
    assert gate["block"](comment["body"]) == expected
    head = gate["review1_head"]({**comment, "author_association": "MEMBER"})
    if head is not None:
        assert expected is not None
        assert expected["head"] == head
        assert expected["defects"] == 0


@pytest.mark.parametrize("title", ["Review session 01a24262-6d40-7bac-aa53-f04673e75547", "Local Reviewer 7"])
def test_the_guard_counts_a_first_run_title_of_any_reviewer(title: str) -> None:
    """The CI controller reuses the guard's parser and count (`AppGitHub.first_review`: `parse_review_block`, then
    `check_comment` with run `first`); the guard's title rule takes any reviewer after the prefix."""
    from agent_cli import a38_review  # noqa: PLC0415

    lines = ["EN:", f"First review with {title}", "Ready.", "", "DE:", f"Erster Review mit {title}", "Bereit."]
    assert a38_review._stated_title_model(lines, "first") == title


def test_the_comment_of_the_event_must_itself_be_the_review_1_of_the_head(tmp_path: Path) -> None:
    """A comment event checks the event's comment only: an older valid comment does not make any comment dispatch."""
    comments = [review_comment(), {"body": "<!-- A38-REVIEW:v1 --> First review", "author_association": "OWNER"}]
    assert run_gate(tmp_path, comments=comments, comment_id="1") == []


# --- the documented rules (decisions D1 and D2) ------------------------------------------------------

ORDER_RULE = (
    "On a draft, a person sets the label `ci` first, then the Review 1 comment is posted. If the label comes after the "
    "comment, GitHub starts nothing by itself: the platform starts the gate once per pull request and head - when it "
    "adds `ci` itself, and through its CI controller when it finds `ci` on a draft whose current head has a Review 1 "
    "comment the A38 guard counts, whoever set the label (ADR-1145). The Review 1 comment is never posted again for "
    "this: the platform refuses a second review comment of the same kind for the same head with the same result "
    "(`review_duplicate`, ADR-1145)."
)
"""D1: the binding order on a draft. No `labeled` trigger (it would take a runner when the label comes before Review 1)
and no schedule sweep of GitHub Actions (it would run all day) start the light checks when the label comes later.
Since ADR-983 only a person sets the label before Review 1 (`LABEL_RULE`). Since ADR-1145 the platform starts the gate
when the label comes after the comment - itself when it adds the label, its CI controller (which polls anyway) when a
person set it - and a second Review 1 comment of the same head is refused instead of being the workaround (the owner's
finding on DFXswiss/agent#1105)."""
BY_HAND = (
    "a person starts the gate by hand",
    "a person then starts the gate by hand",
    "a person starts it by hand",
    "a person then starts this gate by hand",
)
"""Review 1 of #1145: the gate after a label `ci` that came after the comment is no work of a person any more."""
LABEL_RULE = (
    "Before a defect-free Review 1 comment names the current head, only a person sets the label `ci`: the platform "
    "refuses every operation of an agent, task, subagent or bot that would add `ci` (any case, with surrounding "
    "whitespace) to a pull request before then, and to an issue at all (`label_forbidden`, ADR-983); removing `ci` is "
    "always allowed. The one exception is the platform's own Review 1: when it posts a defect-free Review 1 comment "
    "the A38 guard counts on a draft without `ci`, it sets `ci` right before the comment, so the gate finds the label "
    "(ADR-1145). So an agent sets `ci` on a draft only after that comment, and the platform then dispatches the gate "
    "for the head (ADR-1145)."
)
WORKAROUND = (
    "posts the Review 1 comment again",
    "post the Review 1 comment again",
    "the Review 1 comment is posted again",
    "post the comment again",
    "the comment is posted again",
    "Review-1-Kommentar erneut",
)
"""The former workaround for the label `ci` set after the Review 1 comment - posting the same Review 1 again (the
owner's finding on DFXswiss/agent#1105, ADR-1145): no document, workflow or instruction of the sessions names it."""
"""ADR-983, the owner's decision of 2026-12-11 after DFXswiss/agent#980: the platform refuses the label `ci` from every
agent and bot until a defect-free Review 1 names the current head."""
CONTROLLER_RULE = "The CI controller polls, so for the checks of `.agent/ci.json` either order works."
FALLBACK_RULE = (
    "Before each dispatch the gate reads the light workflow's file at the head SHA and dispatches only a file that "
    "declares the input `head`, with `head` and, where declared, `pr`: its first step then checks the head, and its "
    "run is in the group a newer commit's canceller joins. Any other file - one without inputs (a branch created "
    "before this rule carries the old light workflows, which would run without head check, and no newer commit of "
    "that branch cancels them), one without `workflow_dispatch`, or a missing one - is skipped with the notice "
    '"take develop once; the new head needs its own dispatch". There is no dispatch without inputs and no second try: '
    "any dispatch or "
    "read error fails the gate."
)
"""ADR-902: the gate dispatches only light workflow files that declare `head`; a branch whose light workflows predate
their inputs gets nothing until it takes `develop`."""
ORDER_DOCS = (
    "docs/platform/adr/902-no-ci-before-review-1.md",
    "CONTRIBUTING.md",
    "docs/a38.md",
    "docs/pull-request-lifecycle.md",
)
FALLBACK_DOCS = (
    "docs/platform/adr/902-no-ci-before-review-1.md",
    "CONTRIBUTING.md",
    "docs/a38.md",
    "docs/a38-guard.md",
)
OLD_ORDER = ("Review 1 -> label `ci`", "set `ci` before posting Review 1", "by hand after setting it")
"""The former order (the label after the comment, or a manual start as the plan) is gone outside ADR-889's history."""


def _doc(relative: str) -> str:
    """The text on one line; the session rules together with their reference, which a session reads on demand."""
    if relative == "images/harness/RULES.md":
        return normal(harness_text.whole())
    return normal((ROOT / relative).read_text(encoding="utf-8"))


@pytest.mark.parametrize("relative", ORDER_DOCS)
def test_the_docs_state_the_order_of_the_label_and_the_review_1_comment(relative: str) -> None:
    text = _doc(relative)
    assert normal(ORDER_RULE) in text
    assert normal(CONTROLLER_RULE) in text
    assert not any(old in text for old in OLD_ORDER)
    assert normal("On a draft, set the label `ci` first") not in text  # ADR-983: an agent never sets it first


@pytest.mark.parametrize("relative", [*ORDER_DOCS, "docs/a38-guard.md"])
def test_the_docs_state_that_only_a_person_sets_ci_before_review_1(relative: str) -> None:
    assert normal(LABEL_RULE) in _doc(relative)


def _tracked_texts() -> dict[str, str]:
    """Every text of the documents, workflows, skills and session instructions of this repository."""
    found: dict[str, str] = {}
    for pattern in ("*.md", "docs/**/*.md", "images/**/*.md", "skills/**/*.md", "examples/**/*", ".github/**/*.yml"):
        for path in ROOT.glob(pattern):
            if path.is_file():
                found[str(path.relative_to(ROOT))] = normal(path.read_text(encoding="utf-8", errors="replace"))
    return found


def test_no_text_tells_to_post_the_review_1_comment_again() -> None:
    """ADR-1145: the workaround of posting the same Review 1 comment again is gone everywhere."""
    texts = _tracked_texts()
    assert len(texts) > 100
    assert {name for name, text in texts.items() if any(old in text for old in WORKAROUND)} == set()


@pytest.mark.parametrize(
    "relative",
    [
        *ORDER_DOCS,
        "docs/a38-guard.md",
        "images/harness/RULES.md",
        "docs/platform/adr/889-one-ci-start-rule.md",  # Review 2 of #1145: its consequences named the old way out
        "docs/platform/adr/983-label-ci-only-after-a-defect-free-review-1.md",
        "docs/platform/adr/1145-one-review-comment-per-head.md",
        ".github/workflows/ci-after-review-1.yml",
    ],
)
def test_no_document_leaves_the_gate_after_a_late_label_to_a_person(relative: str) -> None:
    """Review 1 of #1145: the CI controller starts the gate also after a person set `ci`."""
    text = _doc(relative).replace("\n# ", " ")
    assert not any(normal(phrase) in normal(text) for phrase in BY_HAND)


STALE_1145 = {
    "docs/platform/runbooks/ci-controller.md": ("while that run is not listed or still runs, nothing is started",),
    "src/agent_runner/ci/controller.py": ("not listed yet: not due",),
    "contracts/api/device-operations.request.json": ("head: the pull request's current head",),
    "docs/platform/spec/15-prerequisites.md": ("for its current head with the same number of defects",),
    "web/scripts/error-texts.json": ("for its current head with the same", "für seinen aktuellen Head schon"),
    "web/src/core/i18n/errors.en.json": ("for its current head with the same",),
    "web/src/core/i18n/errors.de.json": ("für seinen aktuellen Head schon",),
}
"""Review 1 of #1145 at 7577fab4: the texts from before the creation window of the gate's run (a run not listed is
due once `GATE_RUN_CREATED_S` passed) and before the review facts were keyed on the head the review names."""

REVIEW_RESULT_1145 = (
    "web/scripts/error-texts.json",
    "web/src/core/i18n/errors.en.json",
    "web/src/core/i18n/errors.de.json",
    "src/agent_guest/contract_changes/ADR-1145.json",
    "contracts/changes/ADR-1145.md",
    "docs/platform/spec/03-api.md",
    "docs/platform/spec/15-prerequisites.md",
    "docs/platform/adr/1145-one-review-comment-per-head.md",
    "src/agent_runner/operations/failures.py",
    "src/agent_runner/github/review_once.py",
    "src/agent_hub/operations/reviews.py",
)
"""Review 2 of #1145 at d8af2d57: the result of a Review 2 includes its `blocks_merge`, so no text of the refusal
`review_duplicate` names the number of defects alone as the result."""
STALE_RESULT = (
    "with the same number of defects,",
    "with the same number of defects (",
    "mit derselben Zahl an Mängeln,",
)


@pytest.mark.parametrize("relative", REVIEW_RESULT_1145)
def test_no_text_names_the_number_of_defects_alone_as_the_result_of_a_review(relative: str) -> None:
    text = normal((ROOT / relative).read_text(encoding="utf-8")).replace("\n", " ")
    assert not any(normal(phrase) in text for phrase in STALE_RESULT)


@pytest.mark.parametrize("relative", sorted(STALE_1145))
def test_no_text_keeps_the_gate_window_or_the_review_head_of_before(relative: str) -> None:
    text = normal((ROOT / relative).read_text(encoding="utf-8")).replace("\n", " ")
    assert not any(normal(phrase) in text for phrase in STALE_1145[relative])
    if relative.startswith("docs/platform/runbooks"):
        assert normal("within `GATE_RUN_CREATED_S` (600 s) of the comment") in text


@pytest.mark.parametrize("relative", FALLBACK_DOCS)
def test_the_docs_state_the_dispatch_fallback_of_an_older_branch(relative: str) -> None:
    assert normal(FALLBACK_RULE) in _doc(relative)


FORK_RULE = (
    "A pull request from a fork gets no CI from the gate: a dispatch runs only branches of this repository, and the "
    "fork's head is never pushed to a branch of this repository and dispatched there, because that would run the "
    "fork's workflow files with this repository's secrets. A person takes the change into a branch of this "
    "repository by a new commit only after a review confirmed that no change of `.github/`, a workflow or a script "
    "is taken over unreviewed; that branch's pull request then follows the gate like every other."
)
RELEASE_SOURCE_RULE = (
    "`release source branch` (`platform-release-source.yml`) is a narrow fail-closed exception for the owner to "
    "confirm: it runs on every pull request into `staging` or `main`, which no ordinary pull request targets, and "
    "fails a pull request that is not the bot-opened release pull request in its first step, which reads the facts "
    "of the pull request fresh from GitHub and checks out nothing; gated or skipped, the required job would report "
    "success and let such a pull request pass into STG or production. Removing its runner would need a commit status "
    "posted by a schedule sweep instead, which this change does not build. GitHub holds the `pull_request` run of a "
    "pull request the workflow token opened until a person approves it, so the release automation starts the check "
    "right after it opened a release pull request, by a dispatch on the head branch with the pull request's number; "
    "a run whose head a newer one replaced is outdated, not failed: it posts the commit status `release source "
    "branch` as `pending` on its older head and ends without a red result, and only the run of the current head "
    "decides; a run whose pull request is merged at the head it checks judges nothing and ends the same way, with "
    "`pending` on that head, while a pull request closed without a merge fails. GitHub does not evaluate the check "
    "run of a dispatched run for a required check, so the dispatched run posts its result last as "
    "the commit status `release source branch` on the commit it checked, which the rulesets of `staging` and `main` "
    "evaluate. Marking a release pull request ready for review starts no run of the check: the result of its head "
    "stands already."
)
OLD_BRANCH_RULE = (
    "A branch created before this rule carries the old workflow files until it takes `develop`. The `pull_request` "
    "runs of its pull request (without a merge conflict; with one, GitHub starts no `pull_request` run at all) use "
    "the workflow files of the merge commit GitHub computed for the pull request, not those of the tip of `develop`. "
    "That merge commit can still hold the old workflow files for a while after this rule reached `develop`, so an "
    "event of such a pull request into `develop` can start the old workflows on a runner, without the gate, until "
    "GitHub recomputes the merge commit (a new push to the branch, or `develop` taken in). Once the merge commit "
    "carries `develop`'s new files, an event of such a pull request starts none of them, and its pull request starts "
    "no run of the required check `check` until the branch takes `develop` and gets a Review 1 comment for the new "
    "head. Check runs belong to the commit, not to the pull request: only a run dispatched by the gate or started by a "
    "person for that head counts. The cancellers of its close run as well, from the merge commit, once it carries the "
    "new files. Only a push to such a branch fires no canceller, since a push runs the workflow files of the pushed "
    "commit, which has none, and the gate skips the branch's old light workflows, which declare no input `head`, with "
    'the notice "take develop once; the new head needs its own dispatch". Remedy: take `develop` in once - merge it '
    "into the branch - so its next head and the merge commit GitHub computes for it follow this rule, and post a "
    "Review 1 comment for that head; nobody dispatches the branch's old light workflows by hand, which run without the "
    "head check."
)
"""Review 1 of #902: a pull request's runs use its merge commit's workflow files, so an old branch's pull request into
develop starts nothing once that merge commit carries the new files and its required check is missing, not skipped;
only its pushes fire no canceller. Follow-up of #902: GitHub recomputes the merge commit only later (a push to the
branch, or develop taken in), so a stale one still runs the old workflows: agent#907 got a run of `a38 pr event` on
`ready_for_review` after #902 was merged (run 48672551570)."""
GUARD_OLD_BRANCH_RULE = (
    "A branch created before this rule carries the old workflow files until it takes the default branch. The "
    "`pull_request` runs of its pull request (without a merge conflict; with one, GitHub starts no `pull_request` run "
    "at all) use the workflow files of the merge commit GitHub computed for the pull request, not those of the tip of "
    "the default branch. That merge commit can still hold the old workflow files for a while after this rule reached "
    "the default branch, so an event of such a pull request can start the old workflows on a runner, without the "
    "gate, until GitHub recomputes the merge commit (a new push to the branch, or the default branch taken in). Once "
    "the merge commit carries the default branch's new files, an event of such a pull request starts none of them, "
    "and its pull request starts no run of its required light check until the branch takes the default branch and "
    "gets a Review 1 comment for the new head. Check runs belong to the commit, not to the pull request: only a run "
    "dispatched by the gate or started by a person for that head counts. The cancellers of its close run as well, "
    "from the merge commit, once it carries the new files. Only a push to such a branch fires no canceller, since a "
    "push runs the workflow files of the pushed commit, which has none. Remedy: take the default branch in once - "
    "merge it into the branch - so its next head and the merge commit GitHub computes for it follow this rule,"
)
GUARD_STALE_GATE_RULE = (
    "The `pull_request` runs of such a branch's pull request use the workflow files of the merge commit GitHub "
    "computed for it, which can still hold the old ones for a while after this rule reached the default branch, so an "
    "event of that pull request can start the old workflows until GitHub recomputes the merge commit; take the default "
    "branch in once (Old branches, below)."
)
"""Follow-up of #902: the guard guide's gate paragraph names the stale merge commit instead of 'starts nothing'."""
OLD_BRANCH_WRONG = (
    "its pull request events still start the old copies",
    "ends skipped there, which branch protection counts as passed though nothing ran",
    "a branch gets its cancellers only once it carries them",
    # check runs belong to the commit: a missing check of the pull request is no guarantee (a review of another
    # repository)
    "a missing required check blocks the merge",
    "is missing - not skipped -",
    # Review 1 pass 3 (1): an old branch's pull request starts nothing; its runs use the merge commit's files
    "old `pull_request` triggers still start runs",
    # follow-up of #902 (agent#907, run 48672551570): the merge commit GitHub computed can still hold the old
    # workflow files, so an event of such a pull request can start the old workflows until it is recomputed
    "starts nothing on its events",
    "merge commit, which carries `develop`'s new ones",
    "merge commit, which carries the default branch's new ones",
    "merge commit, which carries `develop`'s, while",
    "One limit holds for every claim of this rule",
)
"""The former claims of the old-branch texts, false for a pull request whose runs use its merge commit's files."""


@pytest.mark.parametrize(
    "relative",
    ["docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md", "docs/a38.md", "docs/a38-guard.md"],
)
def test_no_document_keeps_the_former_old_branch_claims(relative: str) -> None:
    text = _doc(relative)
    assert [claim for claim in OLD_BRANCH_WRONG if claim in text] == []


SET_ASIDE_DOC = (
    "every cancelled or skipped run; every `pull_request` run that did not end `success` (a failed release run "
    "reaches the guard through its schedule); and every completed run that is neither a release pull request's nor a "
    "dispatched light run's."
)
SET_ASIDE_COMMENT = (
    "a cancelled or skipped run; a pull_request run that did not end success (a failed release run reaches the guard "
    "through its schedule); and every completed run that is neither a release pull request's"
)
SET_ASIDE_COMMENTS = {"examples/a38-guard.yml": SET_ASIDE_COMMENT}
"""The consumer example keeps its signal-only form; this repository runs no guard since ADR-871 phase 3."""
SET_ASIDE_WRONG = "cancelled or skipped run; and every completed run that is neither"
"""Review 1 pass 3 (2): the set-aside runs of the guard name the `pull_request` run that did not end `success`."""
GUARD_ADR_RULE = (
    "only for a successful run of event `pull_request` or `push` whose head is `develop` or `staging` of this "
    "repository (a release head's: the signal of a release pull request or the light push run that is its light "
    "check; a release head's run that did not end `success` starts no guard job, and a failed release run reaches the "
    "guard through its schedule) or for a completed run of event `workflow_dispatch` (the light runs after Review 1)"
)
ADOPTER_STEP = (
    "Copy `examples/a38-pr-event.yml` onto `.github/workflows/a38-pr-event.yml` and adapt its release branch pairs to "
    "the repository's release path, in the trigger, the job condition and the first step alike. Under the guard's "
    "`workflow_run` list `a38 pr event` and, next to it, the names of the light workflows the repository's gate "
    "dispatches after Review 1, so the guard reads a head's result once its light checks ended; never a heavy suite "
    "and never the guard itself. The guard takes only a successful `pull_request` run and a completed dispatched light "
    "run; its schedule reconciles every other case, such as a failed release run."
)
ADOPTER_WRONG = (
    "onto `.github/workflows/a38-pr-event.yml` unchanged",
    "list no CI workflow there",
    "reconciles the pull request after its CI finished",
    # Review 1 pass 4: the adoption table row and the guard guide said the same
    "Copy [the event signal](../examples/a38-pr-event.yml) unchanged",
    "lists only the event signal `a38 pr event`",
    "no CI workflow and never this guard workflow",
    "reconciles a pull request after its CI finished",
    # Review 1 pass 5: one release pull request event finishes up to three listed runs; the light workflows are listed
    "once per real release pull request event",
    "or of a CI workflow in an older installation that still lists one",
    "(ADR-863 lists none)",
)
"""Review 1 pass 3 (3): an adopter adapts the release pairs and lists its light workflows under `workflow_run`."""
ADOPTER_ROW = (
    "- Path: `.github/workflows/a38-pr-event.yml` - Role: Copy [the event signal](../examples/a38-pr-event.yml) and "
    "adapt its release branch pairs to the repository's release path (trigger, job condition and first step alike). "
    "It brings"
)
"""Review 1 pass 4: the adoption entry of the event signal (one entry per file, ADR-1040), as step 5 says."""
GUARD_GUIDE_INSTALL = (
    "and the guard workflow lists its name `a38 pr event` under `workflow_run`, next to the light workflows the "
    "repository's gate dispatches after Review 1. Adapt the event signal's release branch pairs to the repository's "
    "release path (trigger, job condition and first step alike)."
)
GUARD_GUIDE_TRIGGER = (
    "The installed workflow lists the event signal `a38 pr event` and, next to it, the light workflows the "
    "repository's gate dispatches after Review 1 (ADR-902), never a heavy suite and never this guard workflow, so the "
    "guard runs once per successful run of a listed workflow on a release pull request (the signal and each light "
    "workflow) and once per completed dispatched light run, not for every CI run; it takes a `pull_request` run only "
    "when it ended `success`, the schedule (`17,47 * * * *`) reconciles every "
    "other case, such as a failed release run, and comments and a manual run start the guard at once."
)
"""Review 1 pass 4: the guard guide's installation and trigger texts, as step 5 of docs/a38.md says."""


GUARD_SENTENCES: dict[str, tuple[str, ...]] = {
    "docs/a38-guard.md": (
        # the signal: no opener check in its job, a case-sensitive first step to adapt as well
        "and its job runs only for a release pull request from the repository's own branch (`develop` -> `staging`, "
        "`staging` -> `main`); every other pull request gets no run or a skipped job, which takes no runner, and its "
        "first step fails a case variant of these branches (such as `Develop`) in bash before anything else. Adapt the "
        "branch pairs to the repository's release path (for example `develop` -> `main` only), in the trigger, the job "
        "condition and the first step alike.",
        # the guard's workflow_run branch and the race it names
        "or for a completed run of event `workflow_dispatch` (the light checks the repository's gate dispatched after "
        "Review 1)",
        "A light run dispatched in the race between the gate's check and its dispatch, whose head moved, fails in its "
        "first step. The failed run of that race is no cancelled run:",
        "and a canceller per light workflow on `push` of a feature branch and on a closed pull request shares its "
        "group with a skipped job.",
        "Without the signal on ordinary pull requests the guard learns of their pushes, edits and Ready from the "
        "review comments, the completed light runs the gate dispatched after Review 1 and its schedule (twice an "
        "hour).",
        "(one `pr` group per pull request, keyed by its number, and for a completed run that names no pull request a "
        "fallback group keyed by its head repository and branch, each with at most one waiting run, versus one "
        "`sweep` group)",
        "the guard resolves the open pull request of a completed run by its head repository, branch and SHA, not by "
        "`workflow_run.pull_requests`, so a dispatched light run reaches it as well.",
        # the concurrency paragraph: GitHub names the open pull requests of the head branch in workflow_run, whatever
        # the event (Review 2: run 48645640604 of a push lists #902, run 44190949278 of a dispatch lists #894)
        "before any job exists: one `pr` group per pull request, keyed by its number - its comments, a manual run for "
        "it and every completed run whose `workflow_run.pull_requests` names it (GitHub names there the open pull "
        "requests whose head branch is the run's, whatever the event, so a light run the gate dispatched after "
        "Review 1 joins this group as well, ADR-902) - and, only for a completed run that names no pull request, a "
        "fallback group keyed by its head repository and branch, which stay the same across its heads; and one "
        "repository-wide `sweep` group,",
        "In each `pr` group one run works and at most one waits: GitHub replaces the waiting run by the newest, which "
        "reads the pull request's state when it starts, so a burst of CI completions and comments costs at most two "
        "runs per group instead of one each.",
        "every comment without the review or local-report marker (human comments and the guard's own comments alike), "
        "every marker comment of a poster the guard does not accept, a cancelled or skipped run, a `pull_request` run "
        "that did not end `success`, and every completed run that is neither a release pull request's nor a dispatched "
        "light run's; a push run never starts the guard.",
        "`--all-open` reconciliation on a repository-configured schedule (the example: at minutes 17 and 47 of every "
        "hour).",
        # supported events
        "Pull request events (opened, reopened, synchronize, edited, ready_for_review) of a release pull request "
        "through the completion of the event signal `a38 pr event` (`workflow_run`, below); an ordinary pull request "
        "has no signal run (ADR-902) and reaches the guard through its review comments, its dispatched light runs and "
        "the schedule.",
        "A pull request from a fork gets no signal run (its job is skipped), and GitHub starts no `pull_request` "
        "workflow at all while a pull request has a merge conflict; in both cases the scheduled reconciliation (twice "
        "an hour in the example) and every review or local-report comment of an accepted poster reach the guard.",
        "The example workflow puts every comment without the review or local-report marker - the guard's own "
        "`<!-- PR-GUARD:` comments and human comments alike - and every marker comment of a poster it does not accept "
        "into an `idle` concurrency group of its own and skips its job, so it never replaces a waiting run, while the "
        "CLI also ignores the guard's own comments as defense in depth. A marker comment of an accepted poster is not "
        "skipped.",
        "the event signal `a38 pr event` and the light workflows run on the pull request's head or merge commit, the "
        "guard never.",
    ),
    "docs/platform/adr/902-no-ci-before-review-1.md": (
        # the entry of the workflow table (one entry per workflow, ADR-1040)
        "- Workflow: `a38-guard.yml` - Before: every comment, every signal - Now: A38 review and local-report comments "
        "of trusted authors or the platform App; successful release head runs (signal, light push of develop/staging) "
        "and completed dispatched light runs, never a run of main; schedule; by hand - Reason: point 4",
        "the guard's job only for A38 review and local-report comments of trusted authors or the platform App, "
        "successful release runs and completed dispatched light runs, the schedule and a manual run.",
        "The guard learns of an ordinary pull request's pushes, edits and Ready only from review comments, its "
        "completed light runs the gate dispatched after Review 1 and its schedule (twice an hour)",
    ),
}
"""Review 1 pass 5: every sentence about the guard's triggers, groups and runs, checked against the workflows."""
GUARD_SENTENCE_COMMENTS: dict[str, tuple[str, ...]] = {
    "examples/a38-guard.yml": (
        "one group per pull request, keyed by its number (a comment, a manual run for it, and every completed run "
        "whose workflow_run.pull_requests names it, a dispatched light run included); only a completed run that names "
        "no pull request falls back to a group keyed by its head repository and branch. In each group one run works "
        "and at most one waits,",
    ),
}
DISPATCH_NUMBER_WRONG = (
    "which name no pull request number",
    "which names no pull request number",
    "up to two groups per pull request",
    "up to two `pr` groups per pull request",
    "a pull request has up to two such groups",
    "one by its head branch for its dispatched light runs",
    "(which names no pull request)",
)
"""Review 2: a dispatched light run names its open pull request in `workflow_run.pull_requests`, so it shares the
number group; the branch group is only the fallback for a completed run that names none."""


@pytest.mark.parametrize(
    "relative",
    [
        "docs/a38-guard.md",
        "docs/platform/spec/07-testing.md",
        "docs/platform/adr/902-no-ci-before-review-1.md",
        "examples/a38-guard.yml",
    ],
)
def test_no_text_says_that_a_dispatched_light_run_names_no_pull_request(relative: str) -> None:
    text = _comments(relative) if relative.endswith(".yml") else _doc(relative)
    assert [wrong for wrong in DISPATCH_NUMBER_WRONG if normal(wrong) in text] == []


GUARD_SENTENCES_WRONG: dict[str, tuple[str, ...]] = {
    "docs/a38-guard.md": (
        "only for the bot-opened release pull request",
        "in the trigger and in the job condition alike",
        "or of event `workflow_dispatch` (the light checks",
        "Human `User` comments are never set aside",
        "Human comments are not skipped",
        "a completed CI run of a push to the default branch",
        "so a fork's pull request has at most two groups",
        "A pull request from a fork waits at the signal",
        "and every comment on the pull request reach the guard",
        "only the event signal `a38 pr event` runs on the pull request head",
        "for example every five minutes",
        # Review 1 pass 6: a pull request has up to two groups, each with one working and at most one waiting run
        "before any job exists: one group per pull request",
        "Per pull request one run works and at most one waits",
        "so a pull request has at most two groups",
    ),
    "docs/platform/adr/902-no-ci-before-review-1.md": (
        "completed release runs and dispatched light runs",
        "release and dispatched light runs; schedule",
    ),
    "examples/a38-guard.yml": (
        "completed run of a fork's pull request names no number",
        "one group per pull request, whatever started the run",
        "started the run; one run works and at most one waits",
    ),
}


@pytest.mark.parametrize(
    ("relative", "sentence"),
    [(relative, sentence) for relative, sentences in GUARD_SENTENCES.items() for sentence in sentences],
)
def test_every_guard_sentence_matches_the_workflows(relative: str, sentence: str) -> None:
    assert normal(sentence) in _doc(relative)


@pytest.mark.parametrize(
    ("relative", "sentence"),
    [(relative, sentence) for relative, sentences in GUARD_SENTENCE_COMMENTS.items() for sentence in sentences],
)
def test_every_guard_comment_matches_the_workflow(relative: str, sentence: str) -> None:
    assert normal(sentence) in _comments(relative)


@pytest.mark.parametrize("relative", sorted(GUARD_SENTENCES_WRONG))
def test_no_stale_guard_sentence_is_left(relative: str) -> None:
    text = _comments(relative) if relative.endswith(".yml") else _doc(relative)
    assert [wrong for wrong in GUARD_SENTENCES_WRONG[relative] if normal(wrong) in text] == []


def test_the_adoption_table_row_adapts_the_event_signal() -> None:
    assert normal(ADOPTER_ROW) in _doc("docs/a38.md")


def test_the_guard_guide_lists_the_light_workflows_and_adapts_the_signal() -> None:
    text = _doc("docs/a38-guard.md")
    assert normal(GUARD_GUIDE_INSTALL) in text
    assert normal(GUARD_GUIDE_TRIGGER) in text
    assert [wrong for wrong in ADOPTER_WRONG if wrong in text] == []


def test_the_guard_docs_name_the_failed_pull_request_run_among_the_set_aside_runs() -> None:
    text = _doc("docs/a38-guard.md")
    assert normal(SET_ASIDE_DOC) in text
    assert SET_ASIDE_WRONG not in text


@pytest.mark.parametrize("relative", ["examples/a38-guard.yml"])
def test_the_guard_s_concurrency_comment_names_the_failed_pull_request_run(relative: str) -> None:
    comments = _comments(relative)
    assert normal(SET_ASIDE_COMMENTS[relative]) in comments
    assert SET_ASIDE_WRONG not in comments


def test_the_adr_s_guard_paragraph_takes_only_a_successful_pull_request_run() -> None:
    assert normal(GUARD_ADR_RULE) in _doc("docs/platform/adr/902-no-ci-before-review-1.md")


def test_the_adoption_steps_adapt_the_signal_and_list_the_light_workflows() -> None:
    text = _doc("docs/a38.md")
    assert normal(ADOPTER_STEP) in text
    assert [wrong for wrong in ADOPTER_WRONG if wrong in text] == []


def test_the_guard_docs_state_the_old_branch_rule() -> None:
    text = _doc("docs/a38-guard.md")
    assert normal(GUARD_OLD_BRANCH_RULE) in text
    assert normal(GUARD_STALE_GATE_RULE) in text


def test_adr_889_s_consequence_on_the_label_ci_refers_to_adr_902() -> None:
    text = _doc("docs/platform/adr/889-one-ci-start-rule.md")
    assert "which starts the light checks only" not in text
    expected = normal(
        "which since [ADR-902](902-no-ci-before-review-1.md) starts nothing by itself: the light checks start once "
        "the Review 1 comment of the head exists"
    )
    assert expected in text


def test_adr_889_no_longer_says_the_release_source_check_cancels_per_pull_request() -> None:
    """Review 1 of #2001 (D3): the release source check has no concurrency group since #2001 (ADR-902 section 1 point
    3), so ADR-889 names that change instead of its former group per pull request; `a38-pr-event`, which ADR-871 phase
    3 removed (`GUARD_REMOVED`), stands in the past tense as well."""
    text = _doc("docs/platform/adr/889-one-ci-start-rule.md")
    assert "already cancel" not in text
    assert (
        normal(
            "`a38-pr-event` cancelled per pull request until ADR-871 phase 3 removed it, and `platform-release-source` "
            "did so until #2001, since which it has no concurrency group, so GitHub cancels none of its runs "
            "([ADR-902](902-no-ci-before-review-1.md) section 1 point 3)"
        )
        in text
    )


COMMENT_RULE = (
    "The gate's job runs only for a Review 1 comment of an `OWNER`, `MEMBER`, `COLLABORATOR` or `CONTRIBUTOR` who is "
    "no bot (`user.type` is not `Bot`), whose write access the gate then checks, or of an allowlisted platform App, "
    "and the guard's job for A38 review and "
    "local-report comments (`<!-- A38-REVIEW:v1 -->`, `<!-- DFX-LOCAL-CI:v1 -->`) of the same posters, whose reviews "
    "the guard counts by user ID; both are part of the review "
    "process - they read the comment and the pull request through the API, check out no code of it and build or "
    "test nothing - and are no CI of the change."
)
RULE_DOCS = {
    FORK_RULE: (
        "docs/platform/adr/902-no-ci-before-review-1.md",
        "CONTRIBUTING.md",
        "docs/a38.md",
        "docs/a38-guard.md",
    ),
    RELEASE_SOURCE_RULE: ("docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md"),
    OLD_BRANCH_RULE: ("docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md", "docs/a38.md"),
    COMMENT_RULE: (
        "docs/platform/adr/902-no-ci-before-review-1.md",
        "CONTRIBUTING.md",
        "docs/a38.md",
        "docs/a38-guard.md",
    ),
}


@pytest.mark.parametrize(
    ("rule", "relative"),
    [(rule, relative) for rule, paths in RULE_DOCS.items() for relative in paths],
    ids=[f"{rule[:12]}-{relative}" for rule, paths in RULE_DOCS.items() for relative in paths],
)
def test_the_docs_state_the_fork_release_old_branch_and_comment_rules(rule: str, relative: str) -> None:
    assert normal(rule) in _doc(relative)


@pytest.mark.parametrize(
    "relative",
    [
        "docs/platform/adr/902-no-ci-before-review-1.md",
        "CONTRIBUTING.md",
        "docs/a38.md",
        "docs/a38-guard.md",
        ".github/workflows/ci-after-review-1.yml",
    ],
)
def test_no_document_tells_a_person_to_dispatch_a_fork_head(relative: str) -> None:
    text = _doc(relative)
    assert "pushes the reviewed head to a branch" not in text
    assert "a person who has read it starts" not in text


def test_the_release_source_workflow_documents_its_exception() -> None:
    text = normal((WORKFLOWS / "platform-release-source.yml").read_text(encoding="utf-8").replace("\n# ", " "))
    assert "narrow fail-closed exception for the owner to confirm" in text


COMPACT_RULE = (
    'The JSON of a Review 1 comment must be compact, as the review tools write it (`"defects":0`, no space): a '
    'spaced form (`"defects": 0`) does not start the gate, whose job condition looks for the compact text, while '
    "the CI controller, which uses the guard's parser, accepts it; the CI controller then starts the gate for that "
    "head, whose dispatch reads the comment with the guard's parser (ADR-1145)."
)
CLOSE_RULE = (
    "Closing a pull request from a branch of this repository ends its light and heavy runs the same way: the "
    "cancellers also run on `pull_request` `closed`, keyed by the pull request's head branch, with their job skipped."
)


@pytest.mark.parametrize(
    "relative",
    ["docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md", "docs/a38.md", "docs/a38-guard.md"],
)
def test_the_docs_state_that_the_review_json_must_be_compact(relative: str) -> None:
    assert normal(COMPACT_RULE) in _doc(relative)


ASSOC_RULE = (
    "Organization members with a private membership appear as `CONTRIBUTOR`, so the gate's and the guard's comment "
    "condition accept the author associations `OWNER`, `MEMBER`, `COLLABORATOR` and `CONTRIBUTOR` only for a comment "
    "whose `user.type` is not `Bot`; before it "
    "dispatches, the gate checks the poster's permission (`GET /repos/{repo}/collaborators/{login}/permission`: "
    "its field `permission` is `write`, `maintain` or `admin`, so a custom role with write access counts), else it "
    "logs a notice and stops; the guard counts reviews by user ID itself."
)
RACE_RULE = (
    "A dispatch whose head is no longer the branch's tip (a push between the gate's check and the dispatch) runs and "
    "fails in its first step, without checkout (\"the branch moved after the gate's check; the new head needs its own "
    'dispatch"): a skipped job would count as passed, so it fails closed, which costs seconds of a runner only in that '
    "race."
)


APP_RULE = (
    "A bot or App account has an author association too: GitHub gives it `CONTRIBUTOR` once one of its commits is on "
    "the default branch, so `github-actions[bot]`, `renovate[bot]` or `dependabot[bot]` can comment as `CONTRIBUTOR`, "
    "and the association of a comment whose `user.type` is `Bot` therefore never counts. Such a comment counts only "
    "when its login is on the explicit allowlist `dfx-agent[bot]`, the App that opens the platform's pull requests and "
    "posts their Review 1 comments (the platform App's only current login: a login on the allowlist that no account "
    "holds could later be registered by anyone), and the gate skips the permission check for it, since the App is no "
    "collaborator; any other bot is refused. The CI controller uses the guard's count, which compares numeric user "
    "IDs, so it accepts the bot author's own comment."
)
APP_WRONG = (
    "none of these author associations",
    "none of the accepted author associations",
    "author association NONE",
)
"""A review of another repository of the rule: GitHub gives a bot account `CONTRIBUTOR`; no text may say an App has no
accepted association."""
BOT_TEXTS = (
    "docs/platform/adr/902-no-ci-before-review-1.md",
    "CONTRIBUTING.md",
    "docs/a38.md",
    "docs/a38-guard.md",
    f"{WF}{GATE_FILE}",
    "examples/a38-guard.yml",
)
BOT_COMMENT = (
    "bot's association never counts",
    "GitHub gives a bot CONTRIBUTOR once one of its commits is on the default branch",
)


@pytest.mark.parametrize("relative", BOT_TEXTS)
def test_no_text_says_that_a_bot_has_no_accepted_association(relative: str) -> None:
    text = (ROOT / relative).read_text(encoding="utf-8")
    assert [wrong for wrong in APP_WRONG if wrong in normal(text)] == []


@pytest.mark.parametrize("relative", [f"{WF}{GATE_FILE}", "examples/a38-guard.yml"])
def test_the_workflow_comments_state_that_a_bot_s_association_never_counts(relative: str) -> None:
    comments = _comments(relative)
    assert [part for part in BOT_COMMENT if normal(part) not in comments] == []


CANCEL_EXCEPTIONS_RULE = (
    "A newer commit or the close of a pull request cancels nothing in five cases, each stated below: the close of a "
    "pull request that GitHub reports as conflicting, a newer commit of a release pull request (the `pull_request` "
    "runs of `release source branch` and the release gate have no concurrency group and are never cancelled; with a "
    "merge conflict no newer run starts at all), a commit with a skip instruction (`[skip ci]` and the like, or the "
    "trailer `skip-checks: true`), a "
    "newer commit pushed to a branch created before this rule, until `develop` is merged into it once, and a push that "
    "changes no file (an empty commit, or a forced push to a commit with the same tree)."
)
"""A review of another repository of the rule: the cancellers' exceptions, all five, where the cancel rule is stated
(the fifth is the path filter of ADR-957, addendum "No canceller run on a release commit": no loss of coverage stays
unstated)."""
MEASURING_EXCEPTION_RULE = (
    "The pull request of a measuring run is the second exception: the hub dispatches the light checks of exactly the "
    "head it wrote itself, without any review"
)
"""ADR-2852 points 16 and 17, in the same words in CONTRIBUTING and ADR-902."""
CI_START_SENTENCES: dict[str, tuple[str, ...]] = {
    "CONTRIBUTING.md": (
        "(2) the label `ci` does not lift that gate, and a new commit voids it until a Review 1 comment names the new "
        "head;",
        "(3) then only the light checks start automatically, a draft only with the label `ci`.",
        "(4) heavy suites never start automatically, only by hand",
        "(5) a newer commit cancels everything of the older one at once (the canceller `ci-cancel.yml`, one run per "
        "push whose jobs only call a skipped job and take no runner, ADR-957), and closing a pull request ends its "
        "runs the same way; a heavy suite a person started by hand on develop, staging or main runs to its end;",
        "The first exception to the Review 1 hold: the bot-opened release pull requests (`develop` -> `staging`, "
        "`staging` -> `main` from this repository's own branch) get no review comments by this repository's rule and "
        "keep their light checks without a Review 1 comment.",
        MEASURING_EXCEPTION_RULE,
        CANCEL_EXCEPTIONS_RULE,
        # the Review 1 definition of point 1: a bot's association never counts (Review 1 pass 6)
        "A Review 1 comment for the head is an issue comment on the pull request by an `OWNER`, `MEMBER`, "
        "`COLLABORATOR` or `CONTRIBUTOR` who is no bot (`user.type` is not `Bot`) and whose write access the gate "
        "checks through the permission API, or by an allowlisted platform App,",
    ),
    "docs/a38.md": (
        "The label `ci` does not lift the gate; a new commit voids it.",
        "In every repository a newer commit of a pull request cancels the runs of the older one.",
        "The runs of an older commit ([Start and budget of the checks](#start-and-budget-of-the-checks)) are cancelled "
        "here at once and without a runner (`ci-cancel.yml`, one run per "
        "push, [ADR-957](platform/adr/957-fewer-ci-runs-per-head.md)), apart from the "
        "five cases CONTRIBUTING.md states: the close of a pull request that GitHub reports as conflicting, a newer "
        "commit of a release pull request (the `pull_request` runs of `release source branch` and the release gate "
        "have no concurrency group and are never cancelled; with a merge conflict no newer run starts at all), a "
        "commit with a skip instruction "
        "(`[skip ci]` and the like, or the trailer `skip-checks: true`), a newer commit pushed to a branch created "
        "before this rule, until `develop` is merged into it once, and a push that changes no file (an empty commit, "
        "or a forced push to a commit with the same tree).",
        "A heavy suite a person started by hand on develop, staging or main runs to its end: a newer commit of that "
        "branch does not cancel it, and the suite reports on the commit it started on.",
        "A Review 1 comment for the head is an issue comment by an `OWNER`, `MEMBER`, `COLLABORATOR` or `CONTRIBUTOR` "
        "who is no bot (`user.type` is not `Bot`) and whose write access the gate checks through the permission API, "
        "or by an allowlisted platform App,",
    ),
    "docs/platform/adr/902-no-ci-before-review-1.md": (
        "The label `ci` does not lift that gate, and a new commit voids it.",
        "Then only the light checks start automatically (a draft only with the label `ci`); heavy suites only by hand; "
        "a newer commit cancels everything of the older one at once without a runner, apart from the five cases of "
        "section 1 point 3 (a conflicted close, a newer commit of a release pull request, a skip instruction, a push "
        "to a "
        "branch created before this rule, a push that changes no file); a heavy suite a person started by hand on "
        "develop, staging or main runs to its end; the deploy workflows keep their serialization.",
        "Only the bot-opened release pull requests keep their light checks without a Review 1 comment, and the head a "
        "measuring run wrote gets them from the hub without a review "
        "([ADR-2852](2852-the-hub-measures-develop-every-night.md) point 17).",
        "a newer commit cancels everything of the older one at once (apart from the five cases of section 1 point 3; a "
        "heavy suite a person started by hand on develop, staging or main runs to its end);",
        "The first exception to the Review 1 hold: the bot-opened release pull requests",
        MEASURING_EXCEPTION_RULE,
        CANCEL_EXCEPTIONS_RULE,
    ),
}
"""The CI start rule itself, pinned word for word in CONTRIBUTING and the ADR's summary: the label `ci` does not lift
the gate, a new commit voids it, a draft also needs `ci`, heavy suites only by hand, a newer commit cancels the older
one apart from the five cases of the cancellers' limits, and the release pull requests and the pull request of a
measuring run (ADR-2852) are the two exceptions to the Review 1 hold."""
EXCEPTION_WRONG = (
    "The only exception: the bot-opened",
    "The only exception are the bot-opened",
    "The one exception is the release pull request",
    "a newer commit cancels everything of the older one at once without a runner; the deploy",
    "a newer commit cancels everything of the older one at once; the deploy",
    # the fifth case (a push that changes no file, ADR-957 addendum "No canceller run on a release commit")
    "cancels nothing in four cases",
    "apart from the four cases",
)
"""A review of another repository of the rule: no text names fewer exceptions than the cancellers' limits list, or calls
the release pull
requests the one exception of the whole rule."""


@pytest.mark.parametrize(
    "relative", ["docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md", "docs/a38.md"]
)
def test_no_text_names_fewer_exceptions_than_the_cancellers_limits(relative: str) -> None:
    text = _doc(relative)
    assert [wrong for wrong in EXCEPTION_WRONG if normal(wrong) in text] == []


@pytest.mark.parametrize(
    ("relative", "sentence"),
    [(relative, sentence) for relative, sentences in CI_START_SENTENCES.items() for sentence in sentences],
)
def test_the_ci_start_rule_is_stated_word_for_word(relative: str, sentence: str) -> None:
    assert normal(sentence) in _doc(relative)


@pytest.mark.parametrize(
    "relative",
    ["docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md", "docs/a38.md", "docs/a38-guard.md"],
)
def test_the_docs_state_the_private_member_rule(relative: str) -> None:
    assert normal(ASSOC_RULE) in _doc(relative)
    assert normal(APP_RULE) in _doc(relative)


@pytest.mark.parametrize(
    "relative", ["docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md", "docs/a38.md"]
)
def test_the_docs_state_that_a_moved_head_fails_closed(relative: str) -> None:
    assert normal(RACE_RULE) in _doc(relative)


RACE_COST_RULE = (
    "The failed run of that race is no cancelled run: it completes as `failure`, so the guard's `workflow_run` branch "
    "starts one guard job for it (a standard runner, at most 4 minutes, the guard's timeout for a pull request's "
    "run), which reads the pull request and builds or tests nothing; that job is part of the accepted cost of the "
    "race."
)
"""Review 1 pass 6 (2): the race of a moved head also costs one guard job."""


def _comments(relative: str) -> str:
    """The comment text of a workflow file, without the `#` of each line."""
    lines = (ROOT / relative).read_text(encoding="utf-8").splitlines()
    return normal(" ".join(line.lstrip()[1:] for line in lines if line.lstrip().startswith("#")))


@pytest.mark.parametrize("relative", ["docs/platform/adr/902-no-ci-before-review-1.md", "docs/a38-guard.md"])
def test_the_docs_state_the_guard_job_of_the_race(relative: str) -> None:
    assert normal(RACE_COST_RULE) in _doc(relative)


def test_the_gate_header_states_the_guard_job_of_the_race() -> None:
    assert normal(RACE_COST_RULE) in _comments(f".github/workflows/{GATE_FILE}")


def test_the_race_cost_matches_the_guard_timeout() -> None:
    """The 4 minutes of the race's guard job are the guard's timeout for a pull request's run, as the consumer example
    has it (this repository removed its guard, ADR-871 section 7 phase 3; the repositories that run it copy the
    example)."""
    timeout = str(load(EXAMPLES / "a38-guard.yml")["jobs"]["guard"]["timeout-minutes"])
    assert timeout.endswith("&& 45 || 4 }}")


def test_the_adr_names_the_race_cost_among_the_consequences() -> None:
    consequences = _doc("docs/platform/adr/902-no-ci-before-review-1.md").split("## Consequences", 1)[1]
    assert normal(RACE_CONSEQUENCE) in consequences


RACE_CONSEQUENCE = (
    "A head pushed in the race between the gate's check and its dispatch costs seconds of a runner for each failed "
    "light job and one guard job of at most 4 minutes for each failed completion; nothing else runs for it while the "
    "new tip keeps the fail-closed first step."
)
WORKFLOW_CHANGE_LIMIT = (
    "Two limits hold for every claim of this rule. First, a pull request's own changes to workflow files take effect "
    "before Review 1. A commit that adds or changes a workflow with a `pull_request` or `push` trigger starts that "
    "workflow on a runner before any review, and a run dispatched in the race between the gate's check and its "
    "dispatch runs the workflow file of the new tip, so the race costs only seconds of a runner while that tip keeps "
    "the fail-closed first step. Changes to workflow files therefore need a person's review, as ADR-692 said; the "
    "tests of this rule check the workflow files of a head, not what an unreviewed head runs."
)
"""Review 1 of #902 (D2): the absolute claims are false for a pull request that changes its own workflow files."""
STALE_MERGE_LIMIT = (
    "Second, the stale merge commit of an older branch: the `pull_request` runs of a pull request use the workflow "
    "files of the merge commit GitHub computed for it, which can still hold the old workflow files for a while after "
    "this rule reached `develop`, so an event of a pull request from a branch created before this rule can start the "
    "old workflows on a runner before any review until GitHub recomputes the merge commit (a new push to the branch, "
    "or `develop` taken in); remedy: take `develop` into such a branch once."
)
"""Follow-up of #902: agent#907 got a run of `a38 pr event` on `ready_for_review` (run 48672551570) after #902 was
merged, from the old workflow files of a merge commit GitHub had not yet recomputed against the new develop."""
STALE_MERGE_CONSEQUENCE = (
    "No pull request takes a runner or a platform VM before its Review 1 comment, apart from skipped jobs, the "
    "release pull requests, a pull request's own changes to workflow files and the stale merge commit of an older "
    "branch's pull request (the limits below)."
)
WORKFLOW_CHANGE_COMMENT = (
    "The limit of ADR-902: a pull request's own changes to workflow files take effect before Review 1. A commit that "
    "adds or changes a workflow with a pull_request or push trigger starts it on a runner before any review, and a run "
    "dispatched in the race runs the workflow file of the new tip, so the fail-closed first step holds only while that "
    "tip keeps it. Changes to workflow files need a person's review."
)
KONZEPT_ADR_902 = (
    "**Seit 2026-12-10 [ADR-902](adr/902-no-ci-before-review-1.md)** (Anordnung des Owners, verbindlich, "
    "„No CI before Review 1“; ersetzt die Startteile von ADR-889: dass das Label `ci` oder ein Pull Request, der "
    "kein Entwurf ist, die leichten Prüfungen startet, und dass die Plattform nur die aufwendigen Prüfungen bis zum "
    "Review 1 anhält): auf einem Pull Request startet kein Lauf mit Runner, bevor ein Review-1-Kommentar seinen "
    "aktuellen Head nennt"
)
KONZEPT_LIMIT = (
    "Zwei Grenzen: Erstens wirken eigene Änderungen eines Pull Requests an Workflow-Dateien schon vor dem Review 1 "
    "(ein neuer oder geänderter Workflow mit `pull_request`- oder `push`-Auslöser startet sofort, ein im Wettlauf "
    "gestarteter Lauf nutzt die Workflow-Datei des neuen Heads); Änderungen an Workflow-Dateien brauchen deshalb das "
    "Review einer Person. Zweitens nutzen die `pull_request`-Läufe eines Pull Requests die Workflow-Dateien des "
    "Merge-Commits, den GitHub für ihn berechnet hat; dieser kann eine Zeit lang nach dem Eintreffen der Regel auf "
    "`develop` noch die alten Workflow-Dateien enthalten, sodass ein Ereignis des Pull Requests eines Branches, der "
    "vor der Regel entstand, die alten Workflows starten kann, bis GitHub den Merge-Commit neu berechnet (ein neuer "
    "Push auf den Branch oder `develop` übernommen); Abhilfe: `develop` einmal in einen solchen Branch übernehmen."
)
KONZEPT_ONE_LIMIT_WRONG = "Grenze: eigene Änderungen"
"""E-59 named only the first limit before the follow-up of #902."""
KONZEPT_SUPERSEDED = (
    "ersetzt ADR-823; ihre Startteile sind durch ADR-902 ersetzt, siehe unten",
    "nur noch für die aufwendigen Prüfungen (durch ADR-902 ersetzt)",
)
"""Review 1 of #902 (D1): KONZEPT E-59 states ADR-902 and marks the start parts of ADR-889 as superseded."""


def _adr_parts() -> dict[str, str]:
    """The summary, point 1 of section 1 and the consequences of ADR-902, each whitespace-normalised."""
    text = (ROOT / "docs/platform/adr/902-no-ci-before-review-1.md").read_text(encoding="utf-8")
    # the summary entry with its continuation lines (one sentence per line, ADR-1040)
    summary = text.split("\n- Summary:", 1)[1].split("\n\n", 1)[0]
    section = text.split("### 1. GitHub Actions of this repository", 1)[1]
    point_1 = section.split("\n1. **Light workflows**", 1)[1].split("\n2. **The gate**", 1)[0]
    return {
        "summary": normal(summary),
        "point 1": normal(point_1),
        "consequences": normal(text.split("## Consequences", 1)[1]),
    }


@pytest.mark.parametrize("part", ["summary", "point 1", "consequences"])
def test_the_adr_states_the_limit_of_a_pull_request_s_own_workflow_changes(part: str) -> None:
    assert normal(WORKFLOW_CHANGE_LIMIT) in _adr_parts()[part]


@pytest.mark.parametrize("relative", ["CONTRIBUTING.md", "docs/a38.md"])
def test_the_docs_state_the_limit_of_a_pull_request_s_own_workflow_changes(relative: str) -> None:
    assert normal(WORKFLOW_CHANGE_LIMIT) in _doc(relative)


@pytest.mark.parametrize("part", ["summary", "point 1", "consequences"])
def test_the_adr_states_the_limit_of_an_older_branch_s_stale_merge_commit(part: str) -> None:
    """The second limit follows the first one wherever the ADR states its limits."""
    assert normal(f"{WORKFLOW_CHANGE_LIMIT} {STALE_MERGE_LIMIT}") in _adr_parts()[part]


@pytest.mark.parametrize("relative", ["CONTRIBUTING.md", "docs/a38.md"])
def test_the_docs_state_the_limit_of_an_older_branch_s_stale_merge_commit(relative: str) -> None:
    assert normal(f"{WORKFLOW_CHANGE_LIMIT} {STALE_MERGE_LIMIT}") in _doc(relative)


def test_the_adr_names_the_stale_merge_commit_among_the_exceptions() -> None:
    assert normal(STALE_MERGE_CONSEQUENCE) in _adr_parts()["consequences"]


@pytest.mark.parametrize("name", sorted(LIGHT_FILES))
def test_the_light_workflows_state_the_limit_of_workflow_changes(name: str) -> None:
    assert normal(WORKFLOW_CHANGE_COMMENT) in _comments(f"{WF}{name}")


def test_konzept_e_59_states_adr_902_and_supersedes_the_start_parts_of_adr_889() -> None:
    konzept = _doc("docs/platform/KONZEPT.md")
    e59 = konzept.split('<a id="e-59"></a>', 1)[1].split('<a id="e-60"></a>', 1)[0]
    for text in (KONZEPT_ADR_902, KONZEPT_LIMIT, *KONZEPT_SUPERSEDED):
        assert normal(text) in e59, text
    assert KONZEPT_ONE_LIMIT_WRONG not in e59


WHERE_RULE = (
    "Which files a workflow runs from decides when it acts: the gate (`issue_comment`) and the guard "
    "(`issue_comment`, `workflow_run`, `schedule`) run from the workflow files of the default branch, so they act "
    "once this change is on `develop`; the cancellers (`push`, `pull_request` `closed`) and the light workflows run "
    "from the files of the event's commit - the pushed commit, or the pull request's merge commit - so the close of a "
    "pull request runs the cancellers of the merge commit GitHub computed for it, which carries `develop`'s once "
    "GitHub computed it against `develop` with this rule, while a push fires a canceller only once the branch carries "
    "it, that is once it has taken `develop` (Old branches)."
)
"""Review 1 pass 6 (6): only the gate and the guard run from the default branch."""
SKIP_RULE = (
    "A commit message with `[skip ci]`, `[ci skip]`, `[no ci]`, `[skip actions]` or `[actions skip]`, or with the "
    "trailer `skip-checks: true` or `skip-checks:true`, starts no `push` and no `pull_request` workflow for that "
    "commit (a dispatch and the gate are not skipped): in a push it skips that "
    "push's cancellers, so the runs of the older commit go on, and in the head commit of a pull request it also skips "
    "the pull request's `pull_request` runs, the canceller of its close included, so closing such a pull request "
    "cancels nothing. Such markers must not be used on a branch of this repository."
)
"""A review of another repository of the rule (1): every skip instruction GitHub knows ('Skipping workflow runs'), in a
push and in the head
commit of a pull request."""
OLD_BRANCH_CANCEL_RULE = (
    "A branch created before this rule carries no cancellers until `develop` is merged into it once, so until then a "
    "newer commit pushed to it cancels no run a person started by hand on it; the close of its pull request does "
    "cancel such a run, since the cancellers of the close run from the merge commit and join the same group "
    "(`<workflow name>-refs/heads/<branch>`), unless the pull request has a merge conflict or its merge commit still "
    "holds the old workflow files. The gate dispatches nothing for such a branch."
)
GUARD_OLD_BRANCH_CANCEL_RULE = (
    "Such a branch carries no cancellers until the default branch is merged into it once, so until then a newer "
    "commit pushed to it cancels no run a person started by hand on it; the close of its pull request does cancel "
    "such a run, since the cancellers of the close run from the merge commit and join the same group, unless the "
    "pull request has a merge conflict or its merge commit still holds the old workflow files. The gate dispatches "
    "nothing for such a branch."
)
OLD_BRANCH_CLOSE_WRONG = (
    "the old group names of its light workflows",
    "neither a newer commit nor the close of its pull request cancels",
    "in an old group",
    "starts no workflow for that commit",
)
"""Review 1 at 6d03e219: the base groups of a run started by hand on an older branch are the ones the close's
cancellers join (`test-refs/heads/<branch>`, `platform-static-refs/heads/<branch>`), so the close does cancel it; a skip
instruction skips only `push` and `pull_request` workflows."""


def test_the_base_groups_of_a_run_started_by_hand_are_the_close_canceller_s() -> None:
    """Evidence for the corrected limit: every target's group on a branch is `<workflow name>-<ref>` (the base files
    key the light workflows by `github.event.pull_request.number || github.ref`, the heavy suites by `github.ref`; a
    dispatch has no pull request number), and the canceller of a close keys a same-repository branch by
    `refs/heads/<head_ref>`, so both name `<workflow name>-refs/heads/<branch>`."""
    workflows = committed()
    for target in sorted(CANCEL_TARGETS):
        assert _resolved_group(workflows[target]) == f"{workflows[target]['name']}-${{{{ github.ref }}}}"
        assert "format('refs/heads/{0}', github.head_ref)" in canceller_group(workflows, target)


@pytest.mark.parametrize(
    "relative",
    ["docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md", "docs/a38.md", "docs/a38-guard.md"],
)
def test_no_text_says_that_the_close_of_an_older_branch_cancels_nothing(relative: str) -> None:
    text = _doc(relative)
    assert [wrong for wrong in OLD_BRANCH_CLOSE_WRONG if wrong in text] == []


LIMIT_WRONG = (
    "starts no `push` workflow, so the cancellers do not fire",
    "its former paths",
    "no longer from every pull request event",
    "no longer has one",
)
EARLIER_STATE = re.compile(r"\b(?:former|formerly|used to|previously)\b|\bno longer (?!the )", re.IGNORECASE)
"""Earlier-state wording; "no longer the tip of the branch" describes a present state and stays."""


@pytest.mark.parametrize("relative", ["docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md"])
def test_the_docs_state_that_an_old_branch_cancels_nothing_until_it_took_develop(relative: str) -> None:
    text = _doc(relative)
    assert normal(OLD_BRANCH_CANCEL_RULE) in text
    assert [wrong for wrong in LIMIT_WRONG if wrong in text] == []


def test_the_guard_docs_state_the_skip_markers_and_the_old_branch_cancel_limit() -> None:
    text = _doc("docs/a38-guard.md")
    assert normal(SKIP_RULE) in text
    assert normal(GUARD_OLD_BRANCH_CANCEL_RULE) in text


def _present_state_texts() -> dict[str, str]:
    """The texts of this rule that describe the present state: ADR-902 from its decision on (its context and status
    line record the history), the CI bullet of CONTRIBUTING and the comments of the rule's workflow files."""
    adr = (ROOT / "docs/platform/adr/902-no-ci-before-review-1.md").read_text(encoding="utf-8")
    contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    ci_bullet = next(line for line in contributing.splitlines() if "**Pull request CI on GitHub**" in line)
    texts = {"ADR-902 decision and consequences": adr.split("## Decision", 1)[1], "CONTRIBUTING CI bullet": ci_bullet}
    for relative in TOUCHED_WORKFLOWS:
        texts[relative] = _comments(relative)
    return texts


def test_the_present_state_texts_use_no_earlier_state_wording() -> None:
    found = {name: EARLIER_STATE.findall(text) for name, text in _present_state_texts().items()}
    assert {name: hits for name, hits in found.items() if hits} == {}


def test_the_adr_states_where_the_workflows_run_from() -> None:
    consequences = _doc("docs/platform/adr/902-no-ci-before-review-1.md").split("## Consequences", 1)[1]
    assert normal(WHERE_RULE) in consequences


@pytest.mark.parametrize(
    "relative", ["docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md", "docs/a38-guard.md"]
)
def test_the_docs_forbid_skip_markers(relative: str) -> None:
    assert normal(SKIP_RULE) in _doc(relative)


GUARD_RELEASE_RULE = "a completed `pull_request` run of a fork or of any other head starts no guard job"
"""Review 1 pass 7 (1): the guard's `pull_request` branch is the release pull requests' only."""
HEAVY_CANCEL_RULE = (
    "A push to develop, staging or main starts no canceller run (its trigger leaves out exactly these three branches "
    "and `gh-readonly-queue/**`), so it shows no cancel check and cancels nothing "
    "through a canceller, because the push runs of these branches are the light checks themselves and a heavy suite a "
    "person started there runs to its end and reports on the commit it started on."
)
"""Review 1 pass 7 (2); a heavy suite started by hand on develop, staging or main is no longer cancelled by the next
push there (ADR-957, addenda): since the second addendum the trigger leaves those pushes out."""
LIGHT_PUSH_REPLACE_RULE = (
    "New pushes to `develop`, `staging` and `main` cancel the older light runs of their branch, queued or running, "
    "through the light workflow's own group. Only the release head's own results count, and a cancelled run is no "
    "success."
)
PER_HEAD_WRONG = (
    "a group of its own per head",
    "every head of `develop` goes on to its end",
    "every head goes on to its end",
    "every head keeps its own run to its end",
    "every head keeps its own light run",
    "no later merge replaces or cancels",
)
"""The superseded exception of develop (ADR-957, addendum "A newer head of develop cancels the light runs of older
heads"): the light run of every head went on to its end."""
HEAVY_CANCEL_WRONG = (
    "ends with the next commit of that branch",
    "A heavy suite's canceller job also cancels on a push to develop",
    "the heavy suites' jobs cancel there as well",
    "a newer commit of that branch cancels it.",
    "a newer commit of the branch cancels them",
    "A push to develop, staging or main cancels nothing",
    "-none-<run id>",
    "the canceller runs on a push of every branch but the merge queue's",
    "runs on a push to every branch but the merge queue's",
)
"""The superseded rules: a push to develop, staging or main cancelled a heavy suite started there, and later started a
canceller run whose jobs took a group of their own (`<name>-none-<run id>`); and the false claim that such a push
cancels nothing at all (its newer light push run replaces the older one)."""
CONFLICT_CLOSE_RULE = (
    "Closing a pull request that GitHub reports as conflicting cancels nothing: GitHub starts no `pull_request` run "
    "for a pull request with a merge conflict, the close included, so no canceller runs and the runs of its last "
    "head go on until they end or a person cancels them (`gh run cancel <run id>`)."
)
"""The exception of a closed pull request with a merge conflict."""


@pytest.mark.parametrize("relative", ["docs/platform/adr/902-no-ci-before-review-1.md", "docs/a38-guard.md"])
def test_the_docs_state_that_only_release_pull_request_runs_start_the_guard(relative: str) -> None:
    assert normal(GUARD_RELEASE_RULE) in _doc(relative)


@pytest.mark.parametrize("relative", ["docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md"])
def test_the_docs_state_the_heavy_cancellers_and_the_conflict_exception(relative: str) -> None:
    assert normal(HEAVY_CANCEL_RULE) in _doc(relative)
    assert normal(LIGHT_PUSH_REPLACE_RULE) in _doc(relative)
    assert normal(CONFLICT_CLOSE_RULE) in _doc(relative)


@pytest.mark.parametrize(
    "relative",
    [
        "docs/platform/adr/902-no-ci-before-review-1.md",
        "CONTRIBUTING.md",
        "docs/a38.md",
        "docs/pull-request-lifecycle.md",
        TESTING_SPEC,
        *(f"{WF}{name}" for name in sorted(LIGHT_FILES)),
    ],
)
def test_no_text_says_that_the_light_run_of_an_older_head_of_develop_goes_on(relative: str) -> None:
    text = normal((ROOT / relative).read_text(encoding="utf-8").replace("\n# ", " "))
    assert [wrong for wrong in PER_HEAD_WRONG if wrong in text] == []


@pytest.mark.parametrize(
    "relative",
    [
        "docs/platform/adr/902-no-ci-before-review-1.md",
        f"docs/platform/adr/{ADR_957}",
        "CONTRIBUTING.md",
        "docs/a38.md",
        f".github/workflows/{CANCEL_FILE}",
        f".github/workflows/{RELEASE_GATE_FILE}",
    ],
)
def test_no_text_says_that_a_push_of_a_long_lived_branch_cancels_a_heavy_suite(relative: str) -> None:
    text = normal((ROOT / relative).read_text(encoding="utf-8").replace("\n# ", " "))
    assert [wrong for wrong in HEAVY_CANCEL_WRONG if normal(wrong) in text] == []
    assert "A push to staging cancels them" not in text


@pytest.mark.parametrize("target", sorted(CANCEL_TARGETS))
def test_each_canceller_job_takes_the_key_that_spares_the_long_lived_branches(target: str) -> None:
    assert triggers(load(WORKFLOWS / CANCEL_FILE))["push"] == CANCEL_PUSH
    assert normal(canceller_group(committed(), target)).endswith("-" + normal(CANCEL_KEY))


def test_a_feature_push_starts_one_canceller_run_without_a_runner() -> None:
    """ADR-957: one workflow on `push` of a feature branch (the canceller) instead of one per target, and none of its
    jobs takes a runner: each only calls `ci-cancel-nothing.yml`, whose one job is skipped."""
    workflows = committed()

    def feature_push(data: dict[Any, Any]) -> bool:
        on = triggers(data)
        push = on.get("push")
        spec = push if isinstance(push, dict) else {}
        branches = spec.get("branches")
        long_lived_only = isinstance(branches, list) and set(branches) <= BRANCHES and "branches-ignore" not in spec
        return "push" in on and not long_lived_only

    assert [name for name, data in sorted(workflows.items()) if feature_push(data)] == [CANCEL_FILE]
    for name in (CANCEL_FILE, *CANCEL_LINKS):
        assert all(_takes_no_runner(job) for job in workflows[name]["jobs"].values()), name
    assert all(job.get("if") is False for job in workflows[CANCEL_NOTHING]["jobs"].values())


def test_the_canceller_lists_one_check_through_its_chain() -> None:
    """ADR-957, addendum "One canceller row": the canceller's run follows one chain of calls from `ci-cancel.yml`
    through one link per target, heavy suites first, to `ci-cancel-nothing.yml`; only that skipped job lists a check, so
    a head shows one canceller row (shown on #2526 at 1bc6fda0) instead of one per target, and the chain stays within
    the ten workflows GitHub nests."""
    workflows = committed()
    name, order, rows = CANCEL_FILE, [], []
    while name != CANCEL_NOTHING:
        job = workflows[name]["jobs"][CANCEL_JOB]
        rows.append(job["name"])
        if name in CANCEL_LINKS:
            order.append(CANCEL_LINKS[name])
        name = job["uses"].removeprefix("./.github/workflows/")
    assert order == list(CANCEL_CHAIN)
    assert [target for target in order if target in HEAVY_SUITES] == order[: len(HEAVY_SUITES)]
    assert len(rows) + 1 <= 10
    leaves = list(workflows[CANCEL_NOTHING]["jobs"].values())
    assert len(leaves) == 1
    assert leaves[0]["if"] is False
    row = " / ".join([*rows, leaves[0]["name"]])
    assert row == (
        "cancel older runs / test / platform-runner / platform-web / platform-web-e2e / platform-static / "
        "platform-pr-check / nothing to run"
    )


GATE_PIN_RULE = (
    "The gate's step is pinned exactly: its name, shell and env by equality and its whole script by the SHA-256 of "
    "its exact text in `tests/platform/test_ci_start_rule.py`, so no line of it - its light-workflow list, its one "
    "dispatch, its checks of the review, the draft, the state and the head - changes without the owner's review and "
    "a new pin; tests run the pinned script with a fake `gh` for its behaviour. The script holds no `${{` at all: "
    "every value of the event reaches it through the step's `env`, so no text of a comment, a title or a branch name "
    "ever becomes code."
)
"""A review of another repository of the rule: partial checks of the gate's script were bypassable; the whole step is
pinned."""


@pytest.mark.parametrize("relative", ["docs/platform/adr/902-no-ci-before-review-1.md", "CONTRIBUTING.md"])
def test_the_docs_state_that_the_gate_is_pinned_exactly(relative: str) -> None:
    assert normal(GATE_PIN_RULE) in _doc(relative)


def test_the_gate_pin_covers_the_script_the_behaviour_tests_run() -> None:
    """The behaviour tests run exactly the pinned script."""
    script = load(WORKFLOWS / GATE_FILE)["jobs"][GATE_JOB]["steps"][0]["run"]
    assert hashlib.sha256(script.encode("utf-8")).hexdigest() == GATE_SCRIPT_SHA256


TOUCHED_WORKFLOWS = (
    *(f".github/workflows/{name}" for name in sorted(LIGHT_FILES)),
    f".github/workflows/{GATE_FILE}",
    *(f".github/workflows/{name}" for name in sorted(CANCELLERS)),
    ".github/workflows/platform-release-source.yml",
    f".github/workflows/{RELEASE_GATE_FILE}",
    "examples/a38-guard.yml",
    "examples/a38-pr-event.yml",
)
"""The workflow files this rule wrote or changed."""


@pytest.mark.parametrize("relative", TOUCHED_WORKFLOWS)
def test_the_workflow_files_of_the_rule_are_tidy(relative: str) -> None:
    """No trailing whitespace, and no comment line over 120 characters."""
    for number, line in enumerate((ROOT / relative).read_text(encoding="utf-8").splitlines(), start=1):
        assert line == line.rstrip(), f"{relative}:{number}: trailing whitespace"
        if line.lstrip().startswith("#"):
            assert len(line) <= 120, f"{relative}:{number}: comment line of {len(line)} characters"


@pytest.mark.parametrize("relative", ["examples/a38-guard.yml"])
def test_the_guard_s_concurrency_comment_names_both_markers_and_the_app(relative: str) -> None:
    comment = _comments(relative)
    idle = comment[comment.index("A run with nothing to do") :]
    for part in ("review or local-report marker", "OWNER, MEMBER, COLLABORATOR or CONTRIBUTOR", "dfx-agent[bot]"):
        assert part in idle, part


def test_the_guard_docs_name_both_markers_and_the_app_for_the_idle_group() -> None:
    text = _doc("docs/a38-guard.md")
    idle = text[text.index("A run with nothing to do gets an `idle` group") :].split("Its manual dispatch", 1)[0]
    for part in (
        "`<!-- A38-REVIEW:v1 -->`",
        "`<!-- DFX-LOCAL-CI:v1 -->`",
        "`dfx-agent[bot]`",
        "a comment of that App is kept",
    ):
        assert part in idle, part


def test_the_adr_states_that_a_closed_pull_request_ends_its_runs() -> None:
    assert normal(CLOSE_RULE) in _doc("docs/platform/adr/902-no-ci-before-review-1.md")
    assert normal(RELEASE_CLOSE_RULE) in _doc("docs/platform/adr/902-no-ci-before-review-1.md")


RELEASE_CLOSE_RULE = (
    "Closing a release pull request, a pull request from a fork or any other pull request whose head is "
    "`develop`, `staging` or `main` cancels only that pull request's own runs (the group of its "
    "`pull_request` runs, keyed by `refs/pull/<n>/merge` built from its number, also when it was merged and "
    "`github.ref` is its base branch), never the push runs of its head or its base."
)
CONTRIBUTING_CLOSE_RULE = (
    "The canceller of a close keys a pull request whose head is `develop`, `staging` or `main` or a fork's branch by "
    "its own `refs/pull/<n>/merge`, built from its number, also when it was merged and `github.ref` is its base "
    "branch, so it never cancels the push runs of a long-lived branch."
)
"""Review 1 at c70fff37: `github.ref` of a pull request closed by its merge is its base branch (GitHub's docs), so a
fallback to `github.ref` let a merged release, fork or back-merge pull request join the base's push group."""
CANCELLER_NOTE = (
    "(the group of its pull_request runs, refs/pull/<n>/merge, keyed by its number also when it was merged and "
    "github.ref is its base branch), never the push runs of its head or its base."
)


CONCURRENCY_RULE = (
    "A concurrency group holds one running and one pending run: a newly queued run of the group replaces the pending "
    "one, and `cancel-in-progress: false` protects only the run in progress. So in the groups with "
    "`cancel-in-progress: false` (the guard, `auto-release-pr`) a run in progress is never cancelled, a newer run "
    "replaces a waiting one of the same group, and the newest run decides; the deploy workflows (`agent-core-dev`, "
    "`agent-core-prd`) keep their serialization as it is, which today is no concurrency group at all."
)
GUARD_CONCURRENCY_RULE = (
    "A guard run in progress is never cancelled (`cancel-in-progress: false` protects only the run in progress); a "
    "newer run of the group replaces the one that waits, and the newest run decides."
)
"""A review of another repository of the rule: GitHub keeps one running and one pending run per group, and a newly
queued run cancels the pending one, so no serialized, deploy or guard run is 'never cancelled' while it waits."""


def never_cancelled_claims(text: str) -> list[str]:
    """Sentences that call a deploy, serialized or guard run never cancelled (passive: the run is the one cancelled;
    "the guard never cancels" a run is the guard's own action and stays) without limiting it to the run in progress,
    and every 'queues and never cancels'."""
    found = []
    for sentence in re.split(r"(?<=[.;:])\s+", normal(text)):
        lower = sentence.lower()
        passive = (
            re.search(r"\bnever (?:be |get |gets )?cancelled\b", lower)
            and re.search(r"\b(?:deploy|serializ|guard)", lower)
            and "in progress" not in lower
        )
        if passive or re.search(r"queues? and never cancel", lower):
            found.append(sentence)
    return found


@pytest.mark.parametrize(
    ("relative", "sentence"),
    [
        ("docs/platform/adr/902-no-ci-before-review-1.md", CONCURRENCY_RULE),
        ("CONTRIBUTING.md", CONCURRENCY_RULE),
        ("docs/a38-guard.md", GUARD_CONCURRENCY_RULE),
    ],
)
def test_the_docs_state_what_a_concurrency_group_keeps(relative: str, sentence: str) -> None:
    assert normal(sentence) in _doc(relative)


@pytest.mark.parametrize(
    "relative",
    [
        "docs/platform/adr/902-no-ci-before-review-1.md",
        "CONTRIBUTING.md",
        "docs/a38.md",
        "docs/a38-guard.md",
        "docs/platform/spec/07-testing.md",
        ".github/a38.json",
        *(f"{WF}{name}" for name in ("auto-release-pr.yaml", GATE_FILE)),
        "examples/a38-guard.yml",
    ],
)
def test_no_text_says_that_a_waiting_serialized_run_is_never_cancelled(relative: str) -> None:
    assert never_cancelled_claims((ROOT / relative).read_text(encoding="utf-8")) == []


@pytest.mark.parametrize(
    ("sentence", "claims"),
    [
        ("The deploy workflows queue and never cancel.", True),
        ("A guard run is never cancelled.", True),
        ("A serialized run is never cancelled.", True),
        ("Deleting a hold is no exception to the rule that the guard never cancels:", False),
        ("A guard run in progress is never cancelled; a newer run replaces the one that waits.", False),
        ("The close never cancels the push runs of a long-lived branch.", False),
    ],
)
def test_the_never_cancelled_check(sentence: str, claims: bool) -> None:
    assert bool(never_cancelled_claims(sentence)) is claims


def test_contributing_and_the_cancellers_state_the_number_key_of_a_close() -> None:
    assert normal(CONTRIBUTING_CLOSE_RULE) in _doc("CONTRIBUTING.md")
    assert normal(CANCELLER_NOTE) in _comments(f"{WF}{CANCEL_FILE}")


class _Context:
    """`github.*` of a run as a nested attribute object for `evaluate`."""

    def __init__(self, values: dict[str, Any]) -> None:
        for key, value in values.items():
            setattr(self, key, _Context(value) if isinstance(value, dict) else value)


def evaluate(group: str, github: dict[str, Any]) -> str:
    """The value GitHub gives a concurrency group of the forms in these workflows: literal text around one `${{ }}`
    expression of `&&`, `||`, `==`, `!=`, single-quoted strings, `format()` and `github.*` (the operators return their
    operands, as in GitHub's expressions and in Python's `and`/`or`)."""
    match = re.fullmatch(r"(.*?)\$\{\{(.*)\}\}(.*)", normal(group))
    assert match, group
    expression = match.group(2).replace("&&", " and ").replace("||", " or ")
    assert not re.search(r"(?<![=!])!(?!=)", expression), expression  # no negation in these keys

    def fmt(text: str, *args: Any) -> str:
        for index, arg in enumerate(args):
            text = text.replace("{%d}" % index, str(arg))  # noqa: UP031 - GitHub's own placeholder syntax
        return text

    value = eval(expression.replace("format(", "fmt("), {"__builtins__": {}}, {"github": _Context(github), "fmt": fmt})
    return f"{match.group(1)}{value}{match.group(3)}"


REPO = "DFXswiss/agent"


def _closed(number: int, head: str, base: str, head_repo: str = REPO, *, merged: bool = False) -> dict[str, Any]:
    """`github` of a `pull_request` `closed` run. Its ref is the pull request's merge ref, but for a pull request closed
    by its merge it is the base branch (GitHub's docs: "If a pull request was closed as a result of being merged, it
    will be the fully qualified ref of the branch it was merged into")."""
    return {
        "event_name": "pull_request",
        "ref": f"refs/heads/{base}" if merged else f"refs/pull/{number}/merge",
        "head_ref": head,
        "base_ref": base,
        "repository": REPO,
        "run_id": 99,
        "event": {"pull_request": {"number": number, "merged": merged, "head": {"repo": {"full_name": head_repo}}}},
    }


CLOSE_CASES = [
    (5, "develop", "staging", REPO, "own"),  # release pull requests
    (6, "staging", "main", REPO, "own"),
    (9, "feature", "develop", "someone/agent", "own"),  # a fork's pull request
    (8, "main", "develop", REPO, "own"),  # a back-merge
    (11, "feature", "develop", REPO, "branch"),  # a feature branch of this repository
]
"""Closed pull requests: `own` keys by `refs/pull/<n>/merge` (the pull request's own runs), `branch` by its head branch
(the runs the gate dispatched there)."""


@pytest.mark.parametrize("merged", [False, True], ids=["closed", "merged"])
@pytest.mark.parametrize("target", sorted(CANCEL_TARGETS))
@pytest.mark.parametrize(("number", "head", "base", "head_repo", "key"), CLOSE_CASES)
def test_a_closed_or_merged_pull_request_never_joins_a_push_group_of_its_base_or_its_head(
    *, target: str, number: int, head: str, base: str, head_repo: str, key: str, merged: bool
) -> None:
    """Review 1 at c70fff37: a merged release, fork or back-merge pull request keyed by `github.ref` joined its base's
    push group (`platform-static-refs/heads/staging`) and could cancel the push run of the new commit there."""
    workflows = committed()
    group = _resolved_group(workflows[target]) or ""
    canceller = evaluate(
        canceller_group(workflows, target),
        _closed(number, head, base, head_repo, merged=merged),
    )
    assert canceller != evaluate(group, _run_on(f"refs/heads/{base}", "push"))
    if head in BRANCHES or head_repo != REPO:
        assert canceller != evaluate(group, _run_on(f"refs/heads/{head}", "push"))
    expected = f"refs/pull/{number}/merge" if key == "own" else f"refs/heads/{head}"
    run = "pull_request" if key == "own" else "workflow_dispatch"
    assert canceller == evaluate(group, _run_on(expected, run))


@pytest.mark.parametrize("name", sorted(LIGHT_FILES))
def test_a_newer_head_of_a_branch_cancels_the_light_runs_of_older_heads(name: str) -> None:
    """ADR-957, addendum "A newer head of develop cancels the light runs of older heads": every head of a branch shares
    the group of its ref, develop included, and the newer run cancels the older one, queued or running. A start by hand
    is in the same group. No push of another branch, by its canceller either, leads into the group of develop, but one
    whose name differs only in case (GitHub compares group names without case; ADR-902 forbids such names)."""
    group = committed()[name]["concurrency"]["group"]
    assert committed()[name]["concurrency"]["cancel-in-progress"] is True

    def key(ref: str, event: str, sha: str) -> str:
        return evaluate(group, _run_on(f"refs/heads/{ref}", event, sha))

    for ref, event in (("develop", "push"), ("staging", "push"), ("main", "push"), ("feature", "workflow_dispatch")):
        older, newer = key(ref, event, "a" * 40), key(ref, event, "b" * 40)
        assert older == newer == f"{name.removesuffix('.yml')}-refs/heads/{ref}"
        assert key(ref, "workflow_dispatch", "b" * 40) == newer
    for branch in ("feature", "develop-x", "develop/x"):
        pushed = evaluate(canceller_group(committed(), name), _run_on(f"refs/heads/{branch}", "push"))
        assert key("develop", "push", "a" * 40) not in {key(branch, "workflow_dispatch", "a" * 40), pushed}


def _run_on(ref: str, event: str, sha: str = "c" * 40) -> dict[str, Any]:
    return {
        "event_name": event,
        "ref": ref,
        "sha": sha,
        "head_ref": "",
        "base_ref": "",
        "repository": REPO,
        "run_id": 1,
        "event": {},
    }


@pytest.mark.parametrize("name", sorted(LIGHT_FILES))
@pytest.mark.parametrize(
    ("number", "head", "base"),
    [(5, "develop", "staging"), (6, "staging", "main")],
    ids=["develop-staging", "staging-main"],
)
def test_closing_a_release_pull_request_never_cancels_the_light_push_runs_of_its_head(
    name: str, number: int, head: str, base: str
) -> None:
    """The close keys by the pull request's own `refs/pull/<n>/merge` (no light run is there since ADR-957), never by
    the push group of its head, whose push run is the light check of develop or staging."""
    workflows = committed()
    canceller = evaluate(canceller_group(workflows, name), _closed(number, head, base))
    own_run = evaluate(workflows[name]["concurrency"]["group"], _run_on(f"refs/pull/{number}/merge", "pull_request"))
    assert canceller == own_run
    push_run = evaluate(workflows[name]["concurrency"]["group"], _run_on(f"refs/heads/{head}", "push"))
    assert canceller != push_run  # the branch's own push runs go on


@pytest.mark.parametrize("target", sorted(CANCEL_TARGETS))
@pytest.mark.parametrize(
    ("number", "head", "base", "head_repo"),
    [
        (7, "develop", "main", REPO),  # any pull request from a long-lived branch
        (8, "main", "develop", REPO),
        (9, "develop", "develop", "someone/agent"),  # a fork's branch of the same name
        (10, "feature", "main", "someone/agent"),
    ],
)
def test_a_closed_pull_request_never_cancels_a_long_lived_branch_or_another_repository_s_branch(
    target: str, number: int, head: str, base: str, head_repo: str
) -> None:
    workflows = committed()
    canceller = evaluate(canceller_group(workflows, target), _closed(number, head, base, head_repo))
    assert canceller.endswith(f"refs/pull/{number}/merge")
    for branch in [*sorted(BRANCHES), head]:
        assert not canceller.endswith(f"refs/heads/{branch}")


@pytest.mark.parametrize("target", sorted(CANCEL_TARGETS))
def test_a_closed_or_pushed_feature_branch_cancels_its_dispatched_runs(target: str) -> None:
    workflows = committed()
    dispatched = evaluate(_resolved_group(workflows[target]) or "", _run_on("refs/heads/feature", "workflow_dispatch"))
    group = canceller_group(workflows, target)
    assert evaluate(group, _closed(11, "feature", "develop")) == dispatched
    assert evaluate(group, _run_on("refs/heads/feature", "push")) == dispatched


def test_a_spaced_review_json_does_not_start_the_gate_but_counts_for_the_guard_parser() -> None:
    """The gate's job condition looks for the compact `"defects":0`; a spaced comment fails it, while the guard's parser
    (and with it the CI controller) reads both forms alike."""
    from agent_cli.a38_review import parse_review_block  # noqa: PLC0415

    compact = review_comment()["body"]
    spaced = compact.replace('"defects":0', '"defects": 0')
    assert "contains(github.event.comment.body, '\"defects\":0')" in normal(GATE_CONDITION)
    assert '"defects":0' in compact
    assert '"defects":0' not in spaced
    assert parse_review_block(spaced)["defects"] == parse_review_block(compact)["defects"] == 0


def test_the_gate_has_no_concurrency_group() -> None:
    gate = load(WORKFLOWS / GATE_FILE)
    assert "concurrency" not in gate
    assert all("concurrency" not in job for job in gate["jobs"].values())
    assert SERIALIZED_GROUPS[GATE_FILE] is None


def test_the_review_1_definition_and_the_adr_links_are_current() -> None:
    """The ADR's definition names CONTRIBUTOR with write access checked through the permission API; ADR-902 names
    ADR-655 in its status, ADR-655 names ADR-902; the testing spec and the `head` inputs describe the gate and the
    fail-closed first step."""
    adr = _doc("docs/platform/adr/902-no-ci-before-review-1.md")
    assert (
        "whose author association is `OWNER`, `MEMBER`, `COLLABORATOR` or `CONTRIBUTOR` (organization members with a "
        "private membership appear as `CONTRIBUTOR`) and whose poster has `write`, `maintain` or `admin` permission, "
        "checked through `GET /repos/{repo}/collaborators/{login}/permission`"
    ) in adr
    status = next(line for line in adr.split(" - [KONZEPT]")[:1])
    assert "[ADR-655](655-full-suite-after-review-1.md)" in status
    assert "[ADR-902](902-no-ci-before-review-1.md)" in _doc("docs/platform/adr/655-full-suite-after-review-1.md")
    assert "the gate `ci after review 1`" in _doc("docs/platform/spec/07-testing.md")
    for name in sorted(LIGHT_FILES):
        description = load(WORKFLOWS / name)[True]["workflow_dispatch"]["inputs"]["head"]["description"]
        assert "fails in its first step" in description, name


OLD_TEXTS = (
    "OWNER, MEMBER or COLLABORATOR",
    "`OWNER`, `MEMBER` or `COLLABORATOR`",
    "OWNER/MEMBER/COLLABORATOR",
    "the job runs only while",
    "light checks wait for no Review 1",
    "light check is never held for Review 1",
    "a light check needs none",
    "(with write access)",
    "dfx-agent-ci[bot]",  # the platform App's former login: no account holds it, anyone could register it
    "Unexpected inputs",  # the former 422 fallback: no second dispatch without inputs (ADR-902)
    "dispatched without inputs",
    "dispatches once more without inputs",
    "the workflows run from the default branch, so the gate and the cancellers",  # cancellers run from the event commit
    "or the poster is an allowlisted platform App (the guard counts reviews by user ID) (the guard's own",  # garbled
    "and the concurrency group is `<workflow name>",  # the dangling fragment of ADR-902 section 1 point 1
)
"""Stale texts of the old behaviour: the three-value association list, a skip on a moved head, light checks that start
without Review 1."""
CURRENT_DOCS = (
    "docs/platform/adr/902-no-ci-before-review-1.md",
    "CONTRIBUTING.md",
    "docs/a38.md",
    "docs/a38-guard.md",
    "docs/pull-request-lifecycle.md",
    "docs/platform/runbooks/ci-controller.md",
    "docs/platform/spec/07-testing.md",
    "images/harness/RULES.md",
    "src/agent_runner/ci/controller.py",
    "src/agent_runner/ci/definition.py",
    ".github/workflows/ci-after-review-1.yml",
    ".github/workflows/platform-static.yml",
    ".github/workflows/platform-pr-check.yml",
    "examples/a38-guard.yml",
)


@pytest.mark.parametrize("relative", CURRENT_DOCS)
def test_every_list_of_the_four_associations_names_the_platform_apps(relative: str) -> None:
    """A paragraph (text between blank lines) that lists the accepted author associations also names the platform
    Apps, so no text says only those four posters start CI."""
    text = (ROOT / relative).read_text(encoding="utf-8")
    for paragraph in re.split(r"\n\s*\n", text):
        flat = " ".join(paragraph.split())
        if "COLLABORATOR" in flat and "CONTRIBUTOR" in flat:
            assert "dfx-agent[bot]" in flat or "platform App" in flat, flat[:300]


@pytest.mark.parametrize("relative", CURRENT_DOCS)
def test_no_current_text_states_the_old_behaviour(relative: str) -> None:
    text = _doc(relative)
    assert [old for old in OLD_TEXTS if old in text] == []


def test_adr_889_marks_its_old_order_reversed() -> None:
    text = _doc("docs/platform/adr/889-one-ci-start-rule.md")
    assert "reversed by ADR-902: the label `ci` comes first, then the Review 1 comment" in text
    assert "The flow was (ADR-902 reverses the order of the label and the comment)" in text


def test_the_controller_runbook_takes_either_order() -> None:
    text = _doc("docs/platform/runbooks/ci-controller.md")
    assert "the label `ci` and the Review 1 comment may come in either order here" in text


def test_the_gate_documents_the_order_and_has_no_label_trigger() -> None:
    gate = load(WORKFLOWS / GATE_FILE)
    assert "pull_request" not in triggers(gate)
    assert "schedule" not in triggers(gate)
    text = normal((WORKFLOWS / GATE_FILE).read_text(encoding="utf-8"))
    assert "set the label `ci` first, THEN post the Review 1 comment" in text
    assert "`gh workflow run ci-after-review-1.yml -f pr=<n>`" in text


# --- .agent/ci.json ------------------------------------------------------------------------------------------------


def test_every_check_of_the_definition_names_its_kind() -> None:
    raw = (ROOT / ".agent" / "ci.json").read_bytes()
    for item in json.loads(raw)["checks"]:
        assert item.get("kind") in (LIGHT, HEAVY), item["name"]
    kinds = {check.name: check.kind for check in parse(raw)}
    assert kinds["platform"] == HEAVY
    assert kinds["legacy"] == HEAVY
    assert kinds["web"] == HEAVY  # 4 to 7 minutes on GitHub's runners: borderline is heavy (ADR-889)
    assert kinds["static"] == LIGHT


# The release build checks of the web client before a merge (#1268). `npm run build:check` (reproducible build,
# CSP/SRI, the guide's bytes, the first-load budget of web/build/budget.ts) ran only in the heavy suites, so pull
# requests that crossed the budget stayed green and every release build refused at `build-image`. The part `web` of
# the required light check `platform-pr-check`, which the gate dispatches for every pull request, now runs the release
# build checks after its web checks when the change touches what that build reads, and every dispatch on develop or
# main and every run of the merge queue of develop (ADR-1458) runs them. A push skips the part's steps, and so does a
# dispatch on staging, which runs what the push run of staging runs (`ALONE_RULE`): the job `web` of platform-web.yml
# runs the same commands on develop, and the release into main requires its fresh pass (ADR-2559). The job itself never
# stands skipped (`NEED_CONDITION`).

PARTS_JOBS = {"platform": "platform tests", "web": "web checks and release build"}
"""The parts of platform-pr-check, each a job on a runner of its own with a safety net of 10 minutes against a hung job
(ADR-1998, amendment on runners of their own), by ID and name; the job `check` after them is the required check."""
WEB_STEP = "The web checks and the release build checks of the web client"
"""The step of the part `web`: the web checks, then the release build checks, both shell functions of its script
(`_part`) after the merge base and its comparison, on one runner with one setup and one `npm ci`;
tests/platform/test_light_consistency.py runs the step with stand-ins (a failing check fails the step, the other check
still runs, each output has a group of its own)."""
PARTS_END = "# The parts end here; the rest runs them.\n"
"""The line of the part step's script after its last shell function."""
ALONE_RULE = [
    "alone=no",
    'if [ "$EVENT" = push ]; then alone=yes; fi',
    'if [ "$EVENT" = workflow_dispatch ] && [ "$REF" = refs/heads/staging ]; then',
    "  alone=yes",
    "fi",
]
"""The lines of the deciding step of the part `web` (`NEED_STEP`) that say which runs have the platform
tests alone: a push of develop, staging or main (ADR-1998), and a dispatch on exactly `refs/heads/staging` (amendment of
2026-12-24). A person starts that dispatch for a staging head whose push run did not end green, and the release gate
counts it as the head's `check`; the gate requires a fresh pass of the jobs of platform-web.yml on develop, which run
the commands of the parts left out, before main (ADR-2559, tests/platform/test_release_gate.py). A dispatch on
develop or main, like a feature run and the merge queue, runs every part. bash compares with
case, so a dispatch on a branch `Staging` runs every part (tests/platform/test_light_consistency.py runs the step)."""
NEED_STEP = "Whether this run needs this part"
"""The second step of the part `web` (id `need`): it writes `needed=yes` or `needed=no` (`ALONE_RULE`)."""
NEED_CONDITION = "steps.need.outputs.needed == 'yes'"
"""The condition of every step of the part `web` after its deciding step: a run that does not need the part skips its
steps, not the job, so the job ends `success`; the release gate judges every job of the run, and a skipped job is no
`success`."""
LAUNCHER_STEP_RUN = "make launcher-check"
"""The check of the launcher (ADR-2020, scripts/launcher/check.sh). It was a step of its own (#2230), on every event,
and added its 68 to 87 s to the job, which then ran into its limit on a push to staging (run 51534817605) and to main
(run 51534931486); then a part of the light check of a feature run and of the merge queue, 88 to 120 s on a runner of
its own (runs 51592347768 and 51547383463). No automatic job runs it any more (ADR-1998, amendment on runners of their
own): the job `e2e static` of platform-web.yml, a heavy suite started by hand, runs it, and its row of
docs/platform/test-results.csv documents the last result (tests/platform/test_release_gate.py). A broken launcher is
no longer seen on a pull request."""
LAUNCHER_GUARD_RUN = "python3 -I scripts/light_consistency.py launcher"
"""The guard of tests/platform/launcher that reads the launcher's build, which the job `e2e static` runs right after
the check wrote that build (`run_launcher` of scripts/light_consistency.py). The platform tests of the job `platform`
skip it (`LAUNCHER_CHECK=skipped`): no light job builds the launcher."""
WEB_CHECK_PATHS = ("web", "src/agent_platform/guide.md", "Makefile", ".github/workflows/platform-pr-check.yml")
"""What `make platform-web-check` reads: the web client, the guide it writes as `agents.md`, the Makefile target and
the step itself. Each lies in or below a path of `WEB_STATIC_PATHS`, so wherever the release build checks run, the web
checks before them ran `npm ci` as well."""
BUILD_EQUAL = "the branch changes nothing the release build reads: no release build check needed\n"
"""The one line of release build checks that run no check."""
WEB_BUILD_RUN = (
    "if [ -d web/node_modules ]; then\n  cd web && npm run build:check\nelse\n  make platform-web-check\nfi\n"
)
"""The release build checks after the comparison: `npm run build:check` in `web/` on the `node_modules` the web checks
installed (the same check as `make platform-web-check` without its second `npm ci`), or the Makefile target where no
`npm ci` ran before them."""
MERGE_BASE = (
    "local depth=()\n"
    'if [ "$EVENT" != "workflow_dispatch" ] || [ "$REF" = "refs/heads/develop" ] \\\n'
    '  || [ "$REF" = "refs/heads/staging" ] || [ "$REF" = "refs/heads/main" ]; then\n'
    "  return 1\n"
    "fi\n"
    'if [ "$(git rev-parse --is-shallow-repository)" = true ]; then depth=(--unshallow); fi\n'
    'timeout 60 git fetch --quiet "${depth[@]}" --no-tags --filter=blob:none \\\n'
    "  origin +refs/heads/develop:refs/remotes/origin/develop \\\n"
    "  && git merge-base refs/remotes/origin/develop HEAD\n"
)
"""What the web checks and the release build checks compare with (ADR-2546): only a dispatch on a branch that is
not develop, staging or main compares, with the merge base and not with the tip of develop: develop moves in the
listed paths all the time, and what it changed there was checked with the pull request that brought it. It names
develop by the full ref, which no branch or tag of a head can stand for
(`test_no_name_of_a_branch_or_tag_stands_for_develop`). A fetch that fails or takes over 60 s names no merge base."""
BASE = 'base=$(merge_base) || base=""'
"""The command of the part step before its first check: one fetch per runner, and an empty base where there is
none."""
UNCHANGED = '[ -n "$base" ] && git diff --quiet --no-renames "$base" HEAD -- "$@"\n'
"""How each of the two checks decides over its own paths: without a base, and when the comparison fails, nothing is
"unchanged"."""
BUILD_RUNNER = (
    f"{BASE}\n"
    "failed=0\n"
    "part() {\n"
    '  local title="$1" code=0\n'
    '  echo "::group::$title"\n'
    '  ( "$2" ) || code=$?\n'
    '  echo "::endgroup::"\n'
    '  if [ "$code" != 0 ]; then\n'
    '    echo "::error title=$title::exit code $code; see the group of this name"\n'
    "    failed=1\n"
    "  fi\n"
    "}\n"
    'part "The static checks of the web client and the E2E harness" web_static\n'
    'part "The release build checks of the web client" web_build\n'
    'exit "$failed"\n'
)
"""What the step of the part `web` runs after its shell functions: the merge base once, then the web checks and the
release build checks, one after the other, each in a subshell and a group of its own; both run, and the step fails
unless both passed. The release build never runs beside the web and UI tests (a hook of `web/tests/ui/setup.ts` ran
into its 10 s beside the launcher check on one runner, run 51547383463)."""


def _pr_check_steps(workflows: dict[str, dict[Any, Any]] | None = None, job: str = "web") -> list[dict[str, Any]]:
    steps: list[dict[str, Any]] = (workflows or committed())["platform-pr-check.yml"]["jobs"][job]["steps"]
    return steps


def _named_step(workflows: dict[str, dict[Any, Any]] | None, job: str, name: str) -> dict[str, Any]:
    steps = [step for step in _pr_check_steps(workflows, job) if step.get("name") == name]
    assert len(steps) == 1, f"the job {job} of platform-pr-check has {len(steps)} steps named {name!r}"
    return steps[0]


def _web_check_step(workflows: dict[str, dict[Any, Any]] | None = None) -> dict[str, Any]:
    """The step of the part `web`, which holds the release build checks as its part `web_build`."""
    return _named_step(workflows, "web", WEB_STEP)


def _part(run: str, name: str) -> str:
    """The body of the shell function `name` of a part step, without the two spaces of its indentation."""
    _head, found, rest = run.partition(f"\n{name}() {{\n")
    assert found, name
    body = rest.split("\n}\n", 1)[0]
    return "\n".join(line.removeprefix("  ") for line in body.split("\n")) + "\n"


def _web_build_script(run: str) -> str:
    """The parts of the step's script and a call of the release build part alone, as `part` calls it in the step,
    after the command for the merge base (`BASE`)."""
    parts, found, _rest = run.partition(PARTS_END)
    assert found, PARTS_END
    return parts + f"{BASE}\nweb_build\n"


def test_the_required_light_check_runs_the_release_build_checks_of_the_web_client() -> None:
    """The step is in the part `web` of the check every pull request gets and auto-merge requires, after a pinned
    setup-node, with no `continue-on-error` that could soften it and only the condition of the deciding step
    (`NEED_CONDITION`); the job has the light gate, and the job `check` requires it green."""
    guard = json.loads((ROOT / ".github" / "pr-guard.json").read_text(encoding="utf-8"))
    assert ".github/workflows/platform-pr-check.yml" in guard["lifecycle"]["required_workflows"]
    jobs = committed()["platform-pr-check.yml"]["jobs"]
    assert list(jobs) == [dispatch_status.BEGIN, *PARTS_JOBS, "check"]
    for name, title in PARTS_JOBS.items():
        assert jobs[name]["name"] == title
        assert jobs[name]["timeout-minutes"] == 10
    assert normal(jobs["web"]["if"]) == normal(LIGHT_GATE)
    assert jobs["web"]["permissions"] == dispatch_status.PART_PERMISSIONS
    assert jobs["check"]["needs"] == [dispatch_status.BEGIN, *PARTS_JOBS]
    steps = _pr_check_steps()
    step = _web_check_step()
    index = steps.index(step)
    [setup_node] = [other for other in steps[:index] if other.get("uses") == SETUP_NODE_ACTION]
    assert setup_node == {"uses": SETUP_NODE_ACTION, "if": NEED_CONDITION, "with": {"node-version-file": "web/.nvmrc"}}
    assert set(step) == {"name", "if", "env", "run"}
    assert step["if"] == NEED_CONDITION
    assert step["env"] == {"EVENT": "${{ github.event_name }}", "REF": "${{ github.ref }}"}
    build = _part(step["run"], "web_build")
    # the part has its runner to itself, so nothing steps back with `nice` any more
    assert build.endswith(f"fi\n{WEB_BUILD_RUN}")
    assert "nice" not in step["run"]
    # wherever the release build checks run, the web checks before them changed too, so they ran `npm ci`
    assert all(any(path == own or path.startswith(f"{own}/") for own in WEB_STATIC_PATHS) for path in WEB_CHECK_PATHS)
    # A push never reaches this step: the part's deciding step skips it (`NEED_CONDITION`), and the job `web` of
    # platform-web.yml runs the same check in an ordered run of the heavy suites (ADR-2559). So the part keeps no branch
    # for a push, and every run that reaches it goes to the comparison.
    lines = build.split("\n")
    assert lines[1:5] == ['if unchanged "${paths[@]}"; then', f'  echo "{BUILD_EQUAL.rstrip()}"', "  exit 0", "fi"]
    assert "push" not in build
    for path in WEB_CHECK_PATHS:
        assert path in lines[0]
    # the step runs the web checks and then the release build checks, each in a group of its own
    assert step["run"].partition(PARTS_END)[2] == BUILD_RUNNER
    recipe = (ROOT / "Makefile").read_text(encoding="utf-8").split("\nplatform-web-check:\n")[1].split("\n")[0]
    assert recipe == "\tcd web && npm ci --no-audit --no-fund && npm run build:check"
    # the same check as the target without its `npm ci`, which the web checks ran with the same lock file
    assert recipe.startswith("\tcd web && ")
    assert recipe.endswith(" && npm run build:check")
    assert "  cd web && npm run build:check\n" in WEB_BUILD_RUN


def test_the_web_check_is_light_and_the_other_web_suites_stay_heavy() -> None:
    assert not HEAVY_COMMAND.search("make platform-web-check")
    assert not HEAVY_COMMAND.search(_web_check_step()["run"])
    for command in ("make platform-web", "make platform-web-e2e", "make platform-web-check platform-web"):
        assert HEAVY_COMMAND.search(command), command
    assert violations(committed()) == []


def test_without_the_web_check_step_the_pin_fails() -> None:
    """Mutation: the job without the step (the gap of #1268) is refused by the test above."""
    workflows = committed()
    steps = _pr_check_steps(workflows)
    steps.remove(_web_check_step(workflows))
    with pytest.raises(AssertionError):
        _web_check_step(workflows)


# The static checks of the web client and the E2E harness before a merge (#1489). Those of web/ ran only in the heavy
# suite platform-web, those of e2e/platform in no workflow (only the local `make platform-e2e`), so prettier findings
# reached develop and turned release #1434 red (#1482). The required light jobs cover them on every update.

WEB_STATIC_STEP_RUN = "make -j4 --output-sync=target PYTHON=python3 platform-static-web"
"""Four workers for independent checks: one after the other they took 120 s on GitHub and pushed `check` to 326 s."""
WEB_STATIC_RECIPES = {
    "platform-static-web-lint": ("\tcd web && ./node_modules/.bin/eslint . --max-warnings 0",),
    "platform-static-web-format": ("\tcd web && ./node_modules/.bin/prettier --check .",),
    "platform-static-web-types": ("\tcd web && npm run typecheck",),
    "platform-static-e2e-js": (
        "\tln -sfn ../../web/node_modules $(E2E)/node_modules",
        "\tcd $(E2E) && $(WEB_BIN)/eslint --max-warnings 0 . && $(WEB_BIN)/prettier --check . "
        "&& $(WEB_BIN)/tsc -p tsconfig.json --noEmit",
    ),
    "platform-static-e2e-py": (
        "\tcd $(E2E) && $(PYTHON) -m ruff check . && $(PYTHON) -m ruff format --check . \\",
        "\t\t&& MYPYPATH=.:tests $(PYTHON) -m mypy --strict orchestrator perf checks live tests test_traceability.py",
    ),
}
"""The five parts of `make platform-static-web` with their recipes: the static parts of `platform-web` and
`platform-e2e`, nothing else; the target itself has only these five as prerequisites and no recipe."""


WEB_STATIC_PATHS = (
    "web",
    "e2e/platform",
    "contracts",
    "src/agent_platform/guide.md",
    "docs/platform/calm-pages-work-packages.md",
    "docs/platform/measurements/response-times.csv",
    "docs/platform/measurements/page-times.csv",
    "scripts/list_entries.py",
    "tests/platform/light-consistency.json",
    "scripts/light_consistency.py",
    "Makefile",
    ".github/workflows/platform-pr-check.yml",
    ".editorconfig",
    "e2e/.editorconfig",
)
"""What the web part reads, in the order of the step (ADR-2546). A feature dispatch whose branch changes none of them
since its merge base with develop runs only the Python checks of the E2E harness (`platform-static-e2e-py`):

- `web`: the web client, its tests, its lock file and the configurations of ESLint, Prettier, tsc and Vitest;
- `e2e/platform`: the E2E harness, whose TypeScript ESLint, Prettier and tsc check;
- `contracts`: the fixtures and vectors the tests import or read;
- `src/agent_platform/guide.md` and `docs/platform/calm-pages-work-packages.md`: what two listed tests read;
- the lists of the response and page times and `scripts/list_entries.py`: the maxima a listed test reads through
  `web/e2e/volume/maximum.ts`;
- `tests/platform/light-consistency.json` and `scripts/light_consistency.py`: which tests run, and how;
- `Makefile`: the targets of the static checks;
- the workflow: the part itself;
- `.editorconfig` and `e2e/.editorconfig`: Prettier reads this file from every parent directory; none exists today.

The Python checks of the harness are not left out, since mypy follows the harness's imports into `src/`.
`test_the_web_paths_cover_what_the_web_checks_read` of tests/platform/test_light_consistency.py, a light test, derives
the reads from the code."""
WEB_STATIC_E2E_PY = "make --output-sync=target PYTHON=python3 platform-static-e2e-py"
"""The one command of a web part whose branch changes nothing the web checks read."""
WEB_STATIC_EQUAL = "the branch changes nothing the web checks read: only the Python checks of the E2E harness run\n"
"""The one line such a part prints before that command."""
WEB_STATIC_SKIP = (
    "web_paths=(web e2e/platform contracts src/agent_platform/guide.md\n"
    "  docs/platform/calm-pages-work-packages.md docs/platform/measurements/response-times.csv\n"
    "  docs/platform/measurements/page-times.csv scripts/list_entries.py tests/platform/light-consistency.json\n"
    "  scripts/light_consistency.py Makefile .github/workflows/platform-pr-check.yml\n"
    "  .editorconfig e2e/.editorconfig)\n"
    'if unchanged "${web_paths[@]}"; then\n'
    f'  echo "{WEB_STATIC_EQUAL.rstrip()}"\n'
    f"  {WEB_STATIC_E2E_PY}\n"
    "  exit\n"
    "fi\n"
)
"""How the web part decides (`UNCHANGED`). `exit` hands on the code of the command before it."""


def _make_rule(makefile: str, target: str) -> tuple[str, tuple[str, ...]]:
    """The prerequisites and the recipe lines of `target`, up to the next blank line."""
    rest = makefile.partition(f"\n{target}:")[2]
    assert rest, target
    lines = rest.split("\n\n")[0].split("\n")
    return lines[0].strip(), tuple(lines[1:])


def _web_static_step(workflows: dict[str, dict[Any, Any]] | None = None) -> dict[str, Any]:
    """The step of the part `web`, which holds the web checks as its part `web_static` (the same step as
    `_web_check_step`)."""
    return _named_step(workflows, "web", WEB_STEP)


def test_the_required_light_check_runs_the_static_checks_of_the_web_client() -> None:
    """The part runs on every run of the part `web` that every pull request gets, after `npm ci --prefix web` and the
    pinned Python install (ruff, mypy), on a runner of its own. A feature run whose branch changes nothing these checks
    read runs only the Python checks of the E2E harness (`WEB_STATIC_SKIP`,
    `test_the_web_checks_run_for_their_paths_and_fail_closed` runs the part). A push run skips its steps: only light
    checks run automatically (owner decision of 2026-12-22, ADR-1998), and platform-web.yml runs them in an ordered
    run of the heavy suites, whose result main requires (ADR-2559). The push run of `static` runs Python lint
    and types alone, the same work as on every other event."""
    steps = _pr_check_steps(job="web")
    step = _web_static_step()
    # the part runs in a subshell, so `set -e` does not act inside it: every command is joined with `&&`
    assert _part(step["run"], "web_static") == WEB_STATIC_SKIP + (
        "npm ci --prefix web \\\n"
        "  && python3 -I scripts/light_consistency.py web \\\n"
        "  && python3 -I scripts/light_consistency.py ui \\\n"
        f"  && {WEB_STATIC_STEP_RUN}\n"
    )
    assert step["run"].partition(PARTS_END)[2] == BUILD_RUNNER
    assert step["env"] == {"EVENT": "${{ github.event_name }}", "REF": "${{ github.ref }}"}
    assert "nice" not in step["run"]
    # the platform tests run in the part `platform`, with the launcher guard skipped; the deciding step of the part
    # `web` holds the rule which runs have them alone (`ALONE_RULE`), and the verdict of `check` needs every part green
    platform = _pr_check_steps(job="platform")
    assert {
        "name": "The fast consistency tests of the platform",
        "env": {"LAUNCHER_CHECK": "skipped"},
        "run": "python3 -I scripts/light_consistency.py platform",
    } in platform
    need = steps[1]
    assert need["name"] == NEED_STEP
    assert need["id"] == "need"
    assert need["env"] == {"EVENT": "${{ github.event_name }}", "REF": "${{ github.ref }}"}
    lines = need["run"].split("\n")
    start = lines.index(ALONE_RULE[0])
    assert lines[start : start + len(ALONE_RULE)] == ALONE_RULE
    assert need["run"].count("alone=") == 3
    assert all(item.get("if") == NEED_CONDITION for item in steps[2:])
    verdict = _named_step(None, "check", "Every part that had to run passed")
    assert "alone" not in verdict["run"]
    assert set(verdict["env"]) == {"PLATFORM", "WEB", "BEGIN"}
    index = steps.index(step)
    assert any(item.get("uses") == SETUP_NODE_ACTION for item in steps[:index])
    install = {"if": NEED_CONDITION, "run": 'python3 -m pip install -q -e ".[platform,platform-test,login]"'}
    assert install in steps[:index]
    makefile = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert _make_rule(makefile, "platform-static-web") == (" ".join(WEB_STATIC_RECIPES), ())
    for target, recipe in WEB_STATIC_RECIPES.items():
        assert _make_rule(makefile, target) == ("", recipe), target
    assert "npm run lint && npm run typecheck" in _make_rule(makefile, "platform-web")[1][0]
    # Splitting the commands must never lose a check from the normal web lint target.
    scripts = json.loads((ROOT / "web/package.json").read_text(encoding="utf-8"))["scripts"]
    assert scripts["lint"] == "eslint . --max-warnings 0 && prettier --check ."
    # the same commands as the local `make platform-e2e`, so the light job checks what that target checks
    e2e = _make_rule(makefile, "platform-e2e")[1]
    assert WEB_STATIC_RECIPES["platform-static-e2e-js"][1] in e2e
    assert any(
        line.startswith("\tcd $(E2E) && ruff check . && ruff format --check . && MYPYPATH=.:tests mypy --strict ")
        for line in e2e
    )
    assert not HEAVY_COMMAND.search(step["run"])
    assert violations(committed()) == []


def test_the_part_platform_runs_the_static_checks_and_platform_static_none() -> None:
    """ADR-2775: the static checks run in the part `platform`, right after its install and before its consistency tests;
    the job `check` posts their result as the commit status of a dispatched run (ADR-2111). platform-static runs its
    head check and one shell step."""
    platform = _pr_check_steps(job="platform")
    checks = {
        "name": "Static checks for this branch",
        "id": "static",
        "run": "make -j2 --output-sync=target PYTHON=python3 MYPY_WORKERS=2 platform-types platform-lint",
    }
    at = platform.index(checks)
    assert platform[at - 1] == {"run": 'python3 -m pip install -q -e ".[platform,platform-test,login]"'}
    assert platform[at + 1]["name"] == "The fast consistency tests of the platform"
    assert [step.get("uses") for step in platform[at + 2 : at + 4]] == [CACHE_SAVE_ACTION, CACHE_SAVE_ACTION]
    # after the saves, so that an old row on develop costs no later run its cache
    assert platform[at + 4]["name"] == dispatch_status.LISTS_STEP
    assert at + 5 == len(platform) - 1
    assert platform[-1]["name"] == "The time of this part"
    assert dispatch_status.static_result() in _pr_check_steps(job="check")
    assert [step for step in platform if "uses" in step and step["uses"] == SETUP_NODE_ACTION] == []
    runs = [str(step.get("run") or "") for step in platform]
    assert not any("npm" in run or "platform-static-web" in run for run in runs)
    static = committed()["platform-static.yml"]["jobs"]["static"]["steps"]
    assert static[0] == RACE_STEP
    assert len(static) == 2
    assert set(static[1]) == {"name", "run"}
    assert static[1]["run"].startswith("echo ")


def test_without_the_web_static_step_the_pin_fails() -> None:
    """Mutation: the job without the step (the gap of #1482) is refused by the test above."""
    workflows = committed()
    _pr_check_steps(workflows, "web").remove(_web_static_step(workflows))
    with pytest.raises(AssertionError):
        _web_static_step(workflows)


LAUNCHER_SUITE = ("platform-web.yml", "e2e-static")
"""The one job that runs the check of the launcher and the guard of its build: `e2e static` of platform-web.yml, a
heavy suite a person starts by hand (or a run of all heavy suites, heavy-results.yml)."""


def _launcher_steps(workflows: dict[str, dict[Any, Any]]) -> list[tuple[str, str, str]]:
    """Every step of every workflow that runs the check of the launcher or the guard of its build, by file, job and
    command."""
    return [
        (name, job_name, str(step.get("run")))
        for name, doc in sorted(workflows.items())
        for job_name, job in (doc.get("jobs") or {}).items()
        for step in job.get("steps") or []
        if LAUNCHER_STEP_RUN in str(step.get("run")) or LAUNCHER_GUARD_RUN in str(step.get("run"))
    ]


def test_no_automatic_job_runs_the_launcher_check_and_a_suite_started_by_hand_does() -> None:
    """ADR-1998, amendment on runners of their own: no automatic job runs the check of the launcher or the guard of its
    build - not the light check of a pull request, not the merge queue, not a push - so a broken launcher is no longer
    seen on a pull request. The job `e2e static` of platform-web.yml, which starts only by hand, runs the check and
    right after it the guard, as plain steps; tests/platform/heavy-suites.json lists both commands for its run, whose
    row of docs/platform/test-results.csv documents the last result (tests/platform/test_release_gate.py). The part
    `web` of platform-pr-check decides with one merge base for both its checks."""
    workflows = committed()
    found = _launcher_steps(workflows)
    assert found == [(*LAUNCHER_SUITE, LAUNCHER_STEP_RUN), (*LAUNCHER_SUITE, LAUNCHER_GUARD_RUN)]
    assert set(triggers(workflows[LAUNCHER_SUITE[0]])) == {"workflow_dispatch", "workflow_call"}
    steps = workflows[LAUNCHER_SUITE[0]]["jobs"][LAUNCHER_SUITE[1]]["steps"]
    check = steps.index({"run": LAUNCHER_STEP_RUN})
    assert steps[check + 1] == {"run": LAUNCHER_GUARD_RUN}
    assert LAUNCHER_GUARD_RUN.split()[2:] == ["scripts/light_consistency.py", "launcher"]
    assert light_tool().LAUNCHER_GUARD.startswith("tests/platform/launcher/")
    definition = json.loads((ROOT / "tests" / "platform" / "heavy-suites.json").read_text(encoding="utf-8"))
    [kind] = [kind for kind in definition["kinds"] if kind["job"] == "e2e static"]
    assert kind["commands"][-2:] == [LAUNCHER_STEP_RUN, LAUNCHER_GUARD_RUN]
    # the part `web`: one decision for both its checks, each over its own paths, and one fetch before the first
    step = _web_check_step()
    assert _part(step["run"], "merge_base") == MERGE_BASE
    assert _part(step["run"], "unchanged") == UNCHANGED
    assert step["run"].count("git fetch") == 1
    assert step["run"].count("$(merge_base)") == 1
    assert step["run"].count("base=") == 2  # both in `BASE`, so no check changes it
    assert step["run"].count("if unchanged ") == 2
    assert step["if"] == NEED_CONDITION
    # the platform tests skip the guard of the build, which no light job writes
    assert "LAUNCHER_" not in yaml.safe_dump(workflows["platform-pr-check.yml"]["jobs"]["web"])
    recipe = (ROOT / "Makefile").read_text(encoding="utf-8").split("\nlauncher-check:\n")[1].split("\n")[0]
    assert recipe == "\tscripts/launcher/check.sh"


def test_a_launcher_check_back_in_an_automatic_job_fails_the_pin() -> None:
    """Mutation: the check of the launcher, or the guard alone, in a job of the light check is found and refused by the
    test above."""
    for command in (LAUNCHER_STEP_RUN, LAUNCHER_GUARD_RUN):
        workflows = committed()
        workflows["platform-pr-check.yml"]["jobs"]["web"]["steps"].append({"run": command})
        assert ("platform-pr-check.yml", "web", command) in _launcher_steps(workflows)
        assert len(_launcher_steps(workflows)) == 3


DISPATCH = "workflow_dispatch"


def light_tool() -> Any:
    """scripts/light_consistency.py as a module (`scripts/` is no package)."""
    spec = importlib.util.spec_from_file_location("ci_start_rule_light", ROOT / "scripts" / "light_consistency.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


QUEUE_REF = "refs/heads/gh-readonly-queue/develop/pr-7-" + "a" * 40


def _in_part(run: str, name: str, old: str, new: str) -> str:
    """`run` with the first `old` of its part `name` replaced by `new`."""
    head, mark, rest = run.partition(f"\n{name}() {{\n")
    assert mark
    assert old in rest.split("\n}\n", 1)[0], old
    return head + mark + rest.replace(old, new, 1)


def _git(cwd: Path, *args: str) -> None:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True)


def _commit(cwd: Path, path: str, text: str) -> None:
    (cwd / path).parent.mkdir(parents=True, exist_ok=True)
    (cwd / path).write_text(text, encoding="utf-8")
    _git(cwd, "add", "-A")
    _git(cwd, "commit", "-q", "-m", f"change {path}")


def run_web_check(
    tmp_path: Path,
    run: str,
    *,
    event: str,
    changed: str,
    ref: str = "refs/heads/feature",
    origin: bool = True,
    diff_error: bool = False,
    moved: str | None = None,
) -> bool:
    """Runs the step's `run` text as GitHub does (`bash --noprofile --norc -eo pipefail`) in a shallow clone of a
    repository whose develop holds the web client, after a commit that changes `changed`, for the event `event` on
    the ref `ref`; True when it called `make platform-web-check` (a stand-in `make` records the call). `origin` False
    makes the fetch fail, `diff_error` makes `git diff` fail with exit 128 (a stand-in `git` in front of the real
    one), `moved` is a file develop changes after the branch left it."""
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q", "-b", "develop")
    for path in (*WEB_CHECK_PATHS[1:], "web/src/a.ts", "docs/a.md"):
        _commit(source, path, "one\n")
    remote = tmp_path / "remote.git"
    _git(tmp_path, "clone", "-q", "--bare", str(source), str(remote))
    work = tmp_path / "work"
    _git(tmp_path, "clone", "-q", "--depth=1", f"file://{remote}", str(work))
    _commit(work, changed, "two\n")
    if moved is not None:
        _commit(source, moved, "three\n")
        _git(source, "push", "-q", str(remote), "develop")
    if not origin:
        _git(work, "remote", "set-url", "origin", f"file://{tmp_path / 'missing.git'}")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    called = tmp_path / "make-called"
    (bin_dir / "make").write_text(f'#!/bin/sh\necho "$@" > "{called}"\n', encoding="utf-8")
    (bin_dir / "make").chmod(0o755)
    if diff_error:
        real_git = shutil.which("git")
        (bin_dir / "git").write_text(
            f'#!/bin/sh\n[ "$1" = diff ] && exit 128\nexec "{real_git}" "$@"\n', encoding="utf-8"
        )
        (bin_dir / "git").chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(run, encoding="utf-8")
    env = {**os.environ, "EVENT": event, "REF": ref, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"}
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        check=False,
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    if not called.exists():
        return False
    assert called.read_text(encoding="utf-8").split() == ["platform-web-check"]
    return True


@pytest.mark.parametrize(
    ("case", "expected"),
    [
        ({"event": DISPATCH, "changed": "docs/a.md"}, False),
        ({"event": DISPATCH, "changed": "web/src/a.ts"}, True),
        ({"event": DISPATCH, "changed": "web/package.json"}, True),
        ({"event": DISPATCH, "changed": "src/agent_platform/guide.md"}, True),
        ({"event": DISPATCH, "changed": "Makefile"}, True),
        ({"event": DISPATCH, "changed": ".github/workflows/platform-pr-check.yml"}, True),
        # develop moved on in a listed path after the branch left it: not the branch's change
        ({"event": DISPATCH, "changed": "docs/a.md", "moved": "web/src/a.ts"}, False),
        ({"event": DISPATCH, "changed": "docs/a.md", "moved": ".github/workflows/platform-pr-check.yml"}, False),
        ({"event": DISPATCH, "changed": "web/src/a.ts", "moved": "docs/a.md"}, True),
        # fail closed: develop cannot be fetched, so nothing is compared and the checks run
        ({"event": DISPATCH, "changed": "docs/a.md", "origin": False}, True),
        # fail closed: `git diff` fails (exit above 1), which is no "equal", so the checks run
        ({"event": DISPATCH, "changed": "docs/a.md", "diff_error": True}, True),
        # a dispatch on a long-lived branch never compares: on develop it would compare the tip with itself
        ({"event": DISPATCH, "changed": "docs/a.md", "ref": "refs/heads/develop"}, True),
        ({"event": DISPATCH, "changed": "docs/a.md", "ref": "refs/heads/staging"}, True),
        ({"event": DISPATCH, "changed": "docs/a.md", "ref": "refs/heads/main"}, True),
        # bash compares with case, as the first step does: `Develop` is compared like any feature branch
        ({"event": DISPATCH, "changed": "docs/a.md", "ref": "refs/heads/Develop"}, False),
        # a push run of develop, staging or main never reaches this step: the deciding step of the part skips it
        # (ADR-1998; `test_the_web_part_decides_and_every_later_step_follows_the_decision`), so it has no case here
        # every run of the merge queue of develop runs them on the merge result (ADR-1458): it is no dispatch, so it
        # never compares and never skips
        (
            {
                "event": "merge_group",
                "changed": "docs/a.md",
                "ref": "refs/heads/gh-readonly-queue/develop/pr-7-" + "a" * 40,
            },
            True,
        ),
    ],
)
def test_the_web_check_runs_for_its_paths_skips_a_push_and_fails_closed(
    tmp_path: Path, case: dict[str, Any], expected: bool
) -> None:
    assert run_web_check(tmp_path, _web_build_script(_web_check_step()["run"]), **case) is expected


@pytest.mark.parametrize(
    ("label", "old", "new", "case"),
    [
        # a path dropped from the comparison
        (
            "guide-dropped",
            " src/agent_platform/guide.md",
            "",
            {"event": DISPATCH, "changed": "src/agent_platform/guide.md"},
        ),
    ],
)
def test_the_web_check_tests_catch_each_mutation(
    tmp_path: Path, label: str, old: str, new: str, case: dict[str, Any]
) -> None:
    """A path dropped makes one case of the test above take the wrong way (the checks are skipped)."""
    mutated = _in_part(_web_check_step()["run"], "web_build", old, new)
    assert run_web_check(tmp_path, _web_build_script(mutated), **case) is False, label


# The web checks of a feature run that changes nothing they read (ADR-2546). `check` ran into its 7 minutes on pull
# requests that change only Python, with every part green, while the web part took 356 s beside the platform tests.

WEB_STATIC_FILES = (
    "web/src/a.ts",
    "e2e/platform/specs/a.spec.ts",
    "contracts/common.json",
    "src/agent_platform/guide.md",
    "docs/platform/calm-pages-work-packages.md",
    "docs/platform/measurements/response-times.csv",
    "docs/platform/measurements/page-times.csv",
    "scripts/list_entries.py",
    "tests/platform/light-consistency.json",
    "scripts/light_consistency.py",
    "Makefile",
    ".github/workflows/platform-pr-check.yml",
    ".editorconfig",
    "e2e/.editorconfig",
)
"""One file per path of `WEB_STATIC_PATHS`, in its order: a branch that changes one of them runs every web check."""
WEB_STATIC_CALLS = [
    "npm ci --prefix web",
    "python3 -I scripts/light_consistency.py web",
    "python3 -I scripts/light_consistency.py ui",
    WEB_STATIC_STEP_RUN,
]
"""The commands of a web part that runs everything, in their order."""
DEVELOP_REF = "refs/remotes/origin/develop"
"""Where the lane fetches develop to, and the name it takes the merge base with."""
WEB_STATIC_ALONE = f"{BASE}\ncode=0\n( web_static ) || code=$?\nexit $code\n"
"""The web part alone after the lane's command for the merge base, as `part` calls it in the step."""


def run_web_static(tmp_path: Path, run: str, *, fail: str = "", **case: Any) -> tuple[bool, int]:
    """Runs the part `web_static` alone (`run_in_clone`) and returns whether every web check was called (False: only
    the Python checks of the E2E harness) and the part's exit code."""
    calls, code = run_in_clone(tmp_path, run, WEB_STATIC_ALONE, fail=fail, **case)
    if calls == [WEB_STATIC_E2E_PY]:
        return False, code
    assert calls == WEB_STATIC_CALLS[: len(calls)]
    assert fail or len(calls) == len(WEB_STATIC_CALLS)
    return True, code


def run_in_clone(
    tmp_path: Path,
    run: str,
    tail: str,
    *,
    event: str = DISPATCH,
    changed: str = "docs/a.md",
    branch: str = "feature",
    tag: str | None = None,
    ref: str | None = None,
    origin: bool = True,
    diff_error: bool = False,
    moved: str | None = None,
    unrelated: bool = False,
    fail: str = "",
    stand_ins: dict[str, str] | None = None,
) -> tuple[list[str], int]:
    """Runs the parts of the step's `run` text and then the script `tail`, which calls them, in a shallow clone (one
    commit, as actions/checkout makes it, with a local branch of the same name) of the branch `branch`, whose last two
    commits change `changed` and then `docs/b.md`, for a run on `ref` (without it, on that branch). `tag` is a tag of
    the head in the clone. `moved` is a file develop changes after the branch left it, `unrelated` gives the branch a
    history without a merge base, `origin` False makes the fetch fail, `diff_error` makes `git diff` fail with
    exit 128, and a command whose call holds `fail` ends with 7. Returns the calls of `make`, `python3` and `npm`
    (stand-ins record them) and the exit code. What it printed is left in the file `stdout`. `stand_ins` replaces a
    stand-in by its script, which records its call in the file `$CALLED`."""
    source = tmp_path / "source"
    source.mkdir()
    _git(source, "init", "-q", "-b", "develop")
    for path in (*WEB_STATIC_FILES, "docs/a.md", "src/agent_hub/a.py", "scripts/other.py", "webhooks/a.py"):
        _commit(source, path, "one\n")
    if branch != "develop":
        _git(source, "checkout", "-q", *(["--orphan"] if unrelated else ["-b"]), branch)
    _commit(source, changed, "two\n")
    _commit(source, "docs/b.md", "two\n")
    if moved is not None:
        _git(source, "checkout", "-q", "develop")
        _commit(source, moved, "three\n")
    remote = tmp_path / "remote.git"
    _git(tmp_path, "clone", "-q", "--bare", str(source), str(remote))
    _git(remote, "config", "uploadpack.allowFilter", "true")
    work = tmp_path / "work"
    _git(tmp_path, "clone", "-q", "--depth=1", f"--branch={branch}", f"file://{remote}", str(work))
    if tag is not None:
        _git(work, "tag", tag)
    if not origin:
        _git(work, "remote", "set-url", "origin", f"file://{tmp_path / 'missing.git'}")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    called = tmp_path / "called"
    for name in ("make", "python3", "npm"):
        (bin_dir / name).write_text(
            f'#!/bin/sh\necho "{name} $*" >> "{called}"\n'
            'if [ -n "$FAIL" ]; then case "$*" in *"$FAIL"*) exit 7 ;; esac; fi\n',
            encoding="utf-8",
        )
        (bin_dir / name).chmod(0o755)
    for name, text in (stand_ins or {}).items():
        (bin_dir / name).write_text(text, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    if diff_error:
        real_git = shutil.which("git")
        (bin_dir / "git").write_text(
            f'#!/bin/sh\n[ "$1" = diff ] && exit 128\nexec "{real_git}" "$@"\n', encoding="utf-8"
        )
        (bin_dir / "git").chmod(0o755)
    parts, found, _rest = run.partition(PARTS_END)
    assert found, PARTS_END
    script = tmp_path / "step.sh"
    script.write_text(parts + tail, encoding="utf-8")
    env = {
        **os.environ,
        "EVENT": event,
        "REF": ref or f"refs/heads/{branch}",
        "GITHUB_EVENT_NAME": event,
        "GITHUB_REF": ref or f"refs/heads/{branch}",
        "FAIL": fail,
        "CALLED": str(called),
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
    }
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-eo", "pipefail", str(script)],
        check=False,
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
    )
    (tmp_path / "stdout").write_text(result.stdout, encoding="utf-8")
    if not called.exists():
        # a step whose parts all found nothing to check calls no command; the caller compares the empty list
        assert result.returncode == 0, result.stderr
        return [], result.returncode
    return called.read_text(encoding="utf-8").splitlines(), result.returncode


@pytest.mark.parametrize(
    ("case", "every_check"),
    [
        # a branch that changes nothing the web checks read: the Python checks of the E2E harness alone
        ({"changed": "docs/a.md"}, False),
        ({"changed": "src/agent_hub/a.py"}, False),
        # beside a listed path is not below it
        ({"changed": "scripts/other.py"}, False),
        ({"changed": "webhooks/a.py"}, False),
        # develop moved on in a listed path after the branch left it: not the branch's change
        ({"changed": "src/agent_hub/a.py", "moved": "web/src/a.ts"}, False),
        ({"changed": "web/src/a.ts", "moved": "docs/a.md"}, True),
        # a change of an earlier commit of the branch counts as well (the last commit changes docs/b.md)
        *(({"changed": path}, True) for path in WEB_STATIC_FILES),
        # a new file below a listed path
        ({"changed": "contracts/api/new.json"}, True),
        # fail closed: develop cannot be fetched, there is no merge base, or `git diff` fails
        ({"origin": False}, True),
        ({"unrelated": True}, True),
        ({"diff_error": True}, True),
        # a dispatch on a long-lived branch never compares (the step starts no web part for a dispatch on staging)
        ({"ref": "refs/heads/develop"}, True),
        ({"ref": "refs/heads/staging"}, True),
        ({"ref": "refs/heads/main"}, True),
        # bash compares with case, as the first step does: `Develop` is compared like any feature branch
        ({"ref": "refs/heads/Develop"}, False),
        # every run of the merge queue of develop runs them on the merge result
        ({"event": "merge_group", "ref": QUEUE_REF}, True),
    ],
)
def test_the_web_checks_run_for_their_paths_and_fail_closed(
    tmp_path: Path, case: dict[str, Any], every_check: bool
) -> None:
    """The web part of a feature dispatch runs every check when the branch itself changed something they read, and
    whenever that cannot be told; the merge queue and a dispatch on develop or main always run them. Otherwise it runs
    the Python checks of the E2E harness and says so in one line."""
    assert run_web_static(tmp_path, _web_static_step()["run"], **case) == (every_check, 0)
    assert (tmp_path / "stdout").read_text(encoding="utf-8") == ("" if every_check else WEB_STATIC_EQUAL)


@pytest.mark.parametrize(
    "named",
    [
        {"branch": "origin/develop"},
        {"branch": "develop"},
        {"branch": "remotes/origin/develop"},
        {"tag": "develop"},
        {"tag": "origin/develop"},
        {"tag": "remotes/origin/develop"},
        {"tag": "refs/remotes/origin/develop"},
    ],
)
def test_no_name_of_a_branch_or_tag_stands_for_develop(tmp_path: Path, named: dict[str, Any]) -> None:
    """The checkout makes a local branch of the head's name, and git reads a short name as a tag or a local branch
    before a remote one. A head that changes `web/` runs every web check, whatever its branch or a tag is called."""
    run = _web_static_step()["run"]
    assert run_web_static(tmp_path, run, changed="web/src/a.ts", **named) == (True, 0)
    assert (tmp_path / "stdout").read_text(encoding="utf-8") == ""


@pytest.mark.parametrize(
    ("case", "every_check"),
    [
        ({"fail": "platform-static-e2e-py"}, False),
        *(({"changed": "web/src/a.ts", "fail": call.split(" ", 1)[1]}, True) for call in WEB_STATIC_CALLS),
    ],
)
def test_a_failing_command_fails_the_web_part_on_both_ways(
    tmp_path: Path, case: dict[str, Any], every_check: bool
) -> None:
    assert run_web_static(tmp_path, _web_static_step()["run"], **case) == (every_check, 7)


DECISION_MUTATIONS: list[tuple[str, str, tuple[str, str], dict[str, Any]]] = [
    # the fail-closed branch removed: a failed fetch takes the branch as unchanged
    ("fetch-failure-skips", "unchanged", ('[ -n "$base" ] &&', '[ -z "$base" ] ||'), {"origin": False}),
    # a diff error taken as "unchanged": only exit 0 may skip
    (
        "diff-error-skips",
        "unchanged",
        (
            '&& git diff --quiet --no-renames "$base" HEAD -- "$@"',
            '&& { git diff --quiet --no-renames "$base" HEAD -- "$@" || [ $? -gt 1 ]; }',
        ),
        {"diff_error": True},
    ),
    # the dispatch condition removed: a run of the merge queue would compare and skip
    (
        "queue-compares",
        "merge_base",
        ('[ "$EVENT" != "workflow_dispatch" ]', "false"),
        {"event": "merge_group", "ref": QUEUE_REF},
    ),
    # the ref conditions removed: a dispatch on develop or main compares and skips
    ("develop-compares", "merge_base", ('|| [ "$REF" = "refs/heads/develop" ]', ""), {"ref": "refs/heads/develop"}),
    ("main-compares", "merge_base", ('|| [ "$REF" = "refs/heads/main" ]', ""), {"ref": "refs/heads/main"}),
]
"""Changes of `merge_base` and `unchanged` that each make a part skip what it has to run: the function, the old and the
new text, and the case that notices it."""


@pytest.mark.parametrize(("label", "name", "change", "case"), DECISION_MUTATIONS)
def test_the_tests_catch_each_mutation_of_the_decision(
    tmp_path: Path, label: str, name: str, change: tuple[str, str], case: dict[str, Any]
) -> None:
    """Each mutation of the decision in the step of the part `web` makes one case of the tests of both its checks take
    the wrong way."""
    mutated = _in_part(_web_check_step()["run"], name, *change)
    base: dict[str, Any] = {"event": DISPATCH, "changed": "docs/a.md"}
    for part in ("web", "build"):
        (tmp_path / part).mkdir()
    assert run_web_static(tmp_path / "web", mutated, **case)[0] is False, label
    assert run_web_check(tmp_path / "build", _web_build_script(mutated), **{**base, **case}) is False, label


@pytest.mark.parametrize(
    ("label", "old", "new", "case"),
    [
        # only the last commit compared: an earlier change of the branch is not noticed
        ("last-commit-only", f"git merge-base {DEVELOP_REF} HEAD", "git rev-parse HEAD~1", {}),
        # develop by its short name: git takes the branch or the tag of that name, which is the head itself
        ("short-name-branch", f"merge-base {DEVELOP_REF}", "merge-base origin/develop", {"branch": "origin/develop"}),
        ("short-name-tag", f"merge-base {DEVELOP_REF}", "merge-base origin/develop", {"tag": "origin/develop"}),
    ],
)
def test_the_tests_catch_a_comparison_with_the_wrong_commit(
    tmp_path: Path, label: str, old: str, new: str, case: dict[str, Any]
) -> None:
    mutated = _in_part(_web_static_step()["run"], "merge_base", old, new)
    assert run_web_static(tmp_path, mutated, changed="web/src/a.ts", **case)[0] is False, label


SLOW_FETCH = """#!/bin/sh
[ "$1" = fetch ] && exec sleep 600
exec "{git}" "$@"
"""
"""A `git` whose fetch does not end by itself."""


def test_a_fetch_that_takes_too_long_runs_every_check(tmp_path: Path) -> None:
    """The fetch of develop's history has a time limit (60 s, one second here): when it is over, nothing is compared
    and the part runs every check."""
    slow = tmp_path / "slow"
    slow.mkdir()
    (slow / "git").write_text(SLOW_FETCH.replace("{git}", str(shutil.which("git"))), encoding="utf-8")
    (slow / "git").chmod(0o755)
    run = _in_part(_web_static_step()["run"], "merge_base", "timeout 60 git", f'timeout 1 "{slow}/git"')
    assert run_web_static(tmp_path, run) == (True, 0)


SHALLOW_UI = """#!/bin/sh
echo "python3 $*" >> "$CALLED"
case "$*" in
  *"light_consistency.py ui"*)
    exec git fetch --quiet --depth=1 origin +refs/heads/develop:refs/remotes/origin/develop ;;
esac
"""
"""A `python3` whose run of the UI tests fetches develop shallow again, as `ui_tests` of scripts/light_consistency.py
does: the release build checks after it on the same runner still compare with the merge base read before."""


@pytest.mark.parametrize("moved", [None, ".github/workflows/platform-pr-check.yml"])
@pytest.mark.parametrize(
    ("changed", "web", "build"),
    [
        ("docs/a.md", False, False),
        ("contracts/common.json", True, False),
        ("web/src/a.ts", True, True),
        ("Makefile", True, True),
    ],
)
def test_both_checks_of_the_web_part_decide_with_one_merge_base(
    tmp_path: Path, changed: str, web: bool, build: bool, moved: str | None
) -> None:
    """The step of the part `web` asks for the merge base once and runs the web checks and then the release build
    checks exactly when the branch changes what each reads, also when develop moved on in one of their paths, and also
    after the fetch of the UI tests made the clone shallow again (`SHALLOW_UI`)."""
    run = _web_check_step()["run"]
    shallow = {"python3": SHALLOW_UI}
    calls, code = run_in_clone(tmp_path, run, BUILD_RUNNER, changed=changed, moved=moved, stand_ins=shallow)
    assert code == 0, (tmp_path / "stdout").read_text(encoding="utf-8")
    assert calls == [
        *(WEB_STATIC_CALLS if web else [WEB_STATIC_E2E_PY]),
        *(["make platform-web-check"] if build else []),
    ]
    out = (tmp_path / "stdout").read_text(encoding="utf-8")
    assert (WEB_STATIC_EQUAL in out) is not web
    assert (BUILD_EQUAL in out) is not build
    assert "::error" not in out


@pytest.mark.parametrize(
    ("label", "old", "new", "case"),
    [
        # each path dropped from the comparison: a change of it is no longer noticed
        ("web-dropped", "web_paths=(web ", "web_paths=(", {"changed": WEB_STATIC_FILES[0]}),
        *(
            (f"{path}-dropped", f"{path}{end}", end.strip(" "), {"changed": file})
            for path, end, file in zip(
                WEB_STATIC_PATHS[1:],
                (" ", " ", "\n", " ", "\n", " ", " ", "\n", " ", " ", "\n", " ", ")"),
                WEB_STATIC_FILES[1:],
                strict=True,
            )
        ),
    ],
)
def test_the_tests_of_the_web_checks_catch_each_dropped_path(
    tmp_path: Path, label: str, old: str, new: str, case: dict[str, Any]
) -> None:
    """Each path dropped makes one case of the test above take the wrong way (the web checks are skipped)."""
    mutated = _in_part(_web_static_step()["run"], "web_static", old, new)
    assert run_web_static(tmp_path, mutated, **case)[0] is False, label


def test_a_comparison_with_the_tip_of_develop_runs_the_checks_for_nothing(tmp_path: Path) -> None:
    """Why the parts compare with the merge base: against the tip, a change develop took meanwhile counts as the
    branch's (run 51560514332 of a pull request that changes two Python tests; runs 51579094277 and 51580358544,
    which the launcher check pushed over the limit after develop had changed the workflow)."""

    def mutated_step(step: dict[str, Any]) -> str:
        return _in_part(step["run"], "merge_base", f"git merge-base {DEVELOP_REF} HEAD", f"git rev-parse {DEVELOP_REF}")

    mutated = mutated_step(_web_check_step())
    workflow = ".github/workflows/platform-pr-check.yml"
    for name in ("web", "build"):
        (tmp_path / name).mkdir()
    assert run_web_static(tmp_path / "web", mutated, changed="src/agent_hub/a.py", moved="web/src/a.ts") == (True, 0)
    build = _web_build_script(mutated)
    assert run_web_check(tmp_path / "build", build, event=DISPATCH, changed="docs/a.md", moved=workflow)
